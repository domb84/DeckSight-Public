#!/usr/bin/env python3
"""Build DeckSight bridge (ANX OCM) firmware images from the stock image.

  python3 tools/bios/ocm_patch.py BASE OUT --version-build 0xD5 --audit

BASE is the stock 32 KB OCM image v1.06.04: the BIOS copy (FFS 9043a177-...)
or a dump of your own bridge (tools/decksight-bridge-flash.py dump); both are
byte-identical and checked by SHA-256. The image is not in the repo.

With no options the output is byte-identical to BASE. Every option is a named
patch that says exactly which bytes it changes; --audit lists them. The CRC-32
at 0x7FFC is recomputed last. Write the result with
tools/decksight-bridge-flash.py write OUT.

Patches:
  --version-build N   set header byte 0x102 (reported as bridge reg 0x01:0x99,
                      not visible to the host; 0x100/0x101 also go to DPCD
                      0x50A/0x50B, so they are left alone). Use it to tell our
                      images apart from stock: stock is 0x04.
  --probe-counters    diagnostic, no behaviour change: count Timer 0 ticks in
                      bridge regs 0x01:0xBA/0xBB and main-loop passes in
                      0x01:0xBC/0xBD (16-bit, little-endian). Reading them
                      twice (decksight-bridge-flash.py counters) gives the
                      real tick length and proves injected code runs.
  --panel-restart     THE FIX (includes the counters). After every "video
                      stable" the bridge itself runs the boot service's proven
                      sequence (decksight-dsi-restart.py steps("panel",
                      host_reset=True)): display off, sleep in, command mode,
                      r04 panel init, DSI reset around the switch to video,
                      with display-on moved after video starts (Valve's
                      order; avoids static). If the EC is doing its own init
                      (boot, wake) it waits until the EC is done. Delays are
                      DELAY_SCALE ticks per stated ms (1 tick = 1.13 ms). State/diagnostics in bridge regs 0x01:0xBE-0xC2;
                      write 0xD1 to 0x01:0xB9 to switch it off until reboot.

Experiments (D-PHY settings where r04 differs from the Linux driver):
  --fast-restart      Fix v1, internally fix4 (needs --panel-restart): settle 100 ticks instead of
                      250, display-off wait 20 instead of 64, sleep-in wait
                      108 instead of 150. Nothing else changes.
  --stop-wait N       PHY_STOP_WAIT_TIME (DSI 0xA4 bits 8-15) = N instead of
                      0 (Linux dw-mipi-dsi: 0x20). The DSI set-up (0x0103)
                      builds 0xA4 from the lane count with the other bytes
                      zero and writes it via 0x3832 at 0x03E8; that call is
                      redirected to set byte 1 first.
  --clock-noncontinuous
                      LPCLK_CTRL (DSI 0x94) = 3 (automatic clock-lane
                      control) instead of 1 (continuous HS clock). Both
                      writers change: the set-up (immediate at 0x0651) and
                      the DSI reset routine 0x2AF3 (immediate at 0x2BB9).
  --burst             DSI burst video mode (Valve's setting on the LCD and OLED
                      Decks) instead of r04's non-burst: the panel-table byte
                      SW_PANEL_INFO_1 (0x01:0xB1, from the EC) gets trans_mode
                      2 when the OCM reads it at 0x06A3 (f_0666), and the value
                      is written back so video_init's later read sees it too.
  --clean-reset       a gentler dsi_host_reset (needs --panel-restart for the
                      tick wait): hold the core in reset for CLEAN_HOLD_TICKS
                      between PWR_UP 0 and 1, and only request the HS clock
                      once PHY_STATUS shows the clock lane and all four data
                      lanes in stop state (bounded wait). Use with --stop-wait.
"""

import argparse
import hashlib
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import asm8051  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "bridge_flash", os.path.join(os.path.dirname(HERE), "decksight-bridge-flash.py"))
bridge_flash = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bridge_flash)

