#!/usr/bin/env python3
"""Build DeckSight BIOS images from the stock Steam Deck F7A0133_sign.fd.

All DeckSight-specific data (EDID, ANX DPCD/OCM tables, panel DCS sequence)
comes from the named values in decksight_panel.py. With no build options the
output is byte-identical to ShadeTechnik's signed r04 image.

Pipeline:
  1. Unpack the stock Insyde capsule (.fd) and pull out BIOSIMG (16 MiB flash image).
  2. Replace the boot splash PNG (FFS file F0DA323C..., section 0x19) and/or the
     embedded stock bridge (ANX7580 OCM) firmware (FFS file 9043A177...,
     section 0x19) with BiosMaker/UEFIReplace. This recompresses both A/B DXE
     volumes; the UEFIReplace 0.28.0 LZMA encoder is required for byte-identical
     output.
  3. Patch both EC firmware copies (0x00000 and 0x40000) with the tables
     generated from decksight_panel.py, then fix the EC checksum.
  4. Append " DS" to the $BVDT$ BIOS version strings.
  5. Repack BIOSIMG into the capsule, fix the chunk sizes, PE checksums and
     security directories, and attach signatures.

The embedded bridge firmware (FFS 9043A177-A4D0-448D-95FC-B79481B57E55) is what
`bios-restore-request` (extended CMOS byte 0xF9) asks the BIOS's own
ANX7580OCMflash DXE driver (FFS ED63405E-...) to write back to the bridge's SPI
flash, through the same EC mailbox our own tools use, whenever the EC is stuck
waiting for the bridge to report ready (display state 4/5). There is no version
check and no signature on that write: whatever 32 KB image sits in this FFS
file is what comes back. --bridge-image replaces it, so that recovery path
restores our firmware instead of Valve's. See BRIDGE-REFERENCE.md and the
research-archive tag's BRIDGE-FIRMWARE.md for how this was found.

Signatures: r04 is signed with Insyde's "QA Certificate." key (BIOSCER is an
RSA-SHA256 signature over BIOSIMG; the inner DRV_IMG PE and the outer flasher PE
each carry an Authenticode signature). All three are deterministic. Without that
private key, `--signatures-from` splices the signatures from an existing signed
.fd and verifies that each one really covers the rebuilt content. That only
succeeds for the unmodified r04 baseline.

Firmware-fix build options (any of them changes the image, so the output must
be a raw BIOSIMG via --biosimg-only, to be signed by someone holding the key):

  --fix-ec2-swap        write the panel DCS table correctly into EC copy 2
  --burst               ANX DSI burst mode (SW_PANEL_INFO_1 0x44 -> 0x48, as stock)
  --rate-select HEX     value for ICNA35xx DCS 0x48 (r04: 0x03)
  --edid FILE           use a 256-byte EDID file instead of the generated one
  --hdr-colorimetry     add a CTA BT2020RGB colorimetry block to the generated EDID
  --stock-splash        keep Valve's boot splash (skips UEFIReplace for it)
  --bridge-image FILE   32 KB bridge firmware image (checked like a flash write)
                        to embed as the BIOS's own bridge-recovery copy

  --audit               attribute every byte that differs from stock

Examples:
  ./decksight_bios.py ../../bios/F7A0133_sign.fd r04.fd \\
      --signatures-from ../../bios/F7A0133_DeckSight_signed_r04.fd
  ./decksight_bios.py ../../bios/F7A0133_sign.fd test.bin --biosimg-only \\
      --fix-ec2-swap --burst --audit
"""

import argparse
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import replace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import decksight_panel as panel  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from decksight_lib import bridge  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
UEFIREPLACE = os.path.join(REPO, "BiosMaker", "UEFIReplace")
SPLASH_GUID = "F0DA323C-43A4-48DB-AEFE-CB314F7F5F6E"
BRIDGE_GUID = "9043A177-A4D0-448D-95FC-B79481B57E55"
DEFAULT_SPLASH = os.path.join(REPO, "bios", "extracted_logos", "deck_01_png.png")

R04_FD_SHA256 = "4c0b33f4d48b9557337d690d20014941855acd39a1cfb7e3e46d04b1d12403ea"
R04_BIOSIMG_SHA256 = "5ef3e6e8ddf84fb36c6368156ef67adfd0a92ad362a460fc264c748d653b3549"

