#!/usr/bin/env python3
"""Table-driven 8051 disassembler whose output asm8051.py assembles back to
the same bytes.

decode(code, pc) -> Insn(pc, size, mnemonic, operands, flow, targets)

  flow: "next" (falls through), "jump" (no fall-through), "branch"
        (conditional: target and fall-through), "call" (target, then
        falls through), "return", "indirect" (jmp @a+dptr), "bad"
        (undefined opcode 0xA5)
  targets: code addresses the instruction can transfer to

Operands are printed with numbers, never SFR names, so there is no
ambiguity: direct "0x35", immediate "#0x35", bit "0x24.3" / "0xe0.7"
(always byte.bit, which asm8051 parses back to the same bit address).
"""

from dataclasses import dataclass, field


@dataclass
class Insn:
    pc: int
    size: int
    mnemonic: str
    operands: list
    flow: str = "next"
    targets: list = field(default_factory=list)
    raw: bytes = b""

    def text(self, label_for=None):
        """Assembly text. label_for(address) may return a label to use for
        code-address operands (marked internally as ('addr', value))."""
        ops = []
        for op in self.operands:
            if isinstance(op, tuple) and op[0] == "addr":
                name = label_for(op[1]) if label_for else None
                ops.append(name or f"{op[1]:#06x}")
            else:
                ops.append(op)
        return f"{self.mnemonic:6}{', '.join(ops)}" if ops else self.mnemonic


def _bit(b):
    if b < 0x80:
        return f"{0x20 + b // 8:#04x}.{b % 8}"
    return f"{b & 0xF8:#04x}.{b & 7}"


def _d(b):
    return f"{b:#04x}"


def _i(b):
    return f"#{b:#04x}"


def _rel(pc, size, offset):
    return (pc + size + (offset - 256 if offset > 127 else offset)) & 0xFFFF