STOCK_SHA256 = bridge_flash.STOCK_SHA256
OCM_SIZE = bridge_flash.OCM_SIZE
CRC_OFFSET = bridge_flash.CRC_OFFSET
VERSION_BUILD = 0x102
STOCK_USED_END = 0x3E12          # stock code/data ends here; 0xFF up to the CRC
FREE_START, FREE_END = 0x3E20, CRC_OFFSET


class PatchError(Exception):
    pass


class Image:
    """A stock image being patched. Every change is recorded for the audit."""

    def __init__(self, base: bytes):
        if len(base) != OCM_SIZE:
            raise PatchError(f"base is {len(base):#x} bytes, expected {OCM_SIZE:#x}")
        self.data = bytearray(base)
        self.changes = []            # (address, old bytes, new bytes, why)
        self.free = FREE_START

    def put(self, address, old: bytes, new: bytes, why):
        """Replace bytes at address, checking they are what we expect first."""
        if len(old) != len(new):
            raise PatchError(f"{why}: old/new length differ")
        current = bytes(self.data[address:address + len(old)])
        if current != old:
            raise PatchError(f"{why}: expected {old.hex(' ')} at {address:#06x}, found {current.hex(' ')}")
        if address + len(new) > CRC_OFFSET:
            raise PatchError(f"{why}: would overwrite the CRC")
        self.data[address:address + len(new)] = new
        self.changes.append((address, old, new, why))

    def place(self, source, why, symbols=None, align=1):
        """Assemble source into free space (which must still be 0xFF). Returns labels."""
        start = (self.free + align - 1) // align * align
        code, labels = asm8051.assemble(source, start, symbols)
        if start + len(code) > FREE_END:
            raise PatchError(f"{why}: out of free space")
        self.put(start, b"\xff" * len(code), code, why)
        self.free = start + len(code)
        return labels

    def finish(self) -> bytes:
        crc = bridge_flash.ocm_crc(bytes(self.data[:CRC_OFFSET]))
        old = bytes(self.data[CRC_OFFSET:])
        new = crc.to_bytes(4, "big")
        if old != new:
            self.data[CRC_OFFSET:] = new
            self.changes.append((CRC_OFFSET, old, new, "CRC-32"))
        problems = bridge_flash.check_image(bytes(self.data))
        if problems:
            raise PatchError("built image failed validation: " + "; ".join(problems))
        return bytes(self.data)


def check_base(base: bytes, allow_other=False):
    digest = hashlib.sha256(base).hexdigest()
    if digest != STOCK_SHA256 and not allow_other:
        raise PatchError(f"base SHA-256 {digest} is not the stock v1.06.04 image")
    return digest


def patch_version_build(image: Image, value: int):
    if not 0 <= value <= 0xFF:
        raise PatchError("--version-build must be a byte")
    old = bytes(image.data[VERSION_BUILD:VERSION_BUILD + 1])
    if old[0] != value:
        image.put(VERSION_BUILD, old, bytes([value]), f"version build byte {old[0]:#04x} -> {value:#04x}")


# Hook points in the stock image (see BRIDGE-FIRMWARE.md).
T0_VECTOR = 0x000B               # ljmp 0x29f9 (Timer 0 ISR: reloads 0xE5A2, counts soft timers)
T0_ISR = 0x29F9
MAIN_LOOP_CALL = 0x382D          # lcall 0x3779 inside "0x382a: lcall 0x3057; lcall 0x3779; sjmp 0x382a"
MAIN_LOOP_TARGET = 0x3779
# Page 0x01 registers. 0xE0-0xE9 (used by fix1) turned out not to hold values
# on the Deck; Valve's Galileo firmware uses 0xB9-0xC2 on this chip family
# (reads 0xB9-0xBD as EC-written inputs, writes 0xBE-0xC2), and neither our
# stock OCM nor the EC table touches them.
ENABLE = 0x01B9                  # host-written switch: 0xD1 = fix off (until power cycle)
TICK_COUNTER = 0x01BA            # 16-bit Timer 0 ticks
LOOP_COUNTER = 0x01BC            # 16-bit main-loop passes


def _redirect(image: Image, at, target, new_target, opcode, why):
    old = bytes([opcode, target >> 8, target & 0xFF])
    image.put(at, old, bytes([opcode, new_target >> 8, new_target & 0xFF]), why)


