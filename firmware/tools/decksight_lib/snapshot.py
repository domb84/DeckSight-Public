"""Read-only snapshots of the eDP link (DPCD over AUX, amdgpu debugfs) and new
kernel DRM messages, logged by the tests around every switch or wake. Also the
user's desktop session, for showing windows from a root process."""

import glob
import os
import pwd
import re
import subprocess
import sys

CONNECTOR = "card0-eDP-1"
OUTPUT = "eDP-1"
NATIVE_MODE = "1080x1920@60"
ALT_MODE = "1024x768@60"

LABELS = {"": "ok", "c": "cross-feed", "s": "static"}
# Older logs used these names for the same two failure states.
CROSS_FEED_LABELS = {"cross-feed", "green", "other-colour"}

# DPCD ranges worth keeping raw (address, length)
RAW_RANGES = [(0x000, 16), (0x070, 2), (0x100, 16), (0x200, 16), (0x210, 8),
              (0x600, 1), (0x700, 2), (0x2008, 3)]


# ---------------------------------------------------------------------------
# DPCD
# ---------------------------------------------------------------------------

def aux_device():
    devs = glob.glob(f"/sys/class/drm/{CONNECTOR}/drm_dp_aux*")
    if not devs:
        sys.exit(f"no drm_dp_aux device under /sys/class/drm/{CONNECTOR}")
    return "/dev/" + os.path.basename(devs[0])


def read_dpcd(dev):
    raw = {}
    fd = os.open(dev, os.O_RDONLY)
    try:
        for addr, length in RAW_RANGES:
            try:
                raw[addr] = os.pread(fd, length, addr)
            except OSError as e:
                raw[addr] = e.strerror
    finally:
        os.close(fd)
    return raw