EC_BASES = (0x00000, 0x40000)
EC_SIZE = 0x20000

# ---------------------------------------------------------------------------
# EC layout (stock F7A0133 EC image, identical in both copies)
# ---------------------------------------------------------------------------

EDID_STOCK_OFFSET = 0x68e5   # stock Deck panel EDID (128 bytes): receives EDID[:128]
EDID_EXT_OFFSET = 0x7dcf     # free (0xff) space: receives the full 256-byte EDID
DPCD_OFFSET = 0x6965         # ANX DPCD table, pushed in display state 0x1F
OCM_OFFSET = 0x69ae          # ANX OCM panel table, pushed in display state 0x07
MIPI_OFFSET = 0x6e55         # panel DCS table for display_id 1, run in state 0x13
EC_CHECKSUM_OFFSET = 0x1f7fe

# Code bytes in the display state machine (bank 0). Each entry: offset, stock
# bytes, function returning the new bytes for a PanelConfig, description.
CODE_PATCHES = (
    (0xf2d2, b"\x02", lambda cfg: bytes([cfg.display_id]),
     "display_id (selects the DCS table at 0x6e55)"),
    (0xf37d, b"\x68\xe5", lambda cfg: EDID_EXT_OFFSET.to_bytes(2, "big"),
     "state 6 EDID push pointer -> full EDID copy"),
    (0xf3ad, b"\x7f", lambda cfg: bytes([len(cfg.edid_bytes()) - 1]),
     "state 6 EDID push loop bound (length - 1)"),
)

# --- Optional firmware fix: DSI host reset around the video-mode transition ---
# Display state 0x15 (bank0 0xF86B) finishes panel init by writing MODE_CFG=0
# (video mode) with NO host reset. The working software fix adds a PWR_UP 0->1
# pulse around that transition. This reproduces it in firmware: 0xF873 (start of
# the MODE_CFG staging) is redirected to a stub in free flash that does
# PWR_UP=0, the original MODE_CFG=0 write, then PWR_UP=1, and returns.
# Reset-after-init is the most-supported hypothesis for the boot/wake path; it
# does NOT by itself cover mode changes (the EC never runs state 0x15 then).
# See FIRMWARE-FIX.md. Emulator-verified only; not flashable without signing.
VIDEO_RESET_REDIRECT = 0xF873          # bank0; first byte of the MODE_CFG section
VIDEO_RESET_STUB = 0xFB60              # bank0 free space (0xFB5D-0xFE00 is 0xff)
VIDEO_RESET_OLD = bytes([0x90, 0x0F, 0xD7])   # mov dptr,#0x0fd7


def _dsi_block_write(register, value):
    """Bytes that stage slave 0xC0, `register`, 4 data bytes (value, 0, 0, 0)
    at 0x0FD7/0x0FD9/0x0FDA.. and call the EC's block-write helpers."""
    return bytes([
        0x90, 0x0F, 0xD7, 0x74, 0xC0, 0xF0,            # [0fd7] = 0xC0 (slave)
        0x90, 0x0F, 0xD9, 0x74, register, 0xF0,        # [0fd9] = register
        0x74, value, 0xA3, 0xF0,                       # [0fda] = value
        0xE4, 0xA3, 0xF0, 0xA3, 0xF0, 0xA3, 0xF0,      # [0fdb]=[0fdc]=[0fdd]=0
        0x12, 0xFB, 0x04, 0x12, 0xFA, 0x80, 0x12, 0xFB, 0x0F, 0x12, 0xF1, 0x29,
    ])


def video_reset_stub():
    """PWR_UP=0, MODE_CFG=0 (video), PWR_UP=1, then ljmp back to 0xF894."""
    return (_dsi_block_write(0x04, 0x00) + _dsi_block_write(0x34, 0x00)
            + _dsi_block_write(0x04, 0x01) + bytes([0x02, 0xF8, 0x94]))


VERSION_TAG = b"$BVDT$"
VERSION_SUFFIX = b" DS"


