"""Read-only measurements of the stock MC892 V2.40 coprocessor images."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from functools import reduce
from itertools import combinations, permutations
import json
import math
from operator import and_, or_, xor
from pathlib import Path
import re
import struct
from zipfile import BadZipFile

import inspect_container as upd
import s1_updater_map as stock
from s1_abi_probe import MODELS, MICROCODE, cdnn_model, objdump_rows, shared_microcode_prefix
from s1_video_tables import SEGMENT_BASES, disassembly, read_with_tool


HOSTS = ("program", "postboot1", "postboot3", "postboot5")
HOST_BASES = {**SEGMENT_BASES, "postboot5": 0x1BF0000}
APU = ("apu0_code_i", "apu0_code_e", "apu0_data_i", "apu0_data_e")
DATA = ("ipu_data", "rc_data", "nr_data", "hm_d_ddr")
AUX = ("hm_d_prog", "hm_c_ddr", "hr_d_prog", "hr_c_ddr")
SEGMENTS = (*HOSTS, *APU, *MICROCODE, *AUX, *DATA, "usbcharge")


def read_segments(path, key_file, *, names=SEGMENTS):
    names = frozenset(names)
    if not names or not names.issubset((*SEGMENTS, *MODELS)):
        raise ValueError("unknown or empty segment selection")
    image, crc = upd.load(path)
    parts = {}
    with image:
        digest = upd.sha256(image)
        if digest != stock.MEMBER_SHA:
            raise upd.ContainerError("unexpected firmware member SHA-256")
        stock.header_report(image)
        entries = stock.descriptor_table(image)
        with upd.decoder(upd.read_key(key_file)) as decode:
            for name, start, size, _, flag, expected, iv in entries:
                if name not in names:
                    continue
                section = image[start:start + size]
                plain = decode(iv, section) if flag == 3 else bytes(section)
                if upd.sha256(plain) != expected.hex():
                    raise upd.ContainerError(f"{name}: plaintext digest mismatch")
                parts[name] = plain
    if set(parts) != names:
        raise upd.ContainerError("missing requested firmware segment")
    inventory = {name: {"index": index, "bin_offset": start, "size": size, "p14": p14, "sha256": expected.hex()}
                 for index, (name, start, size, p14, _, expected, _) in enumerate(entries) if name in parts}
    return parts, {"member_sha256": digest, "outer_crc32": f"{crc:08x}",
                   "verified_segments": len(parts), "segments": inventory}


def storage_profile(data):
    """Count occupied storage units. Both terminal byte runs are reported verbatim."""
    ff_start = len(data.rstrip(b"\xff"))
    nonzero_end = len(data[:ff_start].rstrip(b"\0"))
    body = data[:min(ff_start, (nonzero_end + 3) & ~3)]
    lanes = [body[i::4] for i in range(4)]
    entropy = -sum((n / len(body)) * math.log2(n / len(body)) for n in Counter(body).values())
    return {"bytes": len(data), "trailing_ff": len(data) - ff_start,
            "preceding_zeros": ff_start - nonzero_end, "nonzero_end": nonzero_end,
            "profile_bytes": len(body), "byte_entropy": round(entropy, 4),
            "nonzero_octets_mod4": [len(lane) - lane.count(0) for lane in lanes],
            "nonzero_units": {str(w): sum(any(body[i:i+w]) for i in range(0, len(body), w))
                              for w in (1, 2, 4, 16)}}


def apu_vectors(data):
    """Find the LE32 A7 records preceding the first different, nonzero word."""
    vectors = []
    for slot, (value,) in enumerate(struct.iter_unpack("<I", data)):
        if value and value >> 16 != 0xA700:
            break
        if value:
            vectors.append((slot * 4, value & 0xFFFF))
    return vectors


def order_scores(words, targets, width):
    """Compare all within-block orders at the same group of putative entry points."""
    if not targets or len(set(targets)) != len(targets) or width <= 0 or len(words) % 4:
        raise ValueError("invalid repeat geometry")
    if any(t < 0 or t + width > len(words) for t in targets):
        raise ValueError("repeat outside image")
    scores = []
    for order in permutations(range(4)):
        columns = [tuple(words[(i & ~3) + order[i & 3]] for i in range(t, t + width))
                   for t in targets]
        shared = [len(set(col)) == 1 for col in zip(*columns)]
        pairs = sum(a == b for x, y in combinations(columns, 2) for a, b in zip(x, y))
        scores.append({"order": list(order), "equal_pairs": pairs, "all_equal_columns": sum(shared),
                       "common_prefix": next((i for i, equal in enumerate(shared) if not equal), width)})
    return sorted(scores, key=lambda r: -r["equal_pairs"])


def entry_formats(word):
    """Test named public entry-jump encodings under the recovered LE16 reading."""
    return {"teakra_br": word & 0xFFC0 == 0x4180,
            "mep_bra": word & 0xF001 == 0xB000,
            "arc_compact_st_s": word >> 11 == 0x14,
            "xtensa_le_j": word & 0x3F == 0x06,
            "mn10300_rel_jmp": word & 0xFF in (0xCC, 0xDC)}


def apu_evidence(data):
    if len(data) % 8:
        raise ValueError("incomplete 64-bit block")
    raw = struct.unpack(f"<{len(data)//2}H", data)
    vectors = apu_vectors(data)
    targets = sorted(t for _, t in vectors)
    # The shortest bootstrap entry lies outside the arithmetic progression.
    siblings = targets[1:]
    strides = {b - a for a, b in zip(siblings, siblings[1:])}
    if len(siblings) < 3 or len(strides) != 1:
        raise ValueError("expected equally spaced A7 entry candidates")
    width, = strides
    scores = order_scores(raw, siblings, width)
    if scores[0]["equal_pairs"] == scores[1]["equal_pairs"]:
        raise ValueError("ambiguous within-block ordering")
    order = scores[0]["order"]
    logical = [raw[(i & ~3) + order[i & 3]] for i in range(len(raw))]
    logical_vectors = [(i, logical[i+1]) for i in range(0, len(logical)-1) if logical[i] == 0xA700]
    relative_scores = {}
    for pc_bias in (0, 2):
        starts = [pc+pc_bias+val for pc, val in logical_vectors if val in siblings]
        relative_scores[pc_bias] = order_scores(raw, starts, width)[0]["equal_pairs"]
    changes = {i: [logical[t+i] for t in siblings] for i in range(width)
               if len({logical[t+i] for t in siblings}) > 1}
    ff_start = len(data.rstrip(b"\xff"))
    histogram = Counter(logical[:ff_start//2])
    following = Counter(b for a, b in zip(logical, logical[1:ff_start//2]) if a == 0xC140)
    encodings = Counter(k for i, _ in logical_vectors for k, hit in entry_formats(logical[i]).items() if hit)
    lengths = {}
    for unit in (1, 2, 4, 8):
        # A byte-addressed model cannot put odd addresses on halfword boundaries.
        if any(t * unit % 2 for t in siblings):
            lengths[unit] = None
        else:
            other = order_scores(raw, [t*unit//2 for t in siblings], width)
            lengths[unit] = other[0]["equal_pairs"]
    return {"raw_vectors": vectors, "logical_vectors": logical_vectors,
            "sibling_targets": siblings, "stride_halfwords": width, "pair_total": math.comb(len(siblings), 2)*width,
            "order_scores": scores, "best_by_address_unit_bytes": lengths, "varying_columns": changes,
            "relative_hypotheses_by_pc_bias": relative_scores,
            "word_address_in_range": {"le": sum(t < len(raw) for t in targets),
                                      "byteswapped": sum(((t >> 8) | ((t & 255) << 8)) < len(raw) for t in targets)},
            "bootstrap_words": logical[targets[0]:targets[0]+4],
            "entry_format_matches": {k: encodings[k] for k in entry_formats(0)},
            "common_words": histogram.most_common(12), "following_c140": sorted(following.items()),
            "histogram_halfwords": ff_start//2}


def microcode_family(parts):
    prefix = shared_microcode_prefix({n: parts[n] for n in MICROCODE})
    slots = {}
    matches = {}
    for name in MICROCODE:
        data = parts[name]
        slots[name] = {i: list(struct.unpack_from("<4I", data, i)) for i in range(0, 0x300, 16)
                       if any(data[i:i+16])}
        matches[name] = sum(w & 0xFFE00000 == 0x92A00000 for w, in struct.iter_unpack("<I", data))
    ipu = parts["ipu_code"]
    vector_words = [stock.word(ipu, off+8) for off in (0x80, 0xC0, 0x100)]
    deltas = [a-b for a,b in zip(vector_words, vector_words[1:])]
    scores = {shift: [off + ((word & 0x1FFFFF) >> shift)
                      for off, word in zip((0x80, 0xC0, 0x100), vector_words)] for shift in (5, 6, 7)}
    hm_word = stock.word(parts["hm_c_prog"], 0x48)
    field = hm_word & 0x1FFFFF
    if field & 0x100000:
        field -= 0x200000
    return {"prefix": prefix, "first_768_nonzero_slots": slots, "pattern_92a_words": matches,
            "quantitative": microcode_structure(parts),
            "ipu_relative_field": {"words": vector_words, "successive_decrements": deltas,
                                   "slot_plus_scaled_field": scores, "hm_signed_counterexample": 0x40+(field >> 6)}}


def signed(value, bits):
    sign = 1 << (bits - 1)
    return (value ^ sign) - sign


APU0_WINDOW = 1 << 16
APU0_DATA_BASE = 0x7B000000
APU0_REPLY, APU0_ACK, APU0_OBJECT = 0x200, 0x202, 0x204  # word addresses
APU0_TIMER = 0x3F810012  # SP804 value register, in APU word addresses
_APU0_SSP2 = 0x7F042000
_APU0_SLOT_VECTORS = {3: 0x000E, 4: 0x0016, 5: 0x0020}
_APU0_EXTERNAL_READS = {2: (_APU0_SSP2+4, _APU0_SSP2+8, _APU0_SSP2+0xC, _APU0_SSP2+0x14,
                           _APU0_SSP2+0x1C, _APU0_SSP2+0x20),
                        4: (2*APU0_TIMER,)}
_APU0_EXTERNAL_WRITES = {2: (_APU0_SSP2+4, _APU0_SSP2+8, _APU0_SSP2+0x14, _APU0_SSP2+0x20),
                         4: (0x7F085004, 0x7F08500C, 0x7F081C04)}
_APU0_RUNTIME_INPUTS = (0x414, 0x420, 0x430, 0x540)
_APU0_RUNTIME_LOOP = (
    0xD7E6, 0xD306, 0, 0x020A, 0xEDB0, 0x7180, 0x03DE, 0x4A70,
    0xD7E6, 0xD900, 0, 0x02A0, 0xD7E6, 0xD300, 0, 0x0218, 0x4A60,
    0xD7E6, 0xD105, 0x3F81, 0x0012, 0xD7E6, 0xD904, 0, 0x0218,
    0xD7EA, 0x3160, 0, 0x0323, 0xD7E6, 0xD303, 0, 0x0210, 0xC70F, 0x8163,
    0xD7EE, 0x1020, 0xFFFF, 0xFFD9,
)
_U32 = (1 << 32) - 1


class APU0Fault(ValueError):
    def __init__(self, reason, detail):
        super().__init__(f"{reason} {detail}")
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class APU0Word:
    """Unsigned 32-bit value. Only bits in known are meaningful."""
    value: int
    known: int = _U32
    sources: frozenset = frozenset()
    # For a port read/modify/write, these unknown bits still have their original
    # positions in this port. Arithmetic and nonzero shifts drop that identity.
    passthrough: str | None = None

    def __post_init__(self):
        if self.known != (self.known & _U32):
            object.__setattr__(self, "known", self.known & _U32)
        if self.value != (self.value & self.known):
            object.__setattr__(self, "value", self.value & self.known)

    @classmethod
    def unknown(cls, source, *inputs, port=None):
        return cls(0, 0, frozenset((source,)).union(*(v.sources for v in inputs)), port)

    def require(self, use, mask=_U32):
        if self.known & mask != mask:
            raise APU0Fault("SYMBOLIC", {"use": use, **self.record()})
        return self.value & mask

    def record(self):
        return {"value": self.value, "known": self.known, "sources": sorted(self.sources)}

    def masked(self, mask):
        mask &= _U32
        known = self.known | (_U32 ^ mask)
        if known == _U32:
            return APU0Word(self.value & mask)
        return APU0Word(self.value & mask, known, self.sources, self.passthrough)

    def merge_or(self, other):
        value = self.value | other.value
        known = (self.known & other.known) | value
        if known == _U32:
            return APU0Word(value)
        origin = (self.passthrough if other.known == _U32 else
                  other.passthrough if self.known == _U32 else None)
        return APU0Word(value, known, self.sources | other.sources, origin)

    def shift(self, amount):
        if not amount:
            return self
        if amount > 0:
            value = self.value << amount
            unknown = (_U32 ^ self.known) << amount
        else:
            value = self.value >> -amount
            unknown = (_U32 ^ self.known) >> -amount
        known = ~unknown & _U32
        return APU0Word(value & _U32, known, self.sources if known != _U32 else frozenset())

    def add(self, other):
        if self.known == other.known == _U32:
            return APU0Word((self.value + other.value) & _U32)
        # Track possible carry into each bit, including where it becomes known again.
        value = known = 0
        carry_min = carry_max = 0
        for i in range(32):
            bit = 1 << i
            low = bool(self.value & bit) + bool(other.value & bit)
            high = low + (not self.known & bit) + (not other.known & bit) + carry_max
            low += carry_min
            if low == high:
                known |= bit
                value |= (low & 1) << i
            carry_min, carry_max = low >> 1, high >> 1
        return APU0Word(value, known, self.sources | other.sources)

    def equals(self, literal, invert=False):
        return self.compare(APU0Word(literal), invert)

    def compare(self, other, invert=False):
        common = self.known & other.known
        if (self.value ^ other.value) & common:
            return APU0Word(int(invert))
        if common == _U32:
            return APU0Word(int(not invert))
        return APU0Word(0, _U32 ^ 1, self.sources | other.sources)


@dataclass(frozen=True)
class _APU0Form:
    width: int                 # logical halfwords
    grade: str
    operation: str
    mask: int                  # control bits in the second halfword
    selectors: tuple


def _apu0_isa(*, p7d=False):
    """V2.40 operand forms. Literals, displacements and targets come from code."""
    isa = defaultdict(list)

    def form(heads, width, grade, operation, selectors="", mask=0xFFFF):
        suffixes = tuple(int(x, 16) for x in selectors.split())
        rule = _APU0Form(width, grade, operation, mask, suffixes)
        for head in heads.split():
            # xx denotes an inline 8-bit immediate, with the register field fixed.
            if head.endswith("xx"):
                start = int(head[:2], 16) << 8
                keys = range(start, start + 256)
            else:
                keys = (int(head, 16),)
            for key in keys:
                isa[key].append(rule)

    form("0000", 1, "P", "nop")
    form("0001 0002 D4F6", 1, "I", "nop")
    form("0805 0808 0809 0849 08A4 08C0 08C1 08C3 08C8 08DE 08F6 "
         "0901 0903 0923 0AC0 0BC8", 1, "P", "move")
    form("0810 0868 086B 0870 0889 08AA 08CA 0900", 1, "I", "move")
    form("1001 1003 1006 1020 1026 1028 1030 1048 1086 10A0 10A9 "
         "1106 1120 1121 1123 1126 1208 1210 1228", 1, "P", "store_indirect")
    form("43xx 47xx 4Bxx 4Fxx 53xx 9Exx", 1, "P", "literal8")
    form("4A60", 1, "P", "test_zero")
    form("4A70 4A72 4A78 4A7C", 1, "I", "test_zero")
    form("52E1 52E3 52E7 52FE 6686", 1, "P", "push")
    form("5601 5603 5605 5607 561E 6687", 1, "P", "pop")
    form("6200 6210 6230", 1, "P", "return")
    form("0260", 1, "I", "clear_acc")
    form("20E2 20E5", 1, "I", "add_register")
    form("4CE0 56C8 56CC 90xx 91xx", 1, "I", "add_short")
    form("597E", 1, "I", "shift_acc")
    form("6062 6072", 1, "I", "repeat_register")
    form("6Cxx", 1, "I", "repeat_literal")
    form("617C 637E", 1, "I", "load_frame")
    form("6AE3 6AE4", 1, "I", "push_pair")
    form("983F", 1, "I", "mask_counter")
    form("9680", 1, "U", "opaque")
    form("A4E0 A4E1 A4E3 A4E4 A4E5 A4E8 A4EA A4F0", 2, "P", "literal16")
    form("A700", 2, "P", "jump")
    form("C266", 2, "P", "frame", "4000 6000 6008", 0xF81F)
    form("C267", 2, "I", "frame", "4800", 0xF81F)
    form("C26E", 2, "P", "frame", "4000 4002 6000 6001 6002 6003 6004 6005 6008", 0xF81F)
    form("C26F", 2, "I", "frame", "4800 6000 6800 6801 6808", 0xF81F)
    form("C09E", 2, "C", "control", "2508 2520 2528 2548 2909 34C8")
    form("C0A6", 2, "C", "mode", "8020 802C 8030")
    form("C0A0 C0A2", 2, "I", "predicated_literal8", "0000", 0xC020)
    form("C256", 2, "C", "port", "0838 4018")
    form("C257", 2, "C", "port", "2838 6018")
    form("C16A", 2, "S", "step_pair", "7460")
    form("C166", 2, "I", "test_counters", "2D28")
    form("A002", 2, "I", "repeat_block", "0001")
    form("A8F6 B05F B0DF", 2, "I", "add_literal")
    form("AAE0 AAE1", 2, "I", "test_command")
    form("AEE0", 2, "I", "or_literal16")
    form("CBC7 CBCF CBD7 CBDF", 2, "I", "acc_sub_offset", "0007", 0xC03F)
    form("C3C6", 2, "I", "bit_immediate", "800A", 0xC03F)
    form("C3D6", 2, "I", "bit_immediate", "0000 0001", 0xC03F)
    form("C3F6", 2, "I", "add_byte_offset", "4000 C000", 0xC000)
    form("C3F7", 2, "I", "add_byte_offset", "8000", 0xC000)
    form("C45A", 2, "I", "dual_store", "45BB")
    form("C48E C48F", 2, "I", "store_half", "0000", 0x3FE0)
    form("C4A7", 2, "I", "load_half", "8000")
    form("C4CE", 2, "I", "shift_scalar", "00E0 40E9", 0xC0FF)
    form("C4CF", 2, "I", "shift_scalar", "80E0 80E1", 0xC0FF)
    form("C63F", 2, "I", "push_pair", "D0A5")
    form("C706", 2, "I", "add_two", "1084 11C2")
    form("C707", 2, "I", "test_immediate", "8060", 0xC0FF)
    form("C70F", 2, "I", "test_immediate", "8063 8064 8069", 0xC0FF)
    form("C71E", 2, "I", "or_register", "3161")
    form("CC26", 2, "I", "sub_immediate", "8002", 0xC03F)
    form("CE06", 2, "I", "add_scaled", "0801 7008")
    form("CE0E", 2, "I", "add_scaled", "4008 7008")
    form("CE16", 2, "I", "add_scaled", "7009")
    form("CE26", 2, "I", "add_offset", "4000", 0xC03F)
    form("CEC6", 2, "I", "acc_offset", "0000 0002 0003 0009 000A 000B 000E 001E", 0xC03F)
    form("CECE", 2, "I", "acc_offset", "0000", 0xC03F)
    form("CED6", 2, "I", "acc_offset", "000A", 0xC03F)
    form("CEDE", 2, "I", "acc_offset", "000B", 0xC03F)
    if p7d:
        form("C0A6", 2, "I", "advance_longword_cursor", "70A0")
        form("AFF0", 2, "I", "and_not_literal16", "0002 0004 0008")
    form("AFE1 AFF0", 2, "U", "opaque")
    form("C336", 2, "U", "opaque", "4081")
    form("CF86", 2, "U", "opaque", "1000")
    form("CF8F", 2, "I", "mask_consumer", "0FC2")
    form("ED83", 3, "P", "unsigned_literal", "9380")
    form("ED83", 3, "S", "set_step", "A983 A984")
    form("ED83", 3, "I", "clear_and_load", "99AA")
    form("ED83", 3, "I", "direct_store", "BDC3")
    form("ED16", 3, "I", "acc_add_literal", "B182 B183 B189 B18B B388")
    form("ED4A", 3, "I", "multiply", "0980 0989")
    form("EDB0", 3, "I", "long_frame", "7180 7580 7980 7D80", 0xFFE0)
    form("EDB1", 3, "I", "test_long", "F18A")
    form("F7C6", 3, "I", "pop_four", "A007 A800")
    form("F7C6", 3, "I", "pop_four", "A005")
    form("D7E5", 4, "I", "scalar_immediate", "6300 6303 A384 B308")
    form("D7E6", 4, "P", "unsigned_literal", "7300 7301 7302 7303 7304 7305 7306 7308 7309 730A 731E")
    form("D7E6", 4, "I", "unsigned_literal", "730C")
    form("D7E6", 4, "I", "unsigned_literal", "7000 7100", 0xFFE0)
    form("D7E6", 4, "P", "direct_load", "C300 D300", 0xFFE0)
    form("D7E6", 4, "P", "direct_store", "CB00 DB00", 0xFFE0)
    form("D7E6", 4, "I", "direct_load", "C000 C100 D000 D100", 0xFFE0)
    form("D7E6", 4, "I", "direct_store", "C800 C900 D800 D900", 0xFFE0)
    form("D7E6", 4, "I", "clear_and_load", "7B09 7B28")
    form("D7E7", 4, "I", "direct_load", "C300 D300", 0xFFE0)
    form("D7E9", 4, "I", "acc_and", "6308 6F09")
    form("D7EA", 4, "P", "call", "3360 7360 B360 F360")
    form("D7EA", 4, "I", "call", "3160")
    form("D7EE", 4, "P", "branch", "1020 1320 3300 D020 D120 D326")
    form("D7EE", 4, "I", "branch", "1321 1322 5020 9020 9120")
    form("D7F9", 4, "I", "add_memory", "0308")
    if p7d:
        # Previously supported C families with additional selectors on these paths.
        form("084B 08C2", 1, "I", "move")
        form("4C60", 1, "I", "clear_acc_low")
        form("20F2", 1, "I", "add_register")
        form("987F", 1, "I", "mask_counter")
        form("C166", 2, "I", "test_checksum", "1D28")
        form("CF8F", 2, "I", "mask_consumer", "1FC2")
        form("C716", 2, "I", "add_two", "1012")
        form("1040 1041 10C0 10C4 1200 1209 120A", 1, "I", "store_indirect")
        form("52E0 52EC 52ED 52F4 52F5 52F7 52FC", 1, "I", "push")
        form("5600 5606 560C 560D 5614 5615 5617 561C", 1, "I", "pop")
        form("C09E", 2, "C", "control", "2480 2502 2522 2542 2602 2622 2804 2849 34C2")
        form("C3F6", 2, "I", "add_byte_offset", "0054 11D2")
        form("C706", 2, "I", "add_two", "1169 1189")
        form("C70F", 2, "I", "test_immediate", "8060 8061 8062", 0xC0FF)
        form("CE06", 2, "I", "add_scaled", "8009")
        form("CE26", 2, "I", "add_offset", "0188")
        form("D7E5", 4, "I", "scalar_immediate", "6308 A300 A342")
        form("D7E6", 4, "I", "clear_and_load", "7B4C")
        form("D7E6", 4, "I", "unsigned_literal", "730B")
        form("1820 1840", 1, "I", "load_indirect")
        form("6440", 1, "C", "slot_return")
        form("66C4 66C5 66C6 66C7", 1, "C", "slot_push_shadow")
        form("6AE0", 1, "I", "push_pair")
        form("6E80", 1, "I", "call_indirect")
        form("A4E2", 2, "I", "literal16")
        form("A00C", 2, "I", "repeat_block", "0008")
        form("A00E A00F", 2, "I", "repeat_block", "FFFF")
        form("A554", 2, "I", "release_receive_tail", "7FEF")
        form("C0A7", 2, "C", "slot_push_cr", "3C63 3C65 3C66 3C67 3C68 3C69 3C6A 3C70 3C71")
        form("C0A7", 2, "C", "slot_pop_cr", "2C23 2C25 2C26 2C27 2C28 2C29 2C2A 2C30 2C31")
        form("C0A7", 2, "C", "slot_push_scalar", "3B48", 0xFFF8)
        form("C0A7", 2, "C", "slot_pop_scalar", "0B08", 0xFFF8)
        form("C0A7", 2, "C", "slot_push_xr", "185F 1C5E 1C60 1C62")
        form("C0A7", 2, "C", "slot_pop_xr", "081F 0C1E 0C20 0C22")
        form("C0F6", 2, "C", "slot_push_shadow", "59B2 59B3")
        form("C0FE", 2, "C", "slot_pop_shadow", "0982 0983")
        form("C140", 2, "C", "irq_mask", "0000 4000")
        form("C14E", 2, "I", "test_masked_zero", "4060 4260 4460 4660")
        form("C207", 2, "I", "shift_into_acc", "F870 F872")
        form("C217", 2, "I", "shift_into_acc", "FF60")
        form("C266", 2, "I", "frame", "4008", 0xF81F)
        form("C26E", 2, "I", "frame", "4010", 0xF81F)
        form("C26E", 2, "I", "frame", "4031 4052 4073")
        form("C4C6", 2, "I", "shift_scalar", "82E0")
        form("C4C8 C4CA", 2, "I", "predicated_shift_scalar", "3FE0")
        form("C4A6", 2, "I", "load_indexed", "0000 4100 1000 5000")
        form("C637 C63F", 2, "I", "push_pair", "D0A0", 0xFFE0)
        form("C70E", 2, "I", "add_two", "1063")
        form("C74E", 2, "I", "mask_r0", "0044")
        form("C74E", 2, "I", "extract_bits", "0210 0400")
        form("6B83", 1, "I", "shift_register_to_acc")
        form("CC26", 2, "I", "sub_immediate", "4107 8088")
        form("CD0E", 2, "I", "test_registers_unequal", "9060")
        form("CD86", 2, "I", "host_flag_zero", "E068")
        form("CDC7", 2, "I", "sample_flag_zero", "A060")
        form("CE06", 2, "I", "add_scaled", "0001 7002")
        form("CE46", 2, "I", "add_coefficient_index", "3008")
        form("C16B", 2, "I", "step_pair", "1D20")
        form("ED83", 3, "I", "unsigned_literal", "9080 9180", 0xFFE0)
        form("ED83", 3, "I", "receive_tail", "B980 B982 B988")
        form("ED83", 3, "I", "receive_word", "B980 B989 B98A B98B")
        form("0910 0931 0952", 1, "I", "test_acc_low")
        form("4A6C 4A71", 1, "I", "test_zero")
        form("57xx 5Bxx", 1, "I", "literal8")
        form("26E6", 1, "I", "add_register")
        form("D7E6", 4, "I", "unsigned_literal", "730D")
        form("A002", 2, "I", "repeat_block", "0032")
        form("A110", 2, "I", "repeat_block", "0081")
        form("0943", 1, "I", "move")
        form("4CD0 56CE", 1, "I", "add_short")
        form("1822 1A00", 1, "I", "load_indirect")
        form("1002 1060 1062 1080", 1, "I", "store_indirect")
        form("C706", 2, "I", "add_two", "1144")
        form("C70E", 2, "I", "add_two", "1108")
        form("C71E", 2, "I", "add_two", "11A9")
        form("D7E5", 4, "I", "scalar_immediate", "5305 5320 5325 5342 6304 6324 6344 634B 63C4")
        form("C26F", 2, "I", "frame", "6802 6806", 0xF81F)
        form("657A 6D68 6D7A", 1, "I", "load_frame")
        form("C3C6", 2, "I", "bit_immediate", "0000", 0xC03F)
        form("C3C6", 2, "I", "bit_immediate", "0FC6 0FC7 8FCD")
        form("D7E5", 4, "I", "scalar_immediate", "63C2")
        form("D7EE", 4, "I", "branch", "1120 5120 9320")
        form("CE07", 2, "I", "add_scaled", "4009 7809")
        form("CE0F", 2, "I", "add_scaled", "A006")
        form("CE26", 2, "I", "add_offset", "0081 0141 0308 0307 0788")
        form("CE27", 2, "I", "add_offset", "C046")
        form("F7C6", 3, "C", "slot_pop_shadows", "A017")
        form("F7C6", 3, "C", "slot_pop_registers", "A002")
        form("F9C8", 4, "I", "pop_frame", "A0E3")
        form("D7FE", 4, "I", "test_signed_less", "0761")
    return dict(isa)


APU0_ISA = _apu0_isa()
_APU0_P7D_ISA = _apu0_isa(p7d=True)


def _apu0_width(head):
    # C's slot/prefix lookahead determines length before validating an opcode.
    if head < 0xA000 or head == 0xD4F6:
        return 1
    if head < 0xD7E0 or head in (0xE507, 0xE706, 0xE707):
        return 2
    return 4 if head < 0xD800 or head >= 0xF800 else 3


@dataclass(frozen=True)
class APU0Instruction:
    pc: int
    words: tuple
    operation: str
    grade: str


@dataclass(frozen=True)
class APU0Access:
    retirement: int             # one-based index in the committed instruction trace
    instruction: APU0Instruction
    kind: str
    address: int                # word address
    size: int                   # bytes
    value: APU0Word


@dataclass
class _APU0State:
    pc: int = 0
    r: list = field(default_factory=lambda: [APU0Word.unknown(f"reset R{i}") for i in range(32)])
    lr: APU0Word = field(default_factory=lambda: APU0Word.unknown("reset LR"))
    cc: dict = field(default_factory=lambda: {i: APU0Word.unknown(f"reset CC{i}") for i in range(8)})
    ports: dict = field(default_factory=dict)
    steps: dict = field(default_factory=dict)
    modes: tuple = ()
    pending: tuple | None = None    # remaining delay slots, target
    repeat: int | None = None       # body executions remaining, latched before first iteration
    block: tuple | None = None      # first PC, exclusive end, remaining backedges
    register_block: tuple | None = None
    irq_masked: bool = False
    irq_shadow: list = field(default_factory=lambda: [APU0Word.unknown(f"IRQ[{i}]") for i in range(6)])

    def fork(self):
        return replace(self, r=self.r.copy(), cc=self.cc.copy(), ports=self.ports.copy(),
                       steps=self.steps.copy(), irq_shadow=self.irq_shadow.copy())

    def get(self, reg):
        return self.r[reg-8].masked(0xFFFF) if 16 <= reg <= 19 else self.r[reg]

    def put(self, reg, word):
        if 16 <= reg <= 19:
            reg -= 8
            word = self.r[reg].masked(0xFFFF0000).merge_or(word.masked(0xFFFF))
        self.r[reg] = word


class APU0Emulator:
    """Single-step the measured APU0 subset. Both windows are private RAM copies."""

    def __init__(self, code_i, data_i, *, timer_read=None, p7d=False, bus=None):
        """Select P7-D execution explicitly for callers that need the newer trace.

        bus(byte_address, size, write, value) returns a uint32 for reads (value
        is zero) or True for successful writes. Rejected transactions report a
        fault. timer_read remains the SP804 fallback when bus is absent.
        """
        self.code = bytearray(code_i[:APU0_WINDOW])
        self._data = bytearray(data_i[:APU0_WINDOW])
        self._symbols = {}  # byte offset -> partially known byte
        self.timer_read = timer_read
        self.p7d = p7d
        self.bus = bus
        self.state = _APU0State()
        self.trace = []
        self.accesses = []
        self.dispatches = 0         # includes advancing over a zero-trip repeat body
        self.halt = None
        self.runtime_poll = False   # latched when the runtime loop first parks
        self._runtime_wait = None   # poll start, exclusive end, watched flag byte offset
        self._pending_slot = None
        self.irq_return = None      # resume PC while an interrupt wrapper is active
        self._interrupted_pred = None
        self._ssp2_level = False

    @property
    def pc(self):
        return self.state.pc

    def fetch(self, pc):
        offset = 2 * (pc ^ 3)
        limit = min(APU0_WINDOW, len(self.code))
        if not 0 <= pc < limit//2 or not 0 <= offset <= limit-2:
            raise APU0Fault("FETCH_OOB", {"word_pc": pc, "byte_offset": offset})
        return struct.unpack_from("<H", self.code, offset)[0]

    def decode(self, pc):
        head = self.fetch(pc)
        forms = (_APU0_P7D_ISA if self.p7d else APU0_ISA).get(head)
        if not forms:
            raise APU0Fault("UNKNOWN_OPCODE", {"head": head})
        words = (head,) + tuple(self.fetch(pc+i) for i in range(1, forms[0].width))
        for form in forms:
            if form.selectors and words[1] & form.mask not in form.selectors:
                continue
            if form.operation == "pop_four" and words[2] != (0x2067 if words[1] == 0xA005 else 0x2883):
                continue
            if form.operation == "slot_pop_shadows" and words[2] != 0xB1EE:
                continue
            if form.operation == "slot_pop_registers" and words[2] != 0x0807:
                continue
            if form.operation == "pop_frame" and any(words[2:]):
                continue
            if form.operation == "receive_tail" and words[2] != 0x7FEF:
                continue
            if form.operation == "receive_word":
                selector, address = words[1:]
                if not (0x7FEC <= address <= 0x7FEE and selector in (0xB980, 0xB989 + (address - 0x7FEC))):
                    continue
            return APU0Instruction(pc, words, form.operation, form.grade)
        raise APU0Fault("UNKNOWN_OPERANDS", {"words": words})

    def _after_slots(self, pc, slots):
        for _ in range(slots):
            head = self.fetch(pc)
            if self.p7d:
                width = _apu0_width(head)
            else:
                forms = APU0_ISA.get(head)
                if not forms:
                    raise APU0Fault("UNKNOWN_SLOT_LENGTH", {"slot_pc": pc, "head": head})
                width = forms[0].width
            for i in range(1, width):
                self.fetch(pc+i)
            pc += width
        return pc

    def _span(self, offset, size):
        if size not in (1, 2, 4) or not 0 <= offset <= min(APU0_WINDOW, len(self._data))-size:
            raise APU0Fault("DATA_OOB", {"byte_offset": offset, "size": size})

    def _read(self, offset, size):
        self._span(offset, size)
        word = APU0Word(0)
        for i in range(size):
            byte = self._symbols.get(offset+i, APU0Word(self._data[offset+i]))
            word = word.merge_or(byte.shift(i*8))
        return word

    def _write(self, offset, size, word):
        self._span(offset, size)
        self._data[offset:offset+size] = (word.value & ((1 << (8*size))-1)).to_bytes(size, "little")
        for i in range(size):
            byte = word.shift(-8*i).masked(0xFF)
            if byte.known == _U32:
                self._symbols.pop(offset+i, None)
            else:
                self._symbols[offset+i] = byte

    def arm_read(self, byte_offset, size):
        """Read the ARM/DMA view. A tainted requested bit reports its origin."""
        word = self._read(byte_offset, size)
        return word.require(f"ARM/DMA +{byte_offset:#x}/{size}")

    def arm_write(self, byte_offset, size, value):
        self._span(byte_offset, size)
        if not 0 <= value < 1 << (8*size):
            raise ValueError("ARM value outside transfer width")
        self._write(byte_offset, size, APU0Word(value))
        if self._runtime_wait is not None:
            flag = self._runtime_wait[2]
            if any(byte_offset < addr+4 and byte_offset+size > addr for addr in (*_APU0_RUNTIME_INPUTS, flag)):
                self._runtime_wait = None

    def arm_write_code(self, byte_offset, size, value):
        if size not in (1, 2, 4) or not 0 <= byte_offset <= len(self.code)-size:
            raise APU0Fault("CODE_OOB", {"byte_offset": byte_offset, "size": size})
        self.code[byte_offset:byte_offset+size] = value.to_bytes(size, "little")
        if self._runtime_wait is not None:
            start, end, _ = self._runtime_wait
            if any(start <= (i//2 ^ 3) < end for i in range(byte_offset, byte_offset+size)):
                self._runtime_wait = None

    @property
    def waiting(self):
        return self._runtime_wait is not None

    @property
    def pending_slot3(self):
        return self._pending_slot == 3

    def trigger_slot(self, slot):
        """Queue an explicit slot request for the next unmasked runtime wait."""
        if slot not in _APU0_SLOT_VECTORS or not self.runtime_poll or self._pending_slot is not None or self.halt is not None:
            return False
        self._pending_slot = slot
        return True

    def ssp2_irq(self, level):
        """Set the combined, level-sensitive SSP2 interrupt for slot 4."""
        self._ssp2_level = bool(level)

    def _park_runtime(self, previous, ins, transfer):
        state = self.state
        if (not transfer or ins.words[:2] != (0xD7EE, 0x1020)
                or any(s.pending or s.repeat is not None or s.block or s.register_block
                       for s in (previous, state))):
            return
        start, end = state.pc, ins.pc+len(ins.words)
        if (end-start != len(_APU0_RUNTIME_LOOP)
                or len(self._data) < _APU0_RUNTIME_INPUTS[-1]+4
                or tuple(self.fetch(pc) for pc in range(start, end)) != _APU0_RUNTIME_LOOP):
            return
        obj, request, deferred, status = (self._read(off, 4) for off in _APU0_RUNTIME_INPUTS)
        flag = 2*(obj.value+0x03DE)
        if (obj.known != _U32 or flag+4 > len(self._data) or state.get(6) != obj
                or request.known != _U32 or request.value == 1 or state.get(3) != request
                or deferred != APU0Word(0) or state.get(0) != APU0Word(0)):
            return
        word = self._read(flag, 4)
        if not word.value and (word.known != _U32 or status != APU0Word(0)):
            return
        self.runtime_poll = True
        self._runtime_wait = start, end, flag

    def _snapshot(self, fault):
        state = self.state
        words = []
        try:
            head = self.fetch(state.pc)
            forms = (_APU0_P7D_ISA if self.p7d else APU0_ISA).get(head)
            limit = forms[0].width if forms else 4
            for i in range(limit):
                words.append(self.fetch(state.pc+i))
        except APU0Fault:
            pass
        ports = {bank: {i: state.ports.get((bank, i), APU0Word.unknown(f"{bank}[{i:04X}]")).record()
                        for i in range(32)} for bank in ("CR", "XR")}
        ports["I"] = {i: v.record() for (bank, i), v in state.ports.items() if bank == "I"}
        return {"reason": fault.reason, "detail": fault.detail, "pc": state.pc,
                "words": tuple(words), "executed": len(self.trace), "dispatches": self.dispatches,
                "registers": tuple(state.get(i).record() for i in range(32)),
                "lr": state.lr.record(), "predicates": {k: v.record() for k, v in state.cc.items()},
                **ports, "step": tuple(state.steps.get(i) for i in range(8)), "modes": state.modes,
                "pending": state.pending, "repeat": state.repeat, "block": state.block,
                "register_block": state.register_block}

    def step(self):
        """Commit one instruction or repeat iteration. On fault return the latched snapshot."""
        if self.halt is not None:
            return self.halt
        state = self.state
        if self.runtime_poll and self.irq_return is None and not state.irq_masked:
            slot = self._pending_slot if self.waiting else None
            if slot is not None:
                self._pending_slot = None
            elif (self._ssp2_level and state.pending is None and state.repeat is None
                  and not state.block and not state.register_block):
                slot = 4
            if slot is not None:
                self._interrupted_pred = None if self.waiting else state.cc.copy()
                self.irq_return = self.pc
                state.pc = _APU0_SLOT_VECTORS[slot]
                self._runtime_wait = None
        if self.waiting:
            return None
        try:
            head = self.fetch(self.pc)
            state = self.state.fork()
            repeating = state.repeat is not None and head != 0xD4F6
            retire = not repeating or state.repeat > 0
            # A zero-trip prefix skips the fetched body by width, even when
            # that body would fail opcode validation if executed.
            if self.p7d and not retire:
                if head in (0x6062, 0x6072) or head & 0xFF00 == 0x6C00:
                    raise APU0Fault("UNKNOWN_REPEAT_BODY", {"pc": self.pc})
                end = self._after_slots(self.pc, 1)
                ins = APU0Instruction(self.pc, tuple(self.fetch(pc) for pc in range(self.pc, end)), "nop", "I")
            else:
                ins = self.decode(self.pc)
            issue = _APU0Issue(self, state, ins)
            state.pc += len(ins.words)
            if repeating and (ins.operation in _APU0Issue.CONTROL or (not self.p7d and state.pending is not None)):
                raise APU0Fault("UNKNOWN_REPEAT_BODY", {"pc": ins.pc})
            transfer = issue.execute() if retire else None
            if state.pending is not None:
                if transfer is not None:
                    raise APU0Fault("NESTED_TRANSFER", {"pc": ins.pc})
                slots, target = state.pending
                state.pending = (slots-1, target) if slots > 1 else None
                if slots == 1:
                    state.pc = target
            if transfer is not None:
                slots, target = transfer
                if self.p7d and not 0 <= target < APU0_WINDOW//2:
                    raise APU0Fault("BRANCH_OOB", {"word_pc": target})
                if slots:
                    state.pending = transfer
                else:
                    state.pc = target
            if repeating:
                if state.repeat > 1:
                    state.pc = ins.pc
                    state.repeat -= 1
                else:
                    state.repeat = None
            for name in ("block", "register_block"):
                loop = getattr(state, name)
                if loop is not None and state.pc == loop[1]:
                    first, end, remaining = loop
                    setattr(state, name, (first, end, remaining-1) if remaining else None)
                    if remaining:
                        state.pc = first
            external = [a for a in issue.accesses if a.kind == "IO_WRITE"]
            if len(external) > 1:
                raise APU0Fault("MULTIPLE_EXTERNAL_WRITES", {"byte_address": 2*external[1].address})
            if external:
                access = external[0]
                self._bus_access(2*access.address, access.size, write=True, value=access.value.value)
        except APU0Fault as fault:
            self.halt = self._snapshot(fault)
            return self.halt
        # Every span and output was checked against the pre-commit machine. The
        # four-pop and two-store forms cannot partially change registers or RAM.
        for access in issue.accesses:
            if access.kind == "W":
                self._write(2*access.address, access.size, access.value)
        self.accesses.extend(issue.accesses)
        previous = self.state
        self.state = state
        self.dispatches += 1
        if retire:
            self.trace.append(ins)
            if ins.operation == "slot_return":
                self.irq_return = None
                self._interrupted_pred = None
            if self.p7d:
                self._park_runtime(previous, ins, transfer)
        return None

    def _bus_access(self, address, size, *, write=False, value=0):
        reason = "EXTERNAL_WRITE_ERROR" if write else "EXTERNAL_READ_ERROR"
        detail = {"byte_address": address, "size": size}
        try:
            reply = self.bus(address, size, write, value)
        except (OSError, ValueError) as error:
            raise APU0Fault(reason, detail) from error
        if write:
            if reply is not True:
                raise APU0Fault(reason, detail)
        elif type(reply) is not int or not 0 <= reply <= _U32:
            raise APU0Fault(reason, detail)
        else:
            return APU0Word(reply & ((1 << (8*size))-1))

    def probe_handshake(self, arm_obj_ptr, *, poll_backedges=11, step_limit=50000):
        """Run the ARM fixture on bus events; retain this core for subsequent stepping."""
        if not 0 <= arm_obj_ptr <= _U32 or poll_backedges < 1 or step_limit < 1:
            raise ValueError("invalid APU0 probe input")
        poll_pc, backedges, injections = None, 0, 0
        injected_after = None
        status = "budget"
        observer_fault = None
        try:
            for _ in range(step_limit):
                old_accesses = len(self.accesses)
                if self.step() is not None:
                    status = "halted"
                    break
                new_accesses = self.accesses[old_accesses:]
                for access in new_accesses:
                    if (access.kind, access.address, access.size) == ("R", APU0_OBJECT, 4):
                        if access.value == APU0Word(0):
                            poll_pc = access.instruction.pc
                    elif access.kind != "R":
                        poll_pc = None
                if injections:
                    if any((a.kind, a.address, a.size) == ("W", APU0_ACK, 4) for a in new_accesses):
                        status = "second_reply_written"
                        break
                elif poll_pc == self.pc and self.trace[-1].operation in ("branch", "jump"):
                    backedges += 1
                    poll_pc = None
                    if (backedges >= poll_backedges and self.arm_read(2*APU0_REPLY, 4)
                            and self.arm_read(2*APU0_OBJECT, 4) == 0):
                        self.arm_write(2*APU0_OBJECT, 4, arm_obj_ptr)
                        injections += 1
                        injected_after = len(self.trace)
        except APU0Fault as fault:
            status, observer_fault = "observer_fault", {"reason": fault.reason, "detail": fault.detail}
        report = {"status": status, "endpoint_pc": self.pc, "instructions": len(self.trace),
                  "dispatches": self.dispatches, "injected_after": injected_after,
                  "covered_pcs": len({i.pc for i in self.trace}),
                  "distinct_heads": len({i.words[0] for i in self.trace}),
                  "sram_reads": sum(a.kind == "R" for a in self.accesses),
                  "sram_writes": sum(a.kind == "W" for a in self.accesses),
                  "poll_backedges": backedges, "arm_writes": injections, "halt": self.halt,
                  "mailbox_0200": None, "mailbox_0202": None, "object_58": None, "object_6c": None,
                  "table_offsets": (), "table_values": (), "observer_fault": observer_fault}
        try:
            report["mailbox_0200"] = self.arm_read(2*APU0_REPLY, 4)
            report["mailbox_0202"] = self.arm_read(2*APU0_ACK, 4)
            obj = arm_obj_ptr - APU0_DATA_BASE
            report["object_58"] = self.arm_read(obj+0x58, 4)
            report["object_6c"] = self.arm_read(obj+0x6C, 2)
            if injections:
                table = 2*report["object_58"]
                offsets = tuple(self.arm_read(table+4*i, 4) for i in range(6))
                report["table_offsets"] = offsets
                report["table_values"] = tuple(self.arm_read(table+offset, 4) for offset in offsets)
        except APU0Fault as fault:
            report["observer_fault"] = {"reason": fault.reason, "detail": fault.detail}
        return report


def run_apu0_handshake_probe(code_i, data_i, arm_obj_ptr):
    """Return measured retirement, SRAM and object readbacks from a fresh reset."""
    return APU0Emulator(code_i, data_i).probe_handshake(arm_obj_ptr)


class _APU0Issue:
    """Tentative register bank and ordered accesses for one decoded instruction."""
    CONTROL = {"branch", "call", "call_indirect", "jump", "return", "slot_return",
               "repeat_block", "repeat_register", "repeat_literal"}

    def __init__(self, cpu, state, instruction):
        self.cpu, self.s, self.ins = cpu, state, instruction
        self.accesses = []

    def memory(self, address, size, value=None):
        retirement = len(self.cpu.trace)+1
        if isinstance(address, APU0Word):
            address = address.require("data address")
        offset = 2*address
        external = _APU0_EXTERNAL_READS if value is None else _APU0_EXTERNAL_WRITES
        if self.cpu.p7d and self.cpu.bus is not None and offset in external.get(size, ()):
            if value is None:
                value = self.cpu._bus_access(offset, size)
                kind = "IO_READ"
            else:
                value = APU0Word(value.require("external write", (1 << (8*size))-1))
                kind = "IO_WRITE"
            self.accesses.append(APU0Access(retirement, self.ins, kind, address, size, value))
            return value
        if address == APU0_TIMER and size == 4 and value is None:
            if self.cpu.timer_read is None:
                raise APU0Fault("UNMODELLED_TIMER", {"byte_address": 2*address})
            try:
                reply = self.cpu.timer_read(2*address)
            except (OSError, ValueError) as error:
                raise APU0Fault("TIMER_READ_ERROR", {"byte_address": 2*address}) from error
            if not isinstance(reply, int) or not 0 <= reply <= _U32:
                raise APU0Fault("TIMER_READ_ERROR", {"byte_address": 2*address})
            value = APU0Word(reply)
            self.accesses.append(APU0Access(retirement, self.ins, "IO_READ", address, size, value))
            return value
        self.cpu._span(offset, size)
        if value is None:
            value = self.cpu._read(offset, size)
            kind = "R"
        else:
            value = value.masked((1 << (size*8))-1)
            # Check exactly the lanes observed by the handshake, including partial stores.
            for i in range(size):
                if 2*APU0_REPLY <= offset+i < 2*APU0_OBJECT+4:
                    value.require("mailbox output", 0xFF << (8*i))
            kind = "W"
        self.accesses.append(APU0Access(retirement, self.ins, kind, address, size, value))
        return value

    def push(self, word):
        sp = self.s.get(22).require("stack pointer") - 2
        self.memory(sp, 4, word)
        self.s.put(22, APU0Word(sp))

    def pop(self):
        sp = self.s.get(22).require("stack pointer")
        word = self.memory(sp, 4)
        self.s.put(22, APU0Word(sp+2))
        return word

    def port_value(self, bank, index):
        name = f"{bank}[{index:04X}]"
        return self.s.ports.setdefault((bank, index), APU0Word.unknown(name, port=name))

    def predicate(self, index, invert=False, *, use="instruction predicate"):
        flag = self.s.cc[index].require(use, 1)
        return bool(flag) != invert

    def io(self, op, h, b):
        state = self.s
        reg = (b >> 5) & 31
        src = b & 31
        if op == "mode":
            state.modes += (b,)
        elif op == "control":
            if b >> 10 == 10:
                state.put(reg, self.port_value("CR", src))
            else:
                bank = "CR" if b >> 10 == 9 else "XR"
                word = state.get(src)
                if bank == "XR":
                    word.require("XR output")
                state.ports[bank, reg] = word
        else:
            first = ((h & 1) << 2) | (b >> 14)
            second = (b >> 11) & 7
            writing = bool(b & 32)
            index = state.get(second if writing else first).require("I/O selector")
            allowed = (0x30C, 0x414) if writing else (0x300, 0x308, 0x30C, 0x414)
            if index not in allowed:
                raise APU0Fault("UNKNOWN_PORT", {"selector": index, "write": writing})
            old = self.port_value("I", index)
            if writing:
                word = state.get(first)
                # Unchanged unknown bits from this same port can stay symbolic.
                if word.passthrough != f"I[{index:04X}]" or old.known & ~word.known:
                    word.require("I/O output")
                state.ports["I", index] = word
            else:
                state.put(second, old)

    def slot_context(self, op, h, b):
        state = self.s
        if self.cpu.irq_return is None or (op == "slot_return" and state.irq_masked):
            reason = "UNKNOWN_OPCODE" if len(self.ins.words) == 1 else "UNKNOWN_OPERANDS"
            raise APU0Fault(reason, {"words": self.ins.words})
        if op == "slot_return":
            if self.cpu._interrupted_pred is not None:
                for index, before in self.cpu._interrupted_pred.items():
                    after = state.cc[index]
                    common = before.known & after.known & ~(before.value ^ after.value)
                    if common != before.known or common != after.known:
                        sources = before.sources | after.sources | {f"PC {self.ins.pc:04X}"}
                        state.cc[index] = APU0Word(after.value, common, sources)
            return 0, self.cpu.irq_return
        if op == "slot_pop_shadows":
            for index in range(3, -1, -1):
                state.irq_shadow[index] = self.pop()
        elif op == "slot_pop_registers":
            for reg in (2, 1, 0, 7):
                state.put(reg, self.pop())
        else:
            reg = b & 31
            if op.endswith("_shadow"):
                index = h & 3 if h < 0xA000 else 4+(b & 1)
                if op == "slot_push_shadow":
                    self.push(state.irq_shadow[index])
                else:
                    state.irq_shadow[index] = self.pop()
            elif op == "slot_push_scalar":
                self.push(state.get(reg))
            elif op == "slot_pop_scalar":
                state.put(reg, self.pop())
            else:
                bank = "CR" if op.endswith("_cr") else "XR"
                if op.startswith("slot_push"):
                    self.push(self.port_value(bank, reg))
                else:
                    state.ports[bank, reg] = self.pop()
        return None

    def execute(self):
        state, ins = self.s, self.ins
        op = ins.operation
        h, *rest = ins.words
        b = rest[0] if rest else 0
        imm = (rest[1] << 16 | rest[2]) if len(rest) == 3 else rest[-1] if rest else 0
        src = b & 31
        get, put = state.get, state.put

        if op == "jump":
            return 0, b
        if op == "return":
            return (h >> 4) & 3, state.lr.require("return target")
        if op == "call_indirect":
            target = get(0).require("indirect call target")
            state.lr = APU0Word(state.pc)
            return 0, target
        if op.startswith("slot_"):
            return self.slot_context(op, h, b)
        if op in ("branch", "call"):
            condition = b & 0x3FFF
            if condition in (0x1020, 0x1120, 0x1321, 0x1322, 0x1326, 0x3160):
                predicate = condition & 7 if condition in (0x1321, 0x1322, 0x1326) else 0
                if not self.predicate(predicate, condition in (0x1120, 0x3160), use="branch predicate"):
                    return None
            slots = b >> 14
            if op == "call":
                state.lr = APU0Word(self.cpu._after_slots(state.pc, slots))
            return slots, state.pc + signed(imm, 32) if b & 32 else imm
        if op == "repeat_register":
            count = get(h & 31).require("repeat count", 0xFFFF)
            state.repeat = max(0, signed(count, 16) + 1)
        elif op == "repeat_literal":
            state.repeat = (h & 255) + 1
        elif op == "repeat_block":
            reg_count = bool(h & 0x100)
            name = "register_block" if reg_count else "block"
            if getattr(state, name) is not None:
                raise APU0Fault("NESTED_BLOCK", {"pc": ins.pc})
            count = signed(get(h & 31).require("repeat count", 0xFFFF), 16) if reg_count else h & 31
            start = state.pc
            marker = ins.pc if h in (0xA00E, 0xA00F) else start + signed(b, 16)
            if h == 0xA00E and self.cpu.fetch(start) == 0xD4F6:
                marker = start
                start += 1
            setattr(state, name, (start, self.cpu._after_slots(marker, 3), max(0, count)))
        elif op == "irq_mask":
            state.irq_masked = b == 0
        elif op == "set_step":
            state.steps[src] = signed(imm, 16)
        elif op == "step_pair":
            ra, rb = ((h & 1) << 2) | (b >> 14), (b >> 11) & 7
            ia, ib = (b >> 8) & 7, (b >> 5) & 7
            if h == 0xC16B:
                da, db = 2, 1
            else:
                if ia not in state.steps or ib not in state.steps:
                    raise APU0Fault("UNKNOWN_STEP", {"selectors": (ia, ib)})
                da, db = state.steps[ia], state.steps[ib]
            va = get(ra).add(APU0Word(da & _U32))
            vb = get(rb).add(APU0Word(db & _U32))
            put(ra, va)
            put(rb, vb)
        elif op in ("mode", "control", "port"):
            self.io(op, h, b)
        elif op == "advance_longword_cursor":
            put(6, get(6).add(APU0Word(2)))
        elif op in ("push", "push_pair"):
            if op == "push":
                self.push(state.lr if h == 0x6686 else get(h & 31))
            else:
                pair = (src, 6+bool(h & 8)) if h >= 0xA000 else (h & 31, (h & 31)+1)
                for reg in pair:
                    self.push(get(reg))
        elif op == "pop":
            if h == 0x6687:
                state.lr = self.pop()
            else:
                put(h & 31, self.pop())
        elif op == "pop_four":
            for reg in (30 if b == 0xA800 else src, (imm >> 11) & 7, (imm >> 5) & 7, imm & 31):
                put(reg, self.pop())
        elif op == "pop_frame":
            put(src, self.pop())
            put((b >> 5) & 7, self.pop())
        elif op == "host_flag_zero":
            address = get(b >> 14).require("host flag word address")
            flag = self.cpu._read(2 * address, 4)
            if flag.known != _U32 or flag.value > 1:
                raise APU0Fault("AMBIGUOUS_HOST_FLAG", {"word_address": address})
            state.cc[0] = flag.equals(0)
            put(src, APU0Word.unknown(f"PC {self.ins.pc:04X}"))
        elif op == "sample_flag_zero":
            base = ((h & 1) << 2) | (b >> 14)
            address = get(base).require("sample flag address")
            if address >= APU0_WINDOW // 2:
                raise APU0Fault("AMBIGUOUS_SAMPLE_FLAG_ADDRESS", {"word_address": address})
            flag = self.cpu._read(2 * address, 2)
            state.cc[0] = flag.equals(0)
            put(src, APU0Word.unknown(f"PC {self.ins.pc:04X}"))
        elif op == "add_coefficient_index":
            address = get(b >> 14).require("coefficient index address")
            if address >= APU0_WINDOW // 2 - 1:
                raise APU0Fault("AMBIGUOUS_COEFFICIENT_INDEX_ADDRESS", {"word_address": address})
            index = self.cpu._read(2 * address, 4)
            if index.known != _U32 or index.value >= 0x8000:
                raise APU0Fault("AMBIGUOUS_COEFFICIENT_INDEX_WIDTH", {"word_address": address})
            put(src, get(src).add(index))
        elif op == "receive_tail":
            tail = self.cpu._read(2 * imm, 4)
            upper = 0xFFFF8000
            # Inspect both SRAM words without assigning a DSP access width.
            if tail.known & upper != upper or tail.value & upper:
                raise APU0Fault("AMBIGUOUS_RECEIVE_TAIL", {"word_address": imm})
            put(src, tail)
        elif op == "release_receive_tail":
            acc = get(8)
            old = self.cpu._read(2 * b, 4)
            upper = 0xFFFF0000
            if (old.known & acc.known) & upper != upper or (old.value ^ acc.value) & upper:
                raise APU0Fault("AMBIGUOUS_RECEIVE_TAIL_STORE_WIDTH", {"word_address": b})
            self.memory(b, 2, acc)
        elif op == "receive_word":
            low = self.cpu._read(2 * imm, 2)
            high = APU0Word.unknown(f"BIS reply upper half at {ins.pc:04x}").masked(0xFFFF0000)
            put(src, low.merge_or(high))
        elif op in ("direct_load", "direct_store", "add_memory"):
            size = 4 if b & 0x1000 or op == "add_memory" else 2
            if h == 0xD7E6 and (b >> 8) & 3 != 3 and not self.predicate(0, bool(b & 0x100)):
                return None
            if op == "direct_store":
                self.memory(imm, size, get(src))
            elif op == "direct_load":
                put(src, self.memory(imm, size))
            else:
                put(8 + ((b >> 10) & 3), get(src).add(self.memory(imm, size)))
        elif op == "store_indirect":
            reg, base = (h >> 5) & 31, h & 7
            size = 2 if reg >= 16 else 4
            addr = get(base)
            self.memory(addr, size, get(reg))
            mode = (h >> 3) & 3
            if mode:
                delta = size//2 if mode == 1 else -(size//2)
                put(base, addr.add(APU0Word(delta & _U32)))
        elif op == "store_half":
            self.memory(get(((h & 1) << 2) | (b >> 14)), 2, get(src))
        elif op in ("load_half", "load_indexed"):
            base = ((h & 1) << 2) | (b >> 14)
            addr = get(base)
            size = 4 if b & 0x1000 and b != 0x5000 else 2
            loaded = self.memory(addr, size)
            if b == 0x5000 and (not loaded.known & 0x8000 or loaded.value & 0x8000):
                raise APU0Fault("AMBIGUOUS_HALFWORD_EXTENSION", {"word_address": addr.value})
            put(src, loaded)
            if b & 0x100:
                put(base, addr.add(APU0Word(size//2)))
        elif op == "load_indirect":
            dst = (h >> 5) & 31
            put(dst, self.memory(get(h & 7), 4 if dst < 16 else 2))
        elif op == "dual_store":
            for reg in (0, 1):
                addr = get(reg)
                self.memory(addr, 4, get(11))
                put(reg, addr.add(APU0Word(4)))
        elif op == "load_frame":
            addr = get(7).add(APU0Word(signed(h & 127, 7) & _U32))
            put((h >> 9) & 7, self.memory(addr, 4))
        elif op in ("frame", "long_frame"):
            base = 6 + ((b >> 11) & 1)
            if op == "long_frame":
                disp, size, store = signed(imm, 16), 4, b & 0x400
            else:
                disp = signed(((h & 1) << 6) | ((b >> 5) & 63), 7)
                size, store = (4 if b & 0x2000 else 2), h & 8
            address = get(base).add(APU0Word(disp & _U32))
            if store:
                self.memory(address, size, get(src))
            else:
                put(src, self.memory(address, size))
        else:
            self.scalar(op, h, b, imm)
        return None

    def scalar(self, op, h, b, imm):
        state = self.s
        get, put = state.get, state.put
        src = b & 31
        acc = 8 + ((h >> 3) & 3)

        def add_imm(reg, source, delta):
            put(reg, get(source).add(APU0Word(delta & _U32)))

        if op == "nop":
            return
        if op == "move":
            put((h >> 5) & 31, get(h & 31))
        elif op == "test_acc_low":
            word = get(h & 31)
            put((h >> 5) & 31, word)
            state.cc[1] = word.equals(0)
            state.cc[2] = word.equals(0, invert=True)
        elif op == "literal8":
            dst = 8 if h >> 8 == 0x9E else (h >> 10) & 7
            put(dst, APU0Word(signed(h & 255, 8) & _U32))
        elif op == "literal16":
            put(h & 31, APU0Word(signed(b, 16) & _U32))
        elif op in ("unsigned_literal", "clear_and_load"):
            predicated = h == 0xD7E6 or (h == 0xED83 and op == "unsigned_literal")
            if predicated and (b >> 8) & 3 != 3 and not self.predicate(0, bool(b & 0x100)):
                return
            if op == "clear_and_load":
                put(8 + ((b >> 5) & 3), APU0Word(0))
            put(src, APU0Word(imm))
        elif op == "predicated_literal8":
            if self.predicate(0, h == 0xC0A2):
                put(src, APU0Word(signed((b >> 6) & 255, 8) & _U32))
        elif op == "clear_acc":
            put(8, APU0Word(0))
        elif op == "clear_acc_low":
            put(18, APU0Word(0))
        elif op in ("test_zero", "test_immediate", "test_long"):
            if op == "test_zero":
                state.cc[0] = get(h & 15).equals(0, bool(h & 16))
            elif op == "test_immediate":
                state.cc[0] = get(src).equals((b >> 8) & 63, h == 0xC70F)
            else:
                state.cc[6] = get(src).equals(imm)
        elif op == "test_counters":
            state.cc[0] = get(src).compare(get((b >> 5) & 31), invert=True)
        elif op == "test_checksum":
            state.cc[1] = get(src).compare(get((b >> 5) & 31))
        elif op == "test_registers_unequal":
            state.cc[0] = get(src).compare(get((b >> 11) & 7), invert=True)
        elif op == "test_masked_zero":
            state.cc[0] = get(src).masked(1 << ((b >> 9) & 3)).equals(0)
        elif op == "test_signed_less":
            word = get(src)
            state.cc[0] = (APU0Word(int(signed(word.value, 32) < signed(imm, 32)))
                           if word.known == _U32 else APU0Word(0, _U32 ^ 1, word.sources))
        elif op == "test_command":
            word = get(h & 31)
            state.cc[1] = word.equals(b)
            state.cc[2] = word.equals(b, invert=True)
        elif op == "add_short":
            if h in (0x4CD0, 0x4CE0):
                dst, delta = 10, 1 if h == 0x4CD0 else -1
            elif h >> 8 == 0x56:
                dst, delta = h & 7, 1
            else:
                dst, delta = 8 + ((h >> 8) & 3), signed(h & 255, 8)
            add_imm(dst, dst, delta)
        elif op == "add_literal":
            dst = h & 31 if h == 0xA8F6 else 8 + ((h >> 7) & 3)
            add_imm(dst, dst, signed(b, 16))
        elif op == "add_byte_offset":
            dst = ((h & 1) << 2) | (b >> 14)
            add_imm(dst, dst, signed(b & 0x3FFF, 14) >> 1)
        elif op == "add_register":
            dst = 8 + ((h >> 9) & 3)
            put(dst, get(dst).add(get(h & 31)))
        elif op == "add_two":
            put(acc, get((b >> 5) & 31).add(get(src)))
        elif op == "add_scaled":
            base = ((h & 1) << 2) | (b >> 14)
            put((b >> 11) & 7, get(base).add(get(src).shift((h >> 3) & 3)))
        elif op == "add_offset":
            add_imm(((h & 1) << 2) | (b >> 14), src, (b >> 6) & 255)
        elif op in ("acc_offset", "acc_sub_offset"):
            add_imm(acc, src, -(b >> 6) if op == "acc_sub_offset" else b >> 6)
        elif op == "acc_add_literal":
            add_imm(8 + ((b >> 9) & 3), src, signed(imm, 16))
        elif op == "sub_immediate":
            add_imm(b >> 14, src, -((b >> 6) & 255))
        elif op == "scalar_immediate":
            dst = (b >> 5) & 7
            if b >> 8 == 0x53:
                add_imm(dst, src, -imm)
            elif b >> 8 == 0x63:
                add_imm(dst, src, imm)
            elif b >> 8 == 0xA3:
                put(dst, get(src).masked(imm))
            else:
                put(dst, get(src).merge_or(APU0Word(imm)))
        elif op == "bit_immediate":
            mask = (b >> 6) & 255
            put(b >> 14, get(src).masked(mask) if h == 0xC3C6 else get(src).merge_or(APU0Word(mask)))
        elif op == "mask_counter":
            put(8, get(8).masked(h & 255))
        elif op == "mask_consumer":
            put(9, get(src).masked((b >> 6) & 255))
        elif op == "mask_r0":
            put(b >> 14, get(0).masked(src))
        elif op == "extract_bits":
            pos, length = (b >> 1) & 31, (b >> 6) & 31
            put(b >> 14, get((b >> 11) & 7).shift(-pos).masked((1 << length) - 1))
        elif op == "or_literal16":
            put(h & 31, get(h & 31).merge_or(APU0Word(b)))
        elif op == "and_not_literal16":
            put(h & 31, get(h & 31).masked(~b & _U32))
        elif op == "or_register":
            put(acc, get(acc).merge_or(get(src)))
        elif op == "acc_and":
            put(8 + ((b >> 10) & 3), get(src).masked(imm))
        elif op == "shift_acc":
            put(10, get(10).shift(signed(h & 63, 6)))
        elif op == "shift_register_to_acc":
            put(8, get((h >> 9) & 7).shift(h & 31))
        elif op == "shift_into_acc":
            put(acc, get(src).shift(signed((b >> 8) & 63, 6)))
        elif op in ("shift_scalar", "predicated_shift_scalar"):
            if op == "shift_scalar" or self.predicate(0, bool(h & 2)):
                put(((h & 1) << 2) | (b >> 14), get(src).shift(signed((b >> 8) & 63, 6)))
        elif op == "multiply":
            factor = signed(imm, 16) & _U32
            product = APU0Word(0)
            for bit in range(factor.bit_length()):
                if factor & (1 << bit):
                    product = product.add(get(src).shift(bit))
            put(14, product)
        elif op == "opaque":
            if h in (0xAFE1, 0xAFF0, 0x9680):
                dst = 16 if h == 0x9680 else h & 31
                operand = get(dst)
            else:
                dst, operand = b >> 14, get(src)
            put(dst, APU0Word.unknown(f"{self.ins.pc:04X}/{h:04X}", operand))
        else:
            raise AssertionError(f"missing APU0 operation {op}")


def relative_microcode_word(word):
    if word >> 21 != 0x495:
        return None
    return signed((word >> 7) & 0x3FFF, 14), word & 127


def decode_shared_microcode(data, *, xor_mask=7):
    """Return logical LE16 halfwords, reversing the eight within each 16 B block."""
    if xor_mask not in (0, 1, 3, 7, 15) or len(data) % (2 * (xor_mask + 1)):
        raise ValueError("invalid shared microcode block geometry")
    raw = struct.unpack(f"<{len(data)//2}H", data)
    return tuple(raw[i ^ xor_mask] for i in range(len(raw)))


def microcode_word(halfwords, index):
    return (halfwords[index] << 16) | halfwords[index+1]


def microcode_branches(data, halfwords, extent):
    """Map each logical 495h window to its LE32 storage view and two PC hypotheses."""
    if not 0 <= extent <= min(len(data), 2*len(halfwords)) or extent % 16:
        raise ValueError("invalid shared microcode extent")
    candidates = []
    for index in range(extent//2 - 1):
        if halfwords[index] >> 5 != 0x495:
            continue
        word = microcode_word(halfwords, index)
        units, low = relative_microcode_word(word)
        offset = 2 * index
        raw_offset = 2 * (index ^ 7) - 2
        raw_word = stock.word(data, raw_offset) if raw_offset >= 0 else None
        candidates.append({"offset": offset, "word": word, "low7": low,
                           "displacement": 2*units, "crosses_block": offset % 16 == 14,
                           "raw_offset": raw_offset if raw_word is not None else None,
                           "raw_word": raw_word,
                           "target_pc_plus_4": offset+4+2*units, "target_pc_plus_8": offset+8+2*units})
    return {"candidates": candidates,
            "cross_block_count": sum(row["crosses_block"] for row in candidates),
            "cross_block_changed_low": sum(row["crosses_block"] and row["raw_word"] is not None
                                           and (row["word"] & 0xFFFF) != (row["raw_word"] & 0xFFFF)
                                           for row in candidates),
            "targets_in_range": {bias: sum(0 <= row[f"target_pc_plus_{bias}"] < extent for row in candidates)
                                 for bias in (4, 8)}}


def microcode_opcode_families(bodies):
    """Measure overlapping word windows and +4 B adjacencies in logical bodies."""
    def entropy(counts):
        total = sum(counts.values())
        return -sum((n/total) * math.log2(n/total) for n in counts.values())

    groups = defaultdict(list)
    previous, following = defaultdict(Counter), defaultdict(Counter)
    segments = {}
    for name, halves in bodies.items():
        words = [microcode_word(halves, i) for i in range(len(halves)-1)]
        counts = Counter(w >> 21 for w in words if w)
        segments[name] = {"nonzero_windows": counts.total(), "high11_entropy": entropy(counts)}
        for word in words:
            if word:
                groups[word >> 21].append(word)
        for left, right in zip(words, words[2:]):
            if left and right:
                following[left >> 21][right >> 21] += 1
                previous[right >> 21][left >> 21] += 1

    ranked = Counter({f: len(words) for f, words in groups.items()})
    top = {}
    for family, count in ranked.most_common(15):
        words = groups[family]
        fixed = ~(reduce(or_, words) ^ reduce(and_, words)) & 0x1FFFFF
        top[family] = {"windows": count, "modal_high16": Counter(w >> 16 for w in words).most_common(1)[0],
                       "bits_20_16_entropy": entropy(Counter((w >> 16) & 31 for w in words)),
                       "fixed_low21_mask": fixed, "fixed_low21_value": words[0] & fixed,
                       "preceding": next(iter(previous[family].most_common(1)), None),
                       "following": next(iter(following[family].most_common(1)), None)}
    return {"windows": ranked.total(), "distinct_families": len(ranked),
            "adjacent_pairs": sum(c.total() for c in following.values()), "segments": segments, "top": top}


def microcode_extended_immediate(high, middle, low):
    return ((high & 0x3FF) << 22) | (middle << 6) | ((low >> 5) & 63)


def microcode_copy_intervals(halfwords, data):
    """Recover loop operands and compare both data slices at the decoded offsets."""
    head = (0xA802, 0x0C82, 0xE83A, 0xE042, 0x3E02)
    loops = []
    for index in range(0x180, len(halfwords)-len(head)+1):
        if halfwords[index:index+len(head)] != head:
            continue
        operands = {}
        for i in range(max(0, index-16), index-1):
            consumer, low = halfwords[i:i+2]
            if consumer not in (0xA838, 0xE838) or low >> 11 not in (0x1E, 0x1F):
                continue
            value = (low >> 5) & 63
            if i >= 2 and halfwords[i-2] & 0xFC00 == 0xF800:
                value = microcode_extended_immediate(halfwords[i-2], halfwords[i-1], low)
            elif consumer == 0xE838 and i+2 < index and halfwords[i+2] >> 8 == 0x38:
                value |= (halfwords[i+2] & 255) << 6
            operands[low & 31] = value
        src, dst, size = (operands.get(reg) for reg in (0, 1, 2))
        loads = None
        if index+19 <= len(halfwords):
            loads = microcode_word(halfwords, index+13), microcode_word(halfwords, index+17)
        in_bounds = None not in (src, dst, size) and max(src, dst)+size <= len(data)
        a, b = (data[src:src+size], data[dst:dst+size]) if in_bounds else (b"", b"")
        loops.append({"offset": 2*index, "source": src, "destination": dst, "size": size,
                      "access_words": loads, "operand_pair_matches": loads == (0xC1C01C06, 0xC3001C26),
                      "in_bounds": in_bounds, "equal": in_bounds and a == b,
                      "nonzero_source_bytes": len(a) - a.count(0)})
    return loops


def shared_microcode_evidence(parts):
    """Recompute the five short programs' block, relative-field and copy evidence."""
    data_segments = dict(zip(MICROCODE, ("ipu_data", "rc_data", "nr_data", "hm_d_prog", "hr_d_prog")))
    branches, loops, bodies, logical = {}, {}, {}, {}
    for name in MICROCODE:
        raw = parts[name]
        end = len(raw.rstrip(b"\0"))
        extent = (end + 15) & ~15
        halves = decode_shared_microcode(raw)[:extent//2]
        branches[name] = {"raw_nonzero_end": end, "block_extent": extent,
                          **microcode_branches(raw, halves, extent)}
        loops[name] = microcode_copy_intervals(halves[:end//2], parts[data_segments[name]])
        bodies[name] = halves[0x180:end//2]
        if name in ("rc_code", "nr_code"):
            logical[name] = struct.pack(f"<{len(halves)}H", *halves)[:end]

    raw_rc, raw_nr = (parts[name].rstrip(b"\0") for name in ("rc_code", "nr_code"))
    signatures = {"raw": matching_microcode_signatures(raw_rc, raw_nr),
                  "logical": matching_microcode_signatures(logical["rc_code"], logical["nr_code"])}
    for result in signatures.values():
        result["cross_phase_windows"] = result["windows"] - result["phase_delta_mod16"].get(0, 0)
    intervals = [row for items in loops.values() for row in items if row["size"]]
    return {"evidence": "OFFLINE_VERIFIED", "halfword_index_xor": 7, "branches": branches,
            "signatures": signatures, "opcode_families": microcode_opcode_families(bodies),
            "copy_loops": loops, "nonempty_copy_intervals": len(intervals),
            "equal_copy_intervals": sum(row["operand_pair_matches"] and row["equal"] and
                                        row["nonzero_source_bytes"] > 0 for row in intervals)}


def stop_bit_scores(body, width):
    """Best single-bit separation of one channel from the other channels."""
    if width not in (4, 8, 16):
        raise ValueError("unsupported fixed block width")
    channels = width // 2
    best = None
    for phase in range(0, width, 2):
        count = (len(body) - phase) // width
        if count <= 0:
            continue
        words = [word for word, in struct.iter_unpack("<H", body[phase:phase+count*width])]
        columns = [words[i::channels] for i in range(channels)]
        bits = [[sum(word >> bit & 1 for word in col) for bit in range(16)] for col in columns]
        totals = [sum(col) for col in zip(*bits)]
        other_count = count * (channels - 1)
        for channel, col in enumerate(bits):
            for bit, yes in enumerate(col):
                other_yes = totals[bit] - yes
                score = (1 + abs(yes * (channels - 1) - other_yes) / other_count) / 2
                if best is None or score > best["balanced_accuracy"]:
                    best = {"phase": phase, "channel_byte_offset": 2*channel, "bit": bit,
                            "channel_set_total": [yes, count], "others_set_total": [other_yes, other_count],
                            "balanced_accuracy": score}
    return best


def public_packet_violations(body):
    """Count violations of necessary packet constraints in both LE32 phases."""
    results = {}
    orders = {"le": (0, 1, 2, 3), "be": (3, 2, 1, 0),
              "swap_halfwords": (2, 3, 0, 1), "swap_bytes_in_halfwords": (1, 0, 3, 2)}
    for phase in (0, 2):
        for name, order in orders.items():
            hexagon_byte, ti_byte = order[1], order[0]
            runs = (0, 0)
            violations = [0, 0]
            words = 0
            for offset in range(phase, len(body)-3, 4):
                h, t = runs
                runs = (h+1 if body[offset+hexagon_byte] >> 6 in (1, 2) else 0,
                        t+1 if body[offset+ti_byte] & 1 else 0)
                violations[0] += runs[0] >= 4
                violations[1] += runs[1] >= 8
                words += 1
            results[f"{phase}:{name}"] = {"hexagon_v5x": [violations[0], max(0, words-3)],
                                           "ti_c64x": [violations[1], max(0, words-7)]}
    return results


def matching_microcode_signatures(left, right):
    def index(data):
        offsets = defaultdict(list)
        for start in range(0x300, len(data)-31, 2):
            token = data[start:start+32]
            if token.count(0) < 16 and len(set(token)) >= 8:
                offsets[token].append(start)
        return {token: offsets[0] for token, offsets in offsets.items() if len(offsets) == 1}

    a, b = index(left), index(right)
    pairs = sorted((offset, b[token]) for token, offset in a.items() if token in b)
    return {"windows": len(pairs), "phase_delta_mod16": dict(sorted(Counter((x-y) % 16 for x, y in pairs).items()))}


def shared_run(left, right, a, b):
    if not (0 <= a < len(left) and 0 <= b < len(right)):
        raise ValueError("shared run starts outside segment")
    size = 0
    while a+size < len(left) and b+size < len(right) and left[a+size] == right[b+size]:
        size += 1
    maximal_start = a == 0 or b == 0 or left[a-1] != right[b-1]
    return {"offsets": [a, b], "bytes": size, "left_maximal": maximal_start, "phase_delta_mod16": (a-b) % 16}


def microcode_structure(parts):
    segments = {n: parts[n].rstrip(b"\0") for n in MICROCODE}
    slots = []
    for off in range(0, 0x300, 16):
        words = {n: list(struct.unpack_from("<4I", parts[n], off)) for n in MICROCODE}
        slots.append({"offset": off, "words": words, "nonzero": any(map(any, words.values())),
                      "differs": len({tuple(value) for value in words.values()}) > 1})
    reports = {}
    scales, aligned = Counter(), Counter()
    for name, data in segments.items():
        body = data[0x300:]
        candidates = {}
        for offset in range(0, len(data)-3, 2):
            word = stock.word(data, offset)
            fields = relative_microcode_word(word)
            if fields is None:
                continue
            units, low = fields
            candidates[offset] = {"target_pc_plus_4": offset+4+2*units, "displacement": 2*units, "low7": low}
            for scale in (2, 4, 8):
                scales[scale] += 0 <= offset+4+scale*units < len(data)
            for pc in (0, 4, 8):
                target = offset+pc+2*units
                aligned[pc] += 0 <= target < len(data) and target % 16 == 0
        halves = Counter(w for w, in struct.iter_unpack("<H", body[:len(body)//2*2]))
        high11 = {}
        for phase in (0, 2):
            words = [stock.word(body, off) for off in range(phase, len(body)-3, 4)]
            families = Counter(w >> 21 for w in words if w)
            high11[phase] = {"nonzero_words": sum(families.values()), "distinct": len(families),
                             "recurrent_counts": {v: families[v] for v in (0x741, 0x7C0, 0x1E6)}}
        reports[name] = {"body": [0x300, len(data)], "high11": high11,
                         "halfword_counts": {v: halves[v] for v in (0x3CC0, 0xF800)},
                         "relative_candidates": candidates,
                         "stop_bits": {w: stop_bit_scores(body, w) for w in (4, 8, 16)},
                         "public_isa_violations": public_packet_violations(body)}
    rc, nr = segments["rc_code"], segments["nr_code"]
    hm = reports["hm_c_prog"]["relative_candidates"][0x48]["displacement"]
    return {"slots": slots, "segments": reports, "prefix_46_sha256": {n: upd.sha256(parts[n][:46]) for n in MICROCODE},
            "relative_candidates": sum(len(r["relative_candidates"]) for r in reports.values()),
            "targets_in_range_by_scale": dict(scales), "aligned_targets_by_pc_bias": dict(aligned),
            "hm_target_by_pc_origin": {pc: pc+hm for pc in (0x40, 0x48, 0x4C)},
            "rc_nr_run": shared_run(rc, nr, 0xBE82, 0x6B90),
            "rc_nr_signatures": matching_microcode_signatures(rc, nr),
            "segments_excluded_in_all_orders": {
                key: [n for n, r in reports.items() if all(v[key][0] for v in r["public_isa_violations"].values())]
                for key in ("hexagon_v5x", "ti_c64x")},
            "status": dict.fromkeys(("packet_width", "stop_bit", "xm4_encoding", "mnemonics"), "UNKNOWN")}


def data_tables(parts):
    sparse = {}
    for name in ("rc_data", "nr_data"):
        pairs = [(i*4, value) for i, (value,) in enumerate(struct.iter_unpack("<I", parts[name])) if value]
        half = len(pairs)//2
        if not half or len(pairs) % 2:
            raise ValueError(f"{name}: uneven sparse table")
        delta = pairs[half][0] - pairs[0][0]
        if [(i+delta, v) for i, v in pairs[:half]] != pairs[half:]:
            raise ValueError(f"{name}: differing sparse copies")
        sparse[name] = {"nonzero_words": len(pairs), "copy_stride": delta,
                        "first_word": pairs[0][0], "last_word_end": pairs[half-1][0]+4}
    rc = list(struct.unpack_from("<9i", parts["rc_data"]))
    nr = parts["nr_data"]
    row = nr[0x20:0x38]
    positions = [i for i in range(0, len(nr)-len(row)+1, 4) if nr.startswith(row, i)]
    return {"ipu_nonzero_bytes": len(parts["ipu_data"]) - parts["ipu_data"].count(0),
            "sparse": sparse, "rc_first_3x3": rc, "nr_row_u16": list(struct.unpack("<12H", row)),
            "nr_row_offsets": positions}


RTTI = re.compile(rb"([0-9]{1,2})((?:XM4|CDNN)[A-Za-z0-9_]+)\0")


def rtti_names(data):
    return {m.start(): m[2].decode("ascii") for m in RTTI.finditer(data) if int(m[1]) == len(m[2])}


def rtti_addresses(data, siblings):
    """Vote on an aligned data origin using self-references to length-prefixed type names."""
    names = rtti_names(data)
    page_offsets = defaultdict(list)
    words = Counter(v for v, in struct.iter_unpack("<I", data) if v >> 24 == 0x84)
    for address in words:
        page_offsets[address & 4095].append(address)
    votes = defaultdict(set)
    for offset in names:
        for address in page_offsets[offset & 4095]:
            votes[address-offset].add(offset)
    ranked = sorted(votes, key=lambda b: (-len(votes[b]), b))
    if not ranked:
        raise ValueError("no RTTI address matches")
    base = ranked[0]
    locations = defaultdict(list)
    for offset, name in names.items():
        locations[name].append(offset)
    end = base + len(data.rstrip(b"\xff"))
    links = {name: sum(base <= v < end for v, in struct.iter_unpack("<I", buf))
             for name, buf in siblings.items()}
    return {"matched_base": base, "candidate_pages": len(votes), "name_locations": len(names),
            "distinct_names": len(locations), "matched_names": sorted(names[i] for i in votes[base]),
            "matched_pointers": sum(words[base+i] for i in votes[base]),
            "runner_up_matches": len(votes[ranked[1]]) if len(ranked) > 1 else 0,
            "repeated_name_deltas": sorted({b-a for offs in locations.values() for a,b in zip(offs, offs[1:])}),
            "words_linking_into_nonff_extent": links}


TYPE_INFO_NAMES = {b"N10__cxxabiv117__class_type_infoE": "class",
                   b"N10__cxxabiv120__si_class_type_infoE": "single",
                   b"N10__cxxabiv121__vmi_class_type_infoE": "multiple"}


def parse_hm_rtti(data, *, data_base, code_base, code_bytes):
    """Read both name copies and follow the primary RTTI records and inline virtual tables."""
    locations = defaultdict(list)
    for offset, name in rtti_names(data).items():
        locations[name].append(offset)
    if not locations or any(len(offsets) != 2 for offsets in locations.values()):
        raise ValueError("HM RTTI needs two locations per class name")
    strides = {b-a for a, b in locations.values()}
    if len(strides) != 1:
        raise ValueError("inconsistent HM RTTI copy stride")
    stride, = strides
    if stride % 4 or any(not a < stride <= b < 2*stride for a, b in locations.values()):
        raise ValueError("invalid HM RTTI copy geometry")
    first = bytes(data[:stride])
    name_addresses = {data_base+a: name for name, (a, _) in locations.items()}
    second_addresses = {address+stride for address in name_addresses}

    def type_name(address):
        off = address-data_base
        end = first.find(b"\0", off) if 0 <= off < stride else -1
        if end <= off or off < 0:
            raise ValueError("invalid HM RTTI name pointer")
        return first[off:end]

    classes, kinds = {}, {}
    for p in range(4, stride, 4):
        name = name_addresses.get(stock.word(first, p))
        if name is None:
            continue
        off = p-4
        table = stock.word(first, off)
        info = stock.word(first, table-data_base-4)-data_base
        if info % 4 or not 0 <= info <= stride-8:
            raise ValueError(f"invalid HM RTTI type information for {name}")
        kind = TYPE_INFO_NAMES.get(type_name(stock.word(first, info+4)))
        if kind is None or name in classes:
            raise ValueError(f"invalid or ambiguous HM RTTI record for {name}")
        kinds[table] = kind
        classes[name] = off
    if set(classes) != set(locations):
        raise ValueError("unreferenced HM RTTI class names")

    records = {}
    for off in range(0, stride-7, 4):
        table, name_pointer = struct.unpack_from("<2I", first, off)
        if table not in kinds or not data_base <= name_pointer < data_base+stride:
            continue
        kind = kinds[table]
        bases = []
        end = off+8
        flags = None
        if kind == "single":
            bases.append({"type_offset": stock.word(first, end)-data_base})
            end += 4
        elif kind == "multiple":
            flags, count = stock.word(first, end), stock.word(first, end+4)
            end += 8
            if not 0 < count <= (stride-end)//8:
                raise ValueError("invalid HM RTTI base count")
            for p in range(end, end+8*count, 8):
                pointer, offset_flags = struct.unpack_from("<2I", first, p)
                bases.append({"type_offset": pointer-data_base, "offset_flags": offset_flags})
            end += 8 * count
        vtable_address, methods = None, []
        if end+8 <= stride and struct.unpack_from("<2I", first, end) == (0, data_base+off):
            vtable_address = data_base+end+8
            for p in range(end+8, stride, 4):
                target = stock.word(first, p)-code_base
                if not 0 <= target < code_bytes:
                    break
                if target % 2:
                    raise ValueError("unaligned HM RTTI code pointer")
                methods.append(target)
        label = name_addresses.get(name_pointer) or type_name(name_pointer).decode("ascii")
        records[off] = {"name": label, "kind": kind, "name_pointer": name_pointer, "type_info_vtable": table,
                        "flags": flags, "bases": bases, "vtable_address": vtable_address, "methods": methods}
    if any(base["type_offset"] not in records for rec in records.values() for base in rec["bases"]):
        raise ValueError("HM RTTI references a missing base type")

    words = Counter(v for v, in struct.iter_unpack("<I", data[:len(data)//4*4]))
    class_records = [records[off] for off in classes.values()]
    layer_base = classes.get("CDNNLayer")
    return {"evidence": "OFFLINE_VERIFIED", "data_base": data_base, "code_base": code_base,
            "copy_stride": stride, "identical_prefix_bytes": shared_run(data, data, 0, stride)["bytes"],
            "primary_name_pointers": sum(words[p] for p in name_addresses),
            "secondary_name_pointers": sum(words[p] for p in second_addresses),
            "classes": classes, "class_kinds": dict(Counter(row["kind"] for row in class_records)),
            "class_vtables": sum(bool(row["methods"]) for row in class_records),
            "type_info_kinds": kinds, "records": records,
            "direct_cdnn_layer_types": [off for off, row in records.items()
                                        if row["kind"] == "single" and row["bases"][0]["type_offset"] == layer_base],
            "code_entries": sorted({p for row in records.values() for p in row["methods"]})}


def microcode_call_targets(halfwords, code_base, code_bytes):
    """Extract F8FF + 49Bh candidates and compare target signatures under three field shifts."""
    if code_base % 2 or not 0 <= code_bytes <= 2*len(halfwords):
        raise ValueError("invalid shared code target extent")
    sites = [(2*i, halfwords[i+1], microcode_word(halfwords, i+2))
             for i in range(len(halfwords)-3)
             if halfwords[i] == 0xF8FF and halfwords[i+2] >> 5 == 0x49B]
    by_shift = {}
    for shift in (6, 7, 8):
        targets = defaultdict(list)
        for offset, extension, word in sites:
            address = 0x80000000 | (extension << 15) | (((word >> shift) & 0x3FFF) << 1)
            targets[address].append(offset)
        inside = [(address-code_base)//2 for address in targets if 0 <= address-code_base < code_bytes]
        by_shift[shift] = {"unique_targets": len(targets), "in_range": len(inside),
                           "entry_marker": sum(halfwords[i:i+2] == (0xC401, 0x049B) for i in inside),
                           "preceded_by_3c10": sum(i > 0 and halfwords[i-1] == 0x3C10 for i in inside)}
        if shift == 7:
            resolved = dict(sorted(targets.items()))
    return {"sites": len(sites), "targets": resolved, "by_shift": by_shift}


def xm4_kernel_evidence(code, rtti, code_bytes):
    """Compare the first two XM4 method bodies to their data-side virtual table addresses."""
    if len(code) % 32 or not 0 < code_bytes <= len(code):
        raise ValueError("invalid HM code extent for XOR controls")
    halves = decode_shared_microcode(code)
    masks = (0, 1, 3, 7, 15)
    scores = {mask: [0, 0] for mask in masks}
    kernels = {}
    for name, off in rtti["classes"].items():
        if not name.startswith("XM4"):
            continue
        record = rtti["records"][off]
        methods = record["methods"]
        if len(methods) < 2 or record["vtable_address"] is None or max(methods[:2])+16 > code_bytes:
            raise ValueError(f"missing XM4 method body for {name}")
        matches = []
        for slot, (entry, ext, consumer) in enumerate(zip(methods[:2], (2, 0), (6, 2))):
            for mask in masks:
                words = tuple(halves[i ^ 7 ^ mask] for i in range(entry//2, entry//2+8))
                address = microcode_extended_immediate(words[ext], words[ext+1], words[consumer+1])
                hit = address == record["vtable_address"]
                scores[mask][slot] += hit
                if mask == 7:
                    matches.append({"entry_offset": entry, "address": address, "matches": hit,
                                    "halfwords": words})
        start = methods[1]
        frame = []
        for delta in (0xC, 0x36):
            p = start+delta
            word = microcode_word(halves, p//2) if p+4 <= min(methods[0], code_bytes) else None
            adjust = (signed((word >> 5) & 0x3FFF, 14)
                      if word is not None and word & 0xFFF8001F == 0xBC000000 else None)
            frame.append({"offset": p, "word": word, "adjustment": adjust})
        kernels[name] = {"vtable_address": record["vtable_address"], "slots": matches, "stack_fields": frame,
                         "stack_pair_matches": [f["adjustment"] for f in frame] == [-9, 9]}

    entries = rtti["code_entries"]
    short = [{"offset": a, "next_entry": b, "halfwords": halves[a//2:b//2]}
             for a, b in zip(entries, entries[1:]) if b-a == 6]
    return {"evidence": "OFFLINE_VERIFIED", "kernel_count": len(kernels), "self_rebuild_by_xor": scores,
            "kernels": kernels, "stack_pairs": sum(row["stack_pair_matches"] for row in kernels.values()),
            "six_byte_entries": short, "returns_3c10": sum(row["halfwords"][-1] == 0x3C10 for row in short),
            "returns_a838_f000_3c10": sum(row["halfwords"] == (0xA838, 0xF000, 0x3C10) for row in short),
            "calls_49b": microcode_call_targets(halves, rtti["code_base"], code_bytes)}


def parse_cdnn_layer_table(data):
    """Expose the checked CDNN layer records, including their tags and NUL-inclusive lengths."""
    model = cdnn_model(data)
    count_offset = model["graph_offset"]+0x20+stock.word(data, model["graph_offset"]+0x1C)
    layers = []
    for name, off in model["layer_name_offsets"].items():
        tag, size = struct.unpack_from("<2I", data, off-8)
        layers.append({"offset": off-8, "tag": tag, "name_bytes": size, "name": name, "name_offset": off})
    return {"evidence": "OFFLINE_VERIFIED", **model, "layer_count_offset": count_offset, "layers": layers}


WINDOWS = ("7b", "7c1407", "7c15", "7c16")
S5_PROBES = (0x7B000000, 0x7B020000, 0x7B004000, 0x7C14071C, 0x7C140720,
             0x7C140778, 0x7B193400)


def pc_literal_encodings(data):
    """Yield (instruction offset, pool offset, mode), including matches in data."""
    for match in re.finditer(b"[\x48-\x4f]", data):
        i = match.start()-1
        if i >= 0 and i % 2 == 0:
            yield i, ((i+4) & ~3) + 4*data[i], "T16"
    for match in re.finditer(rb"[\x5f\xdf]\xf8", data):
        i = match.start()
        if i % 2 == 0 and i+4 <= len(data):
            imm = struct.unpack_from("<H", data, i+2)[0] & 4095
            yield i, ((i+4) & ~3) + (imm if data[i] == 0xDF else -imm), "T32"
    for match in re.finditer(rb"[\x1f\x9f][\x05\x15\x25\x35\x45\x55\x65\x75\x85\x95\xa5\xb5\xc5\xd5\xe5]", data):
        i = match.start()-2
        if i >= 0 and i % 4 == 0:
            imm = struct.unpack_from("<H", data, i)[0] & 4095
            yield i, i+8 + (imm if data[i+2] == 0x9F else -imm), "A32"


def literal_pools(data):
    """Inventory aligned data words and syntactic PC-relative references to them."""
    pools = {}
    exact = Counter()
    for match in re.finditer(b"[\x7b\x7c]", data[3::4]):
        i = match.start()*4
        value = stock.word(data, i)
        if value >> 24 == 0x7B:
            window = "7b"
        elif value >> 8 == 0x7C1407:
            window = "7c1407"
        elif value >> 16 in (0x7C15, 0x7C16):
            window = f"{value >> 16:04x}"
        else:
            continue
        pools[i] = window
        exact[value] += 1
    counts = Counter(pools.values())
    refs = {w: Counter() for w in WINDOWS}
    for _, pool, mode in pc_literal_encodings(data):
        if pool in pools:
            refs[pools[pool]][mode] += 1
    probes = (*S5_PROBES, 0x7B000400)
    joined = Counter()
    for m in re.finditer(rb"[\x40-\x4f][\xf2\xf6]", data):
        i = m.start()
        if i % 2 or i+8 > len(data):
            continue
        low, dest, high, dest2 = struct.unpack_from("<4H", data, i)
        if high & 0xFBF0 != 0xF2C0 or (dest | dest2) & 0x8000 or (dest ^ dest2) & 0xF00:
            continue
        a = (low & 15) << 12 | (low & 0x400) << 1 | (dest >> 12 & 7) << 8 | dest & 255
        b = (high & 15) << 12 | (high & 0x400) << 1 | (dest2 >> 12 & 7) << 8 | dest2 & 255
        joined[a | b << 16] += 1
    return {"aligned_words": len(data)//4, "window_words": {k: counts[k] for k in WINDOWS},
            "literal_encoding_candidates": {w: {m: refs[w][m] for m in ("T16", "T32", "A32")} for w in WINDOWS},
            "exact_words": {f"{v:08x}": exact[v] for v in probes},
            "adjacent_thumb_movw_movt": {f"{v:08x}": joined[v] for v in probes}}


def image_anchors(hosts, apu):
    """Count two independent code signatures under four explicitly defined layouts."""
    result = {}
    for start in (0, 0x2000):
        region = apu[start:start+64]
        half = [region[i:i+2] for i in range(0, len(region), 2)]
        rev = [half[i^3] for i in range(len(half))]
        for order, words in (("stored", half), ("reversed", rev)):
            for swap in (False, True):
                needle = b"".join(w[::-1] if swap else w for w in words)
                label = f"{start:04x}_{order}_{'be' if swap else 'le'}"
                result[label] = {name: buf.count(needle) for name, buf in hosts.items()}
    return result


def host_evidence(parts):
    hosts = {n: parts[n] for n in HOSTS}
    program = hosts["program"]
    # Pinned instruction offsets in the stock program. Resolve their PC literals afresh.
    literals = {f"{off:x}": stock.thumb_literal(program, off)
                for off in (0x392618, 0x394720, 0x394728, 0x394752, 0x166316)}
    rows = objdump_rows(program[0x39471C:0x394752], 0x39471C, True)
    immediates = {f"{pc:x}": int(args.split("#")[1]) for pc, _, op, args in rows
                  if op.startswith("mov") and pc in (0x39472E, 0x394736, 0x39473E)}
    usb_labels = {}
    for off, expected in ((0x28D9DC, "usbcharge"), (0x28CE9A, "USBCHARGE"),
                          (0x28D8BC, "USB micon firm addr mismatch."), (0x28D8BE, "USBCHARGE")):
        h, h2 = struct.unpack_from("<HH", program, off)
        if h >> 11 == 20:
            delta = (h & 255)*4
        elif h & 0xFBFF in (0xF20F, 0xF2AF) and not h2 & 0x8000:
            delta = (h >> 10 & 1) << 11 | (h2 >> 12 & 7) << 8 | (h2 & 255)
            if h & 0xFBFF == 0xF2AF:
                delta = -delta
        else:
            raise ValueError("expected Thumb ADR of a component label")
        target = ((off+4) & ~3) + delta
        if not program.startswith(expected.encode()+b"\0", target):
            raise ValueError("unexpected component label")
        usb_labels[f"{off:x}"] = {"text_offset": target, "label": expected}
    overlapping = objdump_rows(hosts["postboot1"][0x59BA8:0x59BB4], 0x59BA8, True)
    post5_strings = {off: hosts["postboot5"][off:off+length].decode("ascii")
                     for off, length in ((0x45C4C, 15), (0x626B0, 6))}
    markers = ("MML_MEMORY_TYPE_APU0_CH0", "MML_MEMORY_TYPE_APU0_CH1", "APU0_SUB",
               "HandHeldModeSW", "USBCHARGE", "usbcharge", "USB micon firm addr mismatch.")
    return {"hosts": {n: literal_pools(b) for n, b in hosts.items()}, "program_literal_values": literals,
            "program_immediate_values": immediates, "usb_label_operands": usb_labels,
            "postboot1_overlapping_halfword": [r for r in overlapping if r[0] in (0x59BA8, 0x59BB0)],
            "postboot5_candidate_strings": post5_strings,
            "apu_signatures": image_anchors(hosts, parts["apu0_code_i"]),
            "strings": {n: {s: {"ascii": b.count(s.encode()+b"\0"),
                                 "utf16le": b.count(s.encode("utf-16-le")+b"\0\0")}
                            for s in markers} for n,b in hosts.items()}}


def component_bindings(parts, inventory):
    # These sites are literal loads in code, not occurrences of a guessed address
    # in a data pool. The DDR fields for HM were recovered at structure setup.
    sites = (
        ("apu0_data_i", "program", 0x39260E, None),
        ("apu0_code_i", "program", 0x39261E, 0x392618),
        ("nr_code", "postboot3", 0x16022, 0x16030),
        ("nr_data", "postboot3", 0x16024, 0x1604A),
        ("rc_code", "postboot3", 0x16028, 0x16030),
        ("rc_data", "postboot3", 0x1602A, 0x1604A),
        ("hm_c_prog", "program", 0x4DF654, 0x4DF652),
        ("hm_d_prog", "program", 0x4DF664, 0x4DF660),
        ("hm_c_ddr", "program", 0x4DF682, 0x4DF51C),
        ("hm_d_ddr", "program", 0x4DF698, 0x4DF526),
        ("hr_c_prog", "program", 0x431376, 0x431370),
        ("hr_d_prog", "program", 0x431386, 0x431384),
        ("hr_c_ddr", "program", 0x431394, 0x431390),
        ("usbcharge", "program", 0x28D804, None),
    )
    bindings = {}
    for name, host, address_site, buffer_site in sites:
        region = parts[host]
        mapped = stock.thumb_literal(region, address_site)
        item = {"host": host, "source_load_offset": address_site, "source_alias": mapped,
                "descriptor_delta": mapped-inventory[name]["p14"]}
        if buffer_site is not None:
            item.update(buffer_load_offset=buffer_site, buffer=stock.thumb_literal(region, buffer_site))
        elif name == "apu0_data_i":
            off = 0x392608
            [(pc, _, op, args)] = objdump_rows(region[off:off+4], off, True)
            if (pc, op) != (off, "mov.w") or not re.fullmatch(r"r1, #\d+", args):
                raise ValueError("unexpected APU data buffer operand")
            item.update(buffer_load_offset=off, buffer=int(args.split("#")[1]))
        bindings[name] = item
    biases = {a["descriptor_delta"] for a in bindings.values()}
    if len(biases) != 1:
        raise ValueError("inconsistent component address correspondence")
    bias, = biases
    ipu = {}
    for name in ("ipu_data", "ipu_code"):
        address = inventory[name]["p14"]+bias
        word = re.escape(struct.pack("<I", address))
        ipu[name] = {"predicted_alias": address, "aligned_literal_counts": {
            n: sum(m.start() % 4 == 0 for m in re.finditer(word, parts[n])) for n in HOSTS}}
    return {"observed": bindings, "alias_minus_descriptor": bias, "ipu_prediction_only": ipu,
            "postboot3_code_window": stock.thumb_literal(parts["postboot3"], 0x1603A),
            "postboot3_data_window": stock.thumb_literal(parts["postboot3"], 0x1605A)}


def unpack_initializers(source, limit):
    """Decode the MCU startup literal/back-reference stream into bounded RAM."""
    pos = 0
    result = bytearray()

    def octet():
        nonlocal pos
        if pos == len(source):
            raise ValueError("truncated initializer token")
        pos += 1
        return source[pos - 1]

    while pos < len(source):
        control = octet()
        literals = control & 3
        if not literals:
            literals = octet() + 3
        literals -= 1
        copies = control >> 4
        if copies == 15:
            copies += octet()
        if pos + literals > len(source) or len(result) + literals > limit:
            raise ValueError("initializer literal outside bounds")
        result.extend(source[pos:pos + literals])
        pos += literals
        if copies:
            low = octet()
            high = (control >> 2) & 3
            if high == 3:
                high = octet()
            distance = (high << 8) | low
            copies += 2
            if not 0 < distance <= len(result) or len(result) + copies > limit:
                raise ValueError("initializer reference outside bounds")
            for _ in range(copies):
                result.append(result[-distance])
    return bytes(result)


CORE_NAMES = ("MSP", "Reset", "NMI", "HardFault", *("Reserved",)*7, "SVC",
              "Reserved", "Reserved", "PendSV", "SysTick")
# Peripheral labels are a comparison against ST's L072xx table.
IRQ_NAMES = ("WWDG", "PVD", "RTC", "FLASH", "RCC_CRS", "EXTI0_1", "EXTI2_3", "EXTI4_15",
             "TSC", "DMA1_Ch1", "DMA1_Ch2_3", "DMA1_Ch4_7", "ADC1_COMP", "LPTIM1",
             "USART4_5", "TIM2", "TIM3", "TIM6_DAC", "TIM7", "Reserved", "TIM21", "I2C3",
             "TIM22", "I2C1", "I2C2", "SPI1", "SPI2", "USART1", "USART2", "RNG_LPUART1",
             "Reserved", "USB")


def usb_payload(section):
    size = stock.usb_header(section)["field_0x0c"]
    stock.usb_payload_extent(section, size)
    link = stock.usb_link_evidence(section, size)
    return section[16:16+size], link["payload_link_base"]


def mcu_listing(payload, base):
    return read_with_tool(payload, ["arm-none-eabi-objdump", "-D", "-z", "-EL", "-b", "binary",
                                    "-m", "armv6-m", "-M", "force-thumb", f"--adjust-vma={base}",
                                    "{image}"]).decode("ascii")


def parse_listing(listing, payload, base, *, thumb=True):
    """Require contiguous addresses and reproduce each objdump row's actual bytes."""
    position = 0
    rows = {}
    count = (1, 2) if thumb else (1,)
    width = 2 if thumb else 4
    unit_pattern = re.compile(rf"[0-9a-f]{{{2*width}}}")
    for line in listing.splitlines():
        fields = line.strip().split("\t")
        if len(fields) < 3 or not re.fullmatch(r"[0-9a-f]+:", fields[0]):
            continue
        units = fields[1].split()
        if len(units) not in count or any(not unit_pattern.fullmatch(unit) for unit in units):
            raise ValueError("unexpected ARM objdump encoding")
        raw = b"".join(int(unit, 16).to_bytes(width, "little") for unit in units)
        if int(fields[0][:-1], 16) != base+position or payload[position:position+len(raw)] != raw:
            raise ValueError("objdump address or instruction bytes differ")
        op = fields[2].strip() or "undefined"
        args = fields[3].split("@")[0].strip() if len(fields) > 3 else ""
        rows[position] = (op, args, len(raw))
        position += len(raw)
    tail = payload[position:]
    if tail and (len(tail) != 1 or f"Address 0x{base+position:x} is out of bounds." not in listing):
        raise ValueError("unaccounted objdump bytes")
    sizes = Counter(row[2] for row in rows.values())
    return rows, {"input_bytes": len(payload), "listing_bytes": position, "linear_rows": len(rows),
                  "two_byte_rows": sizes[2], "four_byte_rows": sizes[4],
                  "undefined_rows": sum(op == "undefined" for op, _, _ in rows.values()),
                  "trailing_octet": tail.hex(), "payload_sha256": upd.sha256(payload)}


def vector_table(payload, base):
    vectors = []
    for slot, name in enumerate((*CORE_NAMES, *IRQ_NAMES)):
        value = stock.word(payload, 4*slot)
        if slot == 0:
            if value >> 24 != 0x20 or value % 8:
                raise ValueError("invalid initial stack")
            kind = "stack"
        elif not value:
            kind = "zero"
        else:
            offset = (value & ~1) - base
            if not value & 1 or not 0 <= offset <= len(payload)-2:
                raise ValueError("vector outside linked Thumb image")
            kind = "self_loop" if payload[offset:offset+2] == b"\xfe\xe7" else "handler"
        vectors.append({"slot": slot, "name": name, "value": value, "kind": kind})
    return vectors


def operand(rows, offset, mnemonic):
    op, args, _ = rows[offset]
    if op != mnemonic:
        raise ValueError(f"unexpected {op} at payload +{offset:x}")
    return args


def imm(rows, offset, mnemonic, register):
    args = operand(rows, offset, mnemonic)
    match = re.fullmatch(re.escape(register) + r", #(\d+)", args)
    if not match:
        raise ValueError(f"unexpected immediate at payload +{offset:x}")
    return int(match[1])


def startup_data(payload, base, rows):
    reset = (stock.word(payload, 4) & ~1) - base
    sysinit = (stock.thumb_literal(payload, reset) & ~1) - base
    crt = (stock.thumb_literal(payload, reset+4) & ~1) - base
    runtime = int(operand(rows, crt+8, "bl"), 16) - base
    init = int(operand(rows, runtime+8, "bl"), 16) - base
    main = int(operand(rows, runtime+22, "bl"), 16) - base
    # Thumb high-register ADD reads the instruction address + 4 as PC.
    start = init + 4+4 + stock.thumb_literal(payload, init+2) + imm(rows, init+6, "adds", "r1")
    end = init + 10+4 + stock.thumb_literal(payload, init+8) + imm(rows, init+12, "adds", "r4")
    if end-start != 32 or not 0 <= start <= len(payload)-32:
        raise ValueError("unexpected startup directory extent")
    zero_rel, zero_size, zero_base, terminator, unpack_rel, displacement, packed_len, ram_base = (
        struct.unpack_from("<iIIIiIII", payload, start))
    src = start+20+displacement
    size = packed_len >> 1
    gap = zero_base-ram_base
    if terminator or packed_len & 1 or src+size > len(payload) or not 0 < gap <= len(payload):
        raise ValueError("unexpected initializer bounds")
    ram = unpack_initializers(payload[src:src+size], gap)
    if len(ram) != gap:
        raise ValueError("incomplete initialized data")
    return ram, {"reset_offset": reset, "system_init": sysinit, "system_init_literal": stock.thumb_literal(payload, sysinit),
                 "c_runtime": crt, "runtime_entry": runtime, "init_dispatch": init, "application_entry": main,
                 "directory_offset": start, "zero_handler": (start+zero_rel) & ~1, "bss_size": zero_size,
                 "unpack_handler": (start+16+unpack_rel) & ~1, "packed_start": src, "packed_bytes": size,
                 "ram_base": ram_base, "ram_bytes": len(ram), "ram_sha256": upd.sha256(ram)}


def configuration(data, off):
    if off < 0 or data[off:off+2] != b"\x09\x02" or off+9 > len(data):
        raise ValueError("invalid configuration header")
    end = off + struct.unpack_from("<H", data, off+2)[0]
    if not off+9 <= end <= len(data):
        raise ValueError("configuration outside initialized data")
    result = {"bytes": end-off, "configuration": data[off+5], "attributes": data[off+7],
              "max_power_2ma": data[off+8]}
    pos = off+9
    types = []
    while pos < end:
        if pos+2 > end:
            raise ValueError("truncated USB descriptor")
        size, kind = data[pos:pos+2]
        if size < 2 or pos+size > end:
            raise ValueError("malformed USB descriptor")
        d = data[pos:pos+size]
        if kind == 4 and size == 9:
            result["interface_class"] = d[5]
        elif kind == 0x21 and size == 9 and d[5:7] == b"\x01\x22":
            result["hid_bcd"] = int.from_bytes(d[2:4], "little")
            result["declared_report_bytes"] = int.from_bytes(d[7:9], "little")
        elif kind == 5 and size == 7:
            result["endpoint"] = {"address": d[2], "attributes": d[3],
                                  "max_packet": int.from_bytes(d[4:6], "little"), "interval": d[6]}
        types.append(kind)
        pos += size
    if types != [4, 0x21, 5] or result.get("interface_class") != 3 or "declared_report_bytes" not in result:
        raise ValueError("unexpected stock HID configuration")
    return result


def hid_report(payload, base, ram, origin, rows):
    # Independently follow the configuration getter and the class setup callback.
    conf = stock.thumb_literal(payload, 0x10676)-origin
    stride = imm(rows, 0x10680, "adds", "r0")
    configs = [configuration(ram, conf+i*stride) for i in range(2)]
    get_report = 0x1063C
    setup_ptr = struct.pack("<I", (base+0x105D8) | 1)
    records = [i-8 for i in range(8, len(ram)-48, 4) if ram.startswith(setup_ptr, i)
               and ram[i+32:i+44] == struct.pack("<I", (base+0x10674) | 1)*3]
    if len(records) != 1:
        raise ValueError("HID callback table missing or ambiguous")
    kind = imm(rows, get_report, "cmp", "r4")
    cap = imm(rows, get_report+10, "movs", "r2")
    if (kind != 0x22 or imm(rows, get_report+6, "cmp", "r2") != cap
            or int(operand(rows, get_report+8, "ble.n"), 16) != base+get_report+12
            or operand(rows, get_report+4, "ldrh") != "r2, [r1, #6]"
            or operand(rows, get_report+12, "movs") != "r3, r5"
            or int(operand(rows, 0x1064A, "b.n"), 16) != base+0x1065A
            or operand(rows, 0x1065A, "movs") != "r1, r3"
            or int(operand(rows, 0x1065C, "b.n"), 16) != base+0x10664
            or rows[0x10664][0] != "bl"):
        raise ValueError("unexpected HID response length selection")
    off = stock.thumb_literal(payload, get_report-2)-origin
    if not 0 <= off <= len(ram)-cap:
        raise ValueError("HID response outside initialized data")
    body = ram[off:off+cap]
    if len(body) != 2 or body[0] != 0x05:
        raise ValueError("unexpected HID short-item layout")
    return {"configurations": configs, "config_ram_offsets": [conf, conf+stride], "class_ram_offset": records[0],
            "response_ram_offset": off, "response_cap": cap, "response_hex": body.hex(),
            "global_usage_page": body[1], "main_items": 0, "report_fields": 0}


CONDITIONAL = {"beq", "bne", "bcs", "bcc", "bhs", "blo", "bmi", "bpl", "bvs", "bvc",
               "bhi", "bls", "bge", "blt", "bgt", "ble"}


# Half-open offsets in the unmodified segments. Some tail branches precede
# other paths of the same routine; stopping at the first return loses those paths.
HOST_SPANS = {
    "program": ((0x392604, 0x392624), (0x3946E6, 0x39487A), (0x163E60, 0x163E64),
                (0x1662E0, 0x16640E), (0x431370, 0x4313A2), (0x4DF64A, 0x4DF70C),
                (0x4DF5E6, 0x4DF64A), (0x4A62F4, 0x4A631A), (0x442F20, 0x442F86)),
    "postboot3": ((0x16010, 0x16076), (0x16076, 0x160A2), (0x160A2, 0x160BC),
                  (0x160BC, 0x160C2), (0x160C2, 0x16220)),
    "postboot1": ((0xAB184, 0xAB188),),
}


def checked_host_span(data, base, start, end, *, thumb=True):
    listing = disassembly(data, start, end-start, base, thumb=thumb)
    rows, coverage = parse_listing(listing, data[start:end], base+start, thumb=thumb)
    if coverage["listing_bytes"] != end-start or coverage["undefined_rows"]:
        raise ValueError(f"incomplete host disassembly at +{start:x}")
    return {start+k: v for k, v in rows.items()}, coverage


def host_flow(rows, base, start, end):
    """Follow both sides of conditional branches. Keep calls and outbound tails distinct."""
    pending = [start]
    seen, calls, tails, returns, back = set(), {}, {}, [], []
    while pending:
        pc = pending.pop()
        if pc in seen:
            continue
        if pc not in rows:
            raise ValueError(f"host control flow enters a missing instruction at +{pc:x}")
        seen.add(pc)
        op, args, width = rows[pc]
        op = op.split(".")[0]
        if op in ("bl", "blx"):
            calls[pc] = int(args, 16) if args.startswith("0x") else args
        elif op in ("b", "cbz", "cbnz") or op in CONDITIONAL:
            va = int(args.split(", ")[-1], 16)
            target = va-base
            if start <= target < end:
                pending.append(target)
                if target <= pc:
                    back.append([pc, target])
            else:
                tails[pc] = va
            if op == "b":
                continue
        elif ((op in ("pop", "ldmia") and args.endswith("pc}"))
              or (op == "bx" and args == "lr")):
            returns.append(pc)
            continue
        elif op in ("bx", "tbb", "tbh", "undefined") or args.startswith("pc,"):
            raise ValueError(f"unresolved host control flow at +{pc:x}")
        pending.append(pc+width)
    return {"reachable_rows": len(seen), "return_sites": sorted(returns), "calls": dict(sorted(calls.items())),
            "outbound_branches": dict(sorted(tails.items())), "backward_branches": sorted(back)}


def loaded_literal(data, offset, op, args):
    if op.split(".")[0] != "ldr":
        return None
    match = re.fullmatch(r"\w+, \[pc(?:, #(-?\d+))?\]", args)
    if not match:
        return None
    pool = ((offset+4) & ~3) + int(match[1] or 0)
    return {"pool_offset": pool, "value": stock.word(data, pool)}


def host_bodies(parts):
    """Index complete GNU listings at linked addresses and independently check their control flow."""
    summaries, bodies = {}, {}
    for name, spans in HOST_SPANS.items():
        base, data = SEGMENT_BASES[name], parts[name]
        bodies[name] = {}
        summaries[name] = []
        for start, end in spans:
            rows, coverage = checked_host_span(data, base, start, end)
            flow = host_flow(rows, base, start, end)
            if flow["reachable_rows"] != len(rows):
                raise ValueError(f"unreachable linear rows in {name} +{start:x}")
            bodies[name].update(rows)
            summaries[name].append({"start": start, "end": end, "linked_entry": base+start,
                                    **coverage, **flow})
    return summaries, bodies


def format_host_listing(parts, summaries, bodies):
    lines = []
    for name, spans in summaries.items():
        base, data = SEGMENT_BASES[name], parts[name]
        for span in spans:
            start, end = span["start"], span["end"]
            lines.append(f"{name} +{start:06x}..+{end:06x} (end exclusive), Thumb, SHA-256 {span['payload_sha256']}")
            pc = start
            while pc < end:
                op, args, width = bodies[name][pc]
                literal = loaded_literal(data, pc, op, args)
                note = "" if literal is None else f"  @ pool +{literal['pool_offset']:x} = 0x{literal['value']:08x}"
                lines.append(f"+{pc:06x}  {base+pc:08x}  {data[pc:pc+width].hex():8s}  {op:9s} {args}{note}")
                pc += width
    return "\n".join(lines)


def host_accesses(parts, bodies):
    program, post = bodies["program"], bodies["postboot3"]

    def literal(name, pc):
        op, args, _ = bodies[name][pc]
        return loaded_literal(parts[name], pc, op, args)["value"]

    def displacement(rows, pc, mnemonic, operands):
        args = operand(rows, pc, mnemonic)
        match = re.fullmatch(re.escape(operands)+r", #(\d+)", args)
        if not match:
            raise ValueError(f"unexpected address calculation at +{pc:x}")
        return int(match[1])

    # All three pointers are inside one routine. A stored pointer and an
    # address used as a store destination describe different memory effects.
    mailbox = literal("program", 0x394752)
    next_base = literal("program", 0x3947AA)
    published = next_base + displacement(program, 0x3947AC, "adds", "r1")
    second = published - displacement(program, 0x3947B0, "subs", "r1, r1")
    polls = []
    for pc, reg, ptr, address in ((0x394754, "r1", "r0", mailbox), (0x3947B2, "r2", "r1", second)):
        if (operand(program, pc, "ldr") != f"{reg}, [{ptr}, #0]" or
                operand(program, pc+2, "cmp") != f"{reg}, #0" or
                int(operand(program, pc+4, "beq.n"), 16) != SEGMENT_BASES["program"]+pc):
            raise ValueError(f"unexpected polling loop at +{pc:x}")
        polls.append({"read_site": pc, "address": address, "width": 4, "repeat_if_equal": 0,
                      "branch_site": pc+4})
    control = literal("program", 0x1662E4)
    alternate = control + displacement(program, 0x1662F0, "add.w", "r9, r8")
    entry_words = [literal("program", pc) + displacement(program, pc+2, "adds", "r0")
                   for pc in (0x166316, 0x166320)]
    records = literal("postboot3", 0x16014)
    data_record = records-displacement(post, 0x16016, "sub.w", "r4, r5")
    for rows, pc, op, args in (
            (program, 0x3947AE, "str", "r0, [r1, #0]"), (program, 0x1662FA, "ldr", "r0, [r0, #0]"),
            (program, 0x166312, "str", "r0, [r1, #0]"), (program, 0x166332, "str", "r0, [r1, #0]"),
            (program, 0x166346, "str", "r0, [r1, #0]"), (program, 0x166400, "str", "r0, [r1, #0]"),
            (program, 0x1663D4, "ldr.w", "ip, [r3, r0, lsl #2]"),
            (program, 0x1663D8, "str.w", "ip, [r7, r0, lsl #2]"),
            (post, 0x1603E, "stmia.w", "r5, {r1, r7, r8}"), (post, 0x1605C, "stmia.w", "r4, {r1, r7, r8}"),
            (post, 0x1603C, "str", "r4, [r5, #12]"), (post, 0x16062, "str", "r1, [r4, #12]")):
        if operand(rows, pc, op) != args:
            raise ValueError(f"unexpected host memory operand at +{pc:x}")
    return {"polls": polls, "published_pointer": {"write_site": 0x3947AE, "address": published, "width": 4},
            "control_selection": {"zero": control, "nonzero": alternate, "read_site": 0x1662FA,
                                  "write_sites": [0x166312, 0x166346, 0x166400],
                                  "saved_word_or": [displacement(program, pc, "orr.w", "r0, r0")
                                                    for pc in (0x166300, 0x166308, 0x16633C)],
                                  "saved_word_bic": displacement(program, 0x1663F6, "bic.w", "r0, r0")},
            "shifted_word": {"zero": entry_words[0], "nonzero": entry_words[1], "write_site": 0x166332,
                             "right_shift": displacement(program, 0x16632A, "lsrs", "r0, r0")},
            "postboot3_records": [
                {"address": records, "write_site": 0x1603E, "fields": [literal("postboot3", 0x1603A),
                 literal("postboot3", 0x16030), imm(post, 0x1602C, "mov.w", "r8"), data_record]},
                {"address": data_record, "write_site": 0x1605C, "fields": [literal("postboot3", 0x1605A),
                 literal("postboot3", 0x1604A), imm(post, 0x1604C, "mov.w", "r8"), imm(post, 0x16060, "movs", "r1")]}]}


def wide_transfer_edges(data, base, targets, *, conditional=True):
    for m in re.finditer(rb"[\xf0-\xf7]", data[1::2]):
        off = 2*m.start()
        if off+4 > len(data):
            continue
        first, second = struct.unpack_from("<HH", data, off)
        form = second & 0xD000
        pc = base+off+4
        sign = first >> 10 & 1
        j1, j2 = second >> 13 & 1, second >> 11 & 1
        if form == 0x8000 and conditional and (first >> 6 & 15) < 14:
            delta = signed(sign << 20 | j2 << 19 | j1 << 18 | (first & 63) << 12 | (second & 2047) << 1, 21)
            target = (pc + delta) & 0xFFFFFFFF
            if target in targets:
                yield base+off, target, "T32", "Bcc.w"
            continue
        if form not in (0x9000, 0xC000, 0xD000) or (form == 0xC000 and second & 1):
            continue
        i1 = 1 ^ sign ^ j1
        i2 = 1 ^ sign ^ j2
        delta = (i1 << 23 | i2 << 22 | (first & 1023) << 12 | (second & 2047) << 1) - (sign << 24)
        target = ((pc & ~3 if form == 0xC000 else pc) + delta) & 0xffffffff
        if target in targets:
            yield base+off, target, "T32", {0x9000: "B.w", 0xC000: "BLX", 0xD000: "BL"}[form]


def wide_transfers(data, base, targets):
    """Scan aligned Thumb BL, immediate BLX and unconditional B.W."""
    found = {target: [] for target in targets}
    for site, target, _, _ in wide_transfer_edges(data, base, found, conditional=False):
        found[target].append(site-base)
    return found


def direct_edges(data, base, targets):
    """Report aligned encoding candidates as (site VA, target VA, ISA, kind)."""
    edges = list(wide_transfer_edges(data, base, targets))
    for m in re.finditer(rb"[\xb1\xb3\xb9\xbb\xd0-\xdd\xe0-\xe7]", data[1::2]):
        offset = 2*m.start()
        half, = struct.unpack_from("<H", data, offset)
        if half & 0xF800 == 0xE000:
            delta, kind = signed((half & 2047) << 1, 12), "B.n"
        elif half & 0xF000 == 0xD000:
            delta, kind = signed((half & 255) << 1, 9), "Bcc.n"
        else:
            delta, kind = (half & 0x200) >> 3 | (half & 0xF8) >> 2, "CBZ/CBNZ"
        site = base+offset
        target = (site+4+delta) & 0xFFFFFFFF
        if target in targets:
            edges.append((site, target, "T16", kind))
    for m in re.finditer(rb"[\x0a\x0b\x1a\x1b\x2a\x2b\x3a\x3b\x4a\x4b\x5a\x5b\x6a\x6b\x7a\x7b\x8a\x8b\x9a\x9b\xaa\xab\xba\xbb\xca\xcb\xda\xdb\xea\xeb\xfa\xfb]", data[3::4]):
        offset = 4*m.start()
        word = stock.word(data, offset)
        site = base+offset
        delta = (word & 0xFFFFFF) << 2
        if word >> 28 == 15:
            delta |= word >> 23 & 2
            kind = "BLX"
        else:
            kind = "BL" if word & 0x1000000 else "B"
        target = (site+8+signed(delta, 26)) & 0xFFFFFFFF
        if target in targets:
            edges.append((site, target, "A32", kind))
    return sorted(edges)


def word_offsets(data, value):
    token = struct.pack("<I", value)
    start = data.find(token)
    while start != -1:
        yield start
        start = data.find(token, start+1)


def adr_references(data, base, targets):
    """Report Thumb16, Thumb ADDW/SUBW and A32 ADR encoding candidates."""
    hits = []
    for m in re.finditer(rb"[\xa0-\xa7]", data[1::2]):
        off = 2*m.start()
        target = ((base+off+4) & ~3) + 4*data[off]
        if target in targets:
            hits.append((off, target, "T16"))
    for m in re.finditer(rb"\x0f[\xf2\xf6]|\xaf[\xf2\xf6]", data):
        off = m.start()
        if off % 2 or off+4 > len(data):
            continue
        a, b = struct.unpack_from("<HH", data, off)
        if b & 0x8000:
            continue
        imm = (a & 0x400) << 1 | (b & 0x7000) >> 4 | b & 255
        target = (((base+off+4) & ~3) + (-imm if a & 128 else imm)) & 0xFFFFFFFF
        if target in targets:
            hits.append((off, target, "T32"))
    for m in re.finditer(rb"[\x4f\x8f][\x02\x12\x22\x32\x42\x52\x62\x72\x82\x92\xa2\xb2\xc2\xd2\xe2]", data):
        off = m.start()-2
        if off < 0 or off % 4:
            continue
        word = stock.word(data, off)
        octet, rotate = word & 255, (word >> 7) & 30
        imm = ((octet >> rotate) | (octet << (32-rotate))) & 0xFFFFFFFF
        target = (base+off+8 + (imm if word & 0x800000 else -imm)) & 0xFFFFFFFF
        if target in targets:
            hits.append((off, target, "A32"))
    return sorted(hits)


def scatter_source(scatter, va, size):
    """Invert a complete copy/zero destination interval."""
    if size <= 0:
        raise ValueError("invalid scatter access width")
    for row in scatter:
        if row["destination"] <= va and va+size <= row["destination"]+row["size"]:
            return {"operation": row["operation"],
                    "source_va": row["r0"]+va-row["destination"] if row["operation"] == "copy" else None}
    return None


def ipu_immediate_candidates(data):
    """Inventory immediate arithmetic and ARM MOVT, including code-shaped data."""
    wanted = (0x20000, 0x60000, 0x3EDC0000)
    arithmetic = {value: {"T32": 0, "A32": 0} for value in wanted}
    for match in re.finditer(rb"[\xf1\xf2\xf5\xf6]", data[1::2]):
        off = 2*match.start()
        if off+4 > len(data):
            continue
        a, b = struct.unpack_from("<HH", data, off)
        if b & 0x8000 or a & 0xFBE0 not in (0xF100, 0xF1A0, 0xF200, 0xF2A0):
            continue
        imm = (a & 0x400) << 1 | (b & 0x7000) >> 4 | b & 255
        if not a & 0x200:
            if imm < 1024:
                imm = (imm & 255) * (1, 0x10001, 0x1000100, 0x1010101)[imm >> 8]
            else:
                value, rotation = 128 | (imm & 127), imm >> 7
                imm = ((value >> rotation) | (value << (32-rotation))) & 0xFFFFFFFF
        if imm in arithmetic:
            arithmetic[imm]["T32"] += 1
    movt = []
    for match in re.finditer(rb"[\x02\x03\x12\x13\x22\x23\x32\x33\x42\x43\x52\x53\x62\x63\x72\x73\x82\x83\x92\x93\xa2\xa3\xb2\xb3\xc2\xc3\xd2\xd3\xe2\xe3]", data[3::4]):
        off = 4*match.start()
        word = stock.word(data, off)
        if word & 0x0FF00000 == 0x03400000:
            upper = (word >> 4 & 0xF000) | (word & 0xFFF)
            if upper in (0x43A8, 0x43AA, 0x43AE, 0x04CE, 0x04D2):
                movt.append({"offset": off, "high16": upper, "register": word >> 12 & 15})
        if word & 0x0FE00000 in (0x02400000, 0x02800000):
            value, rotation = word & 255, (word >> 7) & 30
            imm = ((value >> rotation) | (value << (32-rotation))) & 0xFFFFFFFF
            if imm in arithmetic:
                arithmetic[imm]["A32"] += 1
    return {"add_sub_counts": arithmetic, "a32_movt_candidates": movt}


def ipu_table_shapes(data, width, sources, sizes):
    """Test two source/size rows without assuming their alignment or common base."""
    matches = []
    for source, size in zip(sources, sizes, strict=True):
        word, length = (v.to_bytes(width, "little") for v in (source, size))
        keys = set()
        off = data.find(word)
        while off >= 0:
            for delta in range(-12, 13, width):
                if delta and off+delta >= 0 and data.startswith(length, off+delta):
                    keys.add((off, delta))
            off = data.find(word, off+1)
        matches.append(keys)
    a, b = matches
    pairs = sum((off+distance, delta) in b for off, delta in a
                for distance in range(-36, 37, width) if distance)
    return {"row_matches": [len(a), len(b)], "two_row_matches": pairs}


def movt_seed_sites(data, seeds):
    upper = {v >> 16 for v in seeds}
    hits = []
    for m in re.finditer(rb"[\xc0-\xcf][\xf2\xf6]", data):
        pc = m.start()
        if pc % 2 or pc+4 > len(data):
            continue
        hi, lo = struct.unpack_from("<HH", data, pc)
        imm16 = (hi & 15) << 12 | (hi & 0x400) << 1 | (lo >> 12 & 7) << 8 | (lo & 255)
        if not lo & 0x8000 and imm16 in upper:
            hits.append({"site": pc, "high16": imm16, "register": lo >> 8 & 15})
    return hits


def loader_arguments(data, rows, base, start, end, targets):
    """Propagate finite sets of constants in the reviewed Thumb copy callers.

    An absent register is unknown. A join retains a register only when every
    incoming path has a value. Loads from mutable memory and call results are
    unknown. Conditions fork; no device state or instruction is executed.
    """
    incoming, pending, arguments = {start: {}}, [start], {}
    while pending:
        pc = pending.pop()
        regs = incoming[pc].copy()
        mnemonic, args, width = rows[pc]
        op = mnemonic.split(".")[0]
        fields = args.split(", ")
        dest = fields[0]
        following = [pc+width]
        if op in ("b", "cbz", "cbnz") or op in CONDITIONAL:
            target = int(fields[-1], 16)
            if op == "b":
                following = []
            following.append(target-base)
        elif op in ("bl", "blx"):
            target = int(args, 16) if args.startswith("0x") else None
        else:
            target = None
        if op in ("bl", "blx", "b") and target in targets:
            arguments[pc] = {r: sorted(regs[r]) if r in regs else None for r in ("r0", "r1", "r2")}
            arguments[pc]["target"] = target
        if op in ("bl", "blx"):
            for reg in ("r0", "r1", "r2", "r3", "ip", "lr"):
                regs.pop(reg, None)
        elif op == "movt":
            if dest in regs:
                high = int(fields[1][1:], 0) << 16
                regs[dest] = {high | (v & 0xffff) for v in regs[dest]}
        elif op in ("mov", "movs", "movw"):
            source = fields[1]
            if source.startswith("#"):
                regs[dest] = {int(source[1:], 0)}
            elif source in regs:
                regs[dest] = regs[source]
            else:
                regs.pop(dest, None)
        elif op in ("add", "adds", "sub", "subs", "lsl", "lsls"):
            left, right = fields[-2:]
            # GNU's two-operand form uses the destination as its left operand.
            left_values = regs.get(left)
            right_values = {int(right[1:], 0)} if right.startswith("#") else regs.get(right)
            if left_values is None or right_values is None or len(fields) > 3:
                regs.pop(dest, None)
            else:
                values = set()
                for a in left_values:
                    for b in right_values:
                        if op.startswith("add"):
                            value = a+b
                        elif op.startswith("sub"):
                            value = a-b
                        else:
                            value = a << (b & 255)
                        values.add(value & 0xffffffff)
                regs[dest] = values
        elif op == "ldrd":
            regs.pop(dest, None)
            regs.pop(fields[1], None)
        elif op in ("ldr", "ldrh", "ldrb"):
            literal = loaded_literal(data, pc, mnemonic, args)
            if literal is None:
                regs.pop(dest, None)
            else:
                regs[dest] = {literal["value"]}
        elif op in ("pop", "ldmia") and args.endswith("pc}"):
            following = []
        elif op == "ldmia" and args == "sp!, {r4, lr}":
            regs.pop("r4", None)
            regs.pop("lr", None)
        elif op in ("str", "strb", "stmia", "push", "stmdb"):
            if "!" in dest:
                regs.pop(dest.rstrip("!"), None)
        elif op not in CONDITIONAL | {"b", "cbz", "cbnz", "cmp"}:
            raise ValueError(f"unhandled loader operand {mnemonic} at +{pc:x}")
        for nxt in following:
            if not start <= nxt < end:
                continue
            merged = regs
            if nxt in incoming:
                prior = incoming[nxt]
                merged = {r: prior[r] | regs[r] for r in prior.keys() & regs.keys()}
                merged = {r: values for r, values in merged.items() if len(values) <= 8}
                if prior == merged:
                    continue
            incoming[nxt] = merged
            pending.append(nxt)
    return dict(sorted(arguments.items()))


def ipu_extended_scan(parts, seeds, read_targets):
    callbacks = {0x5D62F4, 0x5D631A, 0x5D6350}
    entries = callbacks | read_targets | {0x21D3F0, 0x387862, 0x387982, 0x3879F8, 0x1406076, 0x26D6FAC}
    scans = {}
    for name in HOSTS:
        data, base = parts[name], HOST_BASES[name]
        addresses = {value: list(word_offsets(data, value)) for value in sorted(seeds)}
        pools = {off: value for value, offsets in addresses.items() for off in offsets if off % 4 == 0}
        uses = [{"site": pc, "pool": pool, "value": pools[pool], "mode": mode}
                for pc, pool, mode in pc_literal_encodings(data) if pool in pools]
        direct = direct_edges(data, base, entries)
        shapes = {key: ipu_table_shapes(data, width, sources, sizes) for key, width, sources, sizes in (
            ("p14_le32", 4, (0x04CE0000, 0x04D20000), (0x40000, 0x10000)),
            ("alias_le32", 4, (0x43AA0000, 0x43AE0000), (0x40000, 0x10000)),
            ("sector_le32", 4, (0x1D500, 0x1D700), (0x200, 0x80)),
            ("p14_pages_le16", 2, (0x04CE, 0x04D2), (4, 1)),
            ("alias_pages_le16", 2, (0x43AA, 0x43AE), (4, 1)),
            ("relative_pages_le16", 2, (2, 6), (4, 1)),
        )}
        scans[name] = {"bytes": len(data), "link_interval": [base, base+len(data)],
                       "candidate_starts": {"LE32_bytewise": len(data)-3, "T16": len(data)//2,
                                            "T32": len(data)//2-1, "A32": len(data)//4},
                       "word_offsets_by_alignment": {
                           value: [[off for off in offsets if off % 4 == q] for q in range(4)]
                           for value, offsets in addresses.items()},
                       "aligned_seed_pools": dict(sorted(pools.items())), "pc_relative_uses": uses,
                       "adr_candidates": adr_references(data, base, entries | {x|1 for x in entries}),
                       "entry_pointers": {v: list(word_offsets(data, v))
                                          for t in sorted(entries) for v in (t, t|1)},
                       "direct_transfer_candidates": direct,
                       "read_transfer_count": sum(target in read_targets for _, target, _, _ in direct),
                       "immediate_arithmetic": ipu_immediate_candidates(data),
                       "table_shape_candidates": shapes,
                       "thumb_movt_upper16_candidates": movt_seed_sites(data, seeds),
                       "wide_transfer_candidates": wide_transfers(data, base, read_targets)}
    return scans


def checked_operands(data, start, end, checks):
    rows = {pc: (op, args) for pc, _, op, args in objdump_rows(data[start:end], start, True)}
    for pc, op, args in checks:
        if rows.get(pc) != (op, args):
            raise ValueError(f"unexpected instruction at +{pc:x}")
    return [{"offset": pc, "instruction": f"{op} {args}".rstrip()} for pc, op, args in checks]


def ipu_resource_and_window_chains(parts, inventory, scans, access):
    program = parts["program"]
    base = HOST_BASES["program"]
    arch = stock.program_architecture(program, inventory["program"]["bin_offset"])
    resource_offset = stock.thumb_literal(program, 0x4F640C)-base
    resources = list(struct.iter_unpack("<3I", program[resource_offset:resource_offset+20*12]))
    resource_base = stock.thumb_literal(program, 0x48A19C)
    pseudo_offset = 0xB4E5F8
    pseudo = list(struct.iter_unpack("<2I", program[pseudo_offset:pseudo_offset+12*8]))
    alternate_offset = stock.word(program, 0x1B9AC8)-base
    alternate = list(struct.unpack_from("<4I", program, alternate_offset))
    if (resource_offset, resource_base, alternate_offset) != (0xB1124C, 0x42640000, 0xB4DA08):
        raise ValueError("unexpected IPU resource table bindings")

    pool = ((0xE2382+4) & ~3) + 4*program[0xE2382]
    task = stock.thumb_literal(program, 0xE2382)
    route = (0xED3F0, 0xED478, 0xECED4, 0xECF16, 0xECD4C, 0xECDB0, 0x257982, 0x2579F8, 0x257862)
    if task != (base+route[0]) | 1:
        raise ValueError("unexpected lens task")
    registration = checked_operands(program, 0xE2382, 0xE238C, [(0xE2388, "strd", "r4, r0, [sp, #4]")])
    directory = checked_operands(program, 0x2579F8, 0x257A16, [
        (0x2579F8, "bl", "0x257862"), (0x257A02, "bl", "0x257bc8"),
        (0x257A0C, "movw", "r2, #9300"), (0x257A12, "blx", "0x39b624")])
    record_crc = checked_operands(program, 0x257BE0, 0x257C10, [
        (0x257BE0, "add.w", "r0, r4, r4, lsl #3"), (0x257BE4, "add.w", "r5, r6, r0, lsl #2"),
        (0x257BE8, "add.w", "r0, r5, #87"), (0x257BF6, "bl", "0x457938"),
        (0x257C04, "add.w", "r0, r5, #91"), (0x257C0C, "cmp", "r0, r7")])
    tag_offset = program.index(b"CABRIOLET", 0x257900, 0x257916)

    context = stock.thumb_literal(program, 0x4F6E76)
    backing = scatter_source(arch["scatter"], context, 7*4)
    if backing is None or backing["operation"] != "copy":
        raise ValueError("window callback table has no initialized backing")
    callback_offset = backing["source_va"] - base
    callbacks = list(struct.unpack_from("<4I", program, callback_offset))
    callers = {entry: [[name, site-HOST_BASES[name], isa, kind]
                       for name, scan in scans.items()
                       for site, target, isa, kind in scan["direct_transfer_candidates"] if target == entry]
               for entry in (0x5D62F4, 0x5D631A)}
    descriptor_sites = {
        "HR": ("program", (0x4313C4, 0x4313CC, 0x4313D0, 0x4313D8, 0x4313DC, 0x4313E0)),
        "HM": ("program", (0x4DF712, 0x4DF71A, 0x4DF71E, 0x4DF726, 0x4DF72A, 0x4DF72E)),
    }
    descriptors = {}
    for name, (component, sites) in descriptor_sites.items():
        data = parts[component]
        rows, _ = checked_host_span(data, HOST_BASES[component], sites[0], sites[-1]+4)
        descriptors[name] = [[stock.thumb_literal(data, a), stock.thumb_literal(data, b),
                              imm(rows, c, "mov.w", "r1" if name == "HR" else "r0")]
                             for a, b, c in (sites[:3], sites[3:])]
    descriptors["RC/NR"] = [row["fields"][:3] for row in access["postboot3_records"]]
    context_checks = checked_operands(program, 0x4F6E76, 0x4F6E7A, [(0x4F6E78, "str", "r0, [r1, #0]")])
    unpack = checked_operands(program, 0x4F6E34, 0x4F6E3C, [
        (0x4F6E34, "ldmia.w", "r4, {r0, r1, r2}"), (0x4F6E38, "bl", "0x50aa4e")])
    control = checked_operands(program, 0x4F6D4C, 0x4F6D82, [
        (0x4F6D4C, "movs", "r0, #184"), (0x4F6D50, "str", "r0, [r1, #0]"),
        (0x4F6D56, "bl", "0x50a87a"), (0x4F6D5C, "bl", "0x50a8e2"),
        (0x4F6D62, "bl", "0x50a8c4"), (0x4F6D7A, "bl", "0x50aa2e")])
    poll = checked_operands(program, 0x50AA2E, 0x50AA42, [
        (0x50AA30, "ldr", "r0, [r0, #32]"), (0x50AA32, "tst.w", "r0, #16"),
        (0x50AA3A, "ldr", "r0, [r0, #32]"), (0x50AA3C, "tst.w", "r0, #8")])
    copy = checked_operands(program, 0x50AA5A, 0x50AA64, [
        (0x50AA5A, "mov", "r2, r6"), (0x50AA5C, "mov", "r1, r5"),
        (0x50AA5E, "mov", "r0, r4"), (0x50AA60, "blx", "0x39b4a8")])
    walk = checked_operands(program, 0x4430DC, 0x4430EE, [
        (0x4430E0, "ldr", "r2, [r0, #12]"), (0x4430E4, "blx", "r2"),
        (0x4430E8, "ldr", "r6, [r6, #12]")])
    return {
        "resource_table": {"offset": resource_offset, "base": resource_base, "rows": resources,
                           "maximum_end": resource_base+max(off+size for _, off, size in resources)},
        "pseudo_file_table": {"offset": pseudo_offset, "rows": pseudo, "maximum_end": max(a+b for a, b in pseudo)},
        "alternate_table": {"offset": alternate_offset, "row": alternate},
        "lens_directory": {"registration_load": 0xE2382, "pointer_offset": pool, "thumb_task": task,
                           "registration": registration, "route_offsets": list(route),
                           "directory_checks": directory, "record_crc": record_crc, "object_bytes": 9300,
                           "record_layout": {"count": 0x4A, "first_record": 0x4C, "disk_bytes": 18, "ram_bytes": 36,
                                             "offset": 7, "length": 0xB, "crc": 0xF, "payload_pointer": 0x20},
                           "mark_offset": tag_offset, "mark": "CABRIOLET", "ipu_binding": "UNKNOWN"},
        "window_submit": {"entry_va": 0x5D62F4, "callers": callers[0x5D62F4], "submit_callers": callers[0x5D631A],
                          "descriptors": descriptors,
                          "context_setter_va": 0x572F20, "state_va": context, "scatter": backing,
                          "callback_table_offset": callback_offset, "callbacks": callbacks,
                          "context_checks": context_checks, "descriptor_walk": walk, "descriptor_unpack": unpack,
                          "memcpy": copy, "controls": control, "poll": poll,
                          "control_write": [stock.thumb_literal(program, 0x4F6D4E), 0xB8],
                          "poll_address": stock.thumb_literal(program, 0x50AA2E)+32, "poll_bits": [4, 3]},
        "dedicated_ipu_runtime_entry": "UNKNOWN",
    }


def ipu_followup(parts, inventory, bindings, bodies, access):
    direct = bindings["observed"]
    base = SEGMENT_BASES["program"]
    program = parts["program"]
    mapped = {n: inventory[n]["p14"]+bindings["alias_minus_descriptor"] for n in ("ipu_data", "ipu_code")}
    seeds = {direct["usbcharge"]["source_alias"], *mapped.values(),
             inventory["ipu_data"]["p14"], inventory["ipu_code"]["p14"]}
    targets = {0x277B8C, 0xFFB184, 0x60F5E6, 0x277B66}
    scans = ipu_extended_scan(parts, seeds | {0x3EDC0000}, targets)
    traced = {}
    for name in ("program", "postboot3"):
        data = parts[name]
        spans = ((0x392604, 0x392624), (0x431370, 0x4313A2), (0x4DF64A, 0x4DF70C)) if name == "program" else (
            (0x16010, 0x16076), (0x24C0D8, 0x24C14C))
        traced[name] = {}
        for start, end in spans:
            rows = bodies[name]
            if start not in rows:
                rows, _ = checked_host_span(data, SEGMENT_BASES[name], start, end)
            traced[name].update(loader_arguments(data, rows, SEGMENT_BASES[name], start, end, targets))

    # The only large fixed-base request overlaps the IPU ranges numerically.
    # Recover its length, source and vendor file tag independently of the UPD map.
    bulk_rows, _ = checked_host_span(program, base, 0x257886, 0x25789E)
    bulk = loader_arguments(program, bulk_rows, base, 0x257886, 0x25789E, targets)[0x257898]
    bulk_start, = bulk["r0"]
    bulk_size, = bulk["r2"]
    tag_rows, _ = checked_host_span(program, base, 0x25756C, 0x257576)
    tag_size = imm(tag_rows, 0x25756C, "movs", "r2")
    adr = re.fullmatch(r"r0, pc, #(\d+)", operand(tag_rows, 0x257570, "add"))
    if not adr or tag_size != 20:
        raise ValueError("unexpected file-tag operands")
    tag_site = ((0x257570+4) & ~3)+int(adr[1])
    directory_reader = objdump_rows(program[0x5A20B0:0x5A20D0], base+0x5A20B0, False)
    post = parts["postboot3"]
    # Remaining two postboot3 callers take an offset from the request record.
    # The second gets its base through a stack output parameter of a selector.
    left, _ = checked_host_span(post, SEGMENT_BASES["postboot3"], 0x24C4BE, 0x24C4D8)
    right, _ = checked_host_span(post, SEGMENT_BASES["postboot3"], 0x24C572, 0x24C596)
    selector = int(operand(right, 0x24C576, "bl"), 16)-SEGMENT_BASES["postboot3"]
    choices, _ = checked_host_span(post, SEGMENT_BASES["postboot3"], selector, 0x24C56A)
    for rows, pc, op, args in (
            (left, 0x24C4BE, "ldrd", "r5, r0, [r4, #4]"), (left, 0x24C4D0, "add", "r0, r2"),
            (right, 0x24C572, "add", "r1, sp, #4"), (right, 0x24C57C, "ldrd", "r5, r0, [r4, #4]"),
            (right, 0x24C58A, "ldr", "r2, [sp, #4]"), (right, 0x24C58E, "add", "r0, r2"),
            (choices, 0x24C558, "str", "r0, [r1, #0]"), (choices, 0x24C562, "str", "r3, [r1, #0]")):
        if operand(rows, pc, op) != args:
            raise ValueError(f"unexpected relative source operand at +{pc:x}")
    relative_sources = {0x24C4D4: [stock.thumb_literal(post, 0x24C4CC)],
                        0x24C592: [stock.thumb_literal(post, pc) for pc in (0x24C556, 0x24C542)]}
    return {"seeds": sorted(seeds), "scan": scans, "traced_arguments": traced,
            "extended_evidence": ipu_resource_and_window_chains(parts, inventory, scans, access),
            "postboot3_request_offset_field": 8, "postboot3_runtime_offset_bases": relative_sources,
            "bulk": {"site": 0x257898, "start": bulk_start, "end": bulk_start+bulk_size,
                     "bytes": bulk_size, "tag_site": tag_site, "tag": program[tag_site:tag_site+tag_size].decode("ascii"),
                     "component_spans_relative_to_source": {n: [a-bulk_start, a-bulk_start+inventory[n]["size"]]
                                                            for n, a in mapped.items()},
                     "record_reader_arm_va": directory_reader[0][0],
                     "record_reader_arm": [[op, args] for _, _, op, args in directory_reader]},
            "dedicated_ipu_call": None}


def verify_arm_operands(rows, checks):
    for pc, op, args in checks:
        if pc not in rows or rows[pc][:2] != (op, args):
            raise ValueError(f"unexpected ARM protocol operand at +{pc:x}")


def arm_window_interrupts(program, base, callbacks, mmio):
    """Bind the IAR reader, IRQ registration records and the two completion paths."""
    rows = {}
    for start, end in ((0xE4E88, 0xE4EAC), (0x16D708, 0x16D710), (0x39B428, 0x39B444),
                       (0x39B47C, 0x39B49E), (0x442FFC, 0x443092),
                       (0x4F6E40, 0x4F6E64), (0x50A958, 0x50A982)):
        span, _ = checked_host_span(program, base, start, end)
        rows.update(span)
    table = stock.thumb_literal(program, 0x39B430)
    if table != stock.thumb_literal(program, 0x39B480):
        raise ValueError("registration and dispatch use different IRQ tables")
    verify_arm_operands(rows, [
        (0x39B432, "add.w", "r0, r1, r0, lsl #3"), (0x39B436, "ldr", "r0, [r0, #4]"),
        (0x39B43A, "blx", "r0"), (0x39B48A, "ldr", "r2, [r4, #4]"),
        (0x39B490, "add.w", "r1, r1, r5, lsl #3"), (0x39B494, "str", "r2, [r1, #4]"),
        (0x50A968, "bic.w", "r1, r1, #16711680"), (0x50A96C, "str.w", "r1, [r2, #128]"),
        (0x50A974, "uxtb", "r2, r0"), (0x50A976, "orr.w", "r1, r1, r2, lsl #16"),
        (0x50A97C, "str.w", "r1, [r2, #128]"),
    ])
    if (stock.thumb_literal(program, 0x50A964) != mmio+0x80 or
            stock.thumb_literal(program, 0x50A97A) != mmio):
        raise ValueError("unexpected IRQ acknowledgement MMIO base")

    irqs = {}
    for irq, site, slot, path, ack, done, clear, status_pcs in (
            (160, 0xE4E88, 0x10, 0x442FFC, 0x4F6E40, 0x44302C, 0x443030, (0x443026,)),
            (161, 0xE4E9A, 0x14, 0x443036, 0x4F6E52, 0x443086, 0x44308A, (0x44307C, 0x443078))):
        veneer = stock.thumb_literal(program, site)
        irq_id = imm(rows, site+8, "movs", "r0")
        handler = base+path
        if (irq_id != irq or veneer & 1 == 0 or callbacks[slot//4] != ((base+ack) | 1) or
                int(operand(rows, (veneer & ~1)-base, "b.w"), 16) != handler):
            raise ValueError(f"unexpected IRQ {irq} binding")
        # The registered handler reads the completion callback at ctx + 0x14,
        # invokes it with the status, then clears that same slot.
        dispatch = 0x443020 if irq == 160 else 0x44305A
        verify_arm_operands(rows, [
            (site+2, "add", "r1, sp, #24"), (site+4, "strd", "r4, r0, [sp, #24]"),
            (site+10, "bl", "0x4cb444"), (dispatch-4, "ldr", f"r1, [r0, #{slot}]"),
            (dispatch, "blx", "r1"), (done-2, "ldr", "r2, [r4, #20]"), (done, "blx", "r2"),
            (clear-2, "movs", "r0, #0"), (clear, "str", "r0, [r4, #20]"),
            (ack+6, "bl", "0x63a958"), (ack+10, "movs", "r0, #0"), (ack+12, "bl", "0x63a900"),
        ])
        statuses = [imm(rows, pc, "movs", "r1" if irq == 160 else "r0") for pc in status_pcs]
        irqs[irq_id] = {"register_site": site+10, "registered_thumb_pointer": veneer,
                        "handler_va": handler, "ack_slot": slot, "completion_statuses": statuses,
                        "completion_call": done, "clear_site": clear,
                        "acknowledge_value": imm(rows, ack+4, "movs", "r0"),
                        "parameter_clear_value": imm(rows, ack+10, "movs", "r0")}

    reader, _ = checked_host_span(program, base, 0x595054, 0x595078, thumb=False)
    entry, _ = checked_host_span(program, base, 0x5A2CE8, 0x5A2D20, thumb=False)
    verify_arm_operands(reader, [(0x59505C, "mrc", "15, 0, r2, cr0, cr0, {5}"),
                                 (0x595060, "and", "r2, r2, #3"), (0x595068, "mul", "r3, r3, r2"),
                                 (0x59506C, "add", "r1, r1, r3"), (0x595070, "ldr", "r0, [r1, #12]")])
    verify_arm_operands(entry, [(0x5A2CE8, "bl", "0x6c5054"), (0x5A2CEC, "bic", "r0, r0, #7168"),
                                (0x5A2CF0, "mov", "r4, r0"), (0x5A2D14, "mov", "r0, r4"),
                                (0x5A2D1C, "blx", "0x4cb428")])
    gic_base = imm(reader, 0x595054, "mov", "r1") + imm(reader, 0x595058, "add", "r1, r1")
    return {"table_va": table, "dispatch_va": base+0x39B428, "handlers": irqs,
            "gic_iar": {"read_site": 0x595070, "core0_address": gic_base+12,
                        "core_stride": imm(reader, 0x595064, "mov", "r3"), "dispatch_call": 0x5A2D1C}}


def arm_microcode_requests(parts):
    program, post = parts["program"], parts["postboot3"]
    base, post_base = HOST_BASES["program"], HOST_BASES["postboot3"]
    rc, _ = checked_host_span(post, post_base, 0x16076, 0x160BC)
    verify_arm_operands(rc, [(0x16080, "str", "r2, [r0, #4]"), (0x16084, "ldr", "r2, [r2, #4]"),
                             (0x16086, "str", "r2, [r0, #8]"), (0x1608A, "cmp", "r1, #0"),
                             (0x1608C, "str", "r2, [r0, #16]"), (0x1608E, "bne.n", "0x14060a0"),
                             (0x1609C, "b.w", "0xffb064"), (0x160A6, "str", "r1, [r3, #4]")])
    callback = ((post_base+0x160AA+4) & ~3) - imm(rc, 0x160AA, "subw", "r3, pc")
    target = stock.thumb_literal(post, 0x16076) - imm(rc, 0x1607E, "subs", "r0")
    layouts = []
    for start, stores in (
            (0x23D9F8, (0x23DA10, 0x23DA14, 0x23DA18, 0x23DA1C, 0x23DA24, 0x23DA28)),
            (0x23E1AC, (0x23E1B6, 0x23E1BA, 0x23E1BE, 0x23E1C2, 0x23E1CA, 0x23E1CE))):
        rows, _ = checked_host_span(post, post_base, start, stores[-1]+2)
        fields = []
        for pc, op in zip(stores, ("strh", "strh", "strh", "strh", "str", "str")):
            args = re.fullmatch(r"r0, \[r[14], #(\d+)\]", operand(rows, pc, op))
            if args is None:
                raise ValueError(f"unexpected request field at +{pc:x}")
            fields.append([int(args[1]), 2 if op == "strh" else 4])
        layouts.append({"offset": start, "fields": fields})
    tail, _ = checked_host_span(post, post_base, 0x23E1EC, 0x23E200)
    verify_arm_operands(tail, [(0x23E1EC, "add.w", "r2, r4, r1, lsl #1"),
                               (0x23E1FA, "strh.w", "r0, [r2, #64]"), (0x23E1FE, "bcc.n", "0x162e1ec")])
    layouts[-1]["halfword_tail"] = {"offset": 0x40, "count": imm(tail, 0x23E1F8, "cmp", "r1")}

    hr_request, _ = checked_host_span(program, base, 0x431448, 0x43144A)
    hr_result, _ = checked_host_span(program, base, 0x431E04, 0x431E16)
    verify_arm_operands(hr_request, [(0x431448, "str", "r6, [r4, #32]")])
    halfword_copies = [(0x10, 0x1C), (0x12, 0x1E), (0x14, 0x20)]
    for i, (src, dst) in enumerate(halfword_copies):
        pc = 0x431E04+i*4
        reg = "r0" if i == 2 else "r2"
        verify_arm_operands(hr_result, [(pc, "ldrh", f"{reg}, [r0, #{src}]"),
                                        (pc+2, "strh", f"{reg}, [r1, #{dst}]")])
    hm_result, _ = checked_host_span(program, base, 0xEDB18, 0xEDB44)
    verify_arm_operands(hm_result, [(0xEDB18, "ldr", "r0, [r4, #48]"), (0xEDB1A, "add.w", "r1, r3, r2, lsl #4"),
                                    (0xEDB36, "vldr", "s0, [r0, #12]"), (0xEDB3E, "vstr", "s0, [r1, #12]"),
                                    (0xEDB42, "bcc.n", "0x21db1a")])
    for i, src in enumerate((0, 4, 6, 8, 10)):
        pc = 0xEDB22+i*4
        verify_arm_operands(hm_result, [(pc, "ldrh", f"r4, [r0, #{src}]"),
                                        (pc+2, "strh", f"r4, [r1, #{i*2}]")])
    return {"RC/NR": {"callback": callback, "notification_address": target,
                      "type": imm(rc, 0x16078, "movw", "r2"), "status_gate": 0,
                      "task_tag_word_offsets": {tag: [off for off in word_offsets(post, tag) if off % 4 == 0]
                                                for tag in (0x20000048, 0x20000041)},
                      "request_layouts": layouts},
            "HR": {"result_pointer_offset": 0x20, "halfword_copies": halfword_copies},
            "HM": {"result_pointer_offset": 0x30, "rows": imm(hm_result, 0xEDB3C, "cmp", "r2"),
                   "row_bytes": imm(hm_result, 0xEDB3A, "adds", "r0"), "word_offset": 0xC}}


def arm_shared_microcode_protocol(parts, window):
    """Anchor the stock ARM setup, submission, MMIO and IRQ paths without running them."""
    program, base = parts["program"], HOST_BASES["program"]
    rows = {}
    for start, end in ((0x4A62F4, 0x4A6350), (0x442F86, 0x442FFC), (0x4F6CC0, 0x4F6D88),
                       (0x4F6DD6, 0x4F6E2C), (0x50A8C4, 0x50A92E), (0x50AA10, 0x50AA4E)):
        span, _ = checked_host_span(program, base, start, end)
        rows.update(span)
    status_va = base+0x50AA2E
    open_va, submit_va = base+0x4A62F4, base+0x4A631A
    verify_arm_operands(rows, [
        (0x4A6314, "bl", "0x572f20"), (0x4A634A, "bl", "0x572f86"),
        (0x442FB0, "str.w", "r8, [r4, #16]"), (0x442FB4, "str.w", "r9, [r4, #20]"),
        (0x442FD2, "ldr", "r1, [r0, #8]"), (0x442FD6, "blx", "r1"),
        (0x4F6D3E, "bl", "0x5730c4"), (0x4F6D50, "str", "r0, [r1, #0]"),
        (0x4F6D7A, "bl", f"{status_va:#x}"), (0x4F6D80, "bne.n", "0x626d6a"),
        (0x4F6D84, "movs", "r0, #0"), (0x4F6DDC, "ldr", "r0, [r5, #16]"),
        (0x4F6DDE, "bl", "0x63a900"), (0x4F6DE4, "bl", "0x63aa10"),
        (0x4F6DFC, "bl", "0x63aa10"), (0x4F6E04, "bl", f"{status_va:#x}"),
        (0x4F6E0A, "bne.n", "0x626dec"), (0x4F6E0C, "bl", "0x63aa10"),
        (0x50A902, "str", "r0, [r1, #112]"),
        (0x50AA30, "ldr", "r0, [r0, #32]"), (0x50AA36, "beq.n", "0x63aa4a"),
        (0x50AA3A, "ldr", "r0, [r0, #32]"), (0x50AA40, "beq.n", "0x63aa46"),
    ])
    mmio = stock.thumb_literal(program, 0x50AA2E)
    if (mmio != 0x7C01F000 or any(stock.thumb_literal(program, pc) != mmio
                                  for pc in (0x50AA38, 0x50A900)) or
            stock.thumb_literal(program, 0x4F6D4E) != mmio+0x84):
        raise ValueError("unexpected shared microcode MMIO base")
    for read, write, update, reg, out, off, op in (
            (0x50A8C6, 0x50A8D0, 0x50A8CA, "r1", "r2", 0x34, "bic"),
            (0x50A8D4, 0x50A8DE, 0x50A8D8, "r1", "r2", 0x34, "orr"),
            (0x50A8E4, 0x50A8EE, 0x50A8E8, "r1", "r2", 0x38, "bic"),
            (0x50A8F2, 0x50A8FC, 0x50A8F6, "r1", "r2", 0x38, "orr"),
            (0x50A906, 0x50A910, 0x50A90A, "r0", "r1", 0x3C, "orr"),
            (0x50A920, 0x50A92A, 0x50A924, "r0", "r1", 0x3C, "bic"),
            (0x50AA12, 0x50AA1C, 0x50AA16, "r1", "r2", 0x18, "bic"),
            (0x50AA20, 0x50AA2A, 0x50AA24, "r1", "r2", 0x18, "orr")):
        if any(stock.thumb_literal(program, pc) != mmio for pc in (read, write-2)):
            raise ValueError(f"unexpected MMIO literal at +{read:x}")
        verify_arm_operands(rows, [(read+2, "ldr", f"{reg}, [{reg}, #{off}]"),
                                   (update, f"{op}.w", f"{reg}, {reg}, #1"),
                                   (write, "str", f"{reg}, [{out}, #{off}]")])
    for pc, args, target in ((0x4F6D10, 1, 0x63A8C4), (0x4F6D1A, 1, 0x63A8E2),
                              (0x4F6D5A, 0, 0x63A8E2), (0x4F6D60, 0, 0x63A8C4),
                              (0x4F6DE2, 1, 0x63AA10), (0x4F6DFA, 0, 0x63AA10)):
        verify_arm_operands(rows, [(pc, "movs", f"r0, #{args}"), (pc+2, "bl", f"{target:#x}")])
    verify_arm_operands(rows, [(0x4F6D16, "bl", "0x63a906"),
                                (0x4F6D76, "bls.n", "0x626d7a"), (0x4F6DF8, "bls.n", "0x626e04")])

    callers = {}
    for use, name, open_pc, submit_pc in (
            ("RC/NR", "postboot3", 0x16070, 0x160B6), ("HR", "program", 0x4313F2, 0x431428),
            ("HM", "program", 0x4DF740, 0x4DF824)):
        actual = []
        for pc, target in ((open_pc, open_va), (submit_pc, submit_va)):
            call, _ = checked_host_span(parts[name], HOST_BASES[name], pc, pc+4)
            verify_arm_operands(call, [(pc, "bl", f"{target:#x}")])
            actual.append({"offset": pc, "target_va": int(operand(call, pc, "bl"), 16)})
        callers[use] = {"segment": name, "open": actual[0], "submit": actual[1]}
    for path, scan in (("open", "callers"), ("submit", "submit_callers")):
        expected = {(row["segment"], row[path]["offset"], "T32", "BL") for row in callers.values()}
        if set(map(tuple, window[scan])) != expected:
            raise ValueError(f"unexpected shared microcode {path} callers")
    offset = window["callback_table_offset"]
    callbacks = [stock.word(program, offset+4*i) for i in range(7)]
    if (callbacks[:4] != window["callbacks"] or callbacks !=
            [base+p+1 for p in (0x4F6CC0, 0x4F6D88, 0x4F6DD6, 0x4F6E2C, 0x4F6E40, 0x4F6E52, 0x4F6E64)]):
        raise ValueError("unexpected shared microcode callback table")
    return {"evidence": "DISASM_VERIFIED", "open_va": open_va, "submit_va": submit_va, "callers": callers,
            "callback_table": {"offset": offset, "address": window["state_va"], "entries": callbacks},
            "descriptors": window["descriptors"], "mmio_base": mmio,
            "open": {"control_write": [0x84, imm(rows, 0x4F6D4C, "movs", "r0")],
                     "set_then_clear_bit0": [0x34, 0x38], "pulse_bit0": 0x3C,
                     "wait_status": imm(rows, 0x4F6D7E, "cmp", "r0"),
                     "max_checks": imm(rows, 0x4F6D74, "cmp", "r0")+2, "timeout_result": 0},
            "submit": {"context_fields": [0x10, 0x14], "parameter_mmio_offset": 0x70, "signal_mmio_offset": 0x18,
                       "wait_status": imm(rows, 0x4F6E08, "cmp", "r0"),
                       "max_checks": imm(rows, 0x4F6DF6, "cmp", "r0")+2,
                       "timeout_result": imm(rows, 0x4F6E00, "movs", "r0")},
            "status": {"offset": 0x20, "test_masks": [imm(rows, pc, "tst.w", "r0") for pc in (0x50AA32, 0x50AA3C)],
                       "results": [imm(rows, pc, "movs", "r0") for pc in (0x50AA4A, 0x50AA46, 0x50AA42)]},
            "interrupts": arm_window_interrupts(program, base, callbacks, mmio),
            "requests": arm_microcode_requests(parts),
            "unbound_7b180000": {name: {"aligned_words": sum(off % 4 == 0 for off in word_offsets(parts[name], 0x7B180000)),
                                       "movt_candidates": len(movt_seed_sites(parts[name], {0x7B180000}))}
                                 for name in HOSTS}}


def function_flow(rows, base, entry, payload):
    """Follow direct branches in one function, treating calls as returning edges."""
    pending = [entry]
    visited = set()
    calls = {}
    edges = set()
    unresolved = set()
    restarted = set()
    while pending:
        pc = pending.pop()
        if pc in visited:
            continue
        visited.add(pc)
        if not 0 <= pc <= len(payload)-2 or pc % 2:
            unresolved.add(pc)
            continue
        if pc not in rows:
            # Linear sweep can consume this genuine branch target as the second
            # half of a decoding that started in the previous literal pool.
            half = struct.unpack_from("<H", payload, pc)[0]
            width = 4 if half >> 11 in (29, 30, 31) else 2
            raw = payload[pc:pc+width]
            decoded, _ = parse_listing(mcu_listing(raw, base+pc), raw, base+pc)
            rows[pc] = decoded[0]
            restarted.add(pc)
        opcode, args, size = rows[pc]
        op = opcode.split(".")[0]
        nxt = pc+size
        if op in ("bl", "blx"):
            calls[pc] = int(args, 16)-base if args.startswith("0x") else None
        elif op == "b" or op in CONDITIONAL:
            dest = int(args, 16)-base
            edges.add((pc, dest))
            pending.append(dest)
            if op == "b":
                continue
        elif op == "pop" and "pc" in args:
            continue
        elif op == "bx" and args == "lr":
            continue
        elif op in ("bx", "tbb", "tbh", "undefined") or args.startswith("pc,"):
            unresolved.add(pc)
            continue
        edges.add((pc, nxt))
        pending.append(nxt)
    return visited, edges, calls, unresolved, restarted


def task_evidence(payload, base, rows):
    result = {}
    for name, disp, reg in (("ChargingTask", (0xB2, 0xD4), "r7"),
                            ("UsbPortDetTask", (0x78, 0x8A), "r2")):
        label = name.encode() + b"\0"
        if payload.count(label) != 1:
            raise ValueError(f"{name}: ambiguous task name")
        name_off = payload.index(label)
        pointer = struct.pack("<I", base+name_off)
        pairs = []
        for m in re.finditer(re.escape(pointer), payload):
            if m.start() % 4 or m.start()+8 > len(payload):
                continue
            tagged = stock.word(payload, m.start()+4)
            entry = (tagged & ~1)-base
            if (tagged & 1 and 0 <= entry <= len(payload)-2
                    and struct.unpack_from("<H", payload, entry)[0] >> 8 == 0xB5):
                pairs.append((m.start(), entry))
        if len(pairs) != 1:
            raise ValueError(f"{name}: ambiguous task entry")
        record, entry = pairs[0]
        # A preceding literal pool can leave objdump's Thumb IT state active.
        # Restart at the linked entry even when the linear sweep has a row there.
        body = payload[entry:]
        fresh, _ = parse_listing(mcu_listing(body, base+entry), body, base+entry)
        task_rows = {entry+pc: row for pc, row in fresh.items()}
        visited, edges, calls, unresolved, restarted = function_flow(task_rows, base, entry, payload)
        dispatch = [imm(task_rows, pc, "cmp", reg) for pc in sorted(visited)
                    if entry+disp[0] <= pc < entry+disp[1] and task_rows[pc][0] == "cmp"
                    and task_rows[pc][1].startswith(reg+", #")]
        field = 1 if name == "ChargingTask" else 9
        stores = {pc: imm(task_rows, pc-2, "movs", "r0") for pc in sorted(visited)
                  if task_rows[pc][:2] == ("strb", f"r0, [r4, #{field}]")
                  and task_rows.get(pc-2, ())[:1] == ("movs",)
                  and task_rows[pc-2][1].startswith("r0, #")}
        result[name] = {"name_offset": name_off, "record": record, "entry_offset": entry,
                        "reachable_rows": len(visited - unresolved), "edges": len(edges),
                        "direct_call_sites": sum(v is not None for v in calls.values()),
                        "linear_entry_op": rows[entry][0] if entry in rows else None,
                        "anchored_entry_op": task_rows[entry][0],
                        "returning_call_assumption": True, "unresolved_offsets": sorted(unresolved),
                        "restart_offsets": sorted(restarted), "event_low5_compares": dispatch,
                        "context_byte_offset": field, "immediate_state_stores": stores}
    return result


PERIPHERALS = {"GPIOB": 0x50000400, "I2C1": 0x40005400, "I2C2": 0x40005800,
               "ADC1": 0x40012400, "USB": 0x40005C00, "RCC": 0x40021000}


def peripheral_literals(payload, rows):
    words = Counter(w for w, in struct.iter_unpack("<I", payload[:len(payload)//4*4]))
    loads = Counter()
    for off, (op, args, width) in rows.items():
        if width == 2 and op == "ldr" and "[pc," in args:
            hw = struct.unpack_from("<H", payload, off)[0]
            pool = ((off+4) & ~3)+4*(hw & 255)
            if hw >> 11 == 9 and pool+4 <= len(payload):
                loads[stock.word(payload, pool)] += 1
    return {name: {"aligned_words": words[val], "linear_literal_loads": loads[val]}
            for name, val in PERIPHERALS.items()}


def peripheral_uses(payload, base, rows):
    gpio_read = int(operand(rows, 0x1660, "bl"), 16)-base
    if (operand(rows, gpio_read, "ldr") != "r0, [r0, #16]"
            or operand(rows, gpio_read+2, "ands") != "r0, r1"
            or operand(rows, 0x4F50, "str") != "r1, [r0, #0]"
            or operand(rows, 0x4FC0, "str") != "r0, [r4, #0]"
            or int(operand(rows, 0x4FB8, "b.n"), 16) != base+0x4FC0):
        raise ValueError("unexpected STM32 peripheral operand")
    handlers = {}
    for index in (12, 31):
        entry = (stock.word(payload, 4*(16+index)) & ~1)-base
        count = 0
        pc = entry
        while pc in rows and pc < entry+32 and rows[pc][0] != "pop":
            count += rows[pc][0] == "bl"
            pc += rows[pc][2]
        if pc not in rows or rows[pc][0] != "pop":
            raise ValueError("unexpected IRQ wrapper")
        handlers[index] = {"offset": entry, "direct_calls": count}
    return {"gpio_port_base": stock.thumb_literal(payload, 0x165A), "gpio_input_function": gpio_read,
            "i2c_handle_base_value": stock.thumb_literal(payload, 0x4FB6),
            "adc_handle_base_value": stock.thumb_literal(payload, 0x4F4E), "irq_wrappers": handlers}


def usb_evidence(section):
    payload, base = usb_payload(section)
    rows, coverage = parse_listing(mcu_listing(payload, base), payload, base)
    ram, startup = startup_data(payload, base, rows)
    return {"link_base": base, "coverage": coverage, "vectors": vector_table(payload, base),
            "startup": startup, "hid": hid_report(payload, base, ram, startup["ram_base"], rows),
            "tasks": task_evidence(payload, base, rows), "peripherals": peripheral_literals(payload, rows),
            "peripheral_uses": peripheral_uses(payload, base, rows)}


def usb_command_tables(host_table, mcu_table, link_base, payload_size):
    """Join independent command tables by command byte and verify reply lengths."""
    if len(host_table) % 40 or len(mcu_table) % 12 or not host_table or not mcu_table:
        raise ValueError("incomplete USB command table")
    host, mcu = [], []
    for offset in range(0, len(host_table), 40):
        tx, _, rx, _ = struct.unpack_from("<4I", host_table, offset)
        if tx not in (4, 8) or not 1 <= rx <= 17:
            raise ValueError("invalid host USB command length")
        host.append({"command": host_table[offset+16], "tx": tx, "rx": rx})
    for command, handler, rx in struct.iter_unpack("<3I", mcu_table):
        if command > 255 or not handler & 1 or not link_base <= (handler & ~1) < link_base+payload_size-1 or not 1 <= rx <= 17:
            raise ValueError("invalid MCU USB command row")
        mcu.append({"command": command, "handler": handler, "reply_bytes": rx})
    replies = {r["command"]: r["reply_bytes"] for r in mcu}
    if len(replies) != len(mcu) or len({r["command"] for r in host}) != len(host):
        raise ValueError("duplicate USB command")
    if any(replies.get(r["command"]) != r["rx"] for r in host):
        raise ValueError("host and MCU USB reply lengths differ")
    return host, mcu


def usb_version(reply):
    if len(reply) != 5 or reply[0] != 3:
        raise ValueError("invalid USB version reply")
    return reply[2] << 8 | reply[4]


def upgrade_chunk_xor(chunk):
    if not 1 <= len(chunk) <= 256:
        raise ValueError("USB upgrade chunk length outside 1..256")
    return reduce(xor, chunk, len(chunk)-1)


def usb_protocol(program, section, usb):
    payload, base = usb_payload(section)
    start, end = 0xCAEFF8, 0x103F4
    host_table, mcu_table = program[start:start+35*40], payload[end:end+39*12]
    host, mcu = usb_command_tables(host_table, mcu_table, base, len(payload))
    if len(host) != 35 or len(mcu) != 39:
        raise ValueError("unexpected USB command counts")
    version = stock.usb_header(section)["field_0x0a"]
    version_request = list(program[0xCAF080:0xCAF084])
    version_reply = [3, *payload[0x676C:0x6770]]
    if version_request != [3, 0, 0, 0] or usb_version(version_reply) != version:
        raise ValueError("USB version command does not match package version")
    version_checks = checked_operands(program, 0x1B9E28, 0x1B9E36, [
        (0x1B9E2A, "cmp", "r2, #3"), (0x1B9E2E, "ldrb", "r2, [r1, #4]"),
        (0x1B9E30, "ldrb", "r1, [r1, #2]"), (0x1B9E32, "add.w", "r1, r2, r1, lsl #8")])
    pl011_offset = 0xC9E5C8
    pl011 = stock.word(program, pl011_offset)
    for pc in (0x1A5116, 0x1A533C):
        checked_operands(program, pc, pc+4, [
            (pc, "stmdb", "sp!, {r4, r5, r6, r7, r8, r9, sl, " + ("lr}" if pc == 0x1A5116 else "fp, ip, lr}"))])
    vectors = {r["name"]: (r["value"] & ~1)-base for r in usb["vectors"]
               if r["name"] in ("USART1", "USART2", "USART4_5", "I2C1")}
    template_rows = {}
    for offset in (0xCAF570, 0xCAF598):
        tx, rx = (stock.word(program, offset+d) for d in (0, 8))
        if tx != 8 or rx != 1:
            raise ValueError("unexpected USB upgrade template extent")
        template_rows[program[offset+16]] = {"offset": offset, "tx": tx, "rx": rx,
                                              "request": list(program[offset+16:offset+16+tx])}
    checksums = [upgrade_chunk_xor(payload[p:p+256]) for p in range(0, len(payload), 256)]
    full, tail = divmod(len(payload), 256)
    upgrade_checks = checked_operands(program, 0x29BCA4, 0x29BCE6, [
        (0x29BCA4, "cmp.w", "r6, #256"), (0x29BCBA, "movs", "r0, #66"),
        (0x29BCC2, "strb", "r1, [r6, #1]"), (0x29BCD4, "eors", "r1, r2"),
        (0x29BCE4, "strb", "r1, [r2, #2]")])
    ack_checks = checked_operands(program, 0x29BB9E, 0x29BBA0, [(0x29BB9E, "cmp", "r0, #121")])
    handoff_checks = checked_operands(payload, 0x6822, 0x683E, [
        (0x6830, "msr", "CONTROL, r1"), (0x6836, "msr", "MSP, r0"), (0x683C, "blx", "r0")])
    host_notify = checked_operands(program, 0x1BB978, 0x1BB998, [
        (0x1BB97C, "cmp", "r1, #48"), (0x1BB980, "cmp", "r1, #49"), (0x1BB984, "cmp", "r1, #50"),
        (0x1BB996, "ldrb", "r0, [r0, #1]")])
    mcu_rx = checked_operands(payload, 0x6342, 0x634E, [
        (0x6342, "movs", "r2, #8"), (0x634A, "bl", "0xb518")])
    mcu_dispatch = checked_operands(payload, 0x63CC, 0x641C, [
        (0x63EA, "movs", "r1, #12"), (0x63FA, "cmp", "r5, #38"),
        (0x640E, "movs", "r0, #254"), (0x6414, "movs", "r1, #4")])
    event_checks = [
        checked_operands(payload, start, start+14,
                         [(start, "bl", "0x3dea"), (start+12, "cmp", "r0, #16")])
        for start in (0x2916, 0x1C74)]
    uart_magic = checked_operands(payload, 0xF72A, 0xF736, [
        (0xF72A, "movs", "r0, #85"), (0xF72E, "movs", "r0, #67"), (0xF732, "movs", "r0, #66")])
    return {
        "host": {"channel": 2, "pl011_va": pl011, "mmio_table_offset": pl011_offset,
                 "tx_offset": 0x1A5116, "rx_offset": 0x1A533C, "table_offset": start,
                 "table_sha256": upd.sha256(host_table), "commands": host},
        "mcu": {"usart2": stock.word(payload, 0x50C8), "handle": 0x20003C00,
                "rx_call_offset": 0x634A, "ring_offset": 0x6350, "dispatch_offset": 0x63CC,
                "rx_bytes": 8, "ring_bytes": 40, "ring_stride": 4, "mode": "8E1",
                "rx_checks": mcu_rx, "dispatch_checks": mcu_dispatch,
                "configuration_rate": stock.word(payload, 0x53A4), "wire_rate": "NOT_RUN",
                "table_offset": end, "table_sha256": upd.sha256(mcu_table), "commands": mcu},
        "version": {"request": version_request, "reply": version_reply, "decoded": usb_version(version_reply),
                    "host_checks": version_checks},
        "reverse_notifications": {"commands": [0x30, 0x31, 0x32], "bytes": 2,
                                  "mcu_offsets": [0x6CA8, 0x6D3E], "host_handler_offset": 0x1BB978,
                                  "host_checks": host_notify, "host_ack_bytes": 4, "unknown_command_reply": [0xFE, 0, 0, 0]},
        "upgrade": {"host_route": [0x28DA12, 0x29BEC0], "templates": template_rows, "mcu_handoff_offset": 0x6778,
                    "handoff_uart": "115200 8E1", "boot_vectors": [0x08000000, 0x08000004],
                    "acknowledgment": 0x79, "chunk_opcode": 0x42, "length_field": "payload_bytes - 1",
                    "checksum": "XOR(length_field, payload)", "chunks": len(checksums), "full_chunks": full,
                    "full_chunk_bytes": 256, "tail_bytes": tail, "tail_length": tail-1 if tail else None,
                    "full_wire_bytes": 259, "tail_wire_bytes": tail+3 if tail else None,
                    "host_frame_checks": upgrade_checks, "host_ack_checks": ack_checks, "mcu_handoff_checks": handoff_checks,
                    "tail_xor": checksums[-1], "xor_bytes_sha256": upd.sha256(bytes(checksums)),
                    "bootloader_receiver": "UNKNOWN"},
        "interrupt_offsets": vectors,
        "usart1_5": {"mode": "9600 8N1", "prefix": [0x55, 0x43, 0x42], "prefix_checks": uart_magic,
                     "builder_offset": 0xF71C, "tx_offsets": [0xF7AC, 0xF7B0],
                     "checksum": "sum8 after 0x55, omitting checksum byte",
                     "frame_lengths": {"normal": 7, "command_39": 8}, "peer": "UNKNOWN"},
        "usart4": {"mode": "115200 8N1", "protocol": "UNKNOWN"},
        "i2c": {"timingr": stock.word(payload, 0x50B8),
                "I2C1": {"base": stock.word(payload, 0x50AC), "handle": 0x20003E58, "addresses_7bit": [9, 0x18],
                         "polling_offsets": [0x5600, 0x5774], "cr2_offset": 0x5B4C,
                         "write_bytes_by_register": {str(k): v for ks, v in
                                                     [((8, 0x3C, 0x50, 0x60), 29), ((0x33,), 17),
                                                      ((0x20, 0x23, 0x28, 0x2B, 0x30), 5)] for k in ks},
                         "default_write_bytes": 2},
                "I2C3": {"base": stock.word(payload, 0x50B4), "handle": 0x20003EA4, "addresses_7bit": [0x38],
                         "read_bytes": {"0": 1, "64": 27}}, "device_ids": "UNKNOWN"},
        "tasks": {"event_helper_offset": 0x3DEA, "event_words": 3, "event_status": 0x10, "checks": event_checks,
                  "event_mask": 31, "charging_events": [5, 6, 7, 8, 9, 10, 31],
                  "port_detection_events": [1, 6, 8, 31]},
        "hardware": "NOT_RUN",
    }


def analyze(parts, identity):
    functions, bodies = host_bodies(parts)
    inventory = identity["segments"]
    bindings = component_bindings(parts, inventory)
    access = host_accesses(parts, bodies)
    ipu = ipu_followup(parts, inventory, bindings, bodies, access)
    usb = usb_evidence(parts["usbcharge"])
    usb["host_mcu_protocol"] = usb_protocol(parts["program"], parts["usbcharge"], usb)
    hm_ddr = rtti_addresses(parts["hm_d_ddr"], {n: parts[n] for n in ("hm_d_prog", "hm_c_ddr", "hr_d_prog")})
    hm_code = parts["hm_c_ddr"]
    code_bytes = len(hm_code.rstrip(b"\xff").rstrip(b"\0"))
    if hm_ddr["matched_base"] != bindings["observed"]["hm_d_ddr"]["buffer"]:
        raise ValueError("HM RTTI origin does not match the ARM loader")
    rtti = parse_hm_rtti(parts["hm_d_ddr"], data_base=hm_ddr["matched_base"], code_bytes=code_bytes,
                         code_base=bindings["observed"]["hm_c_ddr"]["buffer"])
    return {"identity": identity, "host": host_evidence(parts),
            "component_bindings": bindings, "host_functions": functions, "host_accesses": access,
            "ipu_followup": ipu,
            "storage": {n: storage_profile(parts[n]) for n in (*APU, *MICROCODE, *AUX, *DATA)},
            "apu": apu_evidence(parts["apu0_code_i"]), "microcode": microcode_family(parts),
            "tables": data_tables(parts), "hm_ddr": hm_ddr,
            "shared_microcode": shared_microcode_evidence(parts),
            "hm_rtti": rtti, "xm4_code": xm4_kernel_evidence(hm_code, rtti, code_bytes),
            "cdnn_models": {n: parse_cdnn_layer_table(parts[n]) for n in MODELS if n in parts},
            "shared_microcode_arm": arm_shared_microcode_protocol(parts, ipu["extended_evidence"]["window_submit"]),
            "usbcharge": usb,
            "unresolved": dict.fromkeys(("apu_vendor_isa", "alternate_embedded_7b_image",
                                         "companion_mailbox_commands", "companion_serial_protocol",
                                         "shared_microcode_full_isa", "shared_vector_interrupt_names",
                                         "ipu_runtime_structure", "usb_pd_physical_state_meanings",
                                         "usbcharge_bootloader_receiver"))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", nargs="?", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--usb-listing", action="store_true", help="print the byte-checked MCU linear Thumb listing")
    mode.add_argument("--host-listing", action="store_true", help="print complete byte-checked host routine listings")
    args = parser.parse_args()
    try:
        names = SEGMENTS if args.host_listing or args.usb_listing else (*SEGMENTS, *MODELS)
        parts, identity = read_segments(args.firmware or stock.default_firmware(), stock.DEFAULT_KEY_FILE, names=names)
        if args.usb_listing:
            payload, base = usb_payload(parts["usbcharge"])
            listing = mcu_listing(payload, base)
            _, summary = parse_listing(listing, payload, base)
            print(listing.rstrip())
            if summary["trailing_octet"]:
                print(f"{base+len(payload)-1:08x}:  .byte 0x{payload[-1]:02x}")
        elif args.host_listing:
            functions, bodies = host_bodies(parts)
            print(format_host_listing(parts, functions, bodies))
        else:
            print(json.dumps(analyze(parts, identity), ensure_ascii=False, indent=2))
    except (ValueError, BadZipFile, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
