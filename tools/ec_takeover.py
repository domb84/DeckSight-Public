"""Replace the EC's bridge panel table (display state 0x07) at runtime.

The r04 EC keeps the table in ROM and sends one (register, value) pair per tick
(~1 ms) to ANX slave 0x01, ending with the two notify writes. This module:

  1. waits for state 0x07 and pauses the state machine, using its own delay
     counter, before the notify writes have been sent;
  2. parks the machine in idle state 0x16, where the EC serves its mailbox;
  3. sends the whole replacement table through the mailbox, which uses the same
     EC routine (bank 0 0xF0CF) as the stock table, reading the settings back
     before it sends the notify writes;
  4. continues from state 0x08 with the stock 200-tick delay, as the EC would.

If the pause comes too late, nothing is replaced and the EC finishes normally.

The EC runs while we write, so the order of writes matters:
  * Pausing is one byte write (delay high byte), so it cannot be half done.
  * The EC updates the 16-bit delay in several steps. Clearing the high byte
    while the low byte is 0 can wrap the delay to 0xFFFF (~65 s), so release()
    only writes when the low byte is well away from 0. If Linux stalls us there
    and it wraps anyway, the loop sees the new value and clears it again.
  * The table index must be 0 before a new cycle or state 0x08. The EC's
    power-off state uses the same index and does not reset it first.

This module has no hardware access of its own. `page` is the EC RAM window and
`wait(seconds)` / `now()` supply time, so the same code runs against the real
EC and the emulator in test_ec_takeover.py.
"""

STATE = 0x0FD2
INDEX_HI, INDEX_LO = 0x0FD3, 0x0FD4
DELAY_HI, DELAY_LO = 0x0FD5, 0x0FD6
RETRY = 0x0FDE
ANXC, ANXD, ANXO, ANWD, ANRD = 0x0BA4, 0x0BA5, 0x0BA6, 0x0BA7, 0x0BAB

TABLE_STATE, AFTER_TABLE_STATE = 0x07, 0x08
IDLE, MAILBOX_IDLE = 0x16, 0x19
# Where the EC can stop for good: waiting for host video, or after the bridge
# failed to become ready. Both have the table index at 0, so a new cycle can
# start from them directly.
VIDEO_WAIT_STATE, FAILED_STATE = 0x0A, 0x18
# States a stock cycle passes through before the table.
BEFORE_TABLE = {IDLE, MAILBOX_IDLE, 0x1C, 0x1D, 0x1E, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x1F}
PAUSE_HI = 0x0B                 # 0x0B00 ticks, about 2.8 s
AFTER_TABLE_DELAY = 0xC8        # what the EC itself uses between 0x07 and 0x08
MAILBOX_BUSY = 0x80
READ8, WRITE8 = 0x81, 0x82
OCM_SLAVE = 0x01
NOTIFY_REGISTERS = (0x9F, 0x9E)  # in the order they are sent


class TakeoverMissed(Exception):
    """Nothing was replaced. The EC is completing its stock sequence."""


class TakeoverFailed(Exception):
    """The EC was taken over but could not be finished. Recovery is needed."""