def patch_ec(ec, copy_index, config, swap_bug, regions=None, video_reset=False):
    """Apply `config` to one EC copy. `regions` collects (offset, length, label)."""
    ec = bytearray(ec)

    def put(offset, data, label):
        ec[offset:offset + len(data)] = data
        if regions is not None:
            regions.append((offset, len(data), label))

    edid = config.edid_bytes()
    put(EDID_STOCK_OFFSET, edid[:128], "EDID base block (stock EDID slot)")
    put(EDID_EXT_OFFSET, edid, "EDID full copy")
    put(DPCD_OFFSET, panel.dpcd_table(config.dpcd), "ANX DPCD table")
    put(OCM_OFFSET, panel.ocm_table(config.ocm), "ANX OCM panel table")
    # DeckHD's patcher.cpp byte-swapped its table in place on every call, so the
    # second EC copy received little-endian values. r04 has the same defect.
    swapped = swap_bug and copy_index == 1
    put(MIPI_OFFSET, panel.encode_mipi(panel.mipi_records(config.dcs_sequence), swapped),
        "panel DCS table" + (" (byte-reversed, inherited bug)" if swapped else ""))

    for offset, stock, new, label in CODE_PATCHES:
        if ec[offset:offset + len(stock)] != stock:
            sys.exit(f"EC copy {copy_index}: unexpected bytes at {offset:#x} "
                     f"({ec[offset:offset + len(stock)].hex()} != {stock.hex()}); "
                     "not a stock F7A0133 EC?")
        put(offset, new(config), f"code: {label}")

    if video_reset:
        if ec[VIDEO_RESET_REDIRECT:VIDEO_RESET_REDIRECT + 3] != VIDEO_RESET_OLD:
            sys.exit(f"EC copy {copy_index}: unexpected bytes at {VIDEO_RESET_REDIRECT:#x}; "
                     "not a stock F7A0133 EC?")
        stub = video_reset_stub()
        if any(b != 0xff for b in ec[VIDEO_RESET_STUB:VIDEO_RESET_STUB + len(stub)]):
            sys.exit(f"EC copy {copy_index}: stub space at {VIDEO_RESET_STUB:#x} is not free")
        put(VIDEO_RESET_REDIRECT, bytes([0x02, VIDEO_RESET_STUB >> 8, VIDEO_RESET_STUB & 0xff]),
            "code: state 0x15 -> video-reset stub")
        put(VIDEO_RESET_STUB, stub, "code: video-reset stub (PWR_UP pulse around MODE_CFG)")

    checksum = sum(ec[0x2000:EC_CHECKSUM_OFFSET]) & 0xffff
    put(EC_CHECKSUM_OFFSET, checksum.to_bytes(2, "big"), "EC checksum")
    return bytes(ec)


def tag_version(img, regions=None):
    img = bytearray(img)
    pos, count = 0, 0
    while True:
        pos = img.find(VERSION_TAG, pos)
        if pos < 0:
            break
        # $BVDT$ ... $<version>\0 : the version string starts 13 bytes in
        start = pos + 13
        end = img.index(0, start)
        img[end:end + len(VERSION_SUFFIX)] = VERSION_SUFFIX
        if regions is not None:
            regions.append((end, len(VERSION_SUFFIX), "BIOS version suffix ' DS'"))
        pos, count = end, count + 1
    if count != 2:
        sys.exit(f"expected 2 $BVDT$ version strings, found {count}")
    return bytes(img)


def changed_ranges(a, b, lo=0, hi=None, gap=8):
    """Byte ranges where a and b differ; ranges closer than `gap` are merged."""
    hi = len(a) if hi is None else hi
    out, i = [], lo
    while i < hi:
        if a[i] != b[i]:
            j = i
            while j < hi and (a[j] != b[j] or a[j:min(j + gap, hi)] != b[j:min(j + gap, hi)]):
                j += 1
            out.append((i, j))
            i = j
        else:
            i += 1
    return out


def audit(stock, built, regions, dxe_volumes_changed):
    """Print every changed range with the build step that explains it."""
    unexplained = 0
    print("audit: byte ranges that differ from stock BIOSIMG")
    for start, end in changed_ranges(stock, built):
        labels = sorted({label for offset, length, label in regions
                         if start < offset + length and end > offset})
        ec = next((i for i, base in enumerate(EC_BASES) if base <= start < base + EC_SIZE), None)
        where = f"EC{ec + 1}+{start - EC_BASES[ec]:#07x}" if ec is not None else f"{start:#09x}"
        if not labels and ec is None and dxe_volumes_changed:
            labels = ["DXE volume recompressed by UEFIReplace (splash and/or bridge-recovery image)"]
        if not labels:
            labels = ["UNEXPLAINED"]
            unexplained += 1
        print(f"  {where:>16}  {end - start:8} bytes  {'; '.join(labels)}")
    print("audit: every changed byte is explained" if not unexplained
          else f"audit: {unexplained} UNEXPLAINED range(s)")
    return unexplained == 0


