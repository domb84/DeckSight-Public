#!/usr/bin/env python3
"""A small two-pass 8051 assembler for bridge (OCM) and EC patches.

Covers the instruction forms those patches need, not the whole ISA. Unknown
forms raise. Syntax follows Rizin's disassembly, so listings can be compared:

    loop:   mov   dptr, #0xc034
            movx  a, @dptr
            jnb   acc.7, loop
            lcall 0x2af3
            db    0x01, 0x02
            dw    0x1234          ; big-endian, as 8051 code tables are
            fill  16, 0xff        ; 16 bytes of 0xff

Numbers: 0x.., decimal, or 'c'; label +/- number; high(x) / low(x).
Labels end with ':'. Comments start with ';'.
Bit operands: acc.7, b.3, psw.7, 0x20.0 .. 0x2f.7, or a plain bit address.
"""

import re

SFR = {
    "acc": 0xE0, "a_sfr": 0xE0, "b": 0xF0, "psw": 0xD0, "sp": 0x81, "dpl": 0x82, "dph": 0x83,
    "p0": 0x80, "p1": 0x90, "p2": 0xA0, "p3": 0xB0, "ie": 0xA8, "ip": 0xB8, "tcon": 0x88,
    "tmod": 0x89, "tl0": 0x8A, "tl1": 0x8B, "th0": 0x8C, "th1": 0x8D, "scon": 0x98, "sbuf": 0x99,
}
BIT_BASES = {"acc": 0xE0, "b": 0xF0, "psw": 0xD0, "p0": 0x80, "p1": 0x90, "p2": 0xA0, "p3": 0xB0,
             "tcon": 0x88, "scon": 0x98, "ie": 0xA8, "ip": 0xB8}


class AsmError(Exception):
    pass


def _number(text):
    text = text.strip().lower()
    if re.fullmatch(r"'.'", text):
        return ord(text[1])
    if text.startswith("-"):
        return -_number(text[1:])
    return int(text, 0)


