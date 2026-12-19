"""`test auto-limit-speed`: how fast auto-limit reacts, at 85 Hz, on Fix v3.6 or later.

  1. Jumps: a 33% white window for 2 s, then full white for 1 s, ten times. Timed from the
     moment the kernel says the white frame started on the screen (its page-flip timestamp).
     Then, on a still picture, how long the bridge takes to pass a level on: send one, stay
     off the link for a set time, ask once. (Asking non-stop for 100 ms never saw the bridge
     finish, 2026-12-19: the asking itself may hold it up, so that is tried once too.)
  2. Alternating: the 33% window and full white swapped on every frame for 8 s.

WARNING: part 2 flickers the whole screen about 42 times a second. Don't run it if you or
anyone nearby is sensitive to flashing light, and look away from the screen.
--no-flicker runs only part 1; --bridge only the still-picture part (about 40 s, no flicker).

It sends the levels auto-limit would send at a 100% slider (raw panel levels). On firmware
before E38 the panel stops at about 420 nits whatever is sent, so there is no bars risk.
What it can't time is the panel's own light: add up to one frame for that.

  sudo python3 firmware/tools/decksight.py test auto-limit-speed
"""

import argparse
import json
import os
import select
import statistics
import sys
import threading
import time

from . import abm_stats, auto_limit as al, bridge as flash, brightness, brightness_power as bp, features, refresh as rs

HZ = 85
WINDOW, WHITE = 0, 1            # buffer numbers
QUIET_MS, QUIET_TURNS = (1, 2, 4, 8, 16, 50), 5
JUMPS, WINDOW_SECONDS, WHITE_SECONDS, ALTERNATE_SECONDS = 10, 2.0, 1.0, 8.0
BRIGHT = 0.66                   # halfway between the two pictures' averages


class Flipper(threading.Thread):
    """Shows a buffer, or swaps both on every frame; records (kernel time, sequence, buffer)."""

    def __init__(self, display):
        super().__init__(daemon=True)
        self.d, self.want, self.alternate = display, WINDOW, False
        self.flips, self.error, self.done = [], None, False

    def flip(self, buffer):
        d = self.d
        if d.mc.drm.drmModePageFlip(d.fd, d.crtc, d.screen.bufs[buffer]["fb"], rs.DRM_MODE_PAGE_FLIP_EVENT, None):
            raise OSError("page flip failed")
        if not select.select([d.fd], [], [], rs.FLIP_TIMEOUT)[0]:
            raise OSError("no page-flip event")
        for when, sequence in rs.parse_flip_events(os.read(d.fd, 4096)):
            self.flips.append((when, sequence, buffer))
        d.screen.front = buffer

    def run(self):
        try:
            while not self.done:
                if self.alternate:
                    self.flip(1 - self.d.screen.front)
                elif self.d.screen.front != self.want:
                    self.flip(self.want)
                else:
                    time.sleep(0.001)
        except OSError as error:
            self.error = error


class Service:
    """auto-limit's loop at a 100% slider, with a timestamp on everything."""

    def __init__(self, regs, levels, aux):
        self.regs, self.levels, self.aux = regs, levels, aux
        self.limiter, self.sent = al.Limiter(), None
        self.reads, self.sends, self.last = [], [], time.monotonic()

    def tick(self):
        now = time.monotonic()
        dt, self.last = min(now - self.last, 0.25), now
        mean = al.picture_mean(self.regs)
        if mean is None:
            self.regs.enable()
        self.reads.append((time.monotonic(), mean))
        level = self.limiter.step(1.0, mean, dt)
        if level is not None and level != self.sent and (
                self.sent is None or level < self.sent or level >= self.sent + 8 or level == al.TOP):
            self.levels.send(al.ocm_patch.RAW_MARK << 24 | level)
            self.sends.append((time.monotonic(), level))
            self.sent = level
        time.sleep(max(0.0, al.POLL - (time.monotonic() - now)))


# What bl_poll in ocm_patch checks before it passes a level on (bridge page, register).
BRIDGE_STATE = {"fix switch": (0x01, 0xB9), "restart state": (0x01, 0xBE), "restarts": (0x01, 0xC1),
                "reason": (0x01, 0xC2), "DSI mode": (0xC0, 0x34), "DSI power": (0xC0, 0x04),
                "pending": (0x13, 0x2E), "panel enable": (0x13, 0x2F)}


