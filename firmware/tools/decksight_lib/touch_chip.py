"""Talk to the touchscreen's FocalTech chip through its HID vendor channel
(report 6), for the 90 Hz touch band (firmware/TOUCH-TIMING-RESULTS.md).

  sudo python3 firmware/tools/decksight.py touch-chip read             # read-only: ID, firmware, modes
  sudo python3 firmware/tools/decksight.py touch-chip noise-mode on    # charger/noise mode (0x8B = 1)
  sudo python3 firmware/tools/decksight.py touch-chip noise-mode off   # back to 0x8B = 0
  sudo python3 firmware/tools/decksight.py touch-chip report-rate 0x0A # scan rate (0x88): 0x0A, 0x0C or 0x0E

Protocol from fwupd's focal-touch plugin (plugins/focal-touch): 64-byte
packets 06 FF FF len cmd ..., checksum = XOR of bytes 1..len-1, plus 1, at
byte len. ReadRegister = 0x50, WriteRegister = 0x51. fwupd uses feature
reports; this module's descriptor declares report 6 as output + input, so
that is tried first, feature reports second.

Only register reads, and the writes below, are ever sent: nothing that
enters upgrade mode, erases or touches the flash. Register meanings are from
FocalTech's Linux driver (AYN's focaltech_common.h) and may differ in this
module's firmware. A write is volatile: the chip's reset (a full shutdown,
or a system sleep) restores it.
"""
import argparse
import fcntl
import glob
import os
import select
import sys
import time

HID_ID = "0018:2808:1015"
REPORT_ID, REPORT_SIZE = 0x06, 64
READ_REGISTER, WRITE_REGISTER = 0x50, 0x51
# register: name (FocalTech's Linux driver; fwupd for the IDs and version)
REGISTERS = {
    0x9F: "chip ID 2 (fwupd VerifyId1)",
    0xA3: "chip ID 1 (fwupd VerifyId2)",
    0xA6: "firmware version 1",
    0xAD: "firmware version 2",
    0xA8: "vendor ID",
    0x00: "work mode (0x00 work, 0x40 factory)",
    0x88: "report rate setting",
    0x8B: "charger/noise mode (0 off, 1 on)",
    0x8D: "ESD check",
    0xC0: "glove mode",
}
NOISE_MODE = 0x8B
REPORT_RATE = 0x88                   # FocalTech's FTS_REG_POINT_RATE, in 10/s units; this chip: 0x0C
RATES = (0x0A, 0x0C, 0x0E)           # about 100, 120 (default), 140 reports/s
WRITABLE = {NOISE_MODE: (0, 1), REPORT_RATE: RATES}   # the only writes this tool sends


class ChipError(Exception):
    pass


def checksum(packet, length):
    value = 0
    for b in packet[1:length]:
        value ^= b
    return (value + 1) & 0xFF


def request(cmd, *data):
    body = bytes([REPORT_ID, 0xFF, 0xFF, 0, cmd, *data])
    packet = bytearray(body.ljust(REPORT_SIZE, b"\0"))
    packet[3] = len(body) + 0          # fwupd: len = the struct's size, checksum right after it
    packet[len(body)] = checksum(packet, len(body))
    return bytes(packet)


def parse(reply, cmd, register=None):
    """The value byte of a reply to cmd (None for a write's ack), or ChipError."""
    if len(reply) < 6 or reply[0] != REPORT_ID or reply[4] != cmd:
        raise ChipError("not a reply to this command")
    length = reply[3]
    if not 5 <= length < len(reply) or reply[length] != checksum(reply, length):
        raise ChipError(f"bad checksum in {reply[:max(8, length + 1)].hex(' ')}")
    if cmd == READ_REGISTER:
        if reply[5] != register or length < 7:
            raise ChipError(f"reply for register {reply[5]:#04x}, not {register:#04x}")
        return reply[6]
    return None


def _ioc(direction, number, size):
    return direction << 30 | size << 16 | ord("H") << 8 | number


def find_hidraw():
    for path in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        if HID_ID in os.path.realpath(os.path.join(path, "device")):
            return "/dev/" + os.path.basename(path)
    raise ChipError(f"no hidraw device for {HID_ID}")