# ---------------------------------------------------------------------------
# Insyde capsule (.fd) handling
# ---------------------------------------------------------------------------

def find_chunks(fd):
    chunks, i = {}, 0
    while True:
        j = fd.find(b"$_IFLASH_", i)
        if j < 0:
            return chunks
        name = fd[j + 9:j + 16].decode()
        _, data_size = struct.unpack("<II", fd[j + 16:j + 24])
        chunks[name] = (j, j + 24, data_size)
        i = j + 1


def pe_info(buf, base):
    pe = base + struct.unpack("<I", buf[base + 0x3c:base + 0x40])[0]
    opt = pe + 24
    nsec = struct.unpack("<H", buf[pe + 6:pe + 8])[0]
    sec_table = opt + struct.unpack("<H", buf[pe + 20:pe + 22])[0]
    return {
        "opt": opt,
        "size_of_image": opt + 56,
        "checksum": opt + 64,
        "secdir": opt + 112 + 4 * 8,
        "sections": [sec_table + 40 * k for k in range(nsec)],
    }


def pe_checksum(buf, base, length, checksum_field):
    total = 0
    data = bytes(buf[base:base + length])
    if len(data) % 2:
        data += b"\0"
    rel = checksum_field - base
    for (word,) in struct.iter_unpack("<H", data):
        total += word
        total = (total & 0xffff) + (total >> 16)
    for (word,) in struct.iter_unpack("<H", data[rel:rel + 4]):  # remove checksum field
        total -= word
        if total < 0:
            total += 0xffff
    total = (total & 0xffff) + (total >> 16)
    return (total + length) & 0xffffffff


def authenticode_hash(buf, base, length):
    """Authenticode PE image hash (SHA-256) of the PE at buf[base:base+length]."""
    info = pe_info(buf, base)
    cert_off, cert_len = struct.unpack("<II", buf[info["secdir"]:info["secdir"] + 8])
    h = hashlib.sha256()
    h.update(buf[base:info["checksum"]])
    h.update(buf[info["checksum"] + 4:info["secdir"]])
    size_of_headers = struct.unpack("<I", buf[info["opt"] + 60:info["opt"] + 64])[0]
    h.update(buf[info["secdir"] + 8:base + size_of_headers])
    end = size_of_headers
    for s in sorted(info["sections"], key=lambda s: struct.unpack("<I", buf[s + 20:s + 24])[0]):
        raw_size, raw_ptr = struct.unpack("<II", buf[s + 16:s + 24])
        if raw_size:
            h.update(buf[base + raw_ptr:base + raw_ptr + raw_size])
            end = max(end, raw_ptr + raw_size)
    if end < cert_off:
        h.update(buf[base + end:base + cert_off])
    return h.digest()


def verify_rsa_sha256(sig, message_digest, modulus):
    decoded = pow(int.from_bytes(sig, "big"), 65537, modulus).to_bytes(len(sig), "big")
    prefix = bytes.fromhex("3031300d060960864801650304020105000420")
    return decoded.startswith(b"\x00\x01\xff") and decoded.endswith(prefix + message_digest)


def certificate_modulus(pkcs7_der):
    with tempfile.TemporaryDirectory() as tmp:
        p7 = os.path.join(tmp, "sig.p7")
        pem = os.path.join(tmp, "cert.pem")
        with open(p7, "wb") as f:
            f.write(pkcs7_der)
        subprocess.run(["openssl", "pkcs7", "-inform", "DER", "-in", p7, "-print_certs", "-out", pem],
                       check=True, capture_output=True)
        out = subprocess.run(["openssl", "x509", "-in", pem, "-noout", "-modulus"],
                             check=True, capture_output=True, text=True).stdout
    return int(out.strip().split("=", 1)[1], 16)


def authenticode_digest(pkcs7_der):
    """The PE image hash inside SpcIndirectDataContent (DigestInfo OCTET STRING)."""
    marker = bytes.fromhex("3031300d0609608648016503040201050004 20".replace(" ", ""))
    i = pkcs7_der.index(marker)
    return pkcs7_der[i + len(marker):i + len(marker) + 32]


def win_cert(buf, secdir):
    off, size = struct.unpack("<II", buf[secdir:secdir + 8])
    return off, size


