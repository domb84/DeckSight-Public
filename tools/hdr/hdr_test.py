#!/usr/bin/env python3
"""Try KDE HDR on the DeckSight with a gamma 2.2 profile. No flashing, no sudo.

  prepare   save your settings, install the profile and add a login script that
            makes KWin treat screens as HDR-capable. Then restart the Deck
  status    show what is set up (changes nothing)
  try       turn HDR on. It turns itself off again unless you type "keep"
            within 30 seconds
  stop      turn HDR off and put the saved settings back
  undo      stop, and remove the login script. Then restart the Deck

KWin applies the override to EVERY connected screen, so unplug external
displays during the test. EDR is unavailable while the override is active.
Game Mode doesn't use any of this.
"""
import argparse
import glob
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import make_profile  # noqa: E402

OUTPUT = "eDP-1"
VARIABLE = "KWIN_FORCE_ASSUME_HDR_SUPPORT"
SCRIPT = f"""#!/bin/sh
# DeckSight HDR test. Remove with: python3 tools/hdr/hdr_test.py undo
export {VARIABLE}=1
"""
CONFIRM_SECONDS = 30
# name in KWin's saved settings: (kscreen-doctor setting, how to write its value)
SETTINGS = {
    "hdrIccProfilePath": ("hdrIccProfile", str),
    "hdrColorProfileSource": ("hdrColorProfileSource", str),
    "colorPowerTradeoff": ("colorPowerTradeoff", lambda v: v[0].lower() + v[1:]),
    "automaticBrightness": ("autoBrightness", lambda v: "enable" if v else "disable"),
}
DEFAULTS = {"hdrIccProfilePath": "", "hdrColorProfileSource": "EDID",
            "colorPowerTradeoff": "PreferEfficiency", "automaticBrightness": False,
            "highDynamicRange": False, "wideColorGamut": False}


class HdrError(Exception):
    pass


class Kde:
    """Everything that touches the real system, so the tests can replace it."""

    def __init__(self, home=None):
        home = home or os.path.expanduser("~")
        self.config = os.path.join(home, ".config/kwinoutputconfig.json")
        self.script = os.path.join(home, ".config/plasma-workspace/env/decksight-hdr-test.sh")
        self.state = os.path.join(home, ".config/decksight-hdr-test.json")
        self.backup = os.path.join(home, ".config/kwinoutputconfig.before-decksight-hdr-test.json")
        self.profile = os.path.join(home, ".local/share/icc/decksight-hdr-gamma22.icc")

    def describe(self):
        result = subprocess.run(["kscreen-doctor", "-o"], capture_output=True, text=True, timeout=15)
        return re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)

    def change(self, *settings):
        arguments = [f"output.{OUTPUT}.{s}" for s in settings]
        result = subprocess.run(["kscreen-doctor", *arguments], capture_output=True, text=True, timeout=20)
        if result.returncode:
            raise HdrError(f"kscreen-doctor failed: {(result.stderr or result.stdout).strip()}")

    def external_displays(self):
        connected = []
        for path in glob.glob("/sys/class/drm/card*-*/status"):
            with open(path) as f:
                name = os.path.basename(os.path.dirname(path)).split("-", 1)[1]
                if f.read().strip() == "connected" and name != OUTPUT:
                    connected.append(name)
        return connected

    def forget_variable(self):
        # the user's systemd manager can outlive a log-out and keep it
        subprocess.run(["systemctl", "--user", "unset-environment", VARIABLE], capture_output=True, timeout=10)

    def sleep(self, seconds):
        time.sleep(seconds)


def panel_section(text):
    """kscreen-doctor's lines for the internal panel only."""
    sections = re.split(r"(?m)^(?=Output: )", text)
    found = [s for s in sections if re.match(rf"Output: \d+ {re.escape(OUTPUT)}\s", s)]
    if len(found) != 1:
        raise HdrError(f"KDE doesn't list {OUTPUT}. Run this in Desktop Mode.")
    return found[0]


