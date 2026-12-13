#!/usr/bin/env python3
"""DSC picture parameter set (PPS) for the DeckSight panel, for the bridge's
DSC encoder (page 0x02, 0x80-0xEF) and the panel's decoder.

A port of Linux's drm_dsc_compute_rc_parameters() and
drm_dsc_pps_payload_pack() (RGB input, no native 4:2:x). Checked byte for
byte against the 10 bpc / 10 bpp PPS that AYN's Android build sends this panel
(test_dsc_pps.py).

  python3 firmware/tools/bios/dsc_pps.py            # print the 8 bpc / 8 bpp candidates
"""
def div_up(a, b):
    return -(-a // b)

RC_BUF_THRESH = [896, 1792, 2688, 3584, 4480, 5376, 6272, 6720, 7168, 7616, 7744, 7872, 8000, 8064]
# VESA DSC 1.1 (pre-SCR) 8 bpc / 8 bpp range parameters, as in Linux drm_dsc_helper.c
RANGE_8BPC_8BPP = [(0, 4, 2), (0, 4, 0), (1, 5, 0), (1, 6, -2), (3, 7, -4), (3, 7, -6), (3, 7, -8), (3, 8, -8),
                   (3, 9, -8), (3, 10, -10), (5, 11, -10), (5, 12, -12), (5, 13, -12), (7, 13, -12), (13, 15, -12)]

def compute(c):
    c = dict(c)
    c.setdefault("initial_scale_value", 8 * c["rc_model_size"] // (c["rc_model_size"] - c["initial_offset"]))
    bpp = c["bits_per_pixel"]                 # 1/16 bpp units
    gpl = div_up(c["slice_width"], 3)
    c["slice_chunk_size"] = div_up(c["slice_width"] * bpp, 8 * 16)
    mux = 48 if c["bits_per_component"] <= 10 else 64
    extra = 3 * (mux + (4 * c["bits_per_component"] + 4) - 2)          # convert_rgb
    slice_bits = 8 * c["slice_chunk_size"] * c["slice_height"]
    while extra > 0 and (slice_bits - extra) % mux:
        extra -= 1
    if gpl < c["initial_scale_value"] - 8:
        c["initial_scale_value"] = gpl + 8
    c["scale_decrement_interval"] = gpl // (c["initial_scale_value"] - 8) if c["initial_scale_value"] > 8 else 4095
    c["final_offset"] = c["rc_model_size"] - (c["initial_xmit_delay"] * bpp + 8) // 16 + extra
    assert c["final_offset"] < c["rc_model_size"]
    final_scale = (c["rc_model_size"] * 8) // (c["rc_model_size"] - c["final_offset"])
    c["nfl_bpg_offset"] = div_up(c["first_line_bpg_offset"] << 11, c["slice_height"] - 1) if c["slice_height"] > 1 else 0
    groups_total = gpl * c["slice_height"]
    c["slice_bpg_offset"] = div_up((c["rc_model_size"] - c["initial_offset"] + extra) << 11, groups_total)
    c["scale_increment_interval"] = ((c["final_offset"] << 11) //
                                     ((c["nfl_bpg_offset"] + c["slice_bpg_offset"]) * (final_scale - 9))
                                     if final_scale > 9 else 0)
    rbs_min = (c["rc_model_size"] - c["initial_offset"] + div_up(c["initial_xmit_delay"] * bpp, 16)
               + gpl * c["first_line_bpg_offset"])
    hrd = div_up(rbs_min * 16, bpp)
    c["rc_bits"] = hrd * bpp // 16
    c["initial_dec_delay"] = hrd - c["initial_xmit_delay"]
    return c

def pack(c):
    p = bytearray(128)
    be = lambda off, v: p.__setitem__(slice(off, off + 2), v.to_bytes(2, "big"))
    p[0] = c["version_major"] << 4 | c["version_minor"]
    p[3] = c["bits_per_component"] << 4 | c["line_buf_depth"]
    p[4] = c["block_pred_enable"] << 5 | 1 << 4 | (c["bits_per_pixel"] >> 8) & 3     # convert_rgb = 1
    p[5] = c["bits_per_pixel"] & 0xFF
    be(6, c["pic_height"]); be(8, c["pic_width"]); be(10, c["slice_height"]); be(12, c["slice_width"])
    be(14, c["slice_chunk_size"])
    p[16] = c["initial_xmit_delay"] >> 8 & 3; p[17] = c["initial_xmit_delay"] & 0xFF
    be(18, c["initial_dec_delay"]); p[21] = c["initial_scale_value"] & 0x3F
    be(22, c["scale_increment_interval"])
    p[24] = c["scale_decrement_interval"] >> 8 & 0xF; p[25] = c["scale_decrement_interval"] & 0xFF
    p[27] = c["first_line_bpg_offset"] & 0x1F
    be(28, c["nfl_bpg_offset"]); be(30, c["slice_bpg_offset"]); be(32, c["initial_offset"]); be(34, c["final_offset"])
    p[36] = c["flatness_min_qp"] & 0x1F; p[37] = c["flatness_max_qp"] & 0x1F
    be(38, c["rc_model_size"]); p[40] = c["rc_edge_factor"] & 0xF
    p[41] = c["rc_quant_incr_limit0"] & 0x1F; p[42] = c["rc_quant_incr_limit1"] & 0x1F
    p[43] = c["rc_tgt_offset_high"] << 4 | c["rc_tgt_offset_low"]
    for i, t in enumerate(c["rc_buf_thresh"]):
        p[44 + i] = t >> 6
    for i, (lo, hi, off) in enumerate(c["rc_range"]):
        be(58 + 2 * i, lo << 11 | hi << 6 | (off & 0x3F))
    return bytes(p)

def config_8bpp(slice_width, slice_height=20, width=1080, height=1920, minor=1, block_pred=1):
    return compute(dict(version_major=1, version_minor=minor, bits_per_component=8, line_buf_depth=9,
                        block_pred_enable=block_pred, bits_per_pixel=8 << 4, pic_width=width, pic_height=height,
                        slice_width=slice_width, slice_height=slice_height, initial_xmit_delay=512,
                        initial_offset=6144, first_line_bpg_offset=12,
                        flatness_min_qp=3, flatness_max_qp=12, rc_model_size=8192, rc_edge_factor=6,
                        rc_quant_incr_limit0=11, rc_quant_incr_limit1=11, rc_tgt_offset_high=3,
                        rc_tgt_offset_low=3, rc_buf_thresh=RC_BUF_THRESH, rc_range=RANGE_8BPC_8BPP))

if __name__ == "__main__":
    for sw in (1080, 540):
        c = config_8bpp(sw)
        p = pack(c)
        print(f"8bpc/8bpp, slice {sw}x20: chunk {c['slice_chunk_size']} B, dec delay {c['initial_dec_delay']}, "
              f"final offset {c['final_offset']}, rc_bits {c['rc_bits']}")
        print("  PPS 0-87:", p[:88].hex(" "))
