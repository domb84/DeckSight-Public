#!/usr/bin/env python3
"""Read-only checks for the DeckSight bridge. Writes nothing to the bridge,
the panel or any flash. Run as root with decksight-brightnessctrl stopped:

  sudo systemctl stop decksight-brightnessctrl
  sudo python3 tools/decksight-bridge-check.py
  sudo systemctl start decksight-brightnessctrl
"""
import importlib.util
import os
import subprocess
import sys

TOOL = "/home/deck/Dev/DeckSight-Public/tools/decksight-anx-status.py"


def load_anx():
    spec = importlib.util.spec_from_file_location("anx", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def dpcd(aux, address, length=1):
    fd = os.open(aux, os.O_RDONLY)
    try:
        os.lseek(fd, address, os.SEEK_SET)
        return os.read(fd, length)
    finally:
        os.close(fd)


def main():
    if os.geteuid():
        sys.exit("Run as root.")
    active = subprocess.run(["systemctl", "is-active", "--quiet",
                             "decksight-brightnessctrl"]).returncode == 0
    if active:
        sys.exit("Stop decksight-brightnessctrl first (it shares the EC mailbox).")
    anx = load_anx()

    print("1) SET_POWER: DPCD 0x600 over AUX vs bridge page 0x16 reg 0x00")
    for aux in ("/dev/drm_dp_aux0", "/dev/drm_dp_aux1"):
        try:
            rev = dpcd(aux, 0x000)[0]
            power = dpcd(aux, 0x600)[0]
            edp = dpcd(aux, 0x700)[0]
            print(f"   {aux}: DPCD_REV={rev:#04x} SET_POWER={power:#04x} EDP_DPCD_REV={edp:#04x}")
        except OSError as error:
            print(f"   {aux}: {error}")
    print(f"   bridge 0x16:0x00 = {anx.read_anx_register(0x16, 0x00):#04x}"
          "   (expect = SET_POWER of the internal panel's AUX)")
    print(f"   bridge 0x10:0x00 = {anx.read_anx_register(0x10, 0x00):#04x}"
          "   (expect = DPCD_REV)")
    print(f"   bridge 0x17:0x00 = {anx.read_anx_register(0x17, 0x00):#04x}"
          "   (expect = EDP_DPCD_REV)")

    print("2) Running bridge firmware version (BIOS copy header 01 06 04 -> expect 0x16 0x04)")
    print(f"   0x01:0x98 = {anx.read_anx_register(0x01, 0x98):#04x}")
    print(f"   0x01:0x99 = {anx.read_anx_register(0x01, 0x99):#04x}")

    print("3) Ready bytes the EC checks before continuing (expect 0xf0 or 0xf2 somewhere here)")
    print("   0x01:0x01..0x05 =", " ".join(
        f"{anx.read_anx_register(0x01, r):02x}" for r in range(0x01, 0x06)))


if __name__ == "__main__":
    main()