def repack(stock_fd, biosimg, sig_source):
    fd = bytearray(stock_fd)
    chunks = find_chunks(fd)
    drv_hdr, drv_data, _ = chunks["DRV_IMG"]
    inner = pe_info(fd, drv_data)
    outer = pe_info(fd, 0)

    _, img_data, img_size = chunks["BIOSIMG"]
    assert img_size == len(biosimg)
    fd[img_data:img_data + img_size] = biosimg

    src = bytearray(sig_source)
    src_chunks = find_chunks(src)
    src_inner = pe_info(src, src_chunks["DRV_IMG"][1])
    src_outer = pe_info(src, 0)

    # BIOSCER: RSA-SHA256 over BIOSIMG
    _, cer_data, cer_size = src_chunks["BIOSCER"]
    bioscer = bytes(src[cer_data:cer_data + cer_size])
    fd[chunks["BIOSCER"][1]:chunks["BIOSCER"][1] + cer_size] = bioscer

    # Inner (DRV_IMG) Authenticode blob sits at the end of the inner PE.
    inner_cert_rel, _ = win_cert(fd, inner["secdir"])
    src_inner_rel, src_inner_len = win_cert(src, src_inner["secdir"])
    inner_blob = bytes(src[src_chunks["DRV_IMG"][1] + src_inner_rel:
                           src_chunks["DRV_IMG"][1] + src_inner_rel + src_inner_len])
    inner_start = drv_data + inner_cert_rel
    outer_cert_off, _ = win_cert(fd, outer["secdir"])
    src_outer_off, src_outer_len = win_cert(src, src_outer["secdir"])
    outer_blob = bytes(src[src_outer_off:src_outer_off + src_outer_len])

    # Layout: [.. inner PE body ..][inner cert][outer cert]; everything before
    # the inner cert keeps its stock position.
    new_inner_len = inner_cert_rel + len(inner_blob)
    body = fd[:inner_start] + inner_blob
    new_outer_cert_off = len(body)
    fd = bytearray(body + outer_blob)

    # Inner PE headers
    struct.pack_into("<I", fd, inner["secdir"] + 4, len(inner_blob))
    # Outer PE: .reloc section wraps the DRV_IMG chunk
    reloc = outer["sections"][-1]
    reloc_ptr = struct.unpack("<I", fd[reloc + 20:reloc + 24])[0]
    reloc_size = new_outer_cert_off - reloc_ptr
    struct.pack_into("<II", fd, reloc + 8, reloc_size, struct.unpack("<I", fd[reloc + 12:reloc + 16])[0])
    struct.pack_into("<I", fd, reloc + 16, reloc_size)
    struct.pack_into("<I", fd, outer["size_of_image"], new_outer_cert_off)
    struct.pack_into("<II", fd, outer["secdir"], new_outer_cert_off, len(outer_blob))

    # Chunk size fields: data_size, and "file size" = distance to whatever follows.
    struct.pack_into("<II", fd, drv_hdr + 16, new_inner_len, new_inner_len)
    order = sorted((v[0], k) for k, v in chunks.items() if k != "DRV_IMG")
    for idx, (hdr, name) in enumerate(order):
        data_start = hdr + 24
        nxt = order[idx + 1][0] if idx + 1 < len(order) else inner_start
        struct.pack_into("<I", fd, hdr + 16, nxt - data_start)

    struct.pack_into("<I", fd, inner["checksum"],
                     pe_checksum(fd, drv_data, new_inner_len, inner["checksum"]))
    # The signer computes both checksums with the certificate already attached.
    struct.pack_into("<I", fd, outer["checksum"],
                     pe_checksum(fd, 0, len(fd), outer["checksum"]))

    # Verify that the spliced signatures really cover this content.
    mod_inner = certificate_modulus(inner_blob[8:])
    mod_outer = certificate_modulus(outer_blob[8:])
    checks = [
        ("BIOSCER (RSA-SHA256 over BIOSIMG)",
         verify_rsa_sha256(bioscer, hashlib.sha256(biosimg).digest(), mod_inner)),
        ("inner DRV_IMG Authenticode image hash",
         authenticode_digest(inner_blob[8:]) == authenticode_hash(fd, drv_data, new_inner_len)),
        ("outer flasher Authenticode image hash",
         authenticode_digest(outer_blob[8:]) == authenticode_hash(fd, 0, new_outer_cert_off)),
    ]
    return bytes(fd), checks