def decode(code, pc):
    """Decode one instruction at pc. Reads past the end as 0xFF."""
    def byte(k):
        return code[pc + k] if pc + k < len(code) else 0xFF

    op = byte(0)
    lo = op & 0x0F
    hi = op >> 4

    def insn(size, mnemonic, operands=(), flow="next", targets=()):
        return Insn(pc, size, mnemonic, list(operands), flow, list(targets),
                    bytes(byte(k) for k in range(size)))

    # ajmp / acall (any high nibble, low 5 bits 0x01 / 0x11)
    if op & 0x1F in (0x01, 0x11):
        target = ((pc + 2) & 0xF800) | ((op >> 5) << 8) | byte(1)
        if op & 0x10:
            return insn(2, "acall", [("addr", target)], "call", [target])
        return insn(2, "ajmp", [("addr", target)], "jump", [target])

    # register / indirect columns (low nibble 6..F) for the regular ALU rows
    if lo >= 6:
        reg = f"@r{lo - 6}" if lo < 8 else f"r{lo - 8}"
        table = {
            0x0: ("inc", [reg]), 0x1: ("dec", [reg]),
            0x2: ("add", ["a", reg]), 0x3: ("addc", ["a", reg]),
            0x4: ("orl", ["a", reg]), 0x5: ("anl", ["a", reg]),
            0x6: ("xrl", ["a", reg]), 0x9: ("subb", ["a", reg]),
            0xC: ("xch", ["a", reg]), 0xE: ("mov", ["a", reg]),
            0xF: ("mov", [reg, "a"]),
        }
        if hi in table:
            m, ops = table[hi]
            return insn(1, m, ops)
        if hi == 0x7:
            return insn(2, "mov", [reg, _i(byte(1))])
        if hi == 0x8:
            return insn(2, "mov", [_d(byte(1)), reg])
        if hi == 0xA:
            return insn(2, "mov", [reg, _d(byte(1))])
        if hi == 0xB:
            t = _rel(pc, 3, byte(2))
            return insn(3, "cjne", [reg, _i(byte(1)), ("addr", t)], "branch", [t])
        if hi == 0xD:
            if lo < 8:
                return insn(1, "xchd", ["a", reg])
            t = _rel(pc, 2, byte(1))
            return insn(2, "djnz", [reg, ("addr", t)], "branch", [t])

    if op == 0x00:
        return insn(1, "nop")
    if op == 0x02:
        t = byte(1) << 8 | byte(2)
        return insn(3, "ljmp", [("addr", t)], "jump", [t])
    if op == 0x12:
        t = byte(1) << 8 | byte(2)
        return insn(3, "lcall", [("addr", t)], "call", [t])
    if op in (0x03, 0x13, 0x23, 0x33):
        return insn(1, {0x03: "rr", 0x13: "rrc", 0x23: "rl", 0x33: "rlc"}[op], ["a"])
    if op == 0x04:
        return insn(1, "inc", ["a"])
    if op == 0x05:
        return insn(2, "inc", [_d(byte(1))])
    if op == 0x14:
        return insn(1, "dec", ["a"])
    if op == 0x15:
        return insn(2, "dec", [_d(byte(1))])
    if op in (0x10, 0x20, 0x30):
        t = _rel(pc, 3, byte(2))
        m = {0x10: "jbc", 0x20: "jb", 0x30: "jnb"}[op]
        return insn(3, m, [_bit(byte(1)), ("addr", t)], "branch", [t])
    if op == 0x22:
        return insn(1, "ret", flow="return")
    if op == 0x32:
        return insn(1, "reti", flow="return")
    alu = {0x2: "add", 0x3: "addc", 0x4: "orl", 0x5: "anl", 0x6: "xrl", 0x9: "subb"}
    if hi in alu and lo in (4, 5):
        if lo == 4:
            return insn(2, alu[hi], ["a", _i(byte(1))])
        return insn(2, alu[hi], ["a", _d(byte(1))])
    if hi in (0x4, 0x5, 0x6) and lo in (2, 3):
        if lo == 2:
            return insn(2, alu[hi], [_d(byte(1)), "a"])
        return insn(3, alu[hi], [_d(byte(1)), _i(byte(2))])
    if op in (0x40, 0x50, 0x60, 0x70, 0x80):
        t = _rel(pc, 2, byte(1))
        m = {0x40: "jc", 0x50: "jnc", 0x60: "jz", 0x70: "jnz", 0x80: "sjmp"}[op]
        return insn(2, m, [("addr", t)], "jump" if op == 0x80 else "branch", [t])
    if op == 0x72:
        return insn(2, "orl", ["c", _bit(byte(1))])
    if op == 0x73:
        return insn(1, "jmp", ["@a+dptr"], "indirect")
    if op == 0x74:
        return insn(2, "mov", ["a", _i(byte(1))])
    if op == 0x75:
        return insn(3, "mov", [_d(byte(1)), _i(byte(2))])
    if op == 0x82:
        return insn(2, "anl", ["c", _bit(byte(1))])
    if op == 0x83:
        return insn(1, "movc", ["a", "@a+pc"])
    if op == 0x84:
        return insn(1, "div", ["ab"])
    if op == 0x85:
        return insn(3, "mov", [_d(byte(2)), _d(byte(1))])      # 85 src dst
    if op == 0x90:
        return insn(3, "mov", ["dptr", f"#{byte(1) << 8 | byte(2):#06x}"])
    if op == 0x92:
        return insn(2, "mov", [_bit(byte(1)), "c"])
    if op == 0x93:
        return insn(1, "movc", ["a", "@a+dptr"])
    if op == 0xA0:
        return insn(2, "orl", ["c", "/" + _bit(byte(1))])
    if op == 0xA2:
        return insn(2, "mov", ["c", _bit(byte(1))])
    if op == 0xA3:
        return insn(1, "inc", ["dptr"])
    if op == 0xA4:
        return insn(1, "mul", ["ab"])
    if op == 0xA5:
        return insn(1, "db", [_d(op)], "bad")
    if op == 0xB0:
        return insn(2, "anl", ["c", "/" + _bit(byte(1))])
    if op == 0xB2:
        return insn(2, "cpl", [_bit(byte(1))])
    if op == 0xB3:
        return insn(1, "cpl", ["c"])
    if op == 0xB4:
        t = _rel(pc, 3, byte(2))
        return insn(3, "cjne", ["a", _i(byte(1)), ("addr", t)], "branch", [t])
    if op == 0xB5:
        t = _rel(pc, 3, byte(2))
        return insn(3, "cjne", ["a", _d(byte(1)), ("addr", t)], "branch", [t])
    if op == 0xC0:
        return insn(2, "push", [_d(byte(1))])
    if op == 0xC2:
        return insn(2, "clr", [_bit(byte(1))])
    if op == 0xC3:
        return insn(1, "clr", ["c"])
    if op == 0xC4:
        return insn(1, "swap", ["a"])
    if op == 0xC5:
        return insn(2, "xch", ["a", _d(byte(1))])
    if op == 0xD0:
        return insn(2, "pop", [_d(byte(1))])
    if op == 0xD2:
        return insn(2, "setb", [_bit(byte(1))])
    if op == 0xD3:
        return insn(1, "setb", ["c"])
    if op == 0xD4:
        return insn(1, "da", ["a"])
    if op == 0xD5:
        t = _rel(pc, 3, byte(2))
        return insn(3, "djnz", [_d(byte(1)), ("addr", t)], "branch", [t])
    if op == 0xE0:
        return insn(1, "movx", ["a", "@dptr"])
    if op in (0xE2, 0xE3):
        return insn(1, "movx", ["a", f"@r{op - 0xE2}"])
    if op == 0xE4:
        return insn(1, "clr", ["a"])
    if op == 0xE5:
        return insn(2, "mov", ["a", _d(byte(1))])
    if op == 0xF0:
        return insn(1, "movx", ["@dptr", "a"])
    if op in (0xF2, 0xF3):
        return insn(1, "movx", [f"@r{op - 0xF2}", "a"])
    if op == 0xF4:
        return insn(1, "cpl", ["a"])
    if op == 0xF5:
        return insn(2, "mov", [_d(byte(1)), "a"])
    raise AssertionError(f"unhandled opcode {op:#04x}")
