"""KDE's display settings for the internal panel (kscreen-doctor and KWin's
saved output config), for the HDR/EDR and light-sensor tests."""

import json
import os
import re
import subprocess
import time

OUTPUT = "eDP-1"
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

    def describe(self):
        result = subprocess.run(["kscreen-doctor", "-o"], capture_output=True, text=True, timeout=15)
        return re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)

    def change(self, *settings):
        arguments = [f"output.{OUTPUT}.{s}" for s in settings]
        result = subprocess.run(["kscreen-doctor", *arguments], capture_output=True, text=True, timeout=20)
        if result.returncode:
            raise HdrError(f"kscreen-doctor failed: {(result.stderr or result.stdout).strip()}")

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


def slider(text):
    """KDE's brightness slider for the panel, in percent, from `kscreen-doctor -o` text."""
    match = re.search(r"Brightness control: supported, set to (\d+)%", panel_section(text))
    if not match:
        raise HdrError("KDE doesn't report a brightness slider for this panel")
    return int(match.group(1))
