"""Which bridge firmware is this? One place for every tool.

From E28 (Fix v3.3) on, the firmware carries its name ("DeckSight Fix v3.3"):
ocm_patch.py --name puts it in the image, and at power-up the bridge copies it
to DPCD 0x380-0x39F (32 bytes, ASCII, NUL-padded). The tools read it through
the bridge mailbox (page 0x13 = DPCD 0x300-0x3FF), the same way they read the
other DPCD bytes, or find it in an image file.

Older images have no name, only the build byte (image offset 0x102, live at
bridge register 0x01:0x99). BUILDS names the releases.
"""

NAME_DPCD, NAME_SIZE, NAME_MARK = 0x380, 32, b"DeckSight "
DPCD_PAGE = 0x13                    # bridge mailbox page for DPCD 0x300-0x3FF
BUILD_PAGE, BUILD_REGISTER = 0x01, 0x99

STOCK_BUILD = 0x04
BUILDS = {STOCK_BUILD: "stock Valve v1.06.04", 0xDE: "Fix v1", 0xE3: "Fix v2", 0xEB: "Fix v3",
          0xF8: "Fix v3.1", 0xF9: "Fix v3.2", 0xFC: "Fix v3.3", 0xFE: "Fix v3.5 (withdrawn)", 0xC4: "Fix v3.6", 0xC5: "E35 raw brightness", 0xC6: "E36 own EDID", 0xC7: "E37 EDID modes", 0xC8: "E38 HBM1 brightness", 0xC9: "E39 brightness", 0xCA: "Fix v3.7", 0xCB: "E40 ELVSS 8B", 0xCC: "E41 hardening", 0xCD: "E42 wake fixes", 0xCE: "Fix v3.8",
          0xC0: "E32 draft (never flashed)", 0xC1: "E32 brightness test",
          0xC2: "E33 brightness + 53 test",
          0xC3: "E34 brightness + diagnostics"}
# Builds whose firmware sets the brightness itself (DeckSight Brightness Control
# must stay off): Fix v2 onwards and every test build between them.
NATIVE_BRIGHTNESS_BUILDS = tuple(range(0xE2, 0xFF)) + (0xC0, 0xC1, 0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xCE)
# Build bytes 0xD5-0xFE are used up: builds from E32 on count from 0xC0 (Fix v3.6 = 0xC4, E35 = 0xC5,
# E36 = 0xC6: Fix v3.6 + --own-edid; E37 = 0xC7: + --edid-modes, --edid-colour;
# E38 = 0xC8: + --hbm1 (53 E0), --brightness-max 0x0B80, --brightness-measured, --edid-peak 520;
# E39 = 0xC9: E38 with --brightness-max 0x0A6A (no bars on any picture) and --edid-peak 488;
# Fix v3.7 = 0xCA: E39 under its release name, with r04's own monitor name "DeckSight").
BRIGHTNESS_TEST_BUILDS = (0xC1, 0xC2, 0xC3)   # E32: Fix v3.3 + --brightness-test-levels; E33: + --panel-writes; E34: + --panel-diag
DIAG_BUILDS = (0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xCE)           # E34, Fix v3.6, E35: write slot (DPCD 0x3BF) and reader skip (0x37E)
RAW_BUILDS = (0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xCE)                   # Fix v3.6, E35: raw panel levels (DPCD 0x320 = 0x5A00hhll)


def parse_name(block):
    """The name in a 32-byte block, or None: it must start with NAME_MARK, be
    printable ASCII and be padded with NULs to the end."""
    block = bytes(block)
    if len(block) != NAME_SIZE or not block.startswith(NAME_MARK) or b"\0" not in block:
        return None
    text = block.split(b"\0")[0]
    if block[len(text):] != bytes(NAME_SIZE - len(text)) or not all(0x20 <= c < 0x7F for c in text):
        return None
    return text.decode()


def find_name(data):
    """The name stamped in an image file, or None."""
    at = data.find(NAME_MARK)
    while at >= 0:
        name = parse_name(data[at:at + NAME_SIZE])
        if name:
            return name
        at = data.find(NAME_MARK, at + 1)
    return None


def build_name(build):
    return BUILDS.get(build, "DeckSight test build" if 0xD5 <= build <= 0xFD and build != 0xFC else "unknown build")


def describe(build, name=None):
    """One line for people: 'DeckSight Fix v3.3 (build 0xfc)', or the table's
    name with a note that the firmware carries none."""
    if name:
        return f"{name} (build {build:#04x})"
    return f"{build_name(build)} (build {build:#04x}; this firmware has no name stamped in it)"


def read_live(mailbox):
    """(build byte, name or None) from the running bridge, through the mailbox."""
    build = mailbox.read8(BUILD_PAGE, BUILD_REGISTER)
    block = bytes(mailbox.read8(DPCD_PAGE, (NAME_DPCD & 0xFF) + i) for i in range(NAME_SIZE))
    return build, parse_name(block)


def describe_image(data):
    """One line for an image file."""
    return describe(data[0x102], find_name(data))