def decode(raw):
    def b(addr):
        for base, data in raw.items():
            if isinstance(data, bytes) and base <= addr < base + len(data):
                return data[addr - base]
        return None

    out = {}
    if b(0x001) is not None:
        out["max_link_rate_gbps"] = round(b(0x001) * 0.27, 2)
        out["max_lanes"] = b(0x002) & 0x1f
    if b(0x100) is not None:
        out["link_rate_gbps"] = round(b(0x100) * 0.27, 2)
        lanes = b(0x101) & 0x1f
        out["lanes"] = lanes
        out["enhanced_framing"] = bool(b(0x101) & 0x80)
        out["training_pattern"] = b(0x102) & 0x0f
        out["drive_preemph"] = [b(0x103 + i) for i in range(lanes)]
        out["downspread"] = bool((b(0x107) or 0) & 0x10)
    if b(0x202) is not None:
        lanes = out.get("lanes", 4) or 4
        status = [(b(0x202 + i // 2) >> (4 * (i % 2))) & 0x7 for i in range(lanes)]
        out["lane_status"] = status          # 7 = CR done | EQ done | symbol locked
        out["interlane_aligned"] = bool(b(0x204) & 0x01)
        out["link_ok"] = all(s == 7 for s in status) and out["interlane_aligned"]
        out["sink_count"] = b(0x200) & 0x3f
        out["irq_vector"] = b(0x201)
        out["sink_status"] = b(0x205)
    if b(0x210) is not None:
        errs = []
        for i in range(out.get("lanes", 4) or 4):
            lo, hi = b(0x210 + 2 * i), b(0x211 + 2 * i)
            # 0xffff = counter not implemented (the ANX returns this); bit 15 = valid
            errs.append(None if (lo, hi) == (0xff, 0xff) or not hi & 0x80 else (hi & 0x7f) << 8 | lo)
        out["symbol_errors"] = errs          # clear-on-read: errors since last read
    if b(0x600) is not None:
        out["sink_power"] = {1: "D0", 2: "D3", 5: "D3-aux"}.get(b(0x600), hex(b(0x600)))
    if b(0x070) is not None:
        out["psr_version"] = b(0x070)
    if b(0x2008) is not None:
        out["psr_sink_state"] = b(0x2008) & 0x07
    return out


# amdgpu debugfs files describing what the APU is sending (colour format, bpc, link)
DEBUGFS_FILES = ["link_settings", "output_bpc", "psr_state", "amdgpu_current_bpc",
                 "amdgpu_current_colorspace", "replay_state", "ilr_setting"]
STATE_KEYS = re.compile(r"^\s*(mode:|colorspace|max_requested_bpc|content_type|"
                        r"HDR_OUTPUT_METADATA|hdr_output_metadata|enable|active|self_refresh_active)")


DEBUGFS_ROOT = "/sys/kernel/debug/dri"


def read_debugfs():
    """Read-only view of the amdgpu side. Needs root and a mounted debugfs."""
    out = {}
    for d in glob.glob(f"{DEBUGFS_ROOT}/*/{OUTPUT}"):
        for name in DEBUGFS_FILES:
            try:
                with open(os.path.join(d, name)) as f:
                    out[name] = " | ".join(l.strip() for l in f.read().splitlines() if l.strip())
            except OSError:
                pass
        for c in glob.glob(os.path.join(os.path.dirname(d), "crtc-*")):
            for name in ("amdgpu_current_bpc", "amdgpu_current_colorspace"):
                try:
                    with open(os.path.join(c, name)) as f:
                        out[f"{os.path.basename(c)}/{name}"] = f.read().strip()
                except OSError:
                    pass
        # connector + active CRTC lines from the atomic state dump
        try:
            with open(os.path.join(os.path.dirname(d), "state")) as f:
                blocks = f.read().split("\n")
        except OSError:
            break
        keep, section = [], None
        for line in blocks:
            if not line.startswith((" ", "\t")):
                section = line.strip()
            if section and (OUTPUT in section or section.startswith("crtc")) and \
                    (STATE_KEYS.match(line) or not line.startswith((" ", "\t"))):
                keep.append(line.strip())
        out["state"] = keep
        break
    return out


def snapshot(dev):
    raw = read_dpcd(dev)
    return {"decoded": decode(raw),
            "raw": {f"{a:#06x}": (d.hex() if isinstance(d, bytes) else f"ERR {d}")
                    for a, d in raw.items()},
            "amdgpu": read_debugfs()}


# ---------------------------------------------------------------------------
# Kernel messages
# ---------------------------------------------------------------------------

class KernelLog:
    KEYWORDS = ("amdgpu", "drm", "dp", "edp", "link", "hpd", "psr", "dmub")

    def __init__(self):
        self.mark = self._lines()

    def _lines(self):
        res = subprocess.run(["dmesg"], capture_output=True, text=True)
        return res.stdout.splitlines()

    def new(self):
        lines = self._lines()
        fresh = lines[len(self.mark):] if len(lines) >= len(self.mark) else lines
        self.mark = lines
        return [l for l in fresh if any(k in l.lower() for k in self.KEYWORDS)]


# ---------------------------------------------------------------------------
# Triggers
# ---------------------------------------------------------------------------

class Session:
    """Run desktop-session commands as the logged-in user."""

    def __init__(self, dry_run):
        self.dry_run = dry_run
        self.user = os.environ.get("SUDO_USER") or pwd.getpwuid(os.getuid()).pw_name
        self.uid = pwd.getpwnam(self.user).pw_uid
        run = f"/run/user/{self.uid}"
        wl = sorted(glob.glob(f"{run}/wayland-[0-9]"))
        self.env = {
            "XDG_RUNTIME_DIR": run,
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={run}/bus",
            "WAYLAND_DISPLAY": os.path.basename(wl[0]) if wl else "wayland-0",
            "DISPLAY": os.environ.get("DISPLAY", ":0"),
        }
        xauth = sorted(glob.glob(f"{run}/xauth_*"))
        if xauth:
            self.env["XAUTHORITY"] = xauth[0]
        # Over SSH there is no DISPLAY; borrow the one Steam uses (Game Mode's Xwayland)
        self.env.update(self._steam_x_env())

    def _steam_x_env(self):
        for comm in glob.glob("/proc/[0-9]*/comm"):
            try:
                with open(comm) as f:
                    if f.read().strip() != "steam":
                        continue
                if os.stat(os.path.dirname(comm)).st_uid != self.uid:
                    continue
                with open(os.path.join(os.path.dirname(comm), "environ"), "rb") as f:
                    env = dict(kv.split(b"=", 1) for kv in f.read().split(b"\0") if b"=" in kv)
            except OSError:
                continue
            return {k: env[k.encode()].decode() for k in ("DISPLAY", "XAUTHORITY") if k.encode() in env}
        return {}

    def _wrap(self, cmd, as_user):
        full = list(cmd)
        if as_user and os.getuid() == 0:
            full = ["runuser", "-u", self.user, "--", "env"] + \
                   [f"{k}={v}" for k, v in self.env.items()] + full
        return full

    def query(self, *cmd):
        """Run a read-only command even in --dry-run; return stdout without colour codes."""
        try:
            res = subprocess.run(self._wrap(cmd, True), capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return ""
        return re.sub(r"\x1b\[[0-9;]*m", "", res.stdout)

    def run(self, *cmd, as_user=True):
        full = self._wrap(cmd, as_user)
        if self.dry_run:
            print("   [dry-run]", " ".join(cmd))
            return
        res = subprocess.run(full, capture_output=True, text=True)
        if res.returncode != 0:
            print(f"   warning: {' '.join(cmd)} -> rc {res.returncode}: {res.stderr.strip()[:200]}")


def brief(dec):
    if "link_rate_gbps" not in dec:
        return "DPCD unreadable"
    return (f"{dec['lanes']}x{dec['link_rate_gbps']}G (max {dec.get('max_lanes')}x"
            f"{dec.get('max_link_rate_gbps')}G) lanes={dec.get('lane_status')} "
            f"aligned={dec.get('interlane_aligned')} errs={dec.get('symbol_errors')} "
            f"pwr={dec.get('sink_power')} psr={dec.get('psr_sink_state')}")
