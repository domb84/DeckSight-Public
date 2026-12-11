#!/usr/bin/env python3
"""Check dsc_pps.py: python3 firmware/tools/tests/test_dsc_pps.py"""
import os
import sys
import unittest

sys.dont_write_bytecode = True
TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [TOOLS, os.path.join(TOOLS, "bios"), os.path.dirname(os.path.abspath(__file__))]
import dsc_pps  # noqa: E402

# PPS bytes 0-63 that AYN's Android device tree (LineageOS android_kernel_ayn_qcs8550-devicetrees,
# dsi-panel-icna3512-1080p-dsc-cmd.dtsi) writes to this panel with commands C7 and C8.
AYN_10BPP = bytes.fromhex("1200 00AB 10A0 0780 0438 0014 0438 0546 019A 02D4 0019 0240 0015 000D 057A 031D"
                          "1600 10EC 0710 2000 060F 0F33 0E1C 2A38 4654 6269 7077 797B 7D7E 01C2 2200 2A40")

# The standard DSI PPS packet (data type 0x0A) in Chipone's 120 Hz video-mode DSC bench script
# for this panel (github.com/csvke/panel-chipone-icna3512, reference/video_120HZ_DSC...,
# 20240620_ICNA3512_GVO_G1700_..._10bitDSC.txt, line 704; also as C7-C9 lines 21-23).
CHIPONE_8BPP = bytes.fromhex(
    "1100 0089 3080 0780 0438 0014 021C 021C 0200 020E 0020 01E8 0007 000C 050E 0516"
    "1800 10F0 030C 2000 060B 0B33 0E1C 2A38 4654 6269 7077 797B 7D7E 0102 0100 0940"
    "09BE 19FC 19FA 19F8 1A38 1A78 1AB6 2AF6 2B34 2B74 3B74 6BF4")


class Pps(unittest.TestCase):
    def test_matches_chipones_8bpp_pps(self):
        self.assertEqual(dsc_pps.pack(dsc_pps.config_8bpp(540))[:88], CHIPONE_8BPP)

    def test_reproduces_ayns_pps(self):
        c = dsc_pps.compute(dict(
            version_major=1, version_minor=2, bits_per_component=10, line_buf_depth=11, block_pred_enable=0,
            bits_per_pixel=10 << 4, pic_width=1080, pic_height=1920, slice_width=1080, slice_height=20,
            initial_xmit_delay=410, initial_offset=5632, first_line_bpg_offset=13, flatness_min_qp=7,
            flatness_max_qp=16, rc_model_size=8192, rc_edge_factor=6, rc_quant_incr_limit0=15,
            rc_quant_incr_limit1=15, rc_tgt_offset_high=3, rc_tgt_offset_low=3,
            rc_buf_thresh=dsc_pps.RC_BUF_THRESH, rc_range=[(0, 7, 2), (4, 8, 0), (5, 9, 0)] + [(0, 0, 0)] * 12))
        self.assertEqual(dsc_pps.pack(c)[:58], AYN_10BPP[:58])     # 58+: the remaining range parameters

    def test_8bpp_is_three_to_one_and_fits_the_bridge(self):
        for width in (1080, 540):
            c = dsc_pps.config_8bpp(width)
            p = dsc_pps.pack(c)
            self.assertEqual(c["slice_chunk_size"], width)        # 8 bpp: one byte per pixel
            self.assertEqual(p[5], 0x80)                          # 8.0 bpp
            self.assertTrue(all(b == 0 for b in p[112:]))         # the bridge holds PPS bytes 0-111
            self.assertLess(c["final_offset"], c["rc_model_size"])
            self.assertLess(c["initial_dec_delay"], 1024)


if __name__ == "__main__":
    unittest.main()