def hdr_state(kde):
    """'incapable', 'disabled' or 'enabled'."""
    match = re.search(r"(?m)^\s*HDR:\s*(\w+)", panel_section(kde.describe()))
    if not match:
        raise HdrError("KDE didn't report an HDR state")
    return match.group(1)


def saved(kde):
    """KWin's own saved settings for this exact panel."""
    uuid = re.match(rf"Output: \d+ {re.escape(OUTPUT)}\s+(\S+)", panel_section(kde.describe())).group(1)
    with open(kde.config) as f:
        outputs = next(s["data"] for s in json.load(f) if s.get("name") == "outputs")
    found = [o for o in outputs if o.get("uuid") == uuid]
    if len(found) != 1:
        raise HdrError(f"expected one saved entry for {OUTPUT} ({uuid}), found {len(found)}")
    return {key: found[0].get(key, default) for key, default in DEFAULTS.items()}


def wait_until_saved(kde, wanted, seconds=6.0):
    waited = 0.0
    while True:
        now = saved(kde)
        wrong = {k: now[k] for k, v in wanted.items() if now[k] != v}
        if not wrong:
            return
        if waited >= seconds:
            raise HdrError(f"KDE didn't apply: {', '.join(f'{k} is {v!r}' for k, v in wrong.items())}")
        kde.sleep(0.25)
        waited += 0.25


def load_state(kde):
    if not os.path.exists(kde.state):
        raise HdrError('not prepared yet: run "prepare" first')
    with open(kde.state) as f:
        return json.load(f)


def prepare(kde, out=print):
    if not os.path.exists(kde.state):                  # never replace the original copy
        original = saved(kde)
        if original["highDynamicRange"] or original["wideColorGamut"]:
            raise HdrError("HDR or wide colour is already on for this panel: turn it off first")
        shutil.copy2(kde.config, kde.backup)
        with open(kde.state, "x") as f:
            json.dump(original, f, indent=2)
        out(f"Saved your settings: {original}")
    else:
        out("Keeping the settings saved the first time.")
    os.makedirs(os.path.dirname(kde.profile), exist_ok=True)
    with open(kde.profile, "wb") as f:
        f.write(make_profile.build())
    if os.path.exists(kde.script):
        with open(kde.script) as f:
            if f.read() != SCRIPT:
                raise HdrError(f"{kde.script} exists but isn't ours: not touching it")
    else:
        os.makedirs(os.path.dirname(kde.script), exist_ok=True)
        with open(kde.script, "x") as f:
            f.write(SCRIPT)
        os.chmod(kde.script, 0o755)
    out("Ready. HDR is still OFF. Unplug any external display, restart the Deck,\n"
        'go to Desktop Mode, then run "status".')


def status(kde, out=print):
    state = hdr_state(kde)
    out(f"HDR for {OUTPUT}: {state}")
    out(f"login script: {'installed' if os.path.exists(kde.script) else 'not installed'}; "
        f"saved settings: {'yes' if os.path.exists(kde.state) else 'no'}; "
        f"profile: {'installed' if os.path.exists(kde.profile) else 'not installed'}")
    out(f"KDE's settings now: {saved(kde)}")
    if kde.external_displays():
        out(f"EXTERNAL DISPLAYS CONNECTED: {', '.join(kde.external_displays())}. Unplug them before the test.")
    if state == "incapable" and os.path.exists(kde.script):
        out("The override isn't active. Restart the Deck; if it still says incapable, share this output.")
    return state