class Assembler:
    def __init__(self, origin, symbols=None):
        self.origin = origin
        self.symbols = dict(symbols or {})

    # --- operand classification -------------------------------------------------
    def _value(self, text, labels):
        text = text.strip()
        key = text.lower()
        if key in labels:
            return labels[key]
        if key in self.symbols:
            return self.symbols[key]
        m = re.fullmatch(r"(high|low)\((.+)\)", key)
        if m:
            value = self._value(m.group(2), labels)
            return (value >> 8) & 0xFF if m.group(1) == "high" else value & 0xFF
        m = re.fullmatch(r"(.+?)\s*([+-])\s*(.+)", text)
        if m and not re.fullmatch(r"-?(0x[0-9a-f]+|\d+)", key):
            left, sign, right = m.groups()
            a, b = self._value(left, labels), self._value(right, labels)
            return a + b if sign == "+" else a - b
        try:
            return _number(text)
        except ValueError:
            raise AsmError(f"unknown symbol {text!r}")

    def _kind(self, operand, labels):
        op = operand.strip()
        low = op.lower()
        if low == "a":
            return ("A", None)
        if low == "c":
            return ("C", None)
        if low == "dptr":
            return ("DPTR", None)
        if low == "ab":
            return ("AB", None)
        if low in ("@dptr",):
            return ("@DPTR", None)
        if low in ("@a+dptr",):
            return ("@A+DPTR", None)
        if low in ("@a+pc",):
            return ("@A+PC", None)
        if low.startswith("/"):
            kind, value = self._kind(op[1:], labels)
            if kind != "bit":
                raise AsmError(f"/ needs a bit operand: {op}")
            return ("/bit", value)
        m = re.fullmatch(r"r([0-7])", low)
        if m:
            return ("Rn", int(m.group(1)))
        m = re.fullmatch(r"@r([01])", low)
        if m:
            return ("@Ri", int(m.group(1)))
        if low.startswith("#"):
            return ("#", self._value(op[1:], labels))
        m = re.fullmatch(r"([a-z0-9_x]+)\.([0-7])", low)
        if m:
            base, bit = m.groups()
            if base in BIT_BASES:
                return ("bit", BIT_BASES[base] + int(bit))
            byte = self._value(base, labels)
            if 0x20 <= byte <= 0x2F:
                return ("bit", (byte - 0x20) * 8 + int(bit))
            if byte >= 0x80 and byte % 8 == 0:
                return ("bit", byte + int(bit))
            raise AsmError(f"not bit-addressable: {op}")
        if low in SFR:
            return ("dir", SFR[low])
        return ("dir", self._value(op, labels))      # direct address or code address

    # --- encoding -----------------------------------------------------------------
    @staticmethod
    def _rel(target, after):
        offset = target - after
        if not -128 <= offset <= 127:
            raise AsmError(f"relative jump out of range ({offset})")
        return offset & 0xFF

    def _encode(self, mnemonic, ops, pc, labels, final):
        k = [self._kind(o, labels) for o in ops]
        t = tuple(x[0] for x in k)
        v = [x[1] for x in k]

        def b8(x):
            if final and not -128 <= x <= 255:
                raise AsmError(f"byte out of range: {x}")
            return x & 0xFF

        def rel(target, length):
            return self._rel(target, pc + length) if final else 0

        def bit(x):
            if final and not 0 <= x <= 0xFF:
                raise AsmError(f"bit address out of range: {x}")
            return x & 0xFF

        m = mnemonic
        alu = {"add": 0x20, "addc": 0x30, "subb": 0x90, "orl": 0x40, "anl": 0x50, "xrl": 0x60}
        if m in ("nop",) and not ops:
            return [0x00]
        if m == "ret" and not ops:
            return [0x22]
        if m == "reti" and not ops:
            return [0x32]
        if m in ("ljmp", "lcall") and t == ("dir",):
            return [0x02 if m == "ljmp" else 0x12, (v[0] >> 8) & 0xFF, v[0] & 0xFF]
        if m in ("ajmp", "acall") and t == ("dir",):
            if final and (v[0] & 0xF800) != ((pc + 2) & 0xF800):
                raise AsmError("ajmp/acall target outside the 2 KB page")
            base = 0x01 if m == "ajmp" else 0x11
            return [base | ((v[0] >> 3) & 0xE0), v[0] & 0xFF]
        if m == "sjmp" and t == ("dir",):
            return [0x80, rel(v[0], 2)]
        if m in ("jz", "jnz", "jc", "jnc") and t == ("dir",):
            return [{"jz": 0x60, "jnz": 0x70, "jc": 0x40, "jnc": 0x50}[m], rel(v[0], 2)]
        if m in ("jb", "jnb", "jbc") and t == ("bit", "dir"):
            return [{"jb": 0x20, "jnb": 0x30, "jbc": 0x10}[m], bit(v[0]), rel(v[1], 3)]
        if m == "cjne":
            if t == ("A", "#", "dir"):
                return [0xB4, b8(v[1]), rel(v[2], 3)]
            if t == ("A", "dir", "dir"):
                return [0xB5, b8(v[1]), rel(v[2], 3)]
            if t == ("Rn", "#", "dir"):
                return [0xB8 + v[0], b8(v[1]), rel(v[2], 3)]
            if t == ("@Ri", "#", "dir"):
                return [0xB6 + v[0], b8(v[1]), rel(v[2], 3)]
        if m == "djnz":
            if t == ("Rn", "dir"):
                return [0xD8 + v[0], rel(v[1], 2)]
            if t == ("dir", "dir"):
                return [0xD5, b8(v[0]), rel(v[1], 3)]
        if m == "mov":
            if t == ("A", "#"):
                return [0x74, b8(v[1])]
            if t == ("A", "Rn"):
                return [0xE8 + v[1]]
            if t == ("A", "dir"):
                return [0xE5, b8(v[1])]
            if t == ("A", "@Ri"):
                return [0xE6 + v[1]]
            if t == ("Rn", "A"):
                return [0xF8 + v[0]]
            if t == ("Rn", "#"):
                return [0x78 + v[0], b8(v[1])]
            if t == ("Rn", "dir"):
                return [0xA8 + v[0], b8(v[1])]
            if t == ("dir", "A"):
                return [0xF5, b8(v[0])]
            if t == ("dir", "#"):
                return [0x75, b8(v[0]), b8(v[1])]
            if t == ("dir", "Rn"):
                return [0x88 + v[1], b8(v[0])]
            if t == ("dir", "dir"):
                return [0x85, b8(v[1]), b8(v[0])]        # mov dest, src -> 85 src dest
            if t == ("dir", "@Ri"):
                return [0x86 + v[1], b8(v[0])]
            if t == ("@Ri", "A"):
                return [0xF6 + v[0]]
            if t == ("@Ri", "#"):
                return [0x76 + v[0], b8(v[1])]
            if t == ("@Ri", "dir"):
                return [0xA6 + v[0], b8(v[1])]
            if t == ("DPTR", "#"):
                return [0x90, (v[1] >> 8) & 0xFF, v[1] & 0xFF]
            if t == ("C", "bit"):
                return [0xA2, bit(v[1])]
            if t == ("bit", "C"):
                return [0x92, bit(v[0])]
        if m == "movx":
            if t == ("A", "@DPTR"):
                return [0xE0]
            if t == ("@DPTR", "A"):
                return [0xF0]
            if t == ("A", "@Ri"):
                return [0xE2 + v[1]]
            if t == ("@Ri", "A"):
                return [0xF2 + v[0]]
        if m == "movc" and t == ("A", "@A+DPTR"):
            return [0x93]
        if m == "movc" and t == ("A", "@A+PC"):
            return [0x83]
        if m == "jmp" and t == ("@A+DPTR",):
            return [0x73]
        if m in ("anl", "orl") and t == ("C", "bit"):
            return [0x82 if m == "anl" else 0x72, bit(v[1])]
        if m in ("anl", "orl") and t == ("C", "/bit"):
            return [0xB0 if m == "anl" else 0xA0, bit(v[1])]
        if m == "xchd" and t == ("A", "@Ri"):
            return [0xD6 + v[1]]
        if m in ("inc", "dec"):
            base = 0x00 if m == "inc" else 0x10
            if t == ("A",):
                return [base + 0x04]
            if t == ("Rn",):
                return [base + 0x08 + v[0]]
            if t == ("dir",):
                return [base + 0x05, b8(v[0])]
            if t == ("@Ri",):
                return [base + 0x06 + v[0]]
            if m == "inc" and t == ("DPTR",):
                return [0xA3]
        if m in alu:
            base = alu[m]
            if t == ("A", "#"):
                return [base + 0x04, b8(v[1])]
            if t == ("A", "dir"):
                return [base + 0x05, b8(v[1])]
            if t == ("A", "@Ri"):
                return [base + 0x06 + v[1]]
            if t == ("A", "Rn"):
                return [base + 0x08 + v[1]]
            if m in ("orl", "anl", "xrl"):
                if t == ("dir", "A"):
                    return [base + 0x02, b8(v[0])]
                if t == ("dir", "#"):
                    return [base + 0x03, b8(v[0]), b8(v[1])]
        if m in ("clr", "setb", "cpl"):
            if t == ("A",) and m in ("clr", "cpl"):
                return [0xE4 if m == "clr" else 0xF4]
            if t == ("C",):
                return [{"clr": 0xC3, "setb": 0xD3, "cpl": 0xB3}[m]]
            if t == ("bit",):
                return [{"clr": 0xC2, "setb": 0xD2, "cpl": 0xB2}[m], bit(v[0])]
        if t == ("A",) and m in ("swap", "rl", "rr", "rlc", "rrc", "da"):
            return [{"swap": 0xC4, "rl": 0x23, "rr": 0x03, "rlc": 0x33, "rrc": 0x13, "da": 0xD4}[m]]
        if m in ("push", "pop") and t == ("dir",):
            return [0xC0 if m == "push" else 0xD0, b8(v[0])]
        if m == "xch":
            if t == ("A", "Rn"):
                return [0xC8 + v[1]]
            if t == ("A", "dir"):
                return [0xC5, b8(v[1])]
            if t == ("A", "@Ri"):
                return [0xC6 + v[1]]
        if m in ("mul", "div") and t == ("AB",):
            return [0xA4 if m == "mul" else 0x84]
        raise AsmError(f"unsupported instruction: {mnemonic} {', '.join(ops)}")

    # --- driver ---------------------------------------------------------------------
    @staticmethod
    def _split_operands(text):
        out, depth, cur = [], 0, ""
        for ch in text:
            if ch == "," and depth == 0:
                out.append(cur.strip())
                cur = ""
            else:
                cur += ch
        if cur.strip():
            out.append(cur.strip())
        return out

    def _lines(self, source):
        for number, raw in enumerate(source.splitlines(), 1):
            line = raw.split(";", 1)[0].strip()
            if not line:
                continue
            labels = []
            while True:
                m = re.match(r"([A-Za-z_.][\w.]*):\s*(.*)$", line)
                if not m:
                    break
                labels.append(m.group(1).lower())
                line = m.group(2).strip()
            mnemonic, _, rest = line.partition(" ")
            yield number, raw, labels, mnemonic.lower(), self._split_operands(rest) if mnemonic else []

    def _size(self, mnemonic, ops, pc, labels, final):
        if mnemonic == "fill":                                   # fill count, value
            count = self._value(ops[0], labels)
            value = self._value(ops[1], labels) if len(ops) > 1 else 0xFF
            return [value & 0xFF] * count
        if mnemonic == "db":
            return [self._value(o, labels) & 0xFF for o in ops] if final else [0] * len(ops)
        if mnemonic == "dw":
            out = []
            for o in ops:
                value = self._value(o, labels) if final else 0
                out += [(value >> 8) & 0xFF, value & 0xFF]
            return out
        return self._encode(mnemonic, ops, pc, labels, final)

    def assemble(self, source):
        """Return (bytes, labels). Labels are absolute addresses."""
        labels = {}
        for final in (False, True):
            pc, out = self.origin, bytearray()
            for number, raw, line_labels, mnemonic, ops in self._lines(source):
                for label in line_labels:
                    if not final:
                        if label in labels:
                            raise AsmError(f"line {number}: duplicate label {label}")
                        labels[label] = pc
                if not mnemonic:
                    continue
                try:
                    code = self._size(mnemonic, ops, pc, labels if final else _Pass1(labels), final)
                except AsmError as error:
                    raise AsmError(f"line {number}: {error}  [{raw.strip()}]") from None
                out += bytes(code)
                pc += len(code)
        return bytes(out), labels

class _Pass1(dict):
    """Pass-1 label table: labels not yet defined resolve to 0 so that sizes
    can be computed (all instruction sizes here are independent of values)."""

    def __init__(self, known):
        super().__init__(known)

    def __contains__(self, key):
        if dict.__contains__(self, key):
            return True
        return isinstance(key, str) and re.fullmatch(r"[a-z_][\w.]*", key) is not None \
            and key not in SFR and key not in BIT_BASES and key not in ("a", "c", "dptr", "ab")

    def __getitem__(self, key):
        return dict.get(self, key, 0)


def assemble(source, origin, symbols=None):
    return Assembler(origin, symbols).assemble(source)
