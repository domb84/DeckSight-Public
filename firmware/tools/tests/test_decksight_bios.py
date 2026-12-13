#!/usr/bin/env python3
"""Checks that decksight_panel.py reproduces r04 and that build options only
change what they claim to.

  python3 tools/bios/test_decksight_bios.py            # fast checks
  DECKSIGHT_FULL_BUILD=1 python3 tools/bios/test_decksight_bios.py   # + full signed .fd

The image-based checks need bios/F7A0133_sign.fd and
bios/F7A0133_DeckSight_signed_r04.fd (untracked) and are skipped without them.
The full build also needs BiosMaker/UEFIReplace on the host.
"""

import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace

TESTS = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(TESTS)
HERE = os.path.join(TOOLS, "bios")
sys.path.insert(0, HERE)
import decksight_bios as bios  # noqa: E402
import decksight_panel as panel  # noqa: E402
from decksight_lib import bridge  # noqa: E402

REPO = os.path.dirname(os.path.dirname(TOOLS))
STOCK_FD = os.path.join(REPO, "bios", "F7A0133_sign.fd")
R04_FD = os.path.join(REPO, "bios", "F7A0133_DeckSight_signed_r04.fd")
R04_EDID = os.path.join(HERE, "r04_edid.bin")
STOCK_OCM = os.environ.get("DECKSIGHT_OCM_STOCK") or bridge.stock_backup() or ""
FIX_V3_IMAGE = os.path.join(REPO, "firmware", "decksight-fix-v3.3.bin")


def biosimg(path):
    with open(path, "rb") as f:
        data = f.read()
    _, start, size = bios.find_chunks(data)["BIOSIMG"]
    return data[start:start + size]


def ec_copies(image):
    return [image[base:base + bios.EC_SIZE] for base in bios.EC_BASES]


class SourceTables(unittest.TestCase):
    def test_edid_matches_r04(self):
        with open(R04_EDID, "rb") as f:
            self.assertEqual(panel.build_edid(), f.read())

    def test_panel_info_registers(self):
        self.assertEqual(panel.BASELINE_R04.ocm.info0(), 0x0C)
        self.assertEqual(panel.BASELINE_R04.ocm.info1(), 0x44)
        burst = replace(panel.BASELINE_R04.ocm, trans_mode=panel.BURST)
        self.assertEqual(burst.info1(), 0x48)  # stock Steam Deck LCD value

    def test_dcs_long_write_encoding(self):
        records = panel.mipi_records((panel.dcs(0x9C, 0xA5, 0xA5),))
        self.assertEqual(records, [(0x70, 0x00A5A59C), (0x6C, 0x00000339), (0xFF, 0)])

    def test_colorimetry_block(self):
        edid = panel.build_edid(replace(panel.EdidConfig(), colorimetry=0x80))
        self.assertEqual(edid[128 + 11:128 + 15], bytes([0xE3, 0x05, 0x80, 0x00]))
        self.assertEqual(sum(edid[128:]) & 0xFF, 0)


@unittest.skipUnless(os.path.exists(STOCK_FD) and os.path.exists(R04_FD),
                     "BIOS images not present")
