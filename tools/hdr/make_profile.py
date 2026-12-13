#!/usr/bin/env python3
"""Make the gamma 2.2 ICC profile for the KDE HDR experiment.

  python3 tools/hdr/make_profile.py OUT.icc [--peak 496] [--gamma 2.2]

In HDR mode KWin 6.7.3 normally sends PQ. With a plain matrix + curve profile
its ICC shader converts to the profile's primaries and inverse curve instead.
So the profile deliberately has NO MHC2 tag (KWin would encode PQ), NO BToA
tables and NO vcgt.

The primaries and white come from the DeckSight r04 EDID. The peak (from the
same EDID) and the gamma are ASSUMPTIONS: nobody has measured this panel.
"""
import argparse
import struct

PRIMARIES = ((0.6816, 0.3154), (0.2402, 0.7158), (0.1376, 0.0458))
WHITE = (0.3095, 0.3164)
PEAK_NITS = 496.0
GAMMA = 2.2
D50 = (0.9642, 1.0, 0.8249)
BRADFORD = ((0.8951, 0.2664, -0.1614), (-0.7502, 1.7135, 0.0367), (0.0389, -0.0685, 1.0296))


def mul(m, v):
    return [sum(m[r][k] * v[k] for k in range(3)) for r in range(3)]


def matmul(a, b):
    return [[sum(a[r][k] * b[k][c] for k in range(3)) for c in range(3)] for r in range(3)]


def inverse(m):
    (a, b, c), (d, e, f), (g, h, i) = m
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    return [[(e * i - f * h) / det, (c * h - b * i) / det, (b * f - c * e) / det],
            [(f * g - d * i) / det, (a * i - c * g) / det, (c * d - a * f) / det],
            [(d * h - e * g) / det, (b * g - a * h) / det, (a * e - b * d) / det]]


def xy_to_xyz(x, y):
    return [x / y, 1.0, (1 - x - y) / y]


def rgb_to_xyz(primaries=PRIMARIES, white=WHITE):
    columns = [xy_to_xyz(*p) for p in primaries]
    m = [[columns[c][r] for c in range(3)] for r in range(3)]
    scale = mul(inverse(m), xy_to_xyz(*white))
    return [[m[r][c] * scale[c] for c in range(3)] for r in range(3)]


def adaptation_to_d50(white=WHITE):
    source, target = mul(BRADFORD, xy_to_xyz(*white)), mul(BRADFORD, D50)
    scale = [[target[r] / source[r] if r == c else 0.0 for c in range(3)] for r in range(3)]
    return matmul(inverse(BRADFORD), matmul(scale, BRADFORD))


def s15f16(value):
    return struct.pack(">i", round(value * 65536))


def xyz_tag(values):
    return b"XYZ \0\0\0\0" + b"".join(s15f16(v) for v in values)


def text_tag(text):
    data = text.encode("utf-16-be")
    return b"mluc\0\0\0\0" + struct.pack(">II", 1, 12) + b"enUS" + struct.pack(">II", len(data), 28) + data


def build(peak=PEAK_NITS, gamma=GAMMA):
    chad = adaptation_to_d50()
    colorants = matmul(chad, rgb_to_xyz())
    curve = b"para\0\0\0\0\0\0\0\0" + s15f16(gamma)
    tags = [
        (b"desc", text_tag(f"DeckSight HDR test (gamma {gamma:g}, {peak:g} nits, unmeasured)")),
        (b"cprt", text_tag("No copyright, use freely")),
        (b"wtpt", xyz_tag(D50)),
        (b"chad", b"sf32\0\0\0\0" + b"".join(s15f16(v) for row in chad for v in row)),
        (b"lumi", xyz_tag((0, peak, 0))),
        *[(name, xyz_tag([colorants[r][c] for r in range(3)]))
          for c, name in enumerate((b"rXYZ", b"gXYZ", b"bXYZ"))],
        (b"rTRC", curve), (b"gTRC", curve), (b"bTRC", curve),
    ]
    directory, data, offsets = b"", b"", {}
    start = 128 + 4 + 12 * len(tags)
    for name, content in tags:
        if content not in offsets:
            offsets[content] = start + len(data)
            data += content + b"\0" * (-len(content) % 4)
        directory += name + struct.pack(">II", offsets[content], len(content))
    size = start + len(data)
    header = (struct.pack(">I", size) + b"\0\0\0\0" + struct.pack(">I", 0x04300000) + b"mntrRGB XYZ "
              + struct.pack(">6H", 2026, 11, 29, 0, 0, 0) + b"acsp" + b"\0" * 28
              + b"".join(s15f16(v) for v in D50)).ljust(128, b"\0")
    return header + struct.pack(">I", len(tags)) + directory + data


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("output")
    parser.add_argument("--peak", type=float, default=PEAK_NITS, help="peak nits (assumed: 496)")
    parser.add_argument("--gamma", type=float, default=GAMMA, help="panel gamma (assumed: 2.2)")
    args = parser.parse_args()
    if not (50 <= args.peak <= 2000 and 1.5 <= args.gamma <= 3):
        parser.error("peak must be 50-2000 and gamma 1.5-3")
    with open(args.output, "wb") as f:
        f.write(build(args.peak, args.gamma))
    print(f"wrote {args.output}: gamma {args.gamma:g}, {args.peak:g} nits (both unmeasured)")


if __name__ == "__main__":
    main()