def bridge_state(mailbox):
    """The bridge's own view; reads only. The queue status is read ten times: it changes with the video."""
    if mailbox is None:
        return None
    try:
        out = {name: mailbox.read8(*where) for name, where in BRIDGE_STATE.items()}
        out["queue"] = [mailbox.read8(0xC0, 0x74) for _ in range(10)]
        loops = [mailbox.read8(0x01, 0xBC) for _ in range(4)]
        out["main loop running"] = len(set(loops)) > 1
        return out
    except (flash.FlashError, OSError) as error:
        return {"error": str(error)}


def explain(state):
    """Which condition holds the level back, as far as it can be read."""
    if not state or "error" in state:
        return f"couldn't read the bridge: {state and state['error']}"
    why = []
    if not state["main loop running"]:
        why.append("main loop not running (flashed since the last full shutdown? Then shut down fully first)")
    if state["fix switch"] == 0xD2:
        why.append("brightness switched off (01:B9 = D2)")
    if state["restart state"] not in (0x00, 0xA4):
        why.append(f"panel restart state {state['restart state']:#04x} (needs 00 or a4)")
    if state["DSI mode"] & 1:
        why.append("command mode")
    if not state["DSI power"] & 1:
        why.append("DSI host in reset")
    if not any(q & 5 == 5 for q in state["queue"]):
        why.append("command queue never empty")
    return "blocked by: " + ", ".join(why) if why else "nothing readable blocks it (left: the bridge's 'video stable' flag)"


def level_taken(aux, levels, level=0x0700):
    """Does the bridge pass a level on? Not after flashing, until a full power-off."""
    for _ in range(3):
        levels.send(al.ocm_patch.RAW_MARK << 24 | level)
        time.sleep(0.1)
        if not aux.read(bp.CONTROL, 1)[0] & 1:
            return True
    return False


def probe_bridge(aux, levels, check=lambda: None, mailbox=None, hz=HZ):
    """[(quiet ms, pending after it, pending after 0.3 s more)], then non-stop asking for 100 ms:
    the ms until it was done, or None."""
    rows = []
    for turn in range(QUIET_TURNS):
        for n, quiet in enumerate(QUIET_MS):
            check()
            levels.send(al.ocm_patch.RAW_MARK << 24 | (0x0900 if (n + turn) % 2 else 0x09E0))
            time.sleep(quiet / 1000)
            first = aux.read(bp.CONTROL, 1)[0] & 1
            time.sleep(0.3)
            rows.append((quiet, first, aux.read(bp.CONTROL, 1)[0] & 1))
    levels.send(al.ocm_patch.RAW_MARK << 24 | 0x09E0)
    start, busy = time.monotonic(), None
    while time.monotonic() - start < 0.1:
        if not aux.read(bp.CONTROL, 1)[0] & 1:
            busy = (time.monotonic() - start) * 1000
            break
    return {"rows": rows, "busy_ms": busy, "hz": hz, "state": bridge_state(mailbox)}


def jump_times(flips, reads, sends):
    """Milliseconds from each white frame's start to: measured, level sent."""
    out = []
    for i, (start, _, buffer) in enumerate(flips):
        if buffer != WHITE:
            continue
        end = flips[i + 1][0] if i + 1 < len(flips) else start + WHITE_SECONDS
        seen = next((t for t, m in reads if start <= t < end and m is not None and m > BRIGHT), None)
        sent = next((s for s in sends if start <= s[0] < end and s[1] == al.SAFE), None)
        ms = [None if t is None else (t - start) * 1000
              for t in (seen, sent and sent[0])]
        out.append(ms)
    return out


