"""The real r04 EC code in an emulator, for tests that need the EC (recovery).

The EC's state machine (0xF207, every tick) and mailbox code (0xF9DA, every
fifth tick) run instruction by instruction. Each host access to EC RAM lets the
EC run for a random number of instructions first, so host writes land in the
middle of EC routines. Bridge transfers are simulated: this checks logic and
ordering, not real timing.

Needs bios/F7A0133_DeckSight_signed_r04.fd.
"""

import os
import random
import struct
import sys

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [TOOLS, os.path.join(TOOLS, "bios")]
from ec8051 import Cpu, RETURN_SENTINEL  # noqa: E402

R04_FD = os.path.join(os.path.dirname(os.path.dirname(TOOLS)), "bios", "F7A0133_DeckSight_signed_r04.fd")
STATE = 0x0FD2                  # EC display state
IDLE, MAILBOX_IDLE = 0x16, 0x19
OCM_SLAVE = 0x01
TICK = 3000                 # emulated instruction slots per 1 ms tick
TRANSFER = 700              # slots taken by one simulated bridge transfer
FLAGS, POWER, GPIO_F = 0x0FE0, 0x0100, 0x1606


def find_chunks(fd):
    """The InsydeH2O capsule's $_IFLASH_ chunks: name -> (header, data start, size)."""
    chunks, i = {}, 0
    while True:
        j = fd.find(b"$_IFLASH_", i)
        if j < 0:
            return chunks
        name = fd[j + 9:j + 16].decode()
        _, data_size = struct.unpack("<II", fd[j + 16:j + 24])
        chunks[name] = (j, j + 24, data_size)
        i = j + 1


def load_ec_view():
    with open(R04_FD, "rb") as f:
        data = f.read()
    _, start, _ = find_chunks(data)["BIOSIMG"]
    return data[start:start + 0x10000]     # common + bank 0 of EC copy 1


class Machine:
    """The EC, stepped in slices so that host accesses can interleave."""

    def __init__(self, code, seed=0):
        self.random = random.Random(seed)
        self.cpu = Cpu(code)
        self.x = self.cpu.xdata
        self.slots = 0
        self.busy_until = 0
        self.tick = 0
        self.queue = []
        self.running = False
        self.writes = []            # (tick, slave, register, value)
        self.blocks = []            # (register, four data bytes): panel commands
        self.registers = {}
        self.fail_write = None      # register whose writes always fail
        self.corrupt = None         # register that reads back wrongly
        self.not_ready = False      # bridge never reports ready (until power is cut)
        self.states = []
        self.cpu.hooks = {0xF0CF: self._write1, 0xF129: self._block, 0xF082: self._read}
        self.x[POWER] = 0x10
        self.x[STATE] = MAILBOX_IDLE
        self.x[GPIO_F] = 0x10       # no host video yet

    def _done(self, ok=1):
        self.cpu.set_reg(7, ok)
        self.busy_until = self.slots + TRANSFER

    def _write1(self, cpu):
        slave, register = cpu.reg(5), cpu.reg(3)
        if slave == OCM_SLAVE and register == self.fail_write:
            return self._done(0)
        value = self.x[self.x[0x06B1] << 8 | self.x[0x06B2]]
        self.registers[slave, register] = value
        self.writes.append((self.tick, slave, register, value))
        self._done()

    def _block(self, cpu):
        self.blocks.append((self.x[0x0FD8], bytes(self.x[0x0FDA:0x0FDE])))
        self._done()

    def _read(self, cpu):
        slave, register = cpu.reg(5), cpu.reg(3)
        value = self.registers.get((slave, register), 0x02 if register == 0x90 else 0xF0)
        if register == 0x90 and self.not_ready:
            value = 0
        self.x[0x9440] = value ^ 0xFF if register == self.corrupt else value
        self._done()

    def advance(self, slots):
        for _ in range(slots):
            self.slots += 1
            if self.slots < self.busy_until:
                continue
            if not self.running:
                if not self.queue and self.slots >= (self.tick + 1) * TICK:
                    self.tick += 1
                    self.queue = [0xF207] + ([0xF9DA] if self.tick % 5 == 0 else [])
                if not self.queue:
                    continue
                self.cpu.sfr[0x81] = 0x60
                self.cpu.pc = RETURN_SENTINEL
                self.cpu._call(self.queue.pop(0))
                self.running = True
            if self.cpu.pc == RETURN_SENTINEL:
                self.running = False
                state = self.x[STATE]
                if not self.states or self.states[-1] != state:
                    if self.states and self.states[-1] in (0x1C, 0x1D, 0x1E) and state in (1, 2):
                        # The EC has cut bridge power, so its registers are lost.
                        self.registers.clear()
                        self.not_ready = False
                    self.states.append(state)
            elif self.cpu.pc in self.cpu.hooks:
                self.cpu.hooks[self.cpu.pc](self.cpu)
                self.cpu.ret()
            else:
                self.cpu.step()

    # host-side view
    def now(self):
        return self.slots / TICK / 1000

    def wait(self, seconds):
        self.advance(int(seconds * 1000 * TICK * self.random.uniform(1.0, 1.4)) + 1)

    def dpcy(self):
        """What the 0xCB command handler does (bank 1 0xAD24)."""
        self.x[FLAGS] = (self.x[FLAGS] | 0x10) & 0xBF
        self.x[STATE] = 0x1C

    def run_until(self, condition, seconds):
        end = self.now() + seconds
        while self.now() < end:
            if condition():
                return True
            self.advance(200)
        return False

    def ocm_writes(self):
        return [(r, v) for _, s, r, v in self.writes if s == OCM_SLAVE and 0x9D <= r <= 0xB1]

    def finish(self):
        """Supply host video and let the EC complete its sequence."""
        if not self.run_until(lambda: self.x[STATE] == 0x0A, 5):
            return False
        self.x[GPIO_F] = 0
        return self.run_until(lambda: self.x[STATE] == IDLE, 2)


class Page:
    """EC RAM as the host sees it. Any access may land mid-routine."""

    def __init__(self, machine, spread=60, stall=0.0):
        self.machine, self.spread, self.stall = machine, spread, stall

    def _slip(self):
        if self.machine.random.random() < self.stall:      # Linux preempts us
            self.machine.advance(self.machine.random.randrange(1, 100 * TICK))
        self.machine.advance(self.machine.random.randrange(1, self.spread))

    def __getitem__(self, address):
        self._slip()
        return self.machine.x[address]

    def __setitem__(self, address, value):
        self._slip()
        self.machine.x[address] = value
