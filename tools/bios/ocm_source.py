#!/usr/bin/env python3
"""Turn the stock ANX OCM firmware into assembly source that rebuilds it
byte for byte, and build images from such source.

  python3 tools/bios/ocm_source.py generate BASE OUT.asm   # labelled source + report
  python3 tools/bios/ocm_source.py build SRC.asm OUT.bin   # assemble (CRC kept as written)
  python3 tools/bios/ocm_source.py check BASE              # generate + build + compare

BASE is the stock v1.06.04 image (your own bridge backup or the BIOS copy).
The generated source is derived from Analogix's firmware, so like the image
it is generated locally and NOT committed; our names and comments live in
ocm_annotations.py, which is.

How the source is found: recursive traversal from the reset and interrupt
vectors, following jumps, calls and branches; Keil ?C?CCASE/?C?ICASE inline
switch tables and `jmp @a+dptr` tables of ljmp instructions are decoded
(tables as data, their targets as code). Bytes not proven to be code are
emitted as data, so the rebuild is exact regardless; the coverage report
says how much is code.
"""

import argparse
import hashlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import asm8051  # noqa: E402
import dis8051  # noqa: E402
import ocm_annotations as notes  # noqa: E402

STOCK_SHA256 = "ee18a7cee281ffc31587f989445ad49b16579b64a6519a5c625a39b293aba9cf"
IMAGE_SIZE = 0x8000
VECTORS = (0x0000, 0x0003, 0x000B, 0x0013, 0x001B, 0x0023, 0x002B, 0x0033)


class Analysis:
    def __init__(self, image):
        self.image = image
        self.insns = {}          # pc -> Insn
        self.owner = {}          # byte address -> instruction start
        self.data_notes = {}     # start -> (end, note) for recognised tables
        self.calls = set()       # call targets
        self.conflicts = []      # (address, reason)
        self.entries = set()

    def in_image(self, address):
        return 0 <= address < IMAGE_SIZE - 4      # never treat the CRC as code

    def add_data(self, start, end, note):
        self.data_notes[start] = (end, note)

    def run(self):
        work = []
        for vector in VECTORS:
            if self.image[vector] == 0x02:
                work.append(vector)
        work += list(notes.EXTRA_ENTRIES)
        self.entries = set(work)
        while work:
            pc = work.pop()
            while True:
                if not self.in_image(pc):
                    self.conflicts.append((pc, "target outside the image"))
                    break
                if pc in self.insns:
                    break
                if pc in self.owner:
                    self.conflicts.append((pc, f"jump into the middle of {self.owner[pc]:#06x}"))
                    break
                insn = dis8051.decode(self.image, pc)
                if insn.flow == "bad" or any(pc + k in self.owner or (pc + k) in self.data_byte_set()
                                             for k in range(insn.size)):
                    self.conflicts.append((pc, "undefined opcode or overlap"))
                    break
                self.insns[pc] = insn
                for k in range(insn.size):
                    self.owner[pc + k] = pc
                if insn.flow == "call":
                    target = insn.targets[0]
                    self.calls.add(target)
                    if target in notes.CASE_HELPERS:
                        work.append(target)           # the helper's own code
                        work += self.case_table(pc + insn.size, notes.CASE_HELPERS[target])
                        break                         # the helper jumps; no fall-through
                    work.append(target)
                elif insn.flow in ("jump", "branch"):
                    work += insn.targets
                    if insn.flow == "jump":
                        break
                elif insn.flow == "indirect":
                    work += self.jump_table(pc)
                    break
                elif insn.flow == "return":
                    break
                pc += insn.size
        return self

    _data_bytes = None

    def data_byte_set(self):
        if self._data_bytes is None or len(self._data_bytes_key) != len(self.data_notes):
            self._data_bytes = {a for s, (e, _) in self.data_notes.items() for a in range(s, e)}
            self._data_bytes_key = dict(self.data_notes)
        return self._data_bytes

    def case_table(self, start, entry_size):
        """Keil ?C?CCASE/?C?ICASE inline table: entries [target16, value...],
        then 0x0000 and the default target16."""
        targets, t = [], start
        while self.in_image(t + 3):
            target = self.image[t] << 8 | self.image[t + 1]
            if target == 0:
                default = self.image[t + 2] << 8 | self.image[t + 3]
                targets.append(default)
                self.add_data(start, t + 4, f"Keil switch table ({entry_size}-byte entries) "
                                            f"for the lcall above")
                return targets
            targets.append(target)
            t += entry_size
        self.conflicts.append((start, "unterminated switch table"))
        return []

    def jump_table(self, pc):
        """`mov dptr,#table ... jmp @a+dptr` with a table of ljmp right after."""
        # find the nearest preceding mov dptr,#imm in the same straight-line run
        back, address = 0, pc
        prev = [p for p in self.insns if p < pc]
        for p in sorted(prev, reverse=True)[:8]:
            insn = self.insns[p]
            if insn.mnemonic == "mov" and insn.operands[0] == "dptr":
                address = int(insn.operands[1][1:], 16)
                break
            if insn.flow in ("jump", "return", "indirect"):
                break
        else:
            return []
        # Keil switch: table of ljmp right after the jmp. Keil ?C?COPY: table
        # of 2-byte sjmp entries anywhere. Entries are code, so they are
        # decoded as instructions and followed.
        size = {0x02: 3, 0x80: 2}.get(self.image[address])
        if size is None or (size == 3 and address != pc + 1):
            return []
        entries, t = [], address
        while self.image[t] == self.image[address] and self.in_image(t + size - 1):
            entries.append(t)
            t += size
        self.add_data(address, address, f"jump table for the jmp @a+dptr at {pc:#06x} "
                                        f"({len(entries)} {'ljmp' if size == 3 else 'sjmp'} entries)")
        return entries


