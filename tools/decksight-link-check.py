#!/usr/bin/env python3
"""Read-only: how fast the two display links run, and what DSC would need.

  sudo python3 tools/decksight-link-check.py [--label 80hz] [--extra]

Reads, and never writes:
  1. amdgpu's eDP debugfs files: colour depth sent (output_bpc), link
     settings, DSC state.
  2. The internal panel's DPCD over AUX: link capabilities, supported link
     rates, DSC capabilities, the link the driver set up.
  3. The bridge over the EC mailbox (as `decksight-brightness.py status`
     does): its panel table and DSC flag, and the DSI host's timing, so the
     DSI lane rate can be estimated. Never page 0x01 registers 0x80-0x8F, and
     never the DSI interrupt registers (0xBC, 0xC0: reading clears them).
  --extra also reads the bridge's DSC parameter block (page 0x02 0x80-0xEF)
  and PLL page 0x70 0x00-0x1F. Both are plain settings in our analysis, but
  have never been read on the Deck, so they are opt-in.

Everything is printed and saved under ~/decksight-dsc/ (date, time, label).
Run it at 60 Hz and at 80 Hz, and once after a sleep/wake.
"""

import argparse
import datetime
import glob
import importlib.util
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEBUGFS_FILES = ("output_bpc", "max_bpc", "link_settings", "edp_ilr_setting", "dp_dsc_fec_support",
                 "dsc_clock_en", "dsc_slice_width", "dsc_slice_height", "dsc_bits_per_pixel",
                 "dsc_pic_width", "dsc_pic_height", "dsc_chunk_size", "dsc_slice_bpg",
                 "psr_capability", "psr_state", "vrr_range")
DPCD_RANGES = (("receiver capabilities", 0x000, 16), ("eDP link rates", 0x010, 16),
               ("DSC capabilities", 0x060, 16), ("PSR / FEC", 0x070, 2), ("FEC capability", 0x090, 1),
               ("link set by the driver", 0x100, 16), ("sink status", 0x200, 16),
               ("eDP capabilities", 0x700, 16), ("extended capabilities", 0x2200, 16))
DSI_REGISTERS = ((0x04, "PWR_UP"), (0x08, "CLKMGR_CFG"), (0x10, "DPI_COLOR_CODING"), (0x2C, "PCKHDL_CFG"),
                 (0x34, "MODE_CFG"), (0x38, "VID_MODE_CFG"), (0x3C, "VID_PKT_SIZE"), (0x40, "VID_NUM_CHUNKS"),
                 (0x44, "VID_NULL_SIZE"), (0x48, "VID_HSA"), (0x4C, "VID_HBP"), (0x50, "VID_HLINE"),
                 (0x54, "VID_VSA"), (0x58, "VID_VBP"), (0x5C, "VID_VFP"), (0x60, "VID_VACTIVE"),
                 (0x94, "LPCLK_CTRL"), (0x98, "PHY_TMR_LPCLK"), (0x9C, "PHY_TMR_CFG"), (0xA0, "PHY_RSTZ"),
                 (0xA4, "PHY_IF_CFG"), (0xB0, "PHY_STATUS"), (0xF0, "vendor 0xF0 (DSC?)"),
                 (0xF4, "vendor 0xF4"), (0xF8, "vendor 0xF8"), (0xFC, "vendor 0xFC"))
NEVER_DSI = {0xBC, 0xC0}                    # INT_ST0/INT_ST1: clear on read
BRIDGE_PAGE1 = ((0x98, 2, "firmware version"), (0x48, 1, "XDATA 0x0148 (0x15 with DSC on, emulated)"),
                (0x92, 3, "OCM config, VIDEO_STABLE_DELAY"), (0x9D, 21, "panel table 0x9D-0xB1"))
LINK_RATES = {0x06: 1.62, 0x0A: 2.7, 0x14: 5.4, 0x1E: 8.1}
MODE_RE = re.compile(r'mode: "[^"]*": (\d+) (\d+) (\d+) (\d+) (\d+) (\d+) (\d+) (\d+) (\d+) (\d+)')