def run_uefireplace_one(src, guid, payload, workdir, tag):
    """One UEFIReplace pass: replace the raw (section type 0x19) payload of the
    FFS file named by guid, in every FV that has it (-all), with payload."""
    dst = os.path.join(workdir, f"BIOSIMG_{tag}.bin")
    contents = os.path.join(workdir, f"{tag}.bin")
    with open(contents, "wb") as f:
        f.write(payload)
    cmd = [UEFIREPLACE, src, guid, "0x19", contents, "-o", dst, "-all"]
    # UEFIReplace needs the host's Qt5Core; step out of the flatpak sandbox if we are in one.
    if os.path.exists("/.flatpak-info"):
        cmd = ["flatpak-spawn", "--host"] + cmd
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not os.path.exists(dst):
        sys.exit(f"UEFIReplace failed ({tag}):\n{res.stdout}{res.stderr}")
    with open(dst, "rb") as f:
        return f.read()


def run_uefireplace(biosimg, replacements, workdir):
    """Apply each (guid, payload_bytes, tag) replacement in turn, feeding each
    pass's output into the next so every substitution lands in the final image."""
    os.makedirs(workdir, exist_ok=True)
    src = os.path.join(workdir, "BIOSIMG.bin")
    with open(src, "wb") as f:
        f.write(biosimg)
    for guid, payload, tag in replacements:
        img = run_uefireplace_one(src, guid, payload, workdir, tag)
        src = os.path.join(workdir, f"BIOSIMG_{tag}.bin")
        with open(src, "wb") as f:
            f.write(img)
    return img


def config_from_args(args):
    """PanelConfig for the requested build options (baseline r04 if none)."""
    config = panel.BASELINE_R04
    if args.burst:
        config = replace(config, ocm=replace(config.ocm, trans_mode=panel.BURST))
    if args.rate_select is not None:
        config = replace(config, dcs_sequence=panel.default_dcs_sequence(args.rate_select))
    if args.hdr_colorimetry:
        config = replace(config, edid=replace(config.edid, colorimetry=0x80))
    if args.edid:
        with open(args.edid, "rb") as f:
            config = replace(config, edid_override=f.read())
    return config