def label_names(analysis):
    names = {}
    used = set()
    targets = set()
    for insn in analysis.insns.values():
        targets.update(insn.targets)
    for address in sorted(targets | analysis.entries | set(notes.FUNCTIONS)):
        if address not in analysis.insns:
            continue
        if address in notes.FUNCTIONS:
            name = notes.FUNCTIONS[address][0]
        elif address in analysis.calls:
            name = f"f_{address:04x}"
        else:
            name = f"l_{address:04x}"
        assert name not in used, name
        used.add(name)
        names[address] = name
    return names


def generate(image):
    analysis = Analysis(image).run()
    names = label_names(analysis)
    out = [
        "; ANX OCM firmware v1.06.04 (stock), as assembly source.",
        "; GENERATED by tools/bios/ocm_source.py from your own image: derived from",
        "; Analogix's firmware, so do not publish or commit it.",
        f"; Source image SHA-256 {hashlib.sha256(image).hexdigest()}",
        "; Rebuild: python3 tools/bios/ocm_source.py build THIS.asm OUT.bin",
        "",
    ]
    data_bytes = analysis.data_byte_set()
    pc, code_bytes = 0, 0
    pending = []

    def flush():
        while pending:
            start = pending[0][0]
            run = [b for _, b in pending]
            if len(run) >= 32 and len(set(run)) == 1:
                out.append(f"        fill  {len(run)}, {run[0]:#04x}    ; {start:#06x}")
            else:
                for i in range(0, len(run), 16):
                    chunk = run[i:i + 16]
                    out.append(f"        db    {', '.join(f'{b:#04x}' for b in chunk)}    ; {start + i:#06x}")
            pending.clear()

    while pc < IMAGE_SIZE:
        if pc in analysis.data_notes:
            flush()
            out.append(f"; {analysis.data_notes[pc][1]}")
        if pc in analysis.insns:
            flush()
            insn = analysis.insns[pc]
            if pc in names:
                if pc in analysis.calls or pc in notes.FUNCTIONS or pc in analysis.entries:
                    out.append("")
                    out.append(f"; ---- {names[pc]} ({pc:#06x})" +
                               (f": {notes.FUNCTIONS[pc][1]}" if pc in notes.FUNCTIONS else ""))
                out.append(f"{names[pc]}:")
            comment = f"{pc:#06x}"
            if insn.mnemonic == "mov" and insn.operands[0] == "dptr":
                value = int(insn.operands[1][1:], 16)
                name = notes.xdata_name(value)
                if name:
                    comment += f"  {name}"
            out.append(f"        {insn.text(lambda a: names.get(a)):34}; {comment}")
            code_bytes += insn.size
            pc += insn.size
        else:
            if pending and (pc in data_bytes) != (pending[-1][0] in data_bytes):
                flush()
            pending.append((pc, image[pc]))
            if len(pending) >= 4096:
                flush()
            pc += 1
    flush()
    used = max(i for i in range(IMAGE_SIZE - 4) if image[i] != 0xFF) + 1
    report = {
        "instructions": len(analysis.insns),
        "code_bytes": code_bytes,
        "used_bytes": used,
        "functions": len(analysis.calls | set(a for a in notes.FUNCTIONS if a in analysis.insns)),
        "named": sum(1 for a in notes.FUNCTIONS if a in analysis.insns),
        "tables": len(analysis.data_notes),
        "conflicts": analysis.conflicts,
    }
    return "\n".join(out) + "\n", report


def assemble(source):
    code, _ = asm8051.assemble(source, 0)
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    g = sub.add_parser("generate")
    g.add_argument("base")
    g.add_argument("output")
    g.add_argument("--any-image", action="store_true", help="allow an image other than stock v1.06.04")
    b = sub.add_parser("build")
    b.add_argument("source")
    b.add_argument("output")
    c = sub.add_parser("check")
    c.add_argument("base")
    args = parser.parse_args(argv)

    if args.command in ("generate", "check"):
        with open(args.base, "rb") as f:
            image = f.read()
        if len(image) != IMAGE_SIZE:
            sys.exit("image must be 32 KB")
        if hashlib.sha256(image).hexdigest() != STOCK_SHA256 and not getattr(args, "any_image", False):
            sys.exit("not the stock v1.06.04 image (use --any-image to try anyway)")
        source, report = generate(image)
        rebuilt = assemble(source)
        ok = rebuilt == image
        print(f"instructions {report['instructions']}, code {report['code_bytes']} of "
              f"{report['used_bytes']} used bytes ({100 * report['code_bytes'] / report['used_bytes']:.1f}%), "
              f"functions {report['functions']} ({report['named']} named), switch tables {report['tables']}")
        print(f"traversal stops (not followed, bytes kept as data): {len(report['conflicts'])}")
        for address, reason in report["conflicts"][:10]:
            print(f"   {address:#06x}: {reason}")
        print("rebuild:", "BYTE-IDENTICAL" if ok else "DIFFERS")
        if args.command == "generate":
            with open(args.output, "w") as f:
                f.write(source)
            print(f"wrote {args.output} ({source.count(chr(10))} lines)")
        return 0 if ok else 1

    with open(args.source) as f:
        code = assemble(f.read())
    if len(code) != IMAGE_SIZE:
        sys.exit(f"assembled {len(code):#x} bytes, expected {IMAGE_SIZE:#x}")
    with open(args.output, "wb") as f:
        f.write(code)
    print(f"{args.output}: SHA-256 {hashlib.sha256(code).hexdigest()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