TICK_RAW, TICK_SEEN = 0x1E, 0x1F   # internal RAM, bank 3 R6/R7: the firmware never uses bank 3

# --panel-restart state, page 0x01 registers next to the counters
STATE, DEADLINE, RESTARTS, REASON = 0x01BE, 0x01BF, 0x01C1, 0x01C2
DISABLED = 0xD1
VIDEO_STABLE_TAIL = 0x3C43        # "mov dptr,#0xa044; movx a,@dptr; orl a,#1; movx @dptr,a; ret"
DSI_PAGE = 0xC0
MODE_CFG, PWR_UP, CMD_PKT_STATUS, GEN_HDR = 0x34, 0x04, 0x74, 0x6C
DELAY_RECORD, END_RECORD = 0xAA, 0xFF
DELAY_SCALE = 1                   # ticks per stated ms. Measured on the Deck: 1 tick = 1.13 ms
                                  # (fix2), so 1 tick per ms meets every stated minimum
DISPLAY_ON = (GEN_HDR, 0x29 << 8 | 0x05)   # DCS short write 0x29 (set_display_on)
DISPLAY_ON_DELAY_MS = 40          # ~2 frames of video before display-on
SETTLE_MS, EC_TIMEOUT_MS, POST_EC_MS, COOLDOWN_MS = 250, 1000, 100, 500
FIFO_TICKS = 20

# --fast-restart (fix4, released as Fix v1). Wait values are ticks (1.13 ms each).
# Settle must still outlast the EC starting its own init (emulated: +29 ms).
FAST_SETTLE_MS = 100
# Sleep-in to sleep-out must be >= 120 ms (DCS); 108 ticks = 122 ms, and the
# first tick can be short, but two packets' pacing also falls in between.
# The sleep-out (60) and display-on (40) waits stay as they are: r04's 60 is
# already below the Linux driver's 120.
FAST_WAITS = {64: 20, 150: 108}   # after display-off, after sleep-in


def _counters_asm(tail):
    """Timer 0 hook + main-loop hook. `tail` is assembled after the counting
    and must end the hook (a jump). Adds no stack in the interrupt; the loop
    hook is entered from main's lcall and must leave with a jump to 0x3779."""
    return f"""
    t0_hook:    inc   {TICK_RAW:#04x}
                ljmp  {T0_ISR:#06x}

    loop_hook:  lcall fold
                mov   dptr, #{LOOP_COUNTER:#06x}
                movx  a, @dptr
                add   a, #1
                movx  @dptr, a
                inc   dptr
                movx  a, @dptr
                addc  a, #0
                movx  @dptr, a
    {tail}

    ; fold the ISR's 8-bit tick count into the 16-bit counter (uses A, R6, R7, DPTR)
    fold:       mov   a, {TICK_RAW:#04x}
                mov   r6, a
                clr   c
                subb  a, {TICK_SEEN:#04x}
                mov   {TICK_SEEN:#04x}, r6
                mov   r7, a
                mov   dptr, #{TICK_COUNTER:#06x}
                movx  a, @dptr
                add   a, r7
                movx  @dptr, a
                inc   dptr
                movx  a, @dptr
                addc  a, #0
                movx  @dptr, a
                ret
    """


def patch_probe_counters(image: Image):
    """Adds no stack anywhere: the Timer 0 hook only does `inc 0x1e` (no
    flags, no registers) and the main-loop hook ends in a tail jump, so the
    stock routines run at their original depth (the stack is only 0xF0-0xFF).
    The main loop folds the 8-bit count into 16-bit counters in bridge regs
    0x01:0xBA..0xBD."""
    labels = image.place(_counters_asm(f"ljmp  {MAIN_LOOP_TARGET:#06x}"),
                         "probe counters: Timer 0 tick and main-loop counters")
    _redirect(image, T0_VECTOR, T0_ISR, labels["t0_hook"], 0x02, "Timer 0 vector -> tick counter hook")
    _redirect(image, MAIN_LOOP_CALL, MAIN_LOOP_TARGET, labels["loop_hook"], 0x12,
              "main loop call -> loop counter hook")
    return labels