def start(kde):
    load_state(kde)
    if kde.external_displays():
        raise HdrError("unplug external displays first: " + ", ".join(kde.external_displays()))
    state = hdr_state(kde)
    if state == "incapable":
        raise HdrError('KDE still says HDR is incapable: restart the Deck after "prepare"')
    if state == "enabled":
        raise HdrError('HDR is already on: run "stop" first')
    with open(kde.profile, "rb") as f:
        if f.read() != make_profile.build():
            raise HdrError('the profile is missing or different: run "prepare" again')
    # Everything that stops KWin sending PQ goes first, and must have been
    # accepted, before HDR is turned on.
    kde.change(f"hdrIccProfile.{kde.profile}", "hdrColorProfileSource.ICC",
               "colorPowerTradeoff.preferAccuracy", "autoBrightness.disable")
    wait_until_saved(kde, {"hdrIccProfilePath": kde.profile, "hdrColorProfileSource": "ICC",
                           "colorPowerTradeoff": "PreferAccuracy", "automaticBrightness": False})
    kde.change("wcg.enable", "hdr.enable")
    wait_until_saved(kde, {"highDynamicRange": True, "wideColorGamut": True})
    if hdr_state(kde) != "enabled":
        raise HdrError("KDE didn't turn HDR on")


def stop(kde, out=print):
    original = load_state(kde)
    # HDR off first, in its own step: the profile must stay while HDR is on.
    if hdr_state(kde) != "incapable":
        kde.change("hdr.disable", "wcg.disable")
        wait_until_saved(kde, {"highDynamicRange": False, "wideColorGamut": False})
    elif saved(kde)["highDynamicRange"] or saved(kde)["wideColorGamut"]:
        # The override is gone but KDE still remembers "HDR on". It has no effect
        # now, but would turn HDR on if the panel ever became HDR-capable.
        kde.change("hdr.disable", "wcg.disable")
        try:
            wait_until_saved(kde, {"highDynamicRange": False, "wideColorGamut": False})
        except HdrError:
            raise HdrError('KDE still has HDR saved as on. It has no effect now, but run "prepare", restart,\n'
                           'then run "undo" in Desktop Mode to clear it properly.')
    kde.change(*(f"{name}.{convert(original[key])}" for key, (name, convert) in SETTINGS.items()))
    wait_until_saved(kde, {key: original[key] for key in SETTINGS})
    out("HDR is off and your settings are back.")


def ask_to_keep(seconds, stream=None):
    stream = stream or sys.stdin
    print(f'\nHDR is on. Type "keep" and press Enter within {seconds} seconds to keep it.\n'
          "Otherwise it turns off by itself (press Enter to turn it off now).", flush=True)
    ready, _, _ = select.select([stream], [], [], seconds)
    return bool(ready) and stream.readline().strip().lower() == "keep"


def try_hdr(kde, confirm, out=print):
    load_state(kde)
    if hdr_state(kde) != "disabled":
        start(kde)                                      # raises with the reason; changes nothing
    keep = False
    try:
        start(kde)
        keep = confirm(CONFIRM_SECONDS)
    finally:
        if not keep:                                    # timeout, Ctrl+C, closed terminal, or an error
            stop(kde, out)
    out('Kept. Run "stop" to turn HDR off.')


def undo(kde, out=print):
    # Remove the override first: without it KWin can't use HDR after a restart,
    # even if the settings below can't be restored (for example in Game Mode).
    if os.path.exists(kde.script):
        with open(kde.script) as f:
            if f.read() != SCRIPT:
                raise HdrError(f"{kde.script} isn't ours: remove it yourself")
        os.remove(kde.script)
    kde.forget_variable()
    out("Removed the login script.")
    if not os.path.exists(kde.state):
        out("There were no saved settings to restore.")
        return
    stop(kde, out)
    os.remove(kde.state)
    out(f"Done. Restart the Deck to bring EDR back. A full copy of your old KDE display\n"
        f"settings is still at {kde.backup}.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("prepare", "status", "try", "stop", "undo"))
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        sys.exit("Run this WITHOUT sudo: it changes your own KDE settings.")
    kde = Kde()

    def interrupted(*_):
        raise KeyboardInterrupt
    for number in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(number, interrupted)
    try:
        if args.command == "try":
            try_hdr(kde, ask_to_keep)
        else:
            {"prepare": prepare, "status": status, "stop": stop, "undo": undo}[args.command](kde)
    except (HdrError, OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"error: {error}")
    except KeyboardInterrupt:
        sys.exit("\ninterrupted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
