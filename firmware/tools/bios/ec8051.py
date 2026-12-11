"""Small 8051 emulator for running DeckSight EC routines offline.

It executes the real EC machine code from a BIOS image against simulated
memory. It has no timers, interrupts, bank switching or GPIO hardware: it maps
the common 32 KB plus one 32 KB bank, and calls single routines to completion.
Hardware access is replaced by Python hooks on routine entry points, so it
can check firmware logic but not timing or how the bridge behaves.
"""

ACC, B, PSW, SP, DPL, DPH = 0xE0, 0xF0, 0xD0, 0x81, 0x82, 0x83
RETURN_SENTINEL = 0xFFF0


class Cpu:
    def __init__(self, code: bytes, on_instruction=None):
        if len(code) != 0x10000:
            raise ValueError("code must be a flat 64 KB view (common + one bank)")
        self.code = code
        self.iram = bytearray(256)
        self.sfr = bytearray(256)      # indexed by direct address, 0x80 and up
        self.xdata = bytearray(0x10000)
        self.hooks = {}                # address -> function(cpu), then RET
        self.on_instruction = on_instruction
        self.sfr[SP] = 0x60
        self.pc = 0

    # -- storage ------------------------------------------------------------
    def direct(self, a):
        if a == PSW:
            parity = bin(self.sfr[ACC]).count("1") & 1
            return (self.sfr[PSW] & 0xFE) | parity
        return self.iram[a] if a < 0x80 else self.sfr[a]

    def set_direct(self, a, v):
        (self.iram if a < 0x80 else self.sfr)[a] = v & 0xFF

    def reg(self, n):
        return self.iram[(self.sfr[PSW] & 0x18) + n]

    def set_reg(self, n, v):
        self.iram[(self.sfr[PSW] & 0x18) + n] = v & 0xFF

    @property
    def a(self):
        return self.sfr[ACC]

    @a.setter
    def a(self, v):
        self.sfr[ACC] = v & 0xFF

    @property
    def dptr(self):
        return self.sfr[DPH] << 8 | self.sfr[DPL]

    @dptr.setter
    def dptr(self, v):
        self.sfr[DPH], self.sfr[DPL] = v >> 8 & 0xFF, v & 0xFF

    @property
    def cy(self):
        return self.sfr[PSW] >> 7

    @cy.setter
    def cy(self, v):
        self.sfr[PSW] = (self.sfr[PSW] & 0x7F) | (0x80 if v else 0)

    @staticmethod
    def _bit(n):
        return (0x20 + (n >> 3), n & 7) if n < 0x80 else (n & 0xF8, n & 7)

    def bit(self, n):
        address, index = self._bit(n)
        return self.direct(address) >> index & 1

    def set_bit(self, n, v):
        address, index = self._bit(n)
        value = self.direct(address) & ~(1 << index)
        self.set_direct(address, value | (1 << index if v else 0))

    def push(self, v):
        self.sfr[SP] = self.sfr[SP] + 1 & 0xFF
        self.iram[self.sfr[SP]] = v & 0xFF

    def pop(self):
        v = self.iram[self.sfr[SP]]
        self.sfr[SP] = self.sfr[SP] - 1 & 0xFF
        return v

    def ret(self):
        high = self.pop()
        self.pc = high << 8 | self.pop()

    def _call(self, target):
        self.push(self.pc & 0xFF)
        self.push(self.pc >> 8)
        self.pc = target

    def _fetch(self):
        v = self.code[self.pc]
        self.pc = self.pc + 1 & 0xFFFF
        return v

    def _jump_if(self, condition):
        offset = self._fetch()
        if condition:
            self.pc = self.pc + (offset - 256 if offset > 127 else offset) & 0xFFFF

    # Operand selected by the low nibble: 5 direct, 6-7 @Ri, 8-F Rn.
    def _operand(self, low):
        if low == 5:
            address = self._fetch()
            return (lambda: self.direct(address)), (lambda v: self.set_direct(address, v))
        if low in (6, 7):
            pointer = self.reg(low & 1)
            return (lambda: self.iram[pointer]), (lambda v: self.iram.__setitem__(pointer, v & 0xFF))
        return (lambda: self.reg(low - 8)), (lambda v: self.set_reg(low - 8, v))

    def _add(self, v, carry):
        total = self.a + v + carry
        ac = (self.a & 15) + (v & 15) + carry > 15
        ov = (~(self.a ^ v) & (self.a ^ total)) >> 7 & 1
        self.sfr[PSW] = (self.sfr[PSW] & 0x3B) | (total > 255) << 7 | ac << 6 | ov << 2
        self.a = total

    def _subb(self, v):
        carry, a = self.cy, self.a
        total = a - v - carry
        ac = (a & 15) - (v & 15) - carry < 0
        ov = ((a ^ v) & (a ^ total)) >> 7 & 1
        self.sfr[PSW] = (self.sfr[PSW] & 0x3B) | (total < 0) << 7 | ac << 6 | ov << 2
        self.a = total

    # -- execution ----------------------------------------------------------
    def call(self, address, limit=200_000):
        """Call one routine and run until it returns. Returns the step count."""
        stack = self.sfr[SP]
        self.pc = RETURN_SENTINEL
        self._call(address)
        for step in range(limit):
            if self.pc == RETURN_SENTINEL and self.sfr[SP] == stack:
                return step
            if self.pc in self.hooks:
                self.hooks[self.pc](self)
                self.ret()
                continue
            if self.on_instruction:
                self.on_instruction(self)
            self.step()
        raise RuntimeError(f"routine 0x{address:04x} did not return (pc 0x{self.pc:04x})")

    def step(self):
        start = self.pc
        op = self._fetch()
        low, high = op & 15, op >> 4
        if low == 1:                                   # AJMP / ACALL
            target_low = self._fetch()
            target = (self.pc & 0xF800) | (op >> 5) << 8 | target_low
            if op & 0x10:
                self._call(target)
            else:
                self.pc = target
            return
        if low >= 5 and not (high in (8, 0xA) and low == 5) and op != 0xB5 and op != 0xD5:
            if not (low == 5 and high in (0xB, 0xD)) and not (high == 0xD and low in (6, 7)):
                return self._regular(high, low)
        handler = self._SPECIAL.get(op)
        if handler is None:
            raise NotImplementedError(f"opcode 0x{op:02x} at 0x{start:04x}")
        handler(self)

    def _regular(self, high, low):
        if high in (0xA, 0xB) and low >= 6:
            if high == 0xA:                            # MOV operand, direct
                source = self._fetch()
                _, put = self._operand(low)
                return put(self.direct(source))
            get, _ = self._operand(low)                # CJNE operand, #imm
            value, immediate = get(), self._fetch()
            self.cy = value < immediate
            return self._jump_if(value != immediate)
        get, put = self._operand(low)
        if high == 0x0:
            put(get() + 1)
        elif high == 0x1:
            put(get() - 1)
        elif high == 0x2:
            self._add(get(), 0)
        elif high == 0x3:
            self._add(get(), self.cy)
        elif high == 0x4:
            self.a |= get()
        elif high == 0x5:
            self.a &= get()
        elif high == 0x6:
            self.a ^= get()
        elif high == 0x7:
            put(self._fetch())
        elif high == 0x8:                              # MOV direct, operand
            self.set_direct(self._fetch(), get())
        elif high == 0x9:
            self._subb(get())
        elif high == 0xC:
            old = get()
            put(self.a)
            self.a = old
        elif high == 0xD:                              # DJNZ Rn
            value = get() - 1 & 0xFF
            put(value)
            self._jump_if(value != 0)
        elif high == 0xE:
            self.a = get()
        elif high == 0xF:
            put(self.a)

    # -- instructions that do not fit the regular pattern -------------------
    def _ljmp(self):
        high = self._fetch()
        self.pc = high << 8 | self._fetch()

    def _lcall(self):
        high = self._fetch()
        self._call(high << 8 | self._fetch())

    def _mov_dptr(self):
        high = self._fetch()
        self.dptr = high << 8 | self._fetch()

    def _rlc(self):
        total = self.a << 1 | self.cy
        self.cy, self.a = total >> 8, total

    def _rrc(self):
        total = self.cy << 8 | self.a
        self.cy, self.a = total & 1, total >> 1

    def _mul(self):
        product = self.a * self.sfr[B]
        self.sfr[PSW] = (self.sfr[PSW] & 0x7B) | (product > 255) << 2
        self.a, self.sfr[B] = product, product >> 8

    def _div(self):
        divisor = self.sfr[B]
        self.sfr[PSW] = (self.sfr[PSW] & 0x7B) | (divisor == 0) << 2
        if divisor:
            self.a, self.sfr[B] = self.a // divisor, self.a % divisor

    def _logic_direct(self, function, immediate):
        address = self._fetch()
        value = self._fetch() if immediate else self.a
        self.set_direct(address, function(self.direct(address), value))

    def _mov_direct_direct(self):
        source = self._fetch()
        self.set_direct(self._fetch(), self.direct(source))

    def _cjne_a(self, direct):
        operand = self._fetch()
        value = self.direct(operand) if direct else operand
        self.cy = self.a < value
        self._jump_if(self.a != value)

    def _djnz_direct(self):
        address = self._fetch()
        value = self.direct(address) - 1 & 0xFF
        self.set_direct(address, value)
        self._jump_if(value != 0)

    def _jump_bit(self, wanted, clear=False):
        number = self._fetch()
        taken = self.bit(number) == wanted
        if taken and clear:
            self.set_bit(number, 0)
        self._jump_if(taken)

    def _xchd(self, n):
        pointer = self.reg(n)
        a, m = self.a, self.iram[pointer]
        self.a = (a & 0xF0) | (m & 15)
        self.iram[pointer] = (m & 0xF0) | (a & 15)

    def _bit_update(self, function):
        number = self._fetch()
        self.set_bit(number, function(self.bit(number)))

    def _carry_update(self, function):
        self.cy = function(self.cy, self.bit(self._fetch()))

    _SPECIAL = {
        0x00: lambda c: None,
        0x02: _ljmp, 0x12: _lcall, 0x22: ret, 0x32: ret,
        0x03: lambda c: setattr(c, "a", c.a >> 1 | c.a << 7),
        0x13: _rrc, 0x33: _rlc,
        0x23: lambda c: setattr(c, "a", c.a << 1 | c.a >> 7),
        0x04: lambda c: setattr(c, "a", c.a + 1),
        0x14: lambda c: setattr(c, "a", c.a - 1),
        0x24: lambda c: c._add(c._fetch(), 0),
        0x34: lambda c: c._add(c._fetch(), c.cy),
        0x44: lambda c: setattr(c, "a", c.a | c._fetch()),
        0x54: lambda c: setattr(c, "a", c.a & c._fetch()),
        0x64: lambda c: setattr(c, "a", c.a ^ c._fetch()),
        0x74: lambda c: setattr(c, "a", c._fetch()),
        0x94: lambda c: c._subb(c._fetch()),
        0x84: _div, 0xA4: _mul,
        0xC4: lambda c: setattr(c, "a", c.a >> 4 | c.a << 4),
        0xE4: lambda c: setattr(c, "a", 0),
        0xF4: lambda c: setattr(c, "a", ~c.a),
        0x10: lambda c: c._jump_bit(1, clear=True),
        0x20: lambda c: c._jump_bit(1),
        0x30: lambda c: c._jump_bit(0),
        0x40: lambda c: c._jump_if(c.cy),
        0x50: lambda c: c._jump_if(not c.cy),
        0x60: lambda c: c._jump_if(c.a == 0),
        0x70: lambda c: c._jump_if(c.a != 0),
        0x80: lambda c: c._jump_if(True),
        0x42: lambda c: c._logic_direct(lambda x, y: x | y, False),
        0x43: lambda c: c._logic_direct(lambda x, y: x | y, True),
        0x52: lambda c: c._logic_direct(lambda x, y: x & y, False),
        0x53: lambda c: c._logic_direct(lambda x, y: x & y, True),
        0x62: lambda c: c._logic_direct(lambda x, y: x ^ y, False),
        0x63: lambda c: c._logic_direct(lambda x, y: x ^ y, True),
        0x72: lambda c: c._carry_update(lambda x, y: x | y),
        0x82: lambda c: c._carry_update(lambda x, y: x & y),
        0xA0: lambda c: c._carry_update(lambda x, y: x | (1 - y)),
        0xB0: lambda c: c._carry_update(lambda x, y: x & (1 - y)),
        0xA2: lambda c: c._carry_update(lambda x, y: y),
        0x92: lambda c: c._bit_update(lambda old: c.cy),
        0xB2: lambda c: c._bit_update(lambda old: 1 - old),
        0xC2: lambda c: c._bit_update(lambda old: 0),
        0xD2: lambda c: c._bit_update(lambda old: 1),
        0xB3: lambda c: setattr(c, "cy", 1 - c.cy),
        0xC3: lambda c: setattr(c, "cy", 0),
        0xD3: lambda c: setattr(c, "cy", 1),
        0x73: lambda c: setattr(c, "pc", c.dptr + c.a & 0xFFFF),
        0x83: lambda c: setattr(c, "a", c.code[c.pc + c.a & 0xFFFF]),
        0x93: lambda c: setattr(c, "a", c.code[c.dptr + c.a & 0xFFFF]),
        0x90: _mov_dptr,
        0xA3: lambda c: setattr(c, "dptr", c.dptr + 1 & 0xFFFF),
        0x85: _mov_direct_direct,
        0xB4: lambda c: c._cjne_a(False),
        0xB5: lambda c: c._cjne_a(True),
        0xD5: _djnz_direct,
        0xD6: lambda c: c._xchd(0), 0xD7: lambda c: c._xchd(1),
        0xC0: lambda c: c.push(c.direct(c._fetch())),
        0xD0: lambda c: c.set_direct(c._fetch(), c.pop()),
        0xE0: lambda c: setattr(c, "a", c.xdata[c.dptr]),
        0xF0: lambda c: c.xdata.__setitem__(c.dptr, c.a),
        0xE2: lambda c: setattr(c, "a", c.xdata[c.direct(0xA0) << 8 | c.reg(0)]),
        0xE3: lambda c: setattr(c, "a", c.xdata[c.direct(0xA0) << 8 | c.reg(1)]),
        0xF2: lambda c: c.xdata.__setitem__(c.direct(0xA0) << 8 | c.reg(0), c.a),
        0xF3: lambda c: c.xdata.__setitem__(c.direct(0xA0) << 8 | c.reg(1), c.a),
    }