class AgainstR04(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stock = biosimg(STOCK_FD)
        cls.r04 = biosimg(R04_FD)

    def patched(self, config=panel.BASELINE_R04, swap_bug=True):
        return [bios.patch_ec(ec, index, config, swap_bug)
                for index, ec in enumerate(ec_copies(self.stock))]

    def test_baseline_reproduces_both_ec_copies(self):
        for built, expected in zip(self.patched(), ec_copies(self.r04)):
            self.assertEqual(hashlib.sha256(built).hexdigest(),
                             hashlib.sha256(expected).hexdigest())

    def test_burst_changes_only_panel_info_1(self):
        config = replace(panel.BASELINE_R04,
                         ocm=replace(panel.BASELINE_R04.ocm, trans_mode=panel.BURST))
        info1 = bios.OCM_OFFSET + 2 * 18 + 1  # value byte of the SW_PANEL_INFO_1 pair
        for built, expected in zip(self.patched(config), ec_copies(self.r04)):
            allowed = {info1, bios.EC_CHECKSUM_OFFSET, bios.EC_CHECKSUM_OFFSET + 1}
            changed = {i for start, end in bios.changed_ranges(expected, built, gap=1)
                       for i in range(start, end)}
            self.assertIn(info1, changed)
            self.assertLessEqual(changed, allowed)
            self.assertEqual(built[info1], 0x48)

    def test_video_reset_changes_only_state_15_and_checksum(self):
        base = self.patched()                                   # r04, no video reset
        fixed = [bios.patch_ec(ec, i, panel.BASELINE_R04, True, video_reset=True)
                 for i, ec in enumerate(ec_copies(self.stock))]
        for b0, f0 in zip(base, fixed):
            changed = {i for start, end in bios.changed_ranges(b0, f0, gap=1)
                       for i in range(start, end)}
            allowed = set(range(0xF873, 0xF876)) | set(range(0xFB60, 0xFB60 + len(bios.video_reset_stub())))
            allowed |= {bios.EC_CHECKSUM_OFFSET, bios.EC_CHECKSUM_OFFSET + 1}
            self.assertLessEqual(changed, allowed)
            self.assertEqual(f0[0xF873:0xF876], bytes([0x02, 0xFB, 0x60]))   # ljmp stub
            stub = bios.video_reset_stub()
            self.assertEqual(f0[0xFB60:0xFB60 + len(stub)], stub)   # whole stub placed
            self.assertEqual(stub[-3:], bytes([0x02, 0xF8, 0x94]))  # ends: ljmp 0xf894

    def test_ec2_fix_makes_copies_agree(self):
        ec1, ec2 = self.patched(swap_bug=False)
        table = slice(bios.MIPI_OFFSET, bios.MIPI_OFFSET + 0x80)
        self.assertEqual(ec1[table], ec2[table])
        self.assertEqual(ec1, ec_copies(self.r04)[0])  # copy 1 unaffected


@unittest.skipUnless(os.environ.get("DECKSIGHT_FULL_BUILD") and os.path.exists(STOCK_FD)
                     and os.path.exists(R04_FD), "set DECKSIGHT_FULL_BUILD=1")
class FullBuild(unittest.TestCase):
    def test_signed_fd_is_byte_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "r04.fd")
            subprocess.run([sys.executable, os.path.join(HERE, "decksight_bios.py"),
                            STOCK_FD, out, "--signatures-from", R04_FD, "--audit"],
                           check=True, capture_output=True)
            with open(out, "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), bios.R04_FD_SHA256)

    @unittest.skipUnless(os.path.exists(STOCK_OCM), "no stock bridge image (DECKSIGHT_OCM_STOCK "
                         "or a stock backup in ~/decksight-bridge)")
    def test_bridge_image_round_trips_to_r04(self):
        """Embedding the stock bridge firmware as the BIOS's own bridge-recovery
        copy (what --bridge-image replaces) must reproduce r04 exactly: this is
        the only other thing in BIOSIMG that --bridge-image's UEFIReplace pass
        touches, so any mistake there would show up as a hash mismatch."""
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "biosimg.bin")
            subprocess.run([sys.executable, os.path.join(HERE, "decksight_bios.py"),
                            STOCK_FD, out, "--biosimg-only", "--bridge-image", STOCK_OCM, "--audit"],
                           check=True, capture_output=True, text=True)
            with open(out, "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), bios.R04_BIOSIMG_SHA256)

    @unittest.skipUnless(os.path.exists(FIX_V3_IMAGE), "firmware/decksight-fix-v3.3.bin not present")
    def test_bridge_image_embeds_our_firmware(self):
        """--bridge-image with our own Fix v3.3 image: the build must succeed and
        be fully audited (no byte changes besides the known EC/splash/DXE ones)."""
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "biosimg.bin")
            result = subprocess.run([sys.executable, os.path.join(HERE, "decksight_bios.py"),
                                     STOCK_FD, out, "--biosimg-only",
                                     "--bridge-image", FIX_V3_IMAGE, "--audit"],
                                    check=True, capture_output=True, text=True)
            self.assertIn("audit: every changed byte is explained", result.stdout)
            self.assertTrue(os.path.exists(out))

    def test_bridge_image_must_pass_the_flash_write_checks(self):
        """A bad image (fails CRC/size/reset-vector) must be refused before
        UEFIReplace ever runs, the same way a bad bridge flash would be."""
        with tempfile.TemporaryDirectory() as tmp:
            bad = os.path.join(tmp, "bad.bin")
            with open(bad, "wb") as f:
                f.write(b"\x00" * 100)
            out = os.path.join(tmp, "biosimg.bin")
            result = subprocess.run([sys.executable, os.path.join(HERE, "decksight_bios.py"),
                                     STOCK_FD, out, "--biosimg-only", "--bridge-image", bad],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("--bridge-image", result.stdout + result.stderr)
            self.assertFalse(os.path.exists(out))


if __name__ == "__main__":
    unittest.main(verbosity=2)