def _load_restart_tool():
    spec = importlib.util.spec_from_file_location(
        "dsi_restart", os.path.join(os.path.dirname(HERE), "decksight-dsi-restart.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def proven_records():
    """The boot service's proven 'panel --host-reset' sequence, unchanged."""
    tool = _load_restart_tool()
    records = []
    for step in tool.steps("panel", host_reset=True):
        if step[0] == "wait":
            records.append((DELAY_RECORD, round(step[1] * 1000)))
        elif step[0] == "write":
            register, value = step[1], step[2]
            if register not in (GEN_HDR, 0x70, MODE_CFG, PWR_UP):
                raise PatchError(f"unexpected register {register:#x} in the restart sequence")
            records.append((register, value))
        else:
            raise PatchError(f"unexpected step {step}")
    return records


def restart_records(fast=False):
    """The proven sequence with one change, as Valve's Galileo firmware does it:
    display-on (DCS 0x29) is sent after video has started (plus ~2 frames),
    not at the end of the init while still in command mode. Sent in command
    mode, the lit panel shows its internal memory (static) until video
    arrives. DCS in video mode works on the Deck (brightness uses it)."""
    records = proven_records()
    if records.count(DISPLAY_ON) != 1:
        raise PatchError("expected exactly one display-on in the proven sequence")
    records.remove(DISPLAY_ON)
    if fast:
        for old, new in FAST_WAITS.items():
            if records.count((DELAY_RECORD, old)) != 1:
                raise PatchError(f"expected exactly one {old} ms wait in the proven sequence")
            records[records.index((DELAY_RECORD, old))] = (DELAY_RECORD, new)
    return records + [(DELAY_RECORD, DISPLAY_ON_DELAY_MS), DISPLAY_ON]


def _table_asm(records):
    lines = ["restart_table:"]
    for register, value in records:
        lines.append(f"    db {register:#04x}, " + ", ".join(f"{(value >> (8 * i)) & 0xFF:#04x}" for i in range(4)))
    lines.append(f"    db {END_RECORD:#04x}, 0, 0, 0, 0")
    return "\n".join(lines)


def _ticks(ms):
    value = ms * DELAY_SCALE
    if not 0 < value < 0x8000:
        raise PatchError("delay out of range")
    return value


def patch_panel_restart(image: Image, fast=False):
    settle_ms = FAST_SETTLE_MS if fast else SETTLE_MS
    settle, ec_timeout, post_ec, cooldown = (_ticks(m) for m in (settle_ms, EC_TIMEOUT_MS, POST_EC_MS, COOLDOWN_MS))
    state_machine = f"""
    sm:         mov   dptr, #{STATE:#06x}
                movx  a, @dptr
                cjne  a, #0xa1, sm_a2
                mov   dptr, #{DSI_PAGE << 8 | MODE_CFG:#06x}   ; A1: is the EC starting its own init?
                movx  a, @dptr
                jnb   acc.0, sm_a1_wait
                mov   r7, #0xa2
                mov   r6, #{ec_timeout >> 8:#04x}
                mov   r5, #{ec_timeout & 0xFF:#04x}
                lcall set_state
                ljmp  sm_done
    sm_a1_wait: lcall expired
                jb    acc.7, sm_done_s1
                mov   r7, #0x01                  ; reason 1: no EC init (mode change)
                ljmp  sm_restart
    sm_done_s1: ljmp  sm_done
    sm_a2:      cjne  a, #0xa2, sm_a3
                mov   dptr, #{DSI_PAGE << 8 | MODE_CFG:#06x}   ; A2: wait for the EC to return to video
                movx  a, @dptr
                jb    acc.0, sm_a2_wait
                mov   r7, #0xa3
                mov   r6, #{post_ec >> 8:#04x}
                mov   r5, #{post_ec & 0xFF:#04x}
                lcall set_state
                ljmp  sm_done
    sm_a2_wait: lcall expired
                jb    acc.7, sm_done_s2
                mov   dptr, #{STATE:#06x}        ; the EC never finished: leave it alone
                clr   a
                movx  @dptr, a
    sm_done_s2: ljmp  sm_done
    sm_a3:      cjne  a, #0xa3, sm_a4
                lcall expired                    ; A3: short pause after the EC's init
                jb    acc.7, sm_done
                mov   r7, #0x02                  ; reason 2: after the EC's own init
                sjmp  sm_restart
    sm_a4:      cjne  a, #0xa4, sm_done
                lcall expired                    ; A4: cooldown after a restart
                jb    acc.7, sm_done
                mov   dptr, #{STATE:#06x}
                clr   a
                movx  @dptr, a
                sjmp  sm_done
    sm_restart: mov   dptr, #{REASON:#06x}
                mov   a, r7
                movx  @dptr, a
                lcall restart
                mov   r7, #0xa4
                mov   r6, #{cooldown >> 8:#04x}
                mov   r5, #{cooldown & 0xFF:#04x}
                lcall set_state
    sm_done:    ljmp  {MAIN_LOOP_TARGET:#06x}

    ; state = R7, deadline = now + R6:R5 ticks
    set_state:  mov   dptr, #{STATE:#06x}
                mov   a, r7
                movx  @dptr, a
                mov   dptr, #{TICK_COUNTER:#06x}
                movx  a, @dptr
                add   a, r5
                mov   r5, a
                inc   dptr
                movx  a, @dptr
                addc  a, r6
                mov   dptr, #{DEADLINE + 1:#06x}
                movx  @dptr, a
                mov   dptr, #{DEADLINE:#06x}
                mov   a, r5
                movx  @dptr, a
                ret

    ; A = high byte of (now - deadline): acc.7 set means not expired yet
    expired:    mov   dptr, #{DEADLINE:#06x}
                movx  a, @dptr
                mov   r5, a
                inc   dptr
                movx  a, @dptr
                mov   r6, a
                mov   dptr, #{TICK_COUNTER:#06x}
                movx  a, @dptr
                clr   c
                subb  a, r5
                inc   dptr
                movx  a, @dptr
                subb  a, r6
                ret

    ; one Timer 0 tick (bounded, so a stopped timer cannot hang the main loop)
    wait_tick:  mov   a, {TICK_RAW:#04x}
                mov   r1, #0
                mov   b, #0
    wt_loop:    cjne  a, {TICK_RAW:#04x}, wt_done
                djnz  b, wt_loop
                djnz  r1, wt_loop
    wt_done:    ljmp  fold

    ; the proven sequence, then always video mode + host running (restore_video)
    restart:    mov   dptr, #{DSI_PAGE << 8 | MODE_CFG:#06x}
                movx  a, @dptr
                jb    acc.0, rs_skip                ; not in video mode: send nothing
                mov   dptr, #{DSI_PAGE << 8 | PWR_UP:#06x}
                movx  a, @dptr
                jb    acc.0, rs_go                  ; host must be running
    rs_skip:    mov   dptr, #{REASON:#06x}
                movx  a, @dptr
                orl   a, #0x80
                movx  @dptr, a
                ret
    rs_go:      mov   r4, #high(restart_table)
                mov   r5, #low(restart_table)
    rs_next:    mov   dph, r4
                mov   dpl, r5
                clr   a
                movc  a, @a+dptr
                mov   r1, a
                mov   a, #1
                movc  a, @a+dptr
                mov   r2, a
                mov   a, #2
                movc  a, @a+dptr
                mov   r3, a
                mov   a, #3
                movc  a, @a+dptr
                mov   r6, a
                mov   a, #4
                movc  a, @a+dptr
                mov   r7, a
                mov   a, r5
                add   a, #5
                mov   r5, a
                mov   a, r4
                addc  a, #0
                mov   r4, a
                cjne  r1, #{END_RECORD:#04x}, rs_notend
                ljmp  rs_end
    rs_notend:  cjne  r1, #{DELAY_RECORD:#04x}, rs_write
    rs_delay:   mov   a, r2                         ; R3:R2 ms, DELAY_SCALE ticks each
                orl   a, r3
                jz    rs_next
                mov   r0, #{DELAY_SCALE}
    rs_ms:      lcall wait_tick
                djnz  r0, rs_ms
                mov   a, r2
                jnz   rs_nb
                dec   r3
    rs_nb:      dec   r2
                sjmp  rs_delay
    rs_write:   mov   dph, #{DSI_PAGE:#04x}         ; 32-bit DSI register, low byte first
                mov   dpl, r1
                mov   a, r2
                movx  @dptr, a
                inc   dptr
                mov   a, r3
                movx  @dptr, a
                inc   dptr
                mov   a, r6
                movx  @dptr, a
                inc   dptr
                mov   a, r7
                movx  @dptr, a
                cjne  r1, #{GEN_HDR:#04x}, rs_next
                mov   r0, #{FIFO_TICKS}             ; packet sent: wait (bounded) for empty FIFOs
    rs_fifo:    mov   dptr, #{DSI_PAGE << 8 | CMD_PKT_STATUS:#06x}
                movx  a, @dptr
                anl   a, #0x05
                xrl   a, #0x05
                jz    rs_sent
                lcall wait_tick
                djnz  r0, rs_fifo
    rs_sent:    lcall wait_tick                     ; and a tick of pacing, like the EC
                ljmp  rs_next
    rs_end:     mov   dptr, #{DSI_PAGE << 8 | MODE_CFG:#06x}
                clr   a
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                mov   dptr, #{DSI_PAGE << 8 | PWR_UP:#06x}
                mov   a, #1
                movx  @dptr, a
                clr   a
                inc   dptr
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                inc   dptr
                movx  @dptr, a
                mov   dptr, #{RESTARTS:#06x}
                movx  a, @dptr
                inc   a
                movx  @dptr, a
                ret

    ; replaces the end of the stock "video stable" routine (0x3c43): same EC
    ; interrupt, then arm the fix. Uses only A, DPTR and PSW, like the original.
    vs_hook:    mov   dptr, #0xa044
                movx  a, @dptr
                orl   a, #0x01
                movx  @dptr, a
                mov   dptr, #{ENABLE:#06x}
                movx  a, @dptr
                xrl   a, #{DISABLED:#04x}
                jz    vs_done
                mov   dptr, #{STATE:#06x}
                movx  a, @dptr
                xrl   a, #0xa4                      ; cooling down after a restart
                jz    vs_done
                mov   dptr, #{STATE:#06x}
                mov   a, #0xa1
                movx  @dptr, a
                mov   dptr, #{TICK_COUNTER:#06x}
                movx  a, @dptr
                add   a, #{settle & 0xFF:#04x}
                mov   dptr, #{DEADLINE:#06x}
                movx  @dptr, a
                mov   dptr, #{TICK_COUNTER + 1:#06x}
                movx  a, @dptr
                addc  a, #{settle >> 8:#04x}
                mov   dptr, #{DEADLINE + 1:#06x}
                movx  @dptr, a
    vs_done:    ret
    """
    source = _counters_asm(state_machine) + "\n" + _table_asm(restart_records(fast))
    labels = image.place(source, "panel restart: counters, state machine, restart routine and table")
    _redirect(image, T0_VECTOR, T0_ISR, labels["t0_hook"], 0x02, "Timer 0 vector -> tick counter hook")
    _redirect(image, MAIN_LOOP_CALL, MAIN_LOOP_TARGET, labels["loop_hook"], 0x12,
              "main loop call -> counters + panel restart state machine")
    image.put(VIDEO_STABLE_TAIL, bytes([0x90, 0xA0, 0x44]),
              bytes([0x02, labels["vs_hook"] >> 8, labels["vs_hook"] & 0xFF]),
              "video stable notify -> arm the panel restart")
    return labels


PHY_IF_CFG_CALL = 0x03E8          # lcall 0x3832 writing PHY_IF_CFG (value in IRAM 0x36..0x39, MSB first)
PHY_IF_CFG_WRITE = 0x3832
PHY_IF_CFG_BYTE1 = 0x38           # bits 8-15: PHY_STOP_WAIT_TIME
LPCLK_IMMEDIATES = (0x0651, 0x2BB9)   # immediates of "mov 0x45, #0x01" at 0x064F (set-up) and "mov 0x38, #0x01" at 0x2BB7 (DSI reset)


def patch_stop_wait(image: Image, value: int):
    if not 0 < value <= 0xFF:
        raise PatchError("--stop-wait must be 1..255")
    labels = image.place(f"""
    stop_wait:  mov   {PHY_IF_CFG_BYTE1:#04x}, #{value:#04x}
                ljmp  {PHY_IF_CFG_WRITE:#06x}
    """, f"PHY_STOP_WAIT_TIME = {value:#04x} before PHY_IF_CFG is written")
    _redirect(image, PHY_IF_CFG_CALL, PHY_IF_CFG_WRITE, labels["stop_wait"], 0x12,
              "DSI set-up: PHY_IF_CFG write -> stop-wait stub")


def patch_clock_noncontinuous(image: Image):
    for address in LPCLK_IMMEDIATES:
        image.put(address, b"\x01", b"\x03", f"LPCLK_CTRL 1 -> 3 (non-continuous clock) at {address:#06x}")


PANEL_INFO_1_READ = 0x06A3        # mov dptr,#0x01b1 (3 bytes), then movx a,@dptr at 0x06A6
PANEL_INFO_1 = 0x01B1
TRANS_MODE_MASK, TRANS_MODE_BURST = 0x0C, 2 << 2
WRITE32 = 0x384C                  # f_384c: 32-bit register write used by dsi_host_reset
RESET_RELEASE_CALL = 0x2B86       # lcall f_384c writing PWR_UP = 1
CLOCK_REQUEST_CALL = 0x2BDD       # lcall f_384c writing LPCLK_CTRL
DSI_BASE_HI = 0x33                # IRAM: high byte of the port's DSI base address (0xC0 for port 0)
PHY_STATUS_OFFSET = 0xB0
STOP_STATE_LO, STOP_STATE_HI = 0x94, 0x0A   # bits 2 (clock lane), 4, 7 (lanes 0, 1) | 9, 11 (lanes 2, 3)
CLEAN_HOLD_TICKS = 2
CLEAN_WAIT_TICKS = 20


def patch_burst(image: Image):
    labels = image.place(f"""
    burst:      mov   dptr, #{PANEL_INFO_1:#06x}
                movx  a, @dptr
                anl   a, #{~TRANS_MODE_MASK & 0xFF:#04x}
                orl   a, #{TRANS_MODE_BURST:#04x}
                movx  @dptr, a                  ; written back: video_init reads it again later
                ljmp  {PANEL_INFO_1_READ + 3:#06x}   ; the original movx a,@dptr re-reads it
    """, "burst: force SW_PANEL_INFO_1 trans_mode = 2")
    image.put(PANEL_INFO_1_READ, bytes([0x90, 0x01, 0xB1]),
              bytes([0x02, labels["burst"] >> 8, labels["burst"] & 0xFF]),
              "f_0666: SW_PANEL_INFO_1 read -> burst stub")


def patch_clean_reset(image: Image, wait_tick):
    labels = image.place(f"""
    ; between PWR_UP = 0 and PWR_UP = 1: hold the core in reset, then do the write
    hold:       mov   r0, #{CLEAN_HOLD_TICKS}
    hold_loop:  lcall {wait_tick:#06x}
                djnz  r0, hold_loop
                mov   r7, 0x34                  ; reload the DSI base for f_384c (wait_tick uses R6/R7)
                mov   r6, 0x33
                mov   r5, 0x32
                mov   r4, 0x31
                ljmp  {WRITE32:#06x}            ; tail call: f_384c runs at its stock depth

    ; before LPCLK_CTRL: wait (bounded) until clock lane and data lanes are in stop state
    clock_req:  mov   r0, #{CLEAN_WAIT_TICKS}
    clk_poll:   mov   dph, {DSI_BASE_HI:#04x}
                mov   dpl, #{PHY_STATUS_OFFSET:#04x}
                movx  a, @dptr
                anl   a, #{STOP_STATE_LO:#04x}
                xrl   a, #{STOP_STATE_LO:#04x}
                jnz   clk_wait
                inc   dptr
                movx  a, @dptr
                anl   a, #{STOP_STATE_HI:#04x}
                xrl   a, #{STOP_STATE_HI:#04x}
                jz    clk_go
    clk_wait:   lcall {wait_tick:#06x}
                djnz  r0, clk_poll
    clk_go:     mov   r7, 0x34
                mov   r6, 0x33
                mov   r5, 0x32
                mov   r4, 0x31
                ljmp  {WRITE32:#06x}
    """, "clean reset: reset hold time and stop-state wait before the HS clock")
    _redirect(image, RESET_RELEASE_CALL, WRITE32, labels["hold"], 0x12,
              "dsi_host_reset: PWR_UP = 1 write -> hold time first")
    _redirect(image, CLOCK_REQUEST_CALL, WRITE32, labels["clock_req"], 0x12,
              "dsi_host_reset: LPCLK_CTRL write -> wait for stop state first")
    return labels


def build(base: bytes, version_build=None, probe_counters=False, panel_restart=False,
          stop_wait=None, clock_noncontinuous=False, burst=False, clean_reset=False,
          allow_other_base=False, fast_restart=False) -> Image:
    if fast_restart and not panel_restart:
        raise PatchError("--fast-restart needs --panel-restart")
    check_base(base, allow_other_base)
    image = Image(base)
    if version_build is not None:
        patch_version_build(image, version_build)
    restart_labels = None
    if panel_restart:
        restart_labels = patch_panel_restart(image, fast_restart)          # includes the counters
    elif probe_counters:
        patch_probe_counters(image)
    if stop_wait is not None:
        patch_stop_wait(image, stop_wait)
    if clock_noncontinuous:
        patch_clock_noncontinuous(image)
    if burst:
        patch_burst(image)
    if clean_reset:
        if restart_labels is None:
            raise PatchError("--clean-reset needs --panel-restart (it uses the tick wait)")
        patch_clean_reset(image, restart_labels["wait_tick"])
    image.finish()
    return image


def audit(image: Image) -> str:
    lines = []
    for address, old, new, why in image.changes:
        lines.append(f"  {address:#06x}+{len(new):<4} {why}")
        if len(new) <= 8:
            lines.append(f"            {old.hex(' ')} -> {new.hex(' ')}")
    return "\n".join(lines) if lines else "  no changes (byte-identical to the base)"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("base", help="stock OCM image (32 KB)")
    parser.add_argument("output")
    parser.add_argument("--version-build", type=lambda t: int(t, 0), help="header byte 0x102")
    parser.add_argument("--probe-counters", action="store_true", help="diagnostic tick/loop counters")
    parser.add_argument("--panel-restart", action="store_true", help="the fix (includes the counters)")
    parser.add_argument("--fast-restart", action="store_true", help="shorter waits for --panel-restart (Fix v1)")
    parser.add_argument("--stop-wait", type=lambda t: int(t, 0), help="experiment: PHY_STOP_WAIT_TIME")
    parser.add_argument("--clock-noncontinuous", action="store_true", help="experiment: LPCLK_CTRL = 3")
    parser.add_argument("--burst", action="store_true", help="experiment: DSI burst video mode")
    parser.add_argument("--clean-reset", action="store_true", help="experiment: gentler dsi_host_reset")
    parser.add_argument("--audit", action="store_true", help="list every changed byte range")
    args = parser.parse_args(argv)
    with open(args.base, "rb") as f:
        base = f.read()
    try:
        image = build(base, version_build=args.version_build, probe_counters=args.probe_counters,
                      panel_restart=args.panel_restart, stop_wait=args.stop_wait,
                      clock_noncontinuous=args.clock_noncontinuous, burst=args.burst,
                      clean_reset=args.clean_reset, fast_restart=args.fast_restart)
    except PatchError as error:
        sys.exit(f"error: {error}")
    data = bytes(image.data)
    with open(args.output, "wb") as f:
        f.write(data)
    print(f"{args.output}: {bridge_flash.describe_image(data)}")
    print(f"  SHA-256 {hashlib.sha256(data).hexdigest()}")
    if args.audit:
        print("Changes:")
        print(audit(image))
    return 0


if __name__ == "__main__":
    sys.exit(main())
