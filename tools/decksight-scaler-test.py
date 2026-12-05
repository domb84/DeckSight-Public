#!/usr/bin/env python3
"""E15 (bridge build 0xEF): the panel upscaler test, one short command per test,
usable on the Deck alone (no external monitor, no physical keyboard).

  sudo python3 tools/decksight-scaler-test.py list
  sudo python3 tools/decksight-scaler-test.py 1
  sudo python3 tools/decksight-scaler-test.py reset

Each test: asks the bridge for the settings (decksight-panel-probe.py request),
shows a 720x1280 test picture on the Deck's screen (drm_modecycle.py --size
720x1280, one modeset at 60 Hz), then puts everything back, returns to the
desktop and prints the panel's read-back (decksight-panel-probe.py results).

While the test picture is up, KDE has handed over the screen, so the on-screen
keyboard is not available: answer with the Deck's buttons.
  A          bands, a white frame on all four screen edges and a centred cross
  Y / Up     there is a picture but it is wrong (frame edges missing or not at
             the screen edges, cross off centre, small, in a corner, doubled,
             stretched, wrong colours)
  X / Down   noise, static, black or frozen
  B / power  stop (counts as no answer)
Afterwards, back on the desktop, you can type what you saw (optional, the
on-screen keyboard works again); it is saved with the results.

If the desktop comes back wrong, or anything else goes wrong: suspend and wake
the Deck (power button). That powers the bridge and panel off and clears every
test setting. `reset` does it without a suspend.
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

# number: (what it tests, request options). Every test also reads the panel back.
TESTS = {
    "0": ("baseline: 720x1280 sent, no scaler (48 03, 42 00). Expect a small or broken picture: "
          "shows what the panel does with 720 input on its own",
          ["--size", "720", "--commands", "on", "--gram", "off", "--scaler", "off", "--window", "off"]),
    "1": ("720x1280, video through the panel's memory (48 02), scaler 42 12 (x1.5 by the write table)",
          ["--size", "720", "--gram", "on", "--scaler", "12", "--window", "off"]),
    "2": ("720x1280, 48 02, scaler 42 11 (x1.5 by the read table)",
          ["--size", "720", "--gram", "on", "--scaler", "11", "--window", "off"]),
    "3": ("720x1280, video bypassing the memory (48 03, as now), scaler 42 12",
          ["--size", "720", "--gram", "off", "--scaler", "12", "--window", "off"]),
    "4": ("720x1280, 48 02, scaler 42 12, plus the 720x1280 drawing area (2A/2B)",
          ["--size", "720", "--gram", "on", "--scaler", "12", "--window", "on"]),
    "5": ("720x1280, 48 02, scaler 42 11, plus the drawing area (2A/2B)",
          ["--size", "720", "--gram", "on", "--scaler", "11", "--window", "on"]),
    "6": ("full size 1080x1920, video through the panel's memory (48 02), no scaler: does that mode work "
          "at all? (the scaler needs it)",
          ["--size", "full", "--gram", "on", "--scaler", "off", "--window", "off"]),
}
FULL_SIZE_TESTS = ("6",)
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
    return os.path.join(folder, "scaler-tests.txt")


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
    what, options = TESTS[number]
    print(f"Test {number}: {what}\n")
    print("In a few seconds the screen goes black for a second (the panel sleeps and wakes), then shows")
    print("the test picture: red, green, blue, white, grey bands, a white frame on all four edges and a")
    print("white cross through the middle. Look at the frame and the cross, then answer with the buttons:")
    for line in ("  A          all four frame edges visible at the screen edges, cross in the centre",
                 "  Y / Up     a picture, but wrong: frame edges missing or not at the screen edges, cross",
                 "             off centre, picture small/in a corner/doubled/stretched, colours wrong",
                 "  X / Down   noise, static, black or frozen",
                 "  B / power  stop"):
        print(line)
    print("Take your time: look closely first (up to 5 minutes). The desktop comes back by itself.\n")
    rc, _ = run([PROBE, "request", *options, "--commands", "on", "--read"], capture=True)
    if rc:
        sys.exit("the bridge request failed (is the E15 firmware, build 0xef, flashed?)")
    for n in range(5, 0, -1):
        print(f"  switching in {n}...", end="\r", flush=True)
        time.sleep(1)
    print()
    mode = ["--same-mode"] if number in FULL_SIZE_TESTS else ["--size", "720x1280"]
    rc, output = run([MODECYCLE, *mode, "-n", "1", "--label-timeout", str(LOOK_SECONDS)], capture=True)
    answer = answer_from(output)
    time.sleep(2)                                   # let the desktop's own wake finish
    # saved even if the screen is black now: the bridge's state after the return
    _, status = run([BRIGHTNESS, "status"], capture=True)
    _, regs = run([PROBE, "regs", "--label", f"scaler-test{number}-after"], capture=True)
    print("\nThe panel's read-back (taken during the test's wake):")
    _, results = run([PROBE, "results", "--label", f"scaler-test{number}"], capture=True)
    saved = [l for l in results.splitlines() if l.startswith("saved to ")]
    print(f"\nYour answer: {answer}")
    try:
        seen = input("Describe what you saw, if you like (Enter to skip): ").strip()
    except EOFError:
        seen = ""
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    path = save_note(f"{stamp} test {number} ({what}): {answer}"
                     + (f"; seen: {seen}" if seen else "")
                     + (f"; {saved[0]}" if saved else "")
                     + "\n  bridge status after the return:\n    " + "\n    ".join(status.splitlines()))
    print(f"noted in {path}")
    return 0


def cmd_reset():
    print("Asking for full size, 48 03 and the scaler off, then one wake (the screen goes to a test")
    print("picture briefly: press A when it shows bars, or B).")
    rc, _ = run([PROBE, "request", "--size", "full", "--commands", "on", "--gram", "off", "--scaler", "off",
                 "--window", "off"], capture=True)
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
        for number, (what, _) in TESTS.items():
            print(f"  {number}  {what}")
        return 0
    if os.geteuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join([sys.argv[0], *argv]))
    return cmd_reset() if argv[0] == "reset" else cmd_test(argv[0])


if __name__ == "__main__":
    sys.exit(main())