def build_biosimg(stock_biosimg, config, args, regions):
    img = stock_biosimg
    replacements, labels = [], []
    # Order matters: UEFIReplace cannot find the bridge-recovery file's GUID in
    # a BIOSIMG that a *previous* UEFIReplace pass already recompressed (the
    # splash swap, if also requested), so the bridge image goes first.
    if args.bridge_image:
        with open(args.bridge_image, "rb") as f:
            bridge_fw = f.read()
        problems = bridge.check_image(bridge_fw)
        if problems:
            sys.exit("--bridge-image: " + "; ".join(problems))
        replacements.append((BRIDGE_GUID, bridge_fw, "BRIDGE"))
        labels.append(f"bridge-recovery image replaced with {os.path.basename(args.bridge_image)}")
    if not args.stock_splash:
        with open(args.splash, "rb") as f:
            replacements.append((SPLASH_GUID, f.read(), "SPLASH"))
        labels.append(f"splash replaced with {os.path.basename(args.splash)}")
    else:
        labels.append("splash left as stock")
    if replacements:
        img = run_uefireplace(img, replacements, args.work_dir)
        print(f"[2] {'; '.join(labels)} (DXE volumes recompressed)")
    else:
        print(f"[2] {'; '.join(labels)}")

    img = bytearray(img)
    for index, base in enumerate(EC_BASES):
        ec_regions = []
        img[base:base + EC_SIZE] = patch_ec(img[base:base + EC_SIZE], index, config,
                                            swap_bug=not args.fix_ec2_swap, regions=ec_regions,
                                            video_reset=args.fix_video_reset)
        regions += [(base + offset, length, label) for offset, length, label in ec_regions]
    print("[3] EC copies patched" + (" (EC2 DCS table fixed)" if args.fix_ec2_swap
                                     else " (EC2 swap bug reproduced)"))
    return tag_version(bytes(img), regions)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stock_fd", help="stock F7A0133_sign.fd")
    ap.add_argument("output", help="output .fd (or .bin with --biosimg-only)")
    ap.add_argument("--splash", default=DEFAULT_SPLASH, help="replacement boot splash PNG")
    ap.add_argument("--stock-splash", action="store_true", help="keep Valve's splash (no UEFIReplace)")
    ap.add_argument("--signatures-from", metavar="SIGNED_FD",
                    help="splice and verify BIOSCER/Authenticode signatures from this signed .fd")
    ap.add_argument("--biosimg-only", action="store_true", help="write the raw 16 MiB flash image instead of a .fd")
    fixes = ap.add_argument_group("firmware fixes (change the image; need --biosimg-only)")
    fixes.add_argument("--fix-ec2-swap", action="store_true",
                       help="write the panel DCS table correctly into EC copy 2")
    fixes.add_argument("--burst", action="store_true",
                       help="ANX DSI burst mode (SW_PANEL_INFO_1 trans_mode 2, as stock)")
    fixes.add_argument("--rate-select", type=lambda v: int(v, 0), metavar="VALUE",
                       help="ICNA35xx DCS 0x48 refresh-rate select value (r04: 0x03)")
    fixes.add_argument("--edid", metavar="FILE", help="256-byte EDID file instead of the generated one")
    fixes.add_argument("--fix-video-reset", action="store_true",
                       help="EC state 0x15 pulses PWR_UP (DSI host reset) around the "
                            "video-mode transition, like the software fix (boot/wake path)")
    fixes.add_argument("--hdr-colorimetry", action="store_true",
                       help="add a CTA BT2020RGB colorimetry block to the generated EDID")
    fixes.add_argument("--bridge-image", metavar="FILE",
                       help="32 KB bridge firmware image to embed as the BIOS's own "
                            "bridge-recovery copy (FFS 9043A177-...; what "
                            "bios-restore-request writes back to the bridge)")
    ap.add_argument("--audit", action="store_true", help="explain every byte that differs from stock")
    ap.add_argument("--work-dir", default=os.path.expanduser("~/.cache/decksight-bios"),
                    help="scratch dir visible to the host (for UEFIReplace)")
    args = ap.parse_args()

    config = config_from_args(args)
    is_baseline = (config == panel.BASELINE_R04 and not args.fix_ec2_swap
                   and not args.fix_video_reset and not args.bridge_image
                   and not args.stock_splash and args.splash == DEFAULT_SPLASH)
    if not is_baseline and not args.biosimg_only:
        sys.exit("build options change the image, so r04's signatures cannot cover it: "
                 "use --biosimg-only (the result must be signed by the key holder)")

    stock_fd = open(args.stock_fd, "rb").read()
    chunks = find_chunks(stock_fd)
    _, img_data, img_size = chunks["BIOSIMG"]
    stock_biosimg = stock_fd[img_data:img_data + img_size]
    print(f"[1] BIOSIMG extracted: {img_size:#x} bytes, sha256 {hashlib.sha256(stock_biosimg).hexdigest()[:16]}")

    regions = []
    img = build_biosimg(stock_biosimg, config, args, regions)
    img_sha = hashlib.sha256(img).hexdigest()
    print(f"[4] version strings tagged; BIOSIMG sha256 {img_sha}")
    if is_baseline:
        print("    baseline: " + ("matches r04 BIOSIMG" if img_sha == R04_BIOSIMG_SHA256
                                  else "DOES NOT match r04 BIOSIMG"))

    if args.audit and not audit(stock_biosimg, img, regions,
                                not args.stock_splash or bool(args.bridge_image)):
        sys.exit("audit failed")

    if args.biosimg_only:
        out = img
    else:
        if not args.signatures_from:
            sys.exit("a signed .fd needs signatures: pass --signatures-from, or use --biosimg-only")
        out, checks = repack(stock_fd, img, open(args.signatures_from, "rb").read())
        print("[5] capsule repacked; signature checks:")
        for name, ok in checks:
            print(f"      {'PASS' if ok else 'FAIL'}  {name}")
        if not all(ok for _, ok in checks):
            sys.exit("signature verification failed: the spliced signatures do not cover this content")

    with open(args.output, "wb") as f:
        f.write(out)
    out_sha = hashlib.sha256(out).hexdigest()
    print(f"wrote {args.output} ({len(out):#x} bytes) sha256 {out_sha}")
    if not args.biosimg_only and out_sha == R04_FD_SHA256:
        print("    identical to ShadeTechnik's signed r04 .fd")


if __name__ == "__main__":
    main()