def alternating(flips, reads, sends):
    """How well the service followed frame-by-frame swaps. The first half second is left out."""
    start, end = flips[0][0] + 0.5, flips[-1][0]
    kept = [f for f in flips if start <= f[0] <= end]
    states = [m > BRIGHT for t, m in reads if start <= t <= end and m is not None]
    levels = [level for t, level in sends if start <= t <= end]
    before = [level for t, level in sends if t < start]
    gaps = [b[0] - a[0] for a, b in zip([r for r in reads if start <= r[0] <= end],
                                        [r for r in reads if start <= r[0] <= end][1:])]
    return {"frames": len(kept), "hz": (len(kept) - 1) / (kept[-1][0] - kept[0][0]),
            "missed_flips": sum(b[1] - a[1] - 1 for a, b in zip(kept, kept[1:])),
            "changes_seen": sum(a != b for a, b in zip(states, states[1:])),
            "highest": max(levels + before[-1:], default=None), "sent": len(levels),
            "reads_per_second": len(states) / (end - start), "longest_gap_ms": max(gaps, default=0) * 1000}


def run(a, mc, display, inputs, aux, regs, result, mailbox=None):
    from .brightness_steps import read_keys
    levels = bp.Levels(aux)

    def stopped():
        if mc.active_vt() != a.vt:
            raise rs.Quit()
        ready, _, _ = select.select(inputs.watch(), [], [], 0)
        if ready and "quit" in read_keys(mc, inputs, ready):
            raise rs.Quit()

    if a.bridge:                                        # the console's own 60 Hz mode first
        time.sleep(3)
        result["bridge60"] = probe_bridge(aux, levels, stopped, mailbox, 60)
    fast = features.Display(rs, mc, display.fd, display.crtc, display.conn_id, a.flip_text,
                            abm_stats.window(33), HZ, None, True)
    flipper = None
    try:
        features.paint(fast.screen.bufs[WHITE]["canvas"], {"background": (255, 255, 255), "items": []})
        regs.enable()
        service = Service(regs, levels, aux)

        def hold(seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                if flipper.error:
                    raise flipper.error
                stopped()
                service.tick()

        time.sleep(3)                                   # the bridge restarts the panel after a mode change
        result["bridge"] = probe_bridge(aux, levels, stopped, mailbox)
        if a.bridge:
            return
        flipper = Flipper(fast)
        flipper.start()
        service.last = time.monotonic()
        hold(2)
        for _ in range(JUMPS):
            flipper.want = WHITE
            hold(WHITE_SECONDS)
            flipper.want = WINDOW
            hold(WINDOW_SECONDS)
        result["jumps"] = {"flips": list(flipper.flips), "reads": service.reads, "sends": service.sends}
        if not a.no_flicker:
            flipper.flips, service.reads, service.sends = [], [], []
            flipper.alternate = True
            hold(ALTERNATE_SECONDS)
            flipper.alternate, flipper.want = False, WINDOW
            time.sleep(0.1)
            result["alternating"] = {"flips": list(flipper.flips), "reads": service.reads, "sends": service.sends}
    finally:
        if flipper:
            flipper.done = True
            flipper.join(1)
        fast.destroy()


def show_state(state):
    return "  ".join(f"{k} {' '.join(f'{q:02x}' for q in v) if isinstance(v, list) else v if isinstance(v, (bool, str)) else f'{v:02x}'}"
                     for k, v in state.items())


def summarise(result):
    lines = []
    if result.get("desktop"):
        lines += [f"Bridge on the desktop: {explain(result['desktop'])}", f"   {show_state(result['desktop'])}", ""]
    for b in (result[key] for key in ("bridge60", "bridge") if key in result):
        lines.append(f"Bridge: level passed to the panel (still picture, {b['hz']} Hz)")
        for quiet in sorted({row[0] for row in b["rows"]}):
            got = [row for row in b["rows"] if row[0] == quiet]
            lines.append(f"   within {quiet:>2} ms: {sum(not row[1] for row in got)} of {len(got)}"
                         f"   (0.3 s later: {sum(not row[2] for row in got)} of {len(got)})")
        lines += ["   asked non-stop: " + ("not done after 100 ms" if b["busy_ms"] is None else
                                            f"done after {b['busy_ms']:.1f} ms")]
        if b["state"]:
            lines += [f"   {explain(b['state'])}", f"   {show_state(b['state'])}"]
        lines.append("")
    if "jumps" in result:
        j = result["jumps"]
        rows = jump_times(j["flips"], j["reads"], j["sends"])
        lines += [f"1. Jump from a 33% window to full white at {HZ} Hz ({1000 / HZ:.1f} ms a frame), {len(rows)} times",
                  f"   {'ms after the white frame starts':<36}{'typical':>9}{'worst':>9}{'missed':>9}"]
        for n, label in enumerate(("measured by the service", "lower level sent")):
            got = [r[n] for r in rows if r[n] is not None]
            lines.append(f"   {label:<36}" + (f"{statistics.median(got):9.1f}{max(got):9.1f}" if got else f"{'-':>9}{'-':>9}")
                         + f"{len(rows) - len(got):9d}")
        lines.append(f"   then the bridge (above), and up to one frame ({1000 / HZ:.1f} ms) for the panel")
    if "alternating" in result:
        r = alternating(result["alternating"]["flips"], result["alternating"]["reads"], result["alternating"]["sends"])
        lines += ["", f"2. Window and white swapped on every frame: {r['frames']} frames at {r['hz']:.1f} Hz, "
                      f"{r['missed_flips']} late",
                  f"   picture changes the service saw: {r['changes_seen']} of {r['frames'] - 1}",
                  f"   highest level: {'none sent' if r['highest'] is None else format(r['highest'], '#06x')} "
                  f"(safe = {al.SAFE:#06x}); levels sent: {r['sent']}",
                  f"   checks per second: {r['reads_per_second']:.0f}; longest gap between checks: {r['longest_gap_ms']:.1f} ms"]
    return lines or ["nothing was measured"]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="decksight.py test auto-limit-speed", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-flicker", action="store_true", help="only the jumps, not the frame-by-frame flicker")
    ap.add_argument("--bridge", action="store_true", help="only how fast the bridge passes a level on (no flicker)")
    ap.add_argument("--flip-text", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--vt", type=int, default=5, help="spare console to switch to (default 5)")
    a = ap.parse_args(argv)
    if os.getuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    if not os.environ.get("DECKSIGHT_INHIBITED"):
        if not a.no_flicker and not a.bridge:
            print("WARNING: part 2 flickers the whole screen 42 times a second for 8 seconds.\n"
                  "Don't run it near anyone sensitive to flashing light. Look away from the screen.")
            if input("Type yes to run it, or anything else for the jumps only: ").strip().lower() != "yes":
                sys.argv.append("--no-flicker")
        os.environ["DECKSIGHT_INHIBITED"] = "1"
        os.execvp("systemd-inhibit", ["systemd-inhibit", "--mode=block", "--who=decksight-auto-limit-speed",
                                      "--why=display test holds DRM master",
                                      "--what=sleep:idle:handle-power-key:handle-suspend-key:handle-lid-switch",
                                      sys.executable, *sys.argv])
    from . import drm as mc
    from . import snapshot as repro
    aux = brightness.Aux(brightness.find_aux())
    name = bp.check_firmware(aux)
    if name not in bp.RAW_NAMES:
        sys.exit(f"this needs Fix v3.6 or later (the bridge runs {name})")
    mc.load_lua(mc.default_lua())
    mailbox = None
    if a.bridge:                                        # read-only, through the EC, as `status` does
        mailbox = flash.Mailbox()
        flash.preflight(mailbox)
    regs, result, stopped = abm_stats.Regs(abm_stats.find_regs(), 0, write=True), {}, None
    try:
        if mailbox:
            result["desktop"] = bridge_state(mailbox)
        _, stopped = bp.console_phase(a, mc, aux, features.Backlight(), repro.Session(False),
                                      lambda display, inputs, levels: run(a, mc, display, inputs, aux, regs, result, mailbox),
                                      title="DeckSight auto-limit speed test")
    finally:
        regs.restore()
        regs.close()
        aux.close()
        if mailbox:
            mailbox.close()
    folder, log_path, summary_path = rs.output_paths("-auto-limit-speed")
    lines = [f"firmware: {name}"] + summarise(result) + ([f"stopped: {stopped}"] if stopped else [])
    with open(log_path, "w") as f:
        f.write(json.dumps(result) + "\n")
    with open(summary_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    rs.chown(folder, log_path, summary_path)
    print("\n" + "\n".join(lines) + f"\n\nsaved to {summary_path}")
    return 0