class Chip:
    def __init__(self, path=None):
        self.path = path or find_hidraw()
        self.fd = os.open(self.path, os.O_RDWR | os.O_NONBLOCK)
        self.method = None

    def close(self):
        os.close(self.fd)

    def _drain(self):
        while select.select([self.fd], [], [], 0)[0]:
            try:
                os.read(self.fd, 4096)
            except BlockingIOError:
                break

    def _via_output(self, packet, cmd, register, timeout=0.3):
        self._drain()
        os.write(self.fd, packet)
        end = time.time() + timeout
        while time.time() < end:
            if not select.select([self.fd], [], [], max(0, end - time.time()))[0]:
                break
            try:
                data = os.read(self.fd, 4096)
            except BlockingIOError:
                continue
            if data[:1] == bytes([REPORT_ID]):     # touch reports (ID 1/7) are skipped
                try:
                    return parse(data.ljust(REPORT_SIZE, b"\0"), cmd, register)
                except ChipError:
                    continue
        raise ChipError("no reply on report 6 (output/input)")

    def _via_feature(self, packet, cmd, register):
        buf = bytearray(packet)
        fcntl.ioctl(self.fd, _ioc(3, 0x06, len(buf)), buf)        # HIDIOCSFEATURE
        for _ in range(5):
            time.sleep(0.002)
            reply = bytearray([REPORT_ID]).ljust(REPORT_SIZE, b"\0")
            fcntl.ioctl(self.fd, _ioc(3, 0x07, len(reply)), reply)    # HIDIOCGFEATURE
            try:
                return parse(bytes(reply), cmd, register)
            except ChipError:
                continue
        raise ChipError("no reply as a feature report")

    def transact(self, cmd, register, *data):
        packet = request(cmd, register, *data)
        methods = [self.method] if self.method else ["output", "feature"]
        errors = []
        for method in methods:
            try:
                value = (self._via_output if method == "output" else self._via_feature)(packet, cmd, register)
                self.method = method
                return value
            except (ChipError, OSError) as error:
                errors.append(f"{method}: {error}")
        raise ChipError("; ".join(errors))

    def read(self, register):
        return self.transact(READ_REGISTER, register)

    def write(self, register, value):
        if value not in WRITABLE.get(register, ()):
            raise ChipError(f"refusing to write {value:#04x} to {register:#04x}")
        self.transact(WRITE_REGISTER, register, value)


def cmd_read(chip, args):
    print(f"touch chip at {chip.path}")
    for register, name in REGISTERS.items():
        try:
            value = chip.read(register)
            print(f"  {register:#04x}  {value:#04x}  {name}")
        except ChipError as error:
            print(f"  {register:#04x}  --    {name}: {error}")
            if chip.method is None:
                print("No reply at all: this module doesn't answer FocalTech's HID vendor commands.")
                return 1
    print(f"(answered as {chip.method} reports)")
    return 0


def cmd_noise_mode(chip, args):
    value = 1 if args.state == "on" else 0
    before = chip.read(NOISE_MODE)
    chip.write(NOISE_MODE, value)
    after = chip.read(NOISE_MODE)
    print(f"0x8B charger/noise mode: {before:#04x} -> {after:#04x}")
    if after != value:
        print("It didn't stick: this firmware may not have the mode, or resets it.")
        return 1
    print("Now run: sudo python3 firmware/tools/decksight.py test touch-timing")
    print("It lasts until the touch chip resets (full shutdown or system sleep).")
    return 0


def cmd_report_rate(chip, args):
    value = int(args.value, 0)
    before = chip.read(REPORT_RATE)
    chip.write(REPORT_RATE, value)
    after = chip.read(REPORT_RATE)
    print(f"0x88 report rate: {before:#04x} -> {after:#04x}")
    if after != value:
        print("It didn't stick: this firmware may ignore it, or resets it.")
        return 1
    print("Now run: sudo python3 firmware/tools/decksight.py test touch-timing")
    print("(the 'rate X/s' lines show whether the scan rate really changed)")
    print("It lasts until the touch chip resets (full shutdown or system sleep); "
          "'report-rate 0x0C' puts the default back.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="decksight.py touch-chip", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("read", help="read-only: chip ID, firmware version and mode registers")
    noise = sub.add_parser("noise-mode", help="set 0x8B (charger/noise mode); volatile")
    noise.add_argument("state", choices=("on", "off"))
    rate = sub.add_parser("report-rate", help="set 0x88 (scan/report rate, 10/s units); volatile")
    rate.add_argument("value", choices=[f"{r:#04x}" for r in RATES] + [f"0x{r:02X}" for r in RATES])
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        sys.exit("run as root: sudo python3 " + " ".join(sys.argv))
    try:
        chip = Chip()
    except (ChipError, OSError) as error:
        sys.exit(f"error: {error}")
    try:
        return {"read": cmd_read, "noise-mode": cmd_noise_mode, "report-rate": cmd_report_rate}[args.command](chip, args)
    except ChipError as error:
        sys.exit(f"error: {error}")
    finally:
        chip.close()
