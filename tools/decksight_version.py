"""Which bridge firmware is this? One place for every tool.

From E28 (Fix v3.3) on, the firmware carries its name ("DeckSight Fix v3.3"):
ocm_patch.py --name puts it in the image, and at power-up the bridge copies it
to DPCD 0x380-0x39F (32 bytes, ASCII, NUL-padded). The tools read it through
the bridge mailbox (page 0x13 = DPCD 0x300-0x3FF), the same way they read the
other DPCD bytes, or find it in an image file.

Older images have no name, only the build byte (image offset 0x102, live at
bridge register 0x01:0x99). BUILDS turns those into names.
"""

NAME_DPCD, NAME_SIZE, NAME_MARK = 0x380, 32, b"DeckSight "
DPCD_PAGE = 0x13                    # bridge mailbox page for DPCD 0x300-0x3FF
BUILD_PAGE, BUILD_REGISTER = 0x01, 0x99

STOCK_BUILD = 0x04
BUILDS = {
    STOCK_BUILD: "stock Valve v1.06.04",
    0xD5: "first custom image (no fix)",
    0xD7: "fix1 test",
    0xDE: "Fix v1",
    0xE1: "brightness test",
    0xE2: "native brightness test",
    0xE3: "Fix v2",
    0xE4: "2.2-curve test",
    0xE5: "early sleep test",
    0xE6: "E6 wake order test",
    0xE7: "E7 proper wake test",
    0xE8: "E8 Valve design test",
    0xE9: "E9 Valve-only (reference)",
    0xEA: "E10 bridge start-up test",
    0xEB: "Fix v3",
    0xEC: "E12 panel probe test",
    0xED: "E13 panel probe test",
    0xEE: "E14 upscaler test (broken: use E15)",
    0xEF: "E15 upscaler test",
    0xF0: "E16 DSC test (drops the link)",
    0xF1: "E17 DSC test",
    0xF2: "E18 DSC test",
    0xF3: "E19 DSC test",
    0xF4: "E20 DSC test",
    0xF5: "E21 DSC test",
    0xF6: "E22 DSC timing test",
    0xF7: "E23 panel read test (broken)",
    0xF8: "Fix v3.1",
    0xF9: "Fix v3.2",
    0xFA: "E26: Fix v3.2 with dimming off",
    0xFB: "E27 DSC options test",
    0xFC: "Fix v3.3",
}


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
    return BUILDS.get(build, "unknown build")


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
