#!/usr/bin/env python3
"""E22 (bridge build 0xF6): the bridge's own DSC encoder (3:1), with the panel
told, one short command per test, usable on the Deck alone. (E16, 0xF0,
dropped the eDP link at the switch: don't use it. E17-E21: black or noise.)

E22 makes the DSI timing selectable. The EC's table sets 0x01:9F = 0x7B, so
the lanes always ran 1.23x the data, which never matched the DSI line in DSC
mode (E19 19% short, E20 2.4% short); in E21 test 3 the panel's own
self-diagnostic (0Fh) said "timing NOT met". With 9F = 0 the stock code
matches them:
  0  the bridge's own colour bars, no DSC (the reference picture)
  1  the eDP picture, two 540-wide slices, events mode, lanes exactly 2x (exact)
  2  the eDP picture, two 540-wide slices, burst, lanes and line both 1.2x
  3  the eDP picture, one 1080-wide slice, events mode, lanes exactly 2x
  4  the eDP picture, one 1080-wide slice, burst, lanes and line both 1.2x
  5  the eDP picture, two slices, E20's timing (the old reference: black)
(Bars through the encoder are dropped: the bridge's bar generator follows the
compressed 360-wide table, so the encoder never gets 1080-pixel lines.)
Reads: documented panel commands on page 0, at the test's wake and at the
restore's wake (what the panel counted while DSC video ran).

  sudo python3 tools/decksight-dsc-test.py list
  sudo python3 tools/decksight-dsc-test.py 1
  sudo python3 tools/decksight-dsc-test.py reset

Each test: asks the bridge for DSC and/or the bars (decksight-panel-probe.py
request), shows the picture at 60 Hz with 1248-pixel lines, 3x the bridge's
compressed table (drm_modecycle.py --dsc, one modeset; the desktop's line for
bars without DSC), reads the bridge's DSC registers (then watches the
encoder's status, DSC_DEBUG_2: decksight-panel-probe.py dsc-debug) and the
wake's results while the picture is up (an EC display restart on the way back
resets the bridge and loses them), then switches DSC and the bars off, returns
to the desktop and prints the results again if the bridge still has them. The
switch back to plain video happens while the DSC line is still sent (E17 and
E18 never switched back with the desktop's own line).

60 Hz needs about 148 MHz, well under the bridge's ~200 MHz limit, so a black
or broken picture here points at the DSC set-up, not a clock limit.

While the test picture is up, answer with the Deck's buttons:
  A          bands, a white frame on all four screen edges and a centred cross
  Y / Up     a picture, but wrong (stripes, blocks, colours, shifted, doubled)
  X / Down   noise, static, black or frozen
  B / power  stop (counts as no answer)

If the desktop comes back wrong, or anything else goes wrong: suspend and wake
the Deck (power button). That powers the bridge and panel off and clears every
test setting. `reset` asks for DSC off and does one wake, without a suspend.
"""

import datetime
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PROBE = os.path.join(HERE, "decksight-panel-probe.py")
MODECYCLE = os.path.join(HERE, "display", "drm_modecycle.py")
BRIGHTNESS = os.path.join(HERE, "decksight-brightness.py")
LOOK_SECONDS = 300               # time to look before an answer is due
SWEEP_WAIT_SECONDS = 25         # regs and dsc-debug while the picture is up
REGS_AFTER_SECONDS = 9           # VT switch, output off 1 s, modeset, settle: then read the registers

# number: (what it tests, request options)
# number: (what it tests, request options, drm_modecycle options, what to expect)
BARS_PICTURE = "the bridge's own test picture (colour bars or a pattern, NOT the usual test picture)"
EDP_PICTURE = ("the test picture: red, green, blue, white, grey bands, a white frame on all four edges and a\n"
               "white cross through the middle")
TESTS = {
    "0": ("the bridge's own colour bars, no DSC (reference: does the bridge's picture show at all)",
          ["--bars", "on", "--dsc", "off"], ["--dsc", "--bars"], BARS_PICTURE),
    "1": ("the eDP picture, DSC, two 540-wide slices, events mode, lanes exactly 2x (exact line)",
          ["--bars", "off", "--dsc", "on", "--slices", "2", "--timing", "events-exact"], ["--dsc"], EDP_PICTURE),
    "2": ("the eDP picture, DSC, two 540-wide slices, burst, lanes and line both 1.2x",
          ["--bars", "off", "--dsc", "on", "--slices", "2", "--timing", "burst-matched"], ["--dsc"], EDP_PICTURE),
    "3": ("the eDP picture, DSC, one 1080-wide slice, events mode, lanes exactly 2x",
          ["--bars", "off", "--dsc", "on", "--slices", "1", "--timing", "events-exact"], ["--dsc"], EDP_PICTURE),
    "4": ("the eDP picture, DSC, one 1080-wide slice, burst, lanes and line both 1.2x",
          ["--bars", "off", "--dsc", "on", "--slices", "1", "--timing", "burst-matched"], ["--dsc"], EDP_PICTURE),
    "5": ("the eDP picture, DSC, two 540-wide slices, E20's timing (the old reference)",
          ["--bars", "off", "--dsc", "on", "--slices", "2", "--timing", "e20"], ["--dsc"], EDP_PICTURE),
}
BUTTONS = {"ok": "A: frame on all four edges, cross centred", "cross-feed": "Y: a picture, but wrong",
           "static": "X: noise/static/black", "timeout": "no answer in time"}