def parse_mode(state_text):
    """First active mode in debugfs dri/N/state: (refresh, kHz, htotal, vtotal)."""
    match = MODE_RE.search(state_text)
    if not match:
        return None
    n = [int(v) for v in match.groups()]
    return n[0], n[1], n[5], n[9]


def link_capacity_gbps(rate_code, lanes):
    """Payload capacity of an 8b/10b DP link (HBR3 and below)."""
    return LINK_RATES.get(rate_code, 0) * lanes * 0.8


def needed_gbps(khz, bpc):
    return khz * 1e3 * bpc * 3 / 1e9


def dsi_lane_gbps(hline, khz, htotal):
    """HLINE counts lane byte clocks per line; a line lasts htotal / pixel clock."""
    return hline * (khz * 1e3 / htotal) * 8 / 1e9


def max_rate_hz(capacity_gbps, bits_per_pixel, htotal, vtotal):
    return capacity_gbps * 1e9 / (bits_per_pixel * htotal * vtotal)


def load_flash_tool():
    spec = importlib.util.spec_from_file_location("bridge_flash", os.path.join(HERE, "decksight-bridge-flash.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_debugfs(out):
    out("== amdgpu debugfs (eDP) ==")
    dirs = sorted(glob.glob("/sys/kernel/debug/dri/*/eDP-1"))
    if not dirs:
        out("  not found (is debugfs mounted?)")
        return None
    text = {}
    for name in DEBUGFS_FILES:
        path = os.path.join(dirs[0], name)
        if not os.path.exists(path):
            continue
        try:
            with open(path) as f:
                text[name] = f.read().strip()
        except OSError as error:
            text[name] = f"(read failed: {error.strerror})"
        out(f"  {name}:")
        for line in text[name].splitlines() or [""]:
            out(f"      {line}")
    mode = None
    state = os.path.join(os.path.dirname(dirs[0]), "state")
    try:
        with open(state) as f:
            mode = parse_mode(f.read())
    except OSError:
        pass
    out(f"  current mode: {mode[0]} Hz, {mode[1] / 1000:.2f} MHz, htotal {mode[2]}, vtotal {mode[3]}"
        if mode else "  current mode: not found in dri state")
    return mode


def read_dpcd(out):
    out("== DPCD over AUX (internal panel) ==")
    found = glob.glob("/sys/class/drm/card*-eDP-1/drm_dp_aux*")
    if len(found) != 1:
        out(f"  expected one eDP AUX device, found {found}")
        return {}
    fd = os.open("/dev/" + os.path.basename(found[0]), os.O_RDONLY)
    values = {}
    try:
        for name, address, length in DPCD_RANGES:
            try:
                data = os.pread(fd, length, address)
            except OSError as error:
                out(f"  {address:#06x} {name:24} (read failed: {error.strerror})")
                continue
            values[address] = data
            out(f"  {address:#06x} {name:24} {data.hex(' ')}")
    finally:
        os.close(fd)
    caps, link = values.get(0x000, b""), values.get(0x100, b"")
    if len(caps) >= 3:
        out(f"  advertised maximum: {caps[2] & 0x1F} lanes x {LINK_RATES.get(caps[1], caps[1])} Gbps")
    if len(link) >= 2:
        out(f"  set by the driver:  {link[1] & 0x1F} lanes x {LINK_RATES.get(link[0], link[0])} Gbps"
            + ("  (0 = eDP rate table in use: see 0x115)" if link[0] == 0 else ""))
    rates = values.get(0x010, b"")
    table = [int.from_bytes(rates[i:i + 2], "little") * 200 / 1e6 for i in range(0, len(rates), 2)]
    if any(table):
        out(f"  eDP supported link rates: {', '.join(f'{r:g} Gbps' for r in table if r)}")
    dsc = values.get(0x060, b"")
    if dsc:
        out(f"  DSC supported by the sink (DPCD 0x060 bit 0): {'yes' if dsc[0] & 1 else 'no'}")
    return values


def read_bridge(flash, out, extra):
    out("== bridge (EC mailbox, read only) ==")
    mailbox = flash.Mailbox()
    regs = {}
    try:
        flash.preflight(mailbox)
        for start, count, name in BRIDGE_PAGE1:
            data = bytes(mailbox.read8(0x01, start + i) for i in range(count)
                         if not 0x80 <= start + i <= 0x8F)
            out(f"  0x01:{start:#04x} {name:44} {data.hex(' ')}")
        for offset, name in DSI_REGISTERS:
            assert offset not in NEVER_DSI
            value = int.from_bytes(mailbox.read32(0xC0, offset), "little")
            regs[offset] = value
            out(f"  DSI {offset:#04x} {name:20} {value:#010x}")
        if extra:
            pps = bytes(mailbox.read8(0x02, r) for r in range(0x80, 0xF0))
            out("  0x02:0x80-0xEF (DSC parameters?)")
            for i in range(0, len(pps), 16):
                out(f"      {0x80 + i:#04x}: {pps[i:i + 16].hex(' ')}")
            pll = bytes(mailbox.read8(0x70, r) for r in range(0x00, 0x20))
            out(f"  0x70:0x00-0x1F (PLL?)  {pll.hex(' ')}")
    finally:
        mailbox.close()
    return regs


def summary(mode, dpcd, dsi, out):
    out("== summary ==")
    link = dpcd.get(0x100, b"")
    if not (mode and len(link) >= 2):
        out("  needs the current mode (debugfs) and DPCD 0x100")
        return
    hz, khz, htotal, vtotal = mode
    capacity = link_capacity_gbps(link[0], link[1] & 0x1F)
    out(f"  eDP link carries {capacity:.2f} Gbps; this mode needs {needed_gbps(khz, 8):.2f} at 8 bpc, "
        f"{needed_gbps(khz, 6):.2f} at 6 bpc, {needed_gbps(khz, 10):.2f} at 10 bpc")
    for bpc in (6, 8, 10):
        out(f"    at {bpc} bpc this link tops out at about {max_rate_hz(capacity, bpc * 3, htotal, vtotal):.0f} Hz"
            f" (HBR2, 2 lanes: {max_rate_hz(link_capacity_gbps(0x14, 2), bpc * 3, htotal, vtotal):.0f} Hz)")
    hline = dsi.get(0x50)
    if hline:
        lane = dsi_lane_gbps(hline, khz, htotal)
        out(f"  DSI: HLINE {hline} byte clocks per line -> about {lane:.2f} Gbps per lane "
            f"(4 lanes = {4 * lane:.2f} Gbps raw; RGB888 needs {needed_gbps(khz, 8):.2f})")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--label", default="", help="added to the saved file name, e.g. 60hz or after-wake")
    parser.add_argument("--extra", action="store_true", help="also read the bridge's DSC block and PLL page")
    parser.add_argument("--no-bridge", action="store_true", help="skip the bridge (debugfs and AUX only)")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_-]{0,32}", args.label):
        parser.error("--label: letters, digits, - and _ only")
    if os.geteuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    lines = []

    def out(text):
        print(text)
        lines.append(text)
    out(f"decksight-link-check {datetime.datetime.now().isoformat(timespec='seconds')} {args.label}")
    mode = read_debugfs(out)
    dpcd = read_dpcd(out)
    dsi = {} if args.no_bridge else read_bridge(load_flash_tool(), out, args.extra)
    summary(mode, dpcd, dsi, out)
    home = os.path.expanduser("~" + os.environ.get("SUDO_USER", ""))
    folder = os.path.join(home, "decksight-dsc")
    os.makedirs(folder, exist_ok=True)
    name = datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + (f"-{args.label}" if args.label else "") + ".txt"
    path = os.path.join(folder, name)
    with open(path, "x") as f:
        f.write("\n".join(lines) + "\n")
    if os.environ.get("SUDO_UID"):
        os.chown(folder, int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"]))
        os.chown(path, int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"]))
    print(f"saved to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
