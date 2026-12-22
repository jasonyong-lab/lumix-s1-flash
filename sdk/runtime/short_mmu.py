"""Read-only ARMv7 short-descriptor walker for the MC892 RTOS cores."""

from dataclasses import asdict, dataclass
import struct


@dataclass(frozen=True)
class Mapping:
    va: int
    pa: int
    size: int
    ttbr: str
    l1_pa: int
    l1: int
    l2_pa: int | None
    l2: int | None
    domain: int
    dac: int
    ap: int
    xn: bool
    pxn: bool
    tex: int
    c: int
    b: int

    @property
    def normal(self):
        return self.tex >= 4 or (self.tex == 0 and self.c == 1) or (
            self.tex == 1 and (self.c, self.b) in ((0, 0), (1, 1)))


class ShortMMU:
    def __init__(self, registers, read):
        self.registers = registers
        self.read = read
        self.control = registers["SCTLR"]
        self.ttbcr = registers["TTBCR"]
        if not self.control & 1 or not self.control & (1 << 23):
            raise ValueError("expected enabled ARMv7 short-descriptor translation")
        if self.ttbcr & (1 << 31) or self.control & (1 << 28):
            raise ValueError("LPAE and TEX remapping are outside the RTOS profile")

    def word(self, pa):
        return struct.unpack("<I", self.read(pa, 4))[0]

    def walk(self, va):
        if not 0 <= va < 2**32:
            raise ValueError("AArch32 VA outside range")
        n = self.ttbcr & 7
        use_ttbr1 = va >= 2**(32 - n)
        if self.ttbcr & (1 << (5 if use_ttbr1 else 4)):
            raise ValueError(f"translation disabled for VA {va:#x}")
        ttbr = "TTBR1" if use_ttbr1 else "TTBR0"
        align = 1 << (14 if use_ttbr1 else 14 - n)
        root = (self.registers[ttbr] & 0xFFFFFFFF) & -align
        l1_pa = root + ((va >> 20) * 4 & (align - 1))
        l1 = self.word(l1_pa)
        l2_pa = l2 = None
        domain = (l1 >> 5) & 15
        if (l1 & 3) >= 2 and not l1 & (1 << 18):
            size = 0x100000
            pa = l1 & 0xFFF00000
            ap = ((l1 >> 13) & 4) | ((l1 >> 10) & 3)
            xn, pxn, tex = bool(l1 & 0x10), bool(l1 & 1), (l1 >> 12) & 7
            attr = l1
        elif l1 & 3 == 1:
            l2_pa = (l1 & 0xFFFFFC00) + ((va >> 12) & 255) * 4
            l2 = self.word(l2_pa)
            ap = ((l2 >> 7) & 4) | ((l2 >> 4) & 3)
            attr, pxn = l2, bool(l1 & 4)
            if l2 & 3 == 1:
                size, pa, xn, tex = 0x10000, l2 & 0xFFFF0000, bool(l2 & 0x8000), (l2 >> 12) & 7
            elif l2 & 2:
                size, pa, xn, tex = 0x1000, l2 & 0xFFFFF000, bool(l2 & 1), (l2 >> 6) & 7
            else:
                raise ValueError(f"L2 translation fault at VA {va:#x}")
        else:
            raise ValueError(f"L1 fault or unsupported supersection at VA {va:#x}")
        dac = self.registers["DACR"] >> (domain * 2) & 3
        return Mapping(va & -size, pa, size, ttbr, l1_pa, l1, l2_pa, l2, domain, dac,
                       ap, xn, pxn, tex, attr >> 3 & 1, attr >> 2 & 1)

    def require_ram(self, low, size, translate, *, write=False, execute=False):
        """Verify each intersected leaf and corroborate its endpoints via QMP."""
        high = low + size
        if not 0x4000 <= low < high <= 0x18000000:
            raise ValueError("range outside low MC892 DRAM")
        evidence = []
        while low < high:
            entry = self.walk(low)
            end = min(high, entry.va + entry.size)
            if entry.l2 is not None:
                # Large pages repeat their descriptor in 16 slots. Check each
                # intersected slot rather than extrapolating one descriptor.
                end = min(end, (low & ~0xFFF) + 0x1000)
            has_af = entry.dac == 3 or not self.control & (1 << 29) or entry.ap & 1
            writable = entry.ap in (1, 2, 3)
            if (entry.pa != entry.va or not entry.normal or entry.dac not in (1, 3) or not has_af
                    or entry.ap not in (1, 2, 3, 5, 6, 7) or (write and not writable)):
                raise ValueError(f"VA {low:#x} is outside permitted normal identity-mapped RAM")
            if execute and (entry.xn or entry.pxn or self.control & ((1 << 19) | (1 << 20))):
                raise ValueError(f"VA {low:#x} is execute-never at PL1")
            if translate(low) != low or translate(end - 1) != end - 1:
                raise ValueError(f"QMP translation disagrees with the table at VA {low:#x}")
            evidence.append({**asdict(entry), "checked": [low, end], "qmp_identity": True})
            low = end
        return evidence