def run(args, capture=False):
    if capture:
        done = subprocess.run([sys.executable, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        print(done.stdout, end="")
        return done.returncode, done.stdout
    return subprocess.run([sys.executable, *args]).returncode, ""


def notes_path():
    home = os.path.expanduser("~" + os.environ.get("SUDO_USER", ""))
    folder = os.path.join(home, "decksight-dsc")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "dsc-tests.txt")


def save_note(text):
    path = notes_path()
    with open(path, "a") as f:
        f.write(text + "\n")
    if os.environ.get("SUDO_UID"):
        os.chown(path, int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"]))
    return path


def answer_from(output):
    for line in output.splitlines():
        if line.startswith("results: {"):
            for label, meaning in BUTTONS.items():
                if f"'{label}'" in line:
                    return meaning
            return "stopped (B / power) or no answer"
    return "unknown (the test did not finish)"


def cmd_test(number):
    what, options, cycle, picture = TESTS[number]
    print(f"Test {number}: {what}\n")
    print("In a few seconds the screen goes black for a second (the panel sleeps and wakes), then shows")
    print(f"{picture}. Answer with the buttons:")
    for line in ("  A          a clean, steady picture (for the test picture: frame edges and cross right)",
                 "  Y / Up     a picture, but wrong: stripes, blocks, wrong colours, shifted or doubled",
                 "  X / Down   noise, static, black or frozen",
                 "  B / power  stop"):
        print(line)
    print("Take your time: look closely first (up to 5 minutes). The desktop comes back by itself,")
    print("with DSC and the bars switched off again.")
    print(f"Please wait {SWEEP_WAIT_SECONDS} s before answering (the bridge's registers are read meanwhile).")
    print("Describe exactly what you see at the end: colours, stripes, blocks, flicker, black.\n")
    rc, _ = run([PROBE, "request", *options, "--read"], capture=True)
    if rc:
        sys.exit("the bridge request failed (is the E22 firmware, build 0xf6, flashed?)")
    for n in range(5, 0, -1):
        print(f"  switching in {n}...", end="\r", flush=True)
        time.sleep(1)
    print()
    # the bridge's DSC registers and the wake's results while the test picture is up
    # (read-only; both saved by the probe tool under ~/decksight-dsc)
    label = f"dsc-test{number}-during"
    regs = subprocess.Popen(["sh", "-c", f"sleep {REGS_AFTER_SECONDS}; {sys.executable} {PROBE} regs --label {label}; "
                                         f"{sys.executable} {PROBE} dsc-debug --label {label}; "
                                         f"exec {sys.executable} {PROBE} results --label {label}"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    rc, output = run([MODECYCLE, *cycle, "-n", "1", "--label-timeout", str(LOOK_SECONDS)], capture=True)
    answer = answer_from(output)
    during, _ = regs.communicate()
    time.sleep(2)                                   # let the desktop's own wake finish
    _, status = run([BRIGHTNESS, "status"], capture=True)
    print("\nWhile the test picture was up (bridge registers, encoder status, the test wake's panel reads):")
    print(during, end="")
    print("\nAfter the return: the panel reads at the restore's wake = what it counted during the test")
    print("(lost if the EC restarted the display):")
    _, results = run([PROBE, "results", "--label", f"dsc-test{number}"], capture=True)
    saved = [l for l in during.splitlines() + results.splitlines() if l.startswith("saved to ")]
    print(f"\nBoth are saved in ~/decksight-dsc/ (labels {label} and dsc-test{number})")
    print(f"Your answer: {answer}")
    try:
        seen = input("Describe what you saw, if you like (Enter to skip): ").strip()
    except EOFError:
        seen = ""
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    path = save_note(f"{stamp} test {number} ({what}): {answer}"
                     + (f"; seen: {seen}" if seen else "")
                     + "".join(f"; {line}" for line in saved)
                     + "\n  bridge status after the return:\n    " + "\n    ".join(status.splitlines()))
    print(f"noted in {path}")
    return 0


def cmd_reset():
    print("Asking for DSC and the bars off, then one wake (the screen goes to a test picture briefly:")
    print("press A when it shows bars, or B).")
    rc, _ = run([PROBE, "request", "--dsc", "off", "--bars", "off"], capture=True)
    if rc:
        sys.exit("the request failed: suspend and wake the Deck instead")
    run([MODECYCLE, "-n", "1", "--same-mode"])
    print("Done. If the screen still looks wrong: suspend and wake the Deck.")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in (*TESTS, "list", "reset"):
        sys.exit(__doc__ + "\ntests: " + ", ".join(TESTS))
    if argv[0] == "list":
        for number, (what, *_) in TESTS.items():
            print(f"  {number}  {what}")
        return 0
    if os.geteuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join([sys.argv[0], *argv]))
    return cmd_reset() if argv[0] == "reset" else cmd_test(argv[0])


if __name__ == "__main__":
    sys.exit(main())