class Takeover:
    def __init__(self, page, wait, now, log=lambda message: None):
        self.page, self.wait, self.now, self.log = page, wait, now, log

    # -- small helpers ------------------------------------------------------
    def index(self):
        return self.page[INDEX_HI] << 8 | self.page[INDEX_LO]

    def _until(self, condition, seconds, interval=0.0005):
        deadline = self.now() + seconds
        while self.now() < deadline:
            if condition():
                return True
            if interval:
                self.wait(interval)
        return condition()

    def release(self):
        """End a pause without wrapping the delay counter."""
        deadline = self.now() + 4.0
        while self.now() < deadline:
            high = self.page[DELAY_HI]
            low = self.page[DELAY_LO]
            if high == 0:
                # At most 255 ticks are left. Let the EC count them down.
                if low == 0 and self.page[DELAY_HI] == 0:
                    return
            elif 0x20 <= low <= 0xE0:
                self.page[DELAY_HI] = 0
                self.wait(0.003)  # the EC may have put the old value back; loop checks
                continue
            self.wait(0.001)
        raise TakeoverFailed("the EC delay counter did not reach zero")

    def _mailbox(self, command, slave, register, value=0):
        if self.page[ANXC] & MAILBOX_BUSY:
            raise TakeoverFailed("EC mailbox is busy; something else is using it")
        self.page[ANXD] = slave
        self.page[ANXO] = register
        for offset, byte in enumerate((value, 0, 0, 0)):
            self.page[ANWD + offset] = byte
        self.page[ANXC] = command
        if not self._until(lambda: not self.page[ANXC] & MAILBOX_BUSY, 0.3):
            raise TakeoverFailed(f"EC mailbox did not finish register 0x{register:02x}")

    def write8(self, register, value):
        self._mailbox(WRITE8, OCM_SLAVE, register, value)

    def read8(self, register):
        self._mailbox(READ8, OCM_SLAVE, register)
        return self.page[ANRD]

    # -- the sequence -------------------------------------------------------
    def pause_in_table(self, first_notify_index, timeout=3.0):
        """Wait for state 0x07 and pause there before the notify writes."""
        deadline = self.now() + timeout
        left_idle = False
        while True:                      # no sleep: the window is about 19 ms
            state = self.page[STATE]
            if state == TABLE_STATE:
                break
            if state not in BEFORE_TABLE:
                raise TakeoverMissed(f"EC was already in state 0x{state:02x}")
            left_idle = left_idle or state not in (IDLE, MAILBOX_IDLE)
            if self.now() > deadline:
                raise TakeoverMissed("EC did not reach state 0x07"
                                     + ("" if left_idle else "; it never left idle"))
        self.page[DELAY_HI] = PAUSE_HI
        # A table write may have been in progress. Let it finish, then check
        # that the machine is paused, still in 0x07, and has not sent notify.
        self.wait(0.008)
        state, index = self.page[STATE], self.index()
        self.wait(0.004)
        paused = (self.page[DELAY_HI] >= PAUSE_HI - 1 and state == TABLE_STATE
                  and self.page[STATE] == TABLE_STATE and self.index() == index)
        if not paused or index >= first_notify_index:
            if self.page[DELAY_HI]:
                self.release()
            raise TakeoverMissed(f"paused too late (state 0x{state:02x}, record {index})")
        return index

    def run(self, pairs):
        """Replace the table with `pairs`. Call straight after starting a cycle."""
        registers = [register for register, _ in pairs]
        if tuple(registers[-2:]) != NOTIFY_REGISTERS or len(set(registers)) != len(registers):
            raise ValueError("table must list each register once and end with 0x9F, 0x9E")
        settings, notify = pairs[:-2], pairs[-2:]

        index = self.pause_in_table(first_notify_index=len(settings))
        self.log(f"paused the EC in state 0x07 at record {index} of {len(pairs)}; "
                 "notify not sent")
        # A long stall could have used up the pause; never park a running cycle.
        if self.page[DELAY_HI] < 2 or self.page[STATE] != TABLE_STATE:
            raise TakeoverMissed("the pause ran out before the EC could be parked")
        self.page[STATE] = IDLE
        if self.page[STATE] != IDLE:
            self.release()
            raise TakeoverFailed("EC state did not change to idle")
        self.page[INDEX_HI] = 0
        self.page[INDEX_LO] = 0
        self.page[RETRY] = 0
        self.release()

        for register, value in settings:
            self.write8(register, value)
        for register, value in settings:
            actual = self.read8(register)
            if actual != value:
                raise TakeoverFailed(f"bridge register 0x{register:02x} read back as "
                                     f"0x{actual:02x}, expected 0x{value:02x}; notify not sent")
        self.log(f"sent and read back {len(settings)} settings")
        for register, value in notify:
            self.write8(register, value)
        self.log("sent the notify writes")

        if self.page[STATE] != MAILBOX_IDLE or self.page[ANXC] & MAILBOX_BUSY:
            raise TakeoverFailed(f"unexpected EC state 0x{self.page[STATE]:02x} before handing back")
        # The delay is zero here, so this single byte pauses the machine, and
        # the state can be changed before its next step.
        self.page[DELAY_LO] = AFTER_TABLE_DELAY
        self.page[STATE] = AFTER_TABLE_STATE
        # If Linux stalled us between those writes, some of the delay has gone.
        # Setting it again can only lengthen the wait.
        self.page[DELAY_LO] = AFTER_TABLE_DELAY
        self.log("handed back to the EC at state 0x08")

    def prepare_recovery(self):
        """Make it safe to start a stock cycle. False means let the EC run on."""
        if self.page[STATE] in (VIDEO_WAIT_STATE, FAILED_STATE):
            return self.index() == 0
        if self.page[STATE] in (TABLE_STATE, IDLE, MAILBOX_IDLE):
            # Stop a stuck mailbox request from being retried, then park.
            self.page[ANXC] = 0
            self.page[STATE] = IDLE
            if self.page[DELAY_HI] or self.page[DELAY_LO]:
                self.release()
            self.wait(0.02)
            self.page[ANXC] = 0
            self.page[STATE] = IDLE
            self.page[INDEX_HI] = 0
            self.page[INDEX_LO] = 0
            self.page[RETRY] = 0
            return True
        return False
