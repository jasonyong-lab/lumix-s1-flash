"""Synthetic boundary checks and mandatory stock MC892 V2.40 evidence checks."""

from collections import Counter, deque
import base64
import hashlib
from itertools import groupby
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import unittest
from unittest.mock import patch

import s1_coproc_re as re_fw


class SharedMicrocodeBoundary(unittest.TestCase):
    def test_block_order_and_partial_blocks(self):
        data = struct.pack("<32H", *range(0x1200, 0x1220))
        for mask in (0, 1, 3, 7, 15):
            count = mask+1
            expected = tuple(value for start in range(0x1200, 0x1220, count)
                             for value in reversed(range(start, start+count)))
            with self.subTest(mask=mask):
                self.assertEqual(re_fw.decode_shared_microcode(data, xor_mask=mask), expected)
        self.assertEqual(re_fw.decode_shared_microcode(data)[:9], (*range(0x1207, 0x11FF, -1), 0x120F))
        for bad, mask in ((data[:-2], 7), (data[:16], 15), (data, 2)):
            with self.assertRaisesRegex(ValueError, "block geometry"):
                re_fw.decode_shared_microcode(bad, xor_mask=mask)

    def test_cross_block_495_uses_following_logical_block(self):
        words = [0] * 32
        words[:2] = [0x92A0, 0x0102]
        words[7:9] = [0x92BF, 0xFF81]
        words[15:17] = [0x92A0, 0x0182]
        raw = b"".join(struct.pack("<8H", *words[i:i+8][::-1]) for i in range(0, len(words), 8))
        evidence = re_fw.microcode_branches(raw, re_fw.decode_shared_microcode(raw), len(raw))
        first, at_start, across = evidence["candidates"]
        self.assertEqual((first["word"], first["raw_word"], first["crosses_block"]),
                         (0x92A00102, 0x92A00102, False))
        self.assertEqual((at_start["offset"], at_start["raw_word"], at_start["displacement"]),
                         (0xE, None, -2))
        self.assertEqual((across["offset"], across["raw_offset"], across["word"], across["raw_word"]),
                         (0x1E, 0xE, 0x92A00182, 0x92A092A0))
        self.assertEqual((across["target_pc_plus_4"], across["target_pc_plus_8"]), (0x28, 0x2C))
        self.assertEqual((evidence["cross_block_count"], evidence["cross_block_changed_low"]), (2, 1))

    def test_call_families_and_out_of_range_targets(self):
        words = [0] * 32
        words[7:11] = [0xF8FF, 0, 0x9360, 0x0800]
        words[11:15] = words[7:11]
        words[15:18] = [0x3C10, 0xC401, 0x049B]
        words[19:23] = [0xF8FF, 1, 0x9360, 0x0800]
        words[23:27] = [0xF8FF, 0, 0xD360, 0x0800]
        words[-1] = 0xF8FF
        evidence = re_fw.microcode_call_targets(tuple(words), 0x80000000, 64)
        self.assertEqual(evidence["sites"], 3)
        self.assertEqual(evidence["targets"], {0x80000020: [14, 22], 0x80008020: [38]})
        self.assertEqual(evidence["by_shift"][7], {"unique_targets": 2, "in_range": 1, "entry_marker": 1,
                                                    "preceded_by_3c10": 1})
        self.assertEqual(evidence["by_shift"][6]["in_range"], 0)
        self.assertEqual(evidence["by_shift"][8]["entry_marker"], 0)

    def test_a32_listing_checks_source_word(self):
        listing = "00001000:\te590000c\tldr\tr0, [r0, #12]"
        data = struct.pack("<I", 0xE590000C)
        rows, coverage = re_fw.parse_listing(listing, data, 0x1000, thumb=False)
        self.assertEqual(rows, {0: ("ldr", "r0, [r0, #12]", 4)})
        self.assertEqual(coverage["listing_bytes"], len(data))
        with self.assertRaisesRegex(ValueError, "objdump address or instruction bytes differ"):
            re_fw.parse_listing(listing, struct.pack("<I", 0xE5900008), 0x1000, thumb=False)


class Synthetic(unittest.TestCase):
    def test_extended_branch_forms_and_adr(self):
        base = 0x1000
        data = bytes.fromhex("00e0 00d0 00b1 40f001a0 00bf")
        targets = {0x1004, 0x1006, 0x1008, 0x4100C}
        self.assertEqual(re_fw.direct_edges(data, base, targets), [
            (base, 0x1004, "T16", "B.n"), (base+2, 0x1006, "T16", "Bcc.n"),
            (base+4, 0x1008, "T16", "CBZ/CBNZ"), (base+6, 0x4100C, "T32", "Bcc.w")])
        arm = struct.pack("<3I", 0xEA000000, 0xEBFFFFFE, 0xFB000000)
        self.assertEqual([edge[1:] for edge in re_fw.direct_edges(arm, base, {0x1004, 0x1008, 0x1012})],
                         [(0x1008, "A32", "B"), (0x1004, "A32", "BL"), (0x1012, "A32", "BLX")])
        self.assertEqual(re_fw.adr_references(bytes.fromhex("01a0 0ff20103 aff23503"), base,
                                             {0x1008, 0x1005, 0xFD3}),
                         [(0, 0x1008, "T16"), (2, 0x1005, "T32"), (6, 0xFD3, "T32")])
        self.assertEqual(re_fw.direct_edges(bytes.fromhex("c0f30080 00f0"), base, {0x1004}), [])

    def test_scatter_lookup_preserves_zero_and_rejects_split_width(self):
        rows = [{"operation": "copy", "r0": 0x1000, "destination": 0x2000, "size": 16},
                {"operation": "zero", "r0": 0, "destination": 0x2010, "size": 16}]
        self.assertEqual(re_fw.scatter_source(rows, 0x2004, 4), {"operation": "copy", "source_va": 0x1004})
        self.assertEqual(re_fw.scatter_source(rows, 0x2010, 4), {"operation": "zero", "source_va": None})
        self.assertIsNone(re_fw.scatter_source(rows, 0x200F, 2))
        with self.assertRaises(ValueError):
            re_fw.scatter_source(rows, 0x2000, 0)
        self.assertEqual(list(re_fw.word_offsets(b"\0"*5, 0)), [0, 1])

    def test_microcode_signed_words_and_cross_phase_signatures(self):
        for units in (8191, -8192, -38, 0):
            self.assertEqual(re_fw.relative_microcode_word(0x495 << 21 | (units & 0x3FFF) << 7 | 17),
                             (units, 17))
        self.assertIsNone(re_fw.relative_microcode_word(0x494 << 21))
        left, right = bytes(0x300)+bytes(range(1, 33))+b"a", bytes(0x302)+bytes(range(1, 33))+b"b"
        self.assertEqual(re_fw.shared_run(left, right, 0x300, 0x302)["bytes"], 32)
        self.assertEqual(re_fw.matching_microcode_signatures(left, right)["phase_delta_mod16"], {14: 1})
        self.assertEqual(re_fw.matching_microcode_signatures(bytes(1024), bytes(1024))["windows"], 0)

    def test_stop_bit_and_public_violation_controls(self):
        body = struct.pack("<4H", 0, 0, 0, 0x100) * 4
        self.assertEqual(re_fw.stop_bit_scores(body, 8)["balanced_accuracy"], 1)
        self.assertEqual(re_fw.stop_bit_scores(bytes(16), 8)["balanced_accuracy"], 0.5)
        self.assertIsNone(re_fw.stop_bit_scores(bytes(7), 8))
        rules = re_fw.public_packet_violations(struct.pack("<I", 0x4001)*8)["0:le"]
        self.assertEqual(rules, {"hexagon_v5x": [5, 5], "ti_c64x": [1, 1]})

    def test_usb_tables_reply_and_xor_validate_lengths(self):
        host = struct.pack("<5I", 4, 0, 5, 0, 3)+bytes(20)
        mcu = struct.pack("<3I", 3, 0x1001, 5)
        self.assertEqual(re_fw.usb_command_tables(host, mcu, 0x1000, 8)[0], [{"command": 3, "tx": 4, "rx": 5}])
        for h, u in ((host[:-1], mcu), (host*2, mcu), (host, mcu[:-1]), (host, mcu[:-4]+bytes([4, 0, 0, 0]))):
            with self.assertRaises(ValueError):
                re_fw.usb_command_tables(h, u, 0x1000, 8)
        self.assertEqual(re_fw.usb_version(bytes([3, 0, 2, 0, 7])), 0x207)
        with self.assertRaises(ValueError):
            re_fw.usb_version(bytes(5))
        self.assertEqual(re_fw.upgrade_chunk_xor(b"\x12\x34"), 1 ^ 0x12 ^ 0x34)
        self.assertEqual(re_fw.upgrade_chunk_xor(bytes(256)), 255)
        for bad in (b"", bytes(257)):
            with self.assertRaises(ValueError):
                re_fw.upgrade_chunk_xor(bad)

    def test_wide_transfers_match_gnu_and_blx_pc_alignment(self):
        raw = bytes.fromhex("00f002f8 fff7fcbf 00bf 00f002e8")
        base = 0x1000
        decoded = {(pc-base, op): int(arg, 16) for pc, _, op, arg in re_fw.objdump_rows(raw, base, True)
                   if op in ("bl", "b.w", "blx")}
        self.assertEqual(decoded, {(0, "bl"): 0x1008, (4, "b.w"): base, (10, "blx"): 0x1010})
        self.assertEqual(re_fw.wide_transfers(raw, base, set(decoded.values())),
                         {0x1008: [0], base: [4], 0x1010: [10]})
        self.assertEqual(re_fw.wide_transfers(raw[:10]+bytes.fromhex("00f003e8"), base, {0x1010}), {0x1010: []})

    def test_movt_seed_scan_preserves_alignment_and_checks_encoding(self):
        insn = struct.pack("<HH", 0xF6C7, 0x3300)
        self.assertEqual(re_fw.movt_seed_sites(insn, {0x7B001234}), [{"site": 0, "high16": 0x7B00, "register": 3}])
        for blob in (b"x"+insn, insn[:3], struct.pack("<HH", 0xF6C7, 0xB300)):
            self.assertEqual(re_fw.movt_seed_sites(blob, {0x7B001234}), [])

    def test_relative_source_forks_and_unknown_input_at_join(self):
        base = 0x1000
        rows = {0: ("movw", "r0, #0", 4), 4: ("movt", "r0, #17320", 4),
                8: ("cbz", "r1, 0x1010", 2), 10: ("add.w", "r0, r0, #131072", 4),
                14: ("b.n", "0x1014", 2), 16: ("add.w", "r0, r0, #393216", 4),
                20: ("bl", "0x2000", 4), 24: ("bl", "0x2000", 4), 28: ("pop", "{r4, pc}", 2)}
        def trace():
            return re_fw.loader_arguments(bytes(30), rows, base, 0, 30, {0x2000})
        self.assertEqual(trace()[20]["r0"], [0x43AA0000, 0x43AE0000])
        self.assertIsNone(trace()[24]["r0"])
        rows[16] = ("ldr.w", "r0, [r3, #0]", 4)
        self.assertIsNone(trace()[20]["r0"])

    def test_host_flow_rejects_branch_into_middle_of_thumb32(self):
        rows = {0: ("cbz", "r0, 0x1004", 2), 2: ("mov.w", "r1, #0", 4), 6: ("bx", "lr", 2)}
        with self.assertRaisesRegex(ValueError, "missing instruction"):
            re_fw.host_flow(rows, 0x1000, 0, 8)
        rows[0] = ("cbz", "r0, 0x1006", 2)
        result = re_fw.host_flow(rows, 0x1000, 0, 8)
        self.assertEqual((result["reachable_rows"], result["return_sites"]), (3, [6]))

    def test_wrong_member_fails_before_key_access(self):
        with patch.object(re_fw.upd, "load", return_value=(memoryview(bytes(512)), 0)), \
                patch.object(re_fw.upd, "read_key") as read_key:
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                re_fw.read_segments(None, None)
            read_key.assert_not_called()

    def test_occupancy_and_fill(self):
        result = re_fw.storage_profile(bytes.fromhex("00010200 00000000 ffffffff"))
        self.assertEqual((result["trailing_ff"], result["preceding_zeros"], result["profile_bytes"]), (4, 5, 4))
        self.assertEqual(result["nonzero_octets_mod4"], [0, 1, 1, 0])
        self.assertEqual(re_fw.storage_profile(b"\xff"*16)["profile_bytes"], 0)

    def test_known_non_native_permutation(self):
        positions = [9, 18, 27, 36]
        logical = list(range(64))
        for t in positions:
            logical[t:t+9] = list(range(128,137))
        packed = [logical[i^3] for i in range(len(logical))]
        ranked = re_fw.order_scores(packed, positions, 9)
        self.assertEqual(len(ranked), 24)
        self.assertEqual((ranked[0]["order"], ranked[0]["equal_pairs"]), ([3, 2, 1, 0], 54))
        self.assertGreater(ranked[0]["equal_pairs"], ranked[1]["equal_pairs"])
        with self.assertRaisesRegex(ValueError, "outside"):
            re_fw.order_scores(packed, [63, 64], 2)

    def test_flat_words_do_not_select_a_lane_order(self):
        scores = re_fw.order_scores([0]*64, [5, 16, 27, 38], 10)
        self.assertEqual(len({r["equal_pairs"] for r in scores}), 1)
        with self.assertRaises(ValueError):
            re_fw.apu_evidence(bytes(64))

    def test_opcode_models_have_positive_controls(self):
        known = {"teakra_br": 0x4187, "mep_bra": 0xB032, "arc_compact_st_s": 0xA700,
                 "xtensa_le_j": 0x0046, "mn10300_rel_jmp": 0x01DC}
        for name, word in known.items():
            self.assertTrue(re_fw.entry_formats(word)[name], name)
            self.assertFalse(re_fw.entry_formats(0xFFFF)[name], name)

    def test_pc_relative_modes_and_alignment(self):
        data = bytearray(80)
        struct.pack_into("<HI", data, 0, 0x4801, 0)
        struct.pack_into("<I", data, 8, 0x7B004000)
        struct.pack_into("<HH", data, 16, 0xF8DF, 0x0010)
        struct.pack_into("<I", data, 36, 0x7C150030)
        struct.pack_into("<II", data, 48, 0xE59F0000, 0)
        struct.pack_into("<I", data, 56, 0x7C160040)
        data[65:69] = struct.pack("<I", 0x7B193400)
        struct.pack_into("<4H", data, 72, 0xF244, 0x0300, 0xF6C7, 0x3300)
        result = re_fw.literal_pools(data)
        refs = result["literal_encoding_candidates"]
        self.assertEqual((refs["7b"]["T16"], refs["7c15"]["T32"], refs["7c16"]["A32"]), (1, 1, 1))
        self.assertEqual(result["exact_words"]["7b193400"], 0)
        self.assertEqual(result["adjacent_thumb_movw_movt"]["7b004000"], 1)
        data[79] ^= 1
        self.assertEqual(re_fw.literal_pools(data)["adjacent_thumb_movw_movt"]["7b004000"], 0)

    def test_rtti_vote_counts_physical_words_and_distinct_offsets(self):
        data = bytearray(256)
        base = 0x84123000
        for off, token in ((32, b"6XM4One\0"), (80, b"6CDNNAb\0")):
            data[off:off+len(token)] = token
        struct.pack_into("<4I", data, 128, base+32, base+32, base+80, base+4096+80)
        vote = re_fw.rtti_addresses(data, {"other": struct.pack("<II", base+4, 1)})
        self.assertEqual((vote["matched_base"], vote["matched_pointers"], vote["runner_up_matches"]),
                         (base, 3, 1))
        self.assertEqual(vote["words_linking_into_nonff_extent"], {"other": 1})

    def test_startup_literals_overlap_and_extensions(self):
        self.assertEqual(re_fw.unpack_initializers(b"\x13AB\x02", 5), b"ABABA")
        self.assertEqual(re_fw.unpack_initializers(b"\x00\x01abc", 3), b"abc")
        self.assertEqual(re_fw.unpack_initializers(b"\xf2\0a\x01", 18), b"a"*18)
        self.assertEqual(re_fw.unpack_initializers(b"\x1eQ\x01\0", 4), b"QQQQ")

    def test_startup_malformed_streams(self):
        for bad, cap in ((b"\x00", 3), (b"\x03A", 4), (b"\x11\x00", 8),
                         (b"\x12X\x02", 8), (b"\x12X\x01", 3), (b"\x1eX\x01", 9)):
            with self.subTest(data=bad, cap=cap), self.assertRaises(ValueError):
                re_fw.unpack_initializers(bad, cap)

    def test_listing_requires_every_address_and_byte(self):
        raw = b"\x00\xbf\x71"
        listing = " 1000:\tbf00\tnop\n 1002:\tAddress 0x1002 is out of bounds."
        _, count = re_fw.parse_listing(listing, raw, 0x1000)
        self.assertEqual((count["listing_bytes"], count["trailing_octet"]), (2, "71"))
        for wrong in (listing.replace("bf00", "bf01"), listing.replace("1000:", "1002:"),
                      listing.splitlines()[0]):
            with self.assertRaises(ValueError):
                re_fw.parse_listing(wrong, raw, 0x1000)

    def test_vector_range_and_thumb_bit(self):
        addr = 0x8001000
        data = bytearray(194)
        struct.pack_into("<II", data, 0, 0x20001000, addr+193)
        data[192:] = b"\xfe\xe7"
        self.assertEqual(re_fw.vector_table(data, addr)[1]["kind"], "self_loop")
        for target in (addr+192, addr+195):
            struct.pack_into("<I", data, 4, target)
            with self.assertRaises(ValueError):
                re_fw.vector_table(data, addr)

    def test_config_length_chain(self):
        conf = bytes.fromhex("090222000101008032 090400000103000000 092111010001221300 0705810304000a")
        self.assertEqual(re_fw.configuration(conf, 0)["declared_report_bytes"], 19)
        for bad in (conf[:-1], conf[:9]+b"\0"+conf[10:], conf.replace(b"\x22\x13", b"\x21\x13")):
            with self.assertRaises(ValueError):
                re_fw.configuration(bad, 0)


def apu0_patch(image, changes):
    patched = bytearray(image)
    for pc, halfword in changes.items():
        struct.pack_into("<H", patched, 2*(pc ^ 3), halfword)
    return patched


class APU0Boundary(unittest.TestCase):
    @staticmethod
    def core(*words, data=None, **options):
        # Independent encoder for the four lanes in each LE64 fetch block.
        logical = list(words) + [0] * (-len(words) % 4)
        image = b"".join(struct.pack("<4H", *reversed(logical[i:i+4])) for i in range(0, len(logical), 4))
        return re_fw.APU0Emulator(image, bytes(65536) if data is None else data, **options)

    def test_fetch_swizzle_and_entire_truncated_instruction(self):
        code = apu0_patch(bytes(65536), {0x7FFF: 0xA4E0}) + bytes(16)
        cpu = re_fw.APU0Emulator(code, bytes(65536))
        cpu.state.pc = 0x7FFF
        stop = cpu.step()
        self.assertEqual((stop["reason"], stop["pc"], stop["words"], stop["executed"]),
                         ("FETCH_OOB", 0x7FFF, (0xA4E0,), 0))
        self.assertEqual(stop["detail"]["word_pc"], 0x8000)
        short = re_fw.APU0Emulator(bytes(7), bytes(8))
        self.assertEqual(short.step()["words"], ())

    def test_fixture_follows_relocated_poll_and_published_values(self):
        cpu = self.core(0xD7E6, 0x7300, 0x1357, 0x9BDF, 0xD7E6, 0xDB00, 0, 0x200,
                        0xD7E6, 0xD300, 0, 0x204, 0x4A60, 0xD7EE, 0x1020, 0xFFFF, 0xFFF7,
                        0xD7E6, 0xDB00, 0, 0x202)
        report = cpu.probe_handshake(0x7B00A000)
        self.assertEqual((report["mailbox_0200"], report["mailbox_0202"]), (0x13579BDF, 0x7B00A000))
        self.assertEqual((report["arm_writes"], report["poll_backedges"], report["endpoint_pc"]), (1, 11, 21))

    def test_predicated_d7e6_lanes_and_unknown_selector(self):
        for flag in (0, 1):
            cpu = self.core(0x4A60, 0xD7E6, 0xD901, 0, 0x2A0, 0xD7E6, 0xD801, 0, 0x2A2,
                            0xD7E6, 0xD102, 0, 0x2A0, 0xD7E6, 0xD003, 0, 0x2A2,
                            0xD7E6, 0xDA00, 0, 0x2A0)
            for reg, value in enumerate((flag, 0xABCDEF01, 2, 3)):
                cpu.state.put(reg, re_fw.APU0Word(value))
            for _ in range(5):
                self.assertIsNone(cpu.step())
            base = 0x2A0 + (0 if flag else 2)
            self.assertEqual([(a.kind, a.address, a.size) for a in cpu.accesses],
                             [("W", base, 4), ("R", base, 4)])
            self.assertEqual(cpu.state.get(2 if flag else 3).value, 0xABCDEF01)
            self.assertEqual(cpu.step()["reason"], "UNKNOWN_OPERANDS")
        unresolved = self.core(0xD7E6, 0xD900, 0, 0x2A0)
        self.assertEqual(unresolved.step()["reason"], "SYMBOLIC")
        self.assertEqual(unresolved.accesses, [])

    def test_last_halfword_and_atomic_multi_access(self):
        cpu = self.core(0xD7E6, 0xCB10, 0, 0x7FFF, 0xD7E6, 0xDB00, 0, 0x7FFF,
                        data=bytes(131072))
        cpu.state.put(16, re_fw.APU0Word(0xDCBA))
        cpu.state.put(0, re_fw.APU0Word(0x12345678))
        self.assertIsNone(cpu.step())
        self.assertEqual(cpu.arm_read(65534, 2), 0xDCBA)
        self.assertEqual(cpu.step()["reason"], "DATA_OOB")
        self.assertEqual((cpu.pc, len(cpu.accesses), cpu.arm_read(65534, 2)), (4, 1, 0xDCBA))
        for offset, width in ((65535, 2), (65536, 1), (-1, 1), (65534, 4)):
            with self.subTest(offset=offset), self.assertRaisesRegex(re_fw.APU0Fault, "DATA_OOB"):
                cpu.arm_read(offset, width)
        dual = self.core(0xC45A, 0x45BB)
        dual.state.put(0, re_fw.APU0Word(12))
        dual.state.put(1, re_fw.APU0Word(0x7FFF))
        dual.state.put(11, re_fw.APU0Word(0x1234))
        self.assertEqual(dual.step()["reason"], "DATA_OOB")
        self.assertEqual((dual.arm_read(24, 4), dual.state.get(0).value, dual.accesses), (0, 12, []))
        pops = self.core(0xF7C6, 0xA007, 0x2883)
        pops.state.put(22, re_fw.APU0Word(0x7FFA))
        self.assertEqual(pops.step()["reason"], "DATA_OOB")
        self.assertEqual((pops.state.get(22).value, pops.state.get(7).known, pops.accesses), (0x7FFA, 0, []))

    def test_signed_latched_repeat_through_marker(self):
        for opcode, reg in ((0x6062, 2), (0x6072, 18)):
            for low in (0xFFFF, 0x8000, 0, 2, 0x7FFF):
                with self.subTest(opcode=hex(opcode), low=hex(low)):
                    cpu = self.core(opcode, 0xD4F6, 0x56C8)
                    cpu.state.put(reg, re_fw.APU0Word(low, 0xFFFF, frozenset(("high",))))
                    cpu.state.put(0, re_fw.APU0Word(0))
                    count = max(0, int.from_bytes(low.to_bytes(2, "little"), "little", signed=True)+1)
                    self.assertIsNone(cpu.step())
                    self.assertEqual(cpu.state.repeat, count)
                    cpu.state.put(reg, re_fw.APU0Word(0x1234))
                    self.assertIsNone(cpu.step())
                    self.assertEqual(cpu.state.repeat, count)
                    for _ in range(max(1, count)):
                        self.assertIsNone(cpu.step())
                    self.assertEqual((cpu.pc, len(cpu.trace), cpu.state.get(0).value), (3, count+2, count))

    def test_unknown_selectors_delayed_fault_and_step_sign(self):
        cpu = self.core(0xED83, 0xA983, 0xFFFF, 0xED83, 0xA984, 2, 0xC16A, 0x7460)
        for reg in (1, 6):
            cpu.state.put(reg, re_fw.APU0Word(0))
        for _ in range(3):
            self.assertIsNone(cpu.step())
        self.assertEqual((cpu.state.get(1).value, cpu.state.get(6).value), (2, 0xFFFFFFFF))
        for words in ((0xED83, 0xA985, 7), (0xC16A, 0x7440), (0xC0A6, 0x8031),
                      (0xF7C6, 0xA007, 0x2882)):
            with self.subTest(words=words):
                stop = self.core(*words).step()
                self.assertEqual((stop["reason"], stop["words"], stop["executed"]),
                                 ("UNKNOWN_OPERANDS", words, 0))
        cpu = self.core(0xD7EA, 0x7360, 0, 4, 0xC16A, 0x7440)
        self.assertIsNone(cpu.step())
        stop = cpu.step()
        self.assertEqual((stop["pc"], stop["pending"], stop["lr"]["value"]), (4, (1, 8), 6))
        self.assertIs(cpu.step(), stop)

    def test_symbolic_lanes_reach_register_predicate_and_consumers(self):
        # Relocate the opaque encoding to PC zero. Only the low byte of its
        # result survives the AND; ARM can read the other three SRAM bytes.
        cpu = self.core(0xAFF0, 0xFF, 0xD7E9, 0x6308, 0, 0xFF, 0xD7E6, 0xDB08, 0, 8)
        for _ in range(3):
            self.assertIsNone(cpu.step())
        self.assertEqual(cpu.arm_read(17, 2), 0)
        with self.assertRaisesRegex(re_fw.APU0Fault, "0000/AFF0"):
            cpu.arm_read(16, 1)
        cpu.arm_write(16, 1, 0xA5)
        self.assertEqual(cpu.arm_read(16, 4), 0xA5)
        cpu = self.core(0xAFE1, 1, 0x08C1, 0xC266, 0x6040)
        self.assertIsNone(cpu.step())
        self.assertIsNone(cpu.step())
        self.assertEqual(cpu.step()["detail"]["use"], "data address")
        for words, use in (((0x6200,), "return target"), ((0x6062,), "repeat count"),
                           ((0xD7E6, 0xDB00, 0, 0x202), "mailbox output"),
                           ((0xD7EE, 0x1020, 0, 0), "branch predicate")):
            with self.subTest(words=words):
                cpu = self.core(*words)
                stop = cpu.step()
                self.assertEqual((stop["reason"], stop["detail"]["use"], cpu.accesses),
                                 ("SYMBOLIC", use, []))
        cpu = self.core(0xCF86, 0x1000, 0x4A60, 0xD7EE, 0x1020, 0, 0)
        self.assertIsNone(cpu.step())
        self.assertIsNone(cpu.step())
        self.assertIn("0000/CF86", cpu.step()["detail"]["sources"])
        cpu = self.core(0xC256, 0x0838)
        cpu.state.put(1, re_fw.APU0Word(0x414))
        self.assertEqual(cpu.step()["detail"]["use"], "I/O output")

    def test_only_observed_timer_address_and_width(self):
        timer = re_fw.APU0_TIMER
        for addr, form, expected in ((timer, 0xD300, None), (timer, 0xC308, "DATA_OOB"),
                                     (timer+1, 0xD300, "DATA_OOB"), (timer, 0xDB00, "DATA_OOB")):
            with self.subTest(addr=addr, form=form):
                reads = []

                def read(bus_address):
                    reads.append(bus_address)
                    return 0x89ABCDEF

                cpu = self.core(0xD7E6, form, addr >> 16, addr & 0xFFFF, timer_read=read)
                stop = cpu.step()
                if expected:
                    self.assertEqual((stop["reason"], reads), (expected, []))
                else:
                    self.assertIsNone(stop)
                    self.assertEqual((cpu.state.get(0).value, reads), (0x89ABCDEF, [0x7F020024]))
        cpu = self.core(0xD7E6, 0xD300, timer >> 16, timer & 0xFFFF)
        self.assertEqual(cpu.step()["reason"], "UNMODELLED_TIMER")

    def test_p7d_interrupt_mask_operands(self):
        cpu = self.core(0xC140, 0, 0xC140, 0x4000, 0xC140, 0x0001, p7d=True)
        self.assertIsNone(cpu.step())
        self.assertTrue(cpu.state.irq_masked)
        self.assertIsNone(cpu.step())
        self.assertFalse(cpu.state.irq_masked)
        self.assertEqual(cpu.step()["reason"], "UNKNOWN_OPERANDS")
        for words in ((0x6440,), (0x66C4,), (0xC0A7, 0x3C66), (0xC0F6, 0x59B2),
                      (0xC0FE, 0x0983), (0xF7C6, 0xA017, 0xB1EE), (0xF7C6, 0xA002, 0x0807)):
            with self.subTest(words=words):
                cpu = self.core(*words, p7d=True)
                self.assertTrue(cpu.step()["reason"].startswith("UNKNOWN_"))
                self.assertEqual((cpu.trace, cpu.accesses), ([], []))
        cpu = self.core(0x6E80, 0, 0x6200, p7d=True)
        cpu.state.put(0, re_fw.APU0Word(2))
        self.assertIsNone(cpu.step())
        self.assertEqual((cpu.pc, cpu.state.lr.value), (2, 1))
        self.assertIsNone(cpu.step())
        self.assertEqual(cpu.pc, 1)

    def test_p7d_receive_mask_signed_compare_and_two_instruction_repeat(self):
        cpu = self.core(0xC74E, 0x0044, 0xC14E, 0x4460, 0xD7FE, 0x0761, 0, 0x7FE3, p7d=True)
        cpu.state.put(0, re_fw.APU0Word(0x8000000D))
        cpu.state.put(1, re_fw.APU0Word(0xFFFFFFFF))
        self.assertIsNone(cpu.step())
        self.assertEqual(cpu.state.get(0), re_fw.APU0Word(4))
        self.assertIsNone(cpu.step())
        self.assertEqual(cpu.state.cc[0], re_fw.APU0Word(0))
        self.assertIsNone(cpu.step())
        self.assertEqual(cpu.state.cc[0], re_fw.APU0Word(1))
        for value, expected in ((re_fw.APU0Word(0x7FE3), re_fw.APU0Word(0)),
                                (re_fw.APU0Word.unknown("cursor"),
                                 re_fw.APU0Word(0, 0xFFFFFFFE, frozenset(("cursor",))))):
            cpu.state.pc = 4
            cpu.state.put(1, value)
            self.assertIsNone(cpu.step())
            self.assertEqual(cpu.state.cc[0], expected)

        cpu = self.core(0xA00F, 0xFFFF, 0xC4A6, 0x4100, 0xC26E, 0x4080, p7d=True)
        cpu.state.put(1, re_fw.APU0Word(0x2000))
        cpu.state.put(6, re_fw.APU0Word(0x2100))
        for i in range(16):
            cpu.arm_write(0x4000+2*i, 2, 0x5110+i)
        for _ in range(33):
            self.assertIsNone(cpu.step())
        self.assertEqual([entry.pc for entry in cpu.trace], [0]+[2, 4]*16)
        self.assertEqual((cpu.pc, cpu.state.block, cpu.state.get(1).value), (6, None, 0x2010))
        self.assertEqual([a.value.value for a in cpu.accesses if a.kind == "W"], list(range(0x5110, 0x5120)))

    def test_p7d_indirect_store_uses_only_the_accumulator_low_half(self):
        cpu = self.core(0x1200, 0x1200, p7d=True)
        for address, accumulator, initial, expected in ((0x7000, 0xCAFE3456, 0x1122DEAD, 0x11223456),
                                                        (0x7010, 0xBEEF789A, 0x4455DEAD, 0x4455789A)):
            cpu.arm_write(2*address, 4, initial)
            cpu.state.put(0, re_fw.APU0Word(address))
            cpu.state.put(8, re_fw.APU0Word(accumulator))
            self.assertIsNone(cpu.step())
            self.assertEqual(cpu.arm_read(2*address, 4), expected)
            self.assertEqual(cpu.state.get(0).value, address)
        self.assertEqual([(a.address, a.size, a.value.value) for a in cpu.accesses],
                         [(0x7000, 2, 0x3456), (0x7010, 2, 0x789A)])

    def test_p7d_dispatch_prefix_and_table_loads(self):
        cpu = self.core(0xCC26, 0x4107, 0xCE06, 0x0801, 0xCC26, 0x8088,
                        0xC4A6, 0x1000, 0xC4A6, 0x5000, 0x1820, 0x1840, 0xC70E, 0x1063, p7d=True)
        for reg, value in ((0, 0x100), (3, 0x80000001), (7, 0x24), (8, 1)):
            cpu.state.put(reg, re_fw.APU0Word(value))
        cpu.arm_write(0x200, 4, 0x80)
        cpu.arm_write(0x100, 4, 0xABCDEF01)
        cpu.arm_write(0x240, 4, 0xBEEF0080)
        for _ in range(3):
            self.assertIsNone(cpu.step())
        self.assertEqual((cpu.state.get(1).value, cpu.state.get(2).value), (0x120, 0xFFFFFFFF))
        for _ in range(5):
            self.assertIsNone(cpu.step())
        self.assertEqual(tuple(cpu.state.get(i).value for i in (0, 1, 2, 9)), (0x80, 0xABCDEF01, 0xABCDEF01, 2))
        self.assertEqual([(a.instruction.pc, a.address, a.size) for a in cpu.accesses],
                         [(6, 0x100, 4), (8, 0x120, 2), (10, 0x80, 4), (11, 0x80, 4)])

    def test_p7d_external_bus_bounds_and_atomic_failure(self):
        events = []

        def bus(byte_address, size, write, value):
            events.append((byte_address, size, write, value))
            return True if write else 0xDEAD1234

        def direct(selector, byte_address, backend=bus):
            word_address = byte_address//2
            return self.core(0xD7E6, selector, word_address >> 16, word_address & 0xFFFF, p7d=True, bus=backend)

        for address, selector in ((0x7F020024, 0xD300), (0x7F042004, 0xC300),
                                  (0x7F042008, 0xC300), (0x7F04200C, 0xC300), (0x7F042014, 0xC300),
                                  (0x7F04201C, 0xC300), (0x7F042020, 0xC300)):
            with self.subTest(read=hex(address)):
                cpu = direct(selector, address)
                self.assertIsNone(cpu.step())
                size = 4 if selector == 0xD300 else 2
                self.assertEqual(events[-1], (address, size, False, 0))
                self.assertEqual(cpu.state.get(0).value, 0xDEAD1234 if size == 4 else 0x1234)
        for address, selector in ((0x7F085004, 0xDB00), (0x7F08500C, 0xDB00), (0x7F081C04, 0xDB00),
                                  (0x7F042004, 0xCB00), (0x7F042008, 0xCB00), (0x7F042014, 0xCB00),
                                  (0x7F042020, 0xCB00)):
            with self.subTest(write=hex(address)):
                cpu = direct(selector, address)
                cpu.state.put(0, re_fw.APU0Word(0xFAFA5678))
                self.assertIsNone(cpu.step())
                size = 4 if selector == 0xDB00 else 2
                self.assertEqual(events[-1], (address, size, True, 0xFAFA5678 if size == 4 else 0x5678))
        events.clear()
        for address, selector in ((0x7F042000, 0xC300), (0x7F042008, 0xD300), (0x7F04200C, 0xCB00),
                                  (0x7F04201C, 0xCB00), (0x7F020024, 0xDB00), (0x7F081C04, 0xD300)):
            with self.subTest(address=hex(address), selector=hex(selector)):
                self.assertEqual(direct(selector, address).step()["reason"], "DATA_OOB")
        self.assertEqual(direct(0xCB00, 0x7F042008).step()["detail"]["use"], "external write")
        self.assertEqual(events, [])
        self.assertEqual(direct(0xC300, 0x7F042008, lambda *_: None).step()["reason"], "EXTERNAL_READ_ERROR")
        for address, expected, calls in ((0x2000, "EXTERNAL_WRITE_ERROR", 1),
                                         (0x7F081C04, "MULTIPLE_EXTERNAL_WRITES", 0)):
            events.clear()

            def reject(*args):
                events.append(args)
                return False

            cpu = self.core(0xC45A, 0x45BB, p7d=True, bus=reject)
            for reg, value in ((0, address//2), (1, 0x7F085004//2), (11, 0xDEADBEEF)):
                cpu.state.put(reg, re_fw.APU0Word(value))
            self.assertEqual(cpu.step()["reason"], expected)
            self.assertEqual((cpu.pc, cpu.arm_read(0x2000, 4), cpu.trace, cpu.accesses), (0, 0, [], []))
            self.assertEqual((cpu.state.get(0).value, cpu.state.get(1).value), (address//2, 0x7F085004//2))
            self.assertEqual(len(events), calls)


class StockMC892(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parts, cls.identity = re_fw.read_segments(re_fw.stock.default_firmware(), re_fw.stock.DEFAULT_KEY_FILE)
        cls.report = re_fw.analyze(cls.parts, cls.identity)

    def test_shared_495_fixes_retail_cross_block_low_halves(self):
        branches = self.report["shared_microcode"]["branches"]
        self.assertEqual(tuple(len(branches[n]["candidates"]) for n in re_fw.MICROCODE), (39, 96, 80, 5, 44))
        self.assertEqual(tuple(branches[n]["cross_block_changed_low"] for n in re_fw.MICROCODE), (6, 15, 10, 0, 6))
        self.assertEqual(sum(row["cross_block_count"] for row in branches.values()), 37)
        self.assertEqual([sum(row["targets_in_range"][k] for row in branches.values()) for k in (4, 8)], [263, 264])
        rc = next(row for row in branches["rc_code"]["candidates"] if row["offset"] == 0x54E)
        raw = self.parts["rc_code"]
        self.assertEqual((rc["raw_offset"], rc["raw_word"], rc["word"]), (0x53E, 0x92A0FC00, 0x92A01182))
        self.assertEqual(rc["raw_word"], struct.unpack_from("<I", raw, 0x53E)[0])
        low = struct.unpack_from("<H", raw, 0x55E)[0]
        self.assertEqual(rc["word"] & 0xFFFF, low)
        hm = next(row for row in branches["hm_c_prog"]["candidates"] if row["offset"] == 0x44)
        self.assertEqual((hm["word"], hm["target_pc_plus_4"], hm["target_pc_plus_8"]), (0x92BFED00, -4, 0))

    def test_shared_logical_signatures_and_opcode_families(self):
        report = self.report["shared_microcode"]
        self.assertEqual(report["evidence"], "OFFLINE_VERIFIED")
        raw, logical = (report["signatures"][name] for name in ("raw", "logical"))
        self.assertEqual((raw["windows"], raw["cross_phase_windows"], raw["phase_delta_mod16"]),
                         (1497, 72, {0: 1425, 2: 72}))
        self.assertEqual((logical["windows"], logical["cross_phase_windows"], logical["phase_delta_mod16"]),
                         (1777, 329, {0: 1448, 2: 13, 4: 195, 6: 121}))
        opcodes = report["opcode_families"]
        self.assertEqual((opcodes["windows"], opcodes["adjacent_pairs"], opcodes["distinct_families"]),
                         (73361, 73335, 1847))
        self.assertEqual([opcodes["segments"][n]["nonzero_windows"] for n in re_fw.MICROCODE],
                         [2102, 24560, 13878, 933, 31888])
        self.assertEqual([round(opcodes["segments"][n]["high11_entropy"], 2) for n in re_fw.MICROCODE],
                         [7.21, 7.96, 7.96, 7.18, 8.29])
        top = opcodes["top"]
        self.assertEqual([v["windows"] for v in top.values()],
                         [3220, 3115, 2515, 2311, 1976, 1760, 1629, 1503, 1178, 1125, 817, 791, 731, 721, 718])
        self.assertEqual(top[0x7C0]["modal_high16"], (0xF800, 2836))
        self.assertEqual(top[0x741]["following"], (0x761, 637))
        self.assertEqual(top[0x780]["following"], (0x780, 1033))
        self.assertEqual({k: (v["fixed_low21_mask"], v["fixed_low21_value"]) for k, v in top.items()
                          if v["fixed_low21_mask"]}, {0x1E6: (0x100000, 0)})

    def test_shared_copy_operands_reproduce_five_data_intervals(self):
        report = self.report["shared_microcode"]
        loops = report["copy_loops"]
        self.assertEqual([len(loops[n]) for n in re_fw.MICROCODE], [4, 2, 2, 0, 2])
        self.assertTrue(all(row["access_words"] == (0xC1C01C06, 0xC3001C26) and row["in_bounds"]
                            for rows in loops.values() for row in rows))
        self.assertEqual((report["equal_copy_intervals"], report["nonempty_copy_intervals"]), (5, 5))
        for name, data_name, intervals in (
                ("rc_code", "rc_data", [(0xC0EE, 0x3269C, 0, 0x24)]),
                ("nr_code", "nr_data", [(0x6C74, 0x2441C, 0x11C, 0x80), (0x6CDC, 0x24300, 0, 0x11C)]),
                ("hr_c_prog", "hr_d_prog", [(0xF104, 0x3BEB0, 0x38600, 0x4A4), (0xF174, 0x3B8BC, 0x38000, 0x5F4)])):
            with self.subTest(name=name):
                self.assertEqual([(p["offset"], p["source"], p["destination"], p["size"])
                                  for p in loops[name] if p["size"]], intervals)
                for _, src, dst, size in intervals:
                    data = self.parts[data_name]
                    self.assertTrue(any(data[src:src+size]))
                    self.assertEqual(data[src:src+size], data[dst:dst+size])

    def test_shared_copy_rejects_changed_data_access_and_bounds(self):
        data = bytearray(self.parts["rc_data"])
        data[0] ^= 1
        changed = re_fw.shared_microcode_evidence({**self.parts, "rc_data": data})
        self.assertEqual((changed["equal_copy_intervals"], changed["nonempty_copy_intervals"]), (4, 5))
        row = changed["copy_loops"]["rc_code"][1]
        self.assertTrue(row["operand_pair_matches"])
        self.assertFalse(row["equal"])

        raw = self.parts["rc_code"]
        code = list(re_fw.decode_shared_microcode(raw))
        code[(0xC0EE+0x22)//2] ^= 1
        row = re_fw.microcode_copy_intervals(tuple(code), self.parts["rc_data"])[1]
        self.assertTrue(row["equal"])
        self.assertFalse(row["operand_pair_matches"])
        row = re_fw.microcode_copy_intervals(tuple(code), self.parts["rc_data"][:0x3269C])[1]
        self.assertFalse(row["in_bounds"])
        self.assertFalse(row["equal"])

    def test_hm_rtti_resolves_layouts_and_primary_copy_references(self):
        rtti = self.report["hm_rtti"]
        classes, records = rtti["classes"], rtti["records"]
        self.assertEqual((rtti["data_base"], rtti["code_base"]), (0x84568000, 0x84268000))
        self.assertEqual((rtti["copy_stride"], rtti["identical_prefix_bytes"]), (0x6A3C, 0x66EC))
        self.assertEqual((rtti["primary_name_pointers"], rtti["secondary_name_pointers"]), (74, 0))
        self.assertEqual((len(classes), len(records), rtti["class_vtables"], len(rtti["code_entries"])), (37, 72, 36, 524))
        self.assertEqual(rtti["class_kinds"], {"class": 7, "single": 24, "multiple": 6})
        self.assertEqual(len(rtti["direct_cdnn_layer_types"]), 20)
        self.assertTrue(all(records[off]["bases"] == [{"type_offset": classes["CDNNLayer"]}]
                            for off in rtti["direct_cdnn_layer_types"]))
        kernels = [records[off] for name, off in classes.items() if name.startswith("XM4")]
        self.assertEqual(len(kernels), 20)
        self.assertTrue(all(row["bases"] == [{"type_offset": classes["CDNNKernel"]}] for row in kernels))
        self.assertEqual((classes["XM4ConvKernel"], classes["CDNNKernel"]), (0x60B0, 0x5484))
        conv = records[classes["XM4ConvKernel"]]
        self.assertEqual((conv["type_info_vtable"], conv["name_pointer"], conv["vtable_address"], conv["methods"][:2]),
                         (0x8456A2A8, 0x8456E0A0, 0x8456E0C4, [0xC47C2, 0xC4784]))
        multi = records[classes["CDNNLayer"]]
        self.assertEqual((multi["flags"], len(multi["bases"])), (0, 2))
        for item in multi["bases"]:
            self.assertIn(item["type_offset"], records)
            self.assertIn("offset_flags", item)

    def test_hm_rtti_rejects_invalid_type_references_and_extent(self):
        rtti = self.report["hm_rtti"]
        options = dict(data_base=rtti["data_base"], code_base=rtti["code_base"], code_bytes=len(self.parts["hm_c_ddr"]))
        for field, value, error in (
                (rtti["classes"]["XM4ConvKernel"]+4, 0, "unreferenced"),
                (rtti["classes"]["XM4ConvKernel"]+8, 0, "missing base"),
                (rtti["classes"]["CDNNLayer"]+0xC, 0xFFFFFFFF, "base count")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, error):
                corrupt = bytearray(self.parts["hm_d_ddr"])
                struct.pack_into("<I", corrupt, field, value)
                re_fw.parse_hm_rtti(corrupt, **options)
        with self.assertRaisesRegex(ValueError, "two locations"):
            re_fw.parse_hm_rtti(self.parts["hm_d_ddr"][:rtti["copy_stride"]], **options)

    def test_xm4_rebuilds_vtables_and_extracts_stack_and_returns(self):
        report = self.report["xm4_code"]
        self.assertEqual(report["kernel_count"], 20)
        self.assertEqual(report["self_rebuild_by_xor"], {0: [0, 0], 1: [0, 0], 3: [0, 0], 7: [19, 19], 15: [0, 0]})
        for slot in (0, 1):
            self.assertEqual([n for n, row in report["kernels"].items() if not row["slots"][slot]["matches"]],
                             ["XM4InputKernel"])
        self.assertEqual(report["stack_pairs"], 19)
        self.assertEqual([n for n, row in report["kernels"].items() if not row["stack_pair_matches"]],
                         ["XM4InputKernel"])
        conv = report["kernels"]["XM4ConvKernel"]
        self.assertEqual(conv["slots"][1]["halfwords"][:4], (0xFA11, 0x5B83, 0xE838, 0xF880))
        self.assertEqual(conv["slots"][1]["address"], 0x8456E0C4)
        self.assertEqual([(row["word"], row["adjustment"]) for row in conv["stack_fields"]],
                         [(0xBC07FEE0, -9), (0xBC000120, 9)])
        self.assertEqual((len(report["six_byte_entries"]), report["returns_3c10"], report["returns_a838_f000_3c10"]),
                         (52, 52, 50))

    def test_xm4_changed_method_body_loses_independent_matches(self):
        original = self.report["xm4_code"]
        conv = original["kernels"]["XM4ConvKernel"]
        code = bytearray(self.parts["hm_c_ddr"])
        code_bytes = len(code.rstrip(b"\xff").rstrip(b"\0"))
        short = next(row for row in original["six_byte_entries"] if row["halfwords"] == (0xA838, 0xF000, 0x3C10))
        for offset, mask in ((conv["slots"][1]["entry_offset"]+6, 0x20),
                             (conv["stack_fields"][1]["offset"]+2, 0x20), (short["offset"]+4, 1)):
            physical = 2*((offset//2) ^ 7)
            old, = struct.unpack_from("<H", code, physical)
            struct.pack_into("<H", code, physical, old ^ mask)
        changed = re_fw.xm4_kernel_evidence(code, self.report["hm_rtti"], code_bytes)
        self.assertEqual(changed["self_rebuild_by_xor"][7], [19, 18])
        self.assertEqual((changed["stack_pairs"], changed["returns_3c10"], changed["returns_a838_f000_3c10"]),
                         (18, 51, 49))

    def test_xm4_49b_extraction_keeps_sites_and_target_controls(self):
        calls = self.report["xm4_code"]["calls_49b"]
        self.assertEqual((calls["sites"], len(calls["targets"])), (4637, 523))
        self.assertEqual(calls["targets"][0x84268000], [0x4C24])
        self.assertEqual(len({off for offsets in calls["targets"].values() for off in offsets}), calls["sites"])
        self.assertEqual([(calls["by_shift"][k]["in_range"], calls["by_shift"][k]["entry_marker"],
                           calls["by_shift"][k]["preceded_by_3c10"]) for k in (6, 7, 8)],
                         [(574, 3, 0), (523, 217, 279), (523, 2, 3)])

    def test_arm_shared_microcode_protocol_and_request_layouts(self):
        arm = self.report["shared_microcode_arm"]
        self.assertEqual((arm["evidence"], arm["open_va"], arm["submit_va"], arm["mmio_base"]),
                         ("DISASM_VERIFIED", 0x5D62F4, 0x5D631A, 0x7C01F000))
        self.assertEqual([(q["segment"], q["open"]["offset"], q["submit"]["offset"]) for q in arm["callers"].values()],
                         [("postboot3", 0x16070, 0x160B6), ("program", 0x4313F2, 0x431428),
                          ("program", 0x4DF740, 0x4DF824)])
        self.assertEqual(arm["callback_table"], {"offset": 0xCAC070, "address": 0x26D6FAC,
                                                "entries": [0x626CC1, 0x626D89, 0x626DD7, 0x626E2D,
                                                            0x626E41, 0x626E53, 0x626E65]})
        self.assertEqual(arm["open"], {"control_write": [0x84, 0xB8], "set_then_clear_bit0": [0x34, 0x38],
                                      "pulse_bit0": 0x3C, "wait_status": 2, "max_checks": 12, "timeout_result": 0})
        self.assertEqual(arm["submit"], {"context_fields": [0x10, 0x14], "parameter_mmio_offset": 0x70,
                                        "signal_mmio_offset": 0x18, "wait_status": 0, "max_checks": 12,
                                        "timeout_result": 1})
        self.assertEqual(arm["status"], {"offset": 0x20, "test_masks": [16, 8], "results": [0, 1, 2]})
        irq = arm["interrupts"]
        self.assertEqual((irq["table_va"], irq["dispatch_va"], irq["gic_iar"]["core0_address"]),
                         (0x2C6CDB8, 0x4CB428, 0x7000200C))
        self.assertEqual([(i, h["register_site"], h["handler_va"], h["completion_statuses"], h["acknowledge_value"],
                           h["parameter_clear_value"]) for i, h in irq["handlers"].items()],
                         [(160, 0xE4E92, 0x572FFC, [0], 0xFF, 0), (161, 0xE4EA4, 0x573036, [1, 2], 0xFF, 0)])
        rc = arm["requests"]["RC/NR"]
        self.assertEqual((rc["callback"], rc["notification_address"], rc["type"], rc["status_gate"]),
                         (0x1406077, 0x4F4C754, 0x2004, 0))
        self.assertEqual(rc["task_tag_word_offsets"], {0x20000048: [0x23E128], 0x20000041: [0x245E8C]})
        self.assertEqual(rc["request_layouts"][1]["halfword_tail"], {"offset": 0x40, "count": 25})
        self.assertEqual(arm["requests"]["HR"]["halfword_copies"], [(0x10, 0x1C), (0x12, 0x1E), (0x14, 0x20)])
        self.assertEqual(arm["requests"]["HM"], {"result_pointer_offset": 0x30, "rows": 60, "row_bytes": 16,
                                                "word_offset": 0xC})
        self.assertTrue(all(not any(counts.values()) for counts in arm["unbound_7b180000"].values()))

    def test_arm_shared_protocol_rejects_corrupt_anchors(self):
        window = self.report["ipu_followup"]["extended_evidence"]["window_submit"]
        program = self.parts["program"]
        for offset, replacement, error in (
                (0xE4E90, struct.pack("<H", 0x20A2), "IRQ 160"),
                (0x50AA74, struct.pack("<I", 0x7C01E000), "MMIO base"),
                (0x431428, bytes.fromhex("00bf00bf"), "protocol operand"),
                (0xCAC080, struct.pack("<I", 0x626E40), "callback table")):
            with self.subTest(offset=offset), self.assertRaisesRegex(ValueError, error):
                modified = program[:offset] + replacement + program[offset+len(replacement):]
                re_fw.arm_shared_microcode_protocol({**self.parts, "program": modified}, window)

    def test_apu0_two_retail_handshakes(self):
        for ptr in (0x7B00A000, 0x7B00B000):
            with self.subTest(ptr=hex(ptr)):
                r = re_fw.run_apu0_handshake_probe(self.parts["apu0_code_i"], self.parts["apu0_data_i"], ptr)
                self.assertEqual((r["status"], r["halt"], r["observer_fault"]),
                                 ("second_reply_written", None, None))
                self.assertEqual((r["endpoint_pc"], r["instructions"], r["covered_pcs"], r["distinct_heads"]),
                                 (0x4068, 2180, 832, 151))
                self.assertEqual((r["sram_reads"], r["sram_writes"], r["poll_backedges"], r["arm_writes"]),
                                 (131, 1379, 11, 1))
                self.assertEqual((r["injected_after"], r["dispatches"]), (343, 2184))
                self.assertEqual((r["mailbox_0200"], r["mailbox_0202"], r["object_58"], r["object_6c"]),
                                 (0x2100, 1, 0x056C, 0x1234))
                self.assertEqual(r["table_offsets"], (0x148, 0x31F0, 0x40D0, 0x4358, 0x450C, 0x5F90))
                self.assertEqual(r["table_values"], (0x1234, 0x5678, 0x9012, 0x3456, 0x7890, 0x5678))

    def test_apu0_table_follows_changed_offset_and_reads_full_word(self):
        image = apu0_patch(self.parts["apu0_code_i"], {0x3F31: 0x9234, 0x3F54: 0x148})
        r = re_fw.run_apu0_handshake_probe(image, self.parts["apu0_data_i"], 0x7B00A000)
        self.assertEqual((r["table_offsets"][:2], r["table_values"][:2]), ((0x148,)*2, (0xFFFF9234,)*2))
        self.assertEqual((r["object_58"], r["object_6c"]), (0x56C, 0x1234))

    def test_apu0_four_negative_controls(self):
        original = self.parts["apu0_code_i"]
        for pc, replacement, first, second in ((None, None, 0, 0), (0x3F25, 0x2101, 0x2101, 1),
                                               (0x3F29, 0xDB01, 0x5678, 1), (0x4063, 0x4300, 0x2100, 0)):
            with self.subTest(pc=pc):
                code = bytes(len(original)) if pc is None else apu0_patch(original, {pc: replacement})
                cpu = re_fw.APU0Emulator(code, self.parts["apu0_data_i"])
                r = cpu.probe_handshake(0x7B00A000)
                self.assertEqual((r["mailbox_0200"], r["mailbox_0202"]), (first, second))
                self.assertIsNone(r["observer_fault"])
                if pc is None:
                    self.assertEqual((r["sram_writes"], r["sram_reads"], r["arm_writes"]), (0, 0, 0))
                    self.assertEqual((r["endpoint_pc"], r["instructions"], r["halt"]["reason"]),
                                     (0x8000, 32768, "FETCH_OOB"))
                else:
                    self.assertEqual((r["endpoint_pc"], r["instructions"], r["arm_writes"]), (0x4068, 2180, 1))
                    writes = [(a.instruction.pc, a.instruction.words[1], a.address, a.size, a.value.value)
                              for a in cpu.accesses if a.kind == "W" and a.instruction.pc in (0x3F28, 0x4064)]
                    self.assertEqual(writes, [(0x3F28, 0xDB01 if pc == 0x3F29 else 0xDB00, 0x200, 4, first),
                                              (0x4064, 0xDB00, 0x202, 4, second)])

    def test_apu0_step_model_discrimination(self):
        # The only consumer in these three iterations uses selectors (4,3).
        # Exchanging the two producer immediates swaps its inputs; clearing both
        # freezes both increments. All five runs execute the same decoder.
        code = self.parts["apu0_code_i"]
        self.assertEqual(tuple(struct.unpack_from("<H", code, 2*(pc ^ 3))[0]
                               for pc in (0x3D69, 0x3D6C)), (0x20, 6))
        for label, changes, distinct, addresses, values in (
                ("paired", {}, 66, (0x3898, 0x38B8, 0x38D8), (0x260, 0x266, 0x26C)),
                ("exchanged", {0x3D69: 6, 0x3D6C: 0x20}, 37, (0x3898, 0x389E, 0x38A4), (0x260, 0x280, 0x2A0)),
                ("frozen", {0x3D69: 0, 0x3D6C: 0}, 22, (0x3898,)*3, (0x260,)*3),
                ("step3", {0x3D69: 0x12}, 56, (0x3898, 0x38AA, 0x38BC), (0x260, 0x266, 0x26C)),
                ("step4", {0x3D6C: 0xC}, 66, (0x3898, 0x38B8, 0x38D8), (0x260, 0x26C, 0x278))):
            with self.subTest(label=label):
                cpu = re_fw.APU0Emulator(apu0_patch(code, changes), self.parts["apu0_data_i"])
                self.assertEqual(cpu.probe_handshake(0x7B00A000)["mailbox_0202"], 1)
                writes = [a for a in cpu.accesses if a.kind == "W" and 0x39AB <= a.instruction.pc <= 0x3A2D
                          and a.instruction.words[0] in (0xC26E, 0xEDB0)]
                self.assertEqual((len(writes), len({a.address for a in writes})), (66, distinct))
                self.assertEqual([(a.address, a.value.value) for a in writes if a.instruction.pc == 0x39B0],
                                 list(zip(addresses, values)))
                self.assertEqual(sum(i.pc == 0x3A2D and i.words == (0xC16A, 0x7460) for i in cpu.trace), 3)

    def test_apu0_retirement_grades_symbols_and_post_handshake(self):
        cpu = re_fw.APU0Emulator(self.parts["apu0_code_i"], self.parts["apu0_data_i"],
                                 p7d=True, timer_read=lambda _: 0x1357)
        cpu.probe_handshake(0x7B00A000)
        for n, expected in enumerate(((92, 875), (46, 774), (6, 146), (7, 385)), 1):
            heads = [i.words[0] for i in cpu.trace if len(i.words) == n]
            self.assertEqual((len(set(heads)), len(heads)), expected)
        self.assertEqual(Counter(i.grade for i in cpu.trace), {"P": 1414, "I": 741, "C": 15, "S": 5, "U": 5})
        self.assertEqual([i.pc for i in cpu.trace if i.grade == "U"], [0x3DEB, 0x3DF1, 0x3E01, 0x3E20, 0x3E22])
        self.assertEqual(cpu.state.ports["CR", 9], re_fw.APU0Word(0x3F))
        self.assertEqual(cpu.state.modes, (0x8020, 0x802C, 0x8030))
        self.assertEqual((cpu.state.steps[3], cpu.state.steps[4]), (0x20, 6))
        with self.assertRaisesRegex(re_fw.APU0Fault, r"I\[0300\]"):
            cpu.arm_read(2*0x58, 4)
        for addr, value in ((0x30C, 0), (0x414, 1)):
            word = cpu.state.ports["I", addr]
            self.assertEqual((word.known, word.value), (1, value))
        important = (0, 0x2A, 0x1000, 0x105C, 0x1019, 0x1021, 0x1066, 0x1084, 0x627E,
                     0x6E7E, 0x1060, 0x3F05, 0x0577, 0x0509, 0x3DD2, 0x3F28, 0x3F76, 0x3FB7,
                     0x4027, 0x3991, 0x3D52, 0x384A, 0x3851, 0x4054, 0x42D1, 0x431D, 0x4058, 0x4063, 0x4064)
        pcs = iter(i.pc for i in cpu.trace)
        for pc in important:
            self.assertIn(pc, pcs)
        # First 664C fill, with requested length 16h. The two instructions
        # emit halfwords or pairs of longwords; check each actual addressed lane.
        writes = [a for a in cpu.accesses if a.instruction.pc in (0x6663, 0x6668)]
        lanes = [word for a in writes[:12] for word in range(a.address, a.address+a.size//2)]
        self.assertEqual(lanes, list(range(0x98, 0xAE)))
        for pc in (0x4068, 0x4069, 0x406D, 0x3EA9, 0x3EAA, 0x3EAB, 0x3EAC, 0x3EAD, 0x3EAE, 0x3EAF):
            self.assertEqual(cpu.pc, pc)
            self.assertIsNone(cpu.step())
        self.assertEqual((cpu.pc, len(cpu.trace)), (0x3EB3, 2190))
        loop = (0x3EB3, 0x3EB7, 0x3EBA, 0x3EBB, 0x3EBF, 0x3EC3, 0x3EC4, 0x3EC8,
                0x3ECC, 0x3ED0, 0x3ED4, 0x3ED6)
        for _ in range(3):
            cpu.arm_write(0x420, 4, 0)
            for pc in loop:
                self.assertEqual(cpu.pc, pc)
                self.assertIsNone(cpu.step())
            self.assertTrue(cpu.waiting)
        self.assertEqual((cpu.pc, len(cpu.trace)), (0x3EB3, 2226))
        runtime = [a for a in cpu.accesses if a.retirement > 2190]
        self.assertEqual([(a.instruction.pc, a.address, a.size, a.value.value)
                          for a in runtime if a.kind == "W"], [(0x3EBB, 0x2A0, 4, 0)] * 3)
        self.assertFalse(any(a.kind == "IO_READ" for a in runtime))
        self.assertEqual(tuple(cpu.arm_read(2 * (0x4844 + 2*i), 4) for i in range(6)),
                         (0x0515, 0x051B, 0x0521, 0x0527, 0x056D, 0x0544))
        cpu.arm_write(2 * 0x3450, 4, 1)
        cpu.arm_write(0x420, 4, 1)
        for _ in range(512):
            if stop := cpu.step():
                break
        self.assertIsNotNone(cpu.halt)
        self.assertEqual((stop["pc"], stop["words"][:2], stop["reason"], cpu.arm_read(0x420, 4)),
                         (0x1794, (0xC09E, 0x3110), "UNKNOWN_OPERANDS", 0))
        self.assertTrue(cpu.state.irq_masked)
        self.assertIn((0x319E, (0xC140, 0)), [(i.pc, i.words) for i in cpu.trace])
        self.assertEqual(stop["CR"][9]["value"], 0x3F)
        self.assertEqual(stop["step"][3:5], (6, 6))  # 10AC updates STEP3 before 10E9
        for pc, first, count in ((0x10B7, 0x1E72, 3), (0x10D1, 0x1E78, 3),
                                 (0x1228, 0x1E7E, 9), (0x123E, 0x1E90, 9)):
            reads = [a.address for a in cpu.accesses if a.kind == "R" and a.instruction.pc == pc]
            self.assertEqual(reads, list(range(first, first + 2*count, 2)))
        self.assertEqual(tuple(sum(i.pc == pc for i in cpu.trace) for pc in (0x10E9, 0x1217, 0x121C, 0x1250)),
                         (3, 1, 3, 9))
        count = len(cpu.accesses)
        self.assertIs(cpu.step(), stop)
        self.assertEqual(len(cpu.accesses), count)

    def test_p7d_table_scan_updates_three_longword_rows(self):
        cpu = re_fw.APU0Emulator(self.parts["apu0_code_i"], self.parts["apu0_data_i"],
                                 p7d=True, timer_read=lambda _: 0x1357)
        cpu.probe_handshake(0x7B00A000)
        for _ in range(64):
            if cpu.waiting:
                break
            self.assertIsNone(cpu.step())
        self.assertTrue(cpu.waiting)
        rows = (0x0566, 0x0568, 0x056A)
        for index, address in enumerate(rows):
            cpu.arm_write(2*(0x1E78 + 2*index), 4, 1)
            cpu.arm_write(2*address, 4, 0xABCD0000 | index)
        sentinel = cpu.arm_read(2*0x056C, 4)
        cpu.arm_write(0x420, 4, 1)
        for _ in range(512):
            if cpu.pc == 0x31B5:
                break
            self.assertIsNone(cpu.step())
        self.assertEqual(cpu.pc, 0x31B5)
        writes = [(a.address, a.size, a.value.value) for a in cpu.accesses
                  if a.kind == "W" and a.instruction.pc == 0x10DB]
        self.assertEqual(writes, [(address, 4, 0) for address in rows])
        self.assertEqual(cpu.arm_read(2*0x056C, 4), sentinel)

    def test_p7d_explicit_slot3_and_mask_at_retail_poll(self):
        events = []

        def bus(*args):
            events.append(args)
            return True

        cpu = re_fw.APU0Emulator(self.parts["apu0_code_i"], self.parts["apu0_data_i"], p7d=True, bus=bus)
        self.assertFalse(cpu.trigger_slot(3))
        cpu.arm_write(0xA02C, 4, 0x7F085004)
        cpu.probe_handshake(0x7B00A000)
        for _ in range(64):
            if cpu.waiting:
                break
            self.assertIsNone(cpu.step())
        self.assertTrue(cpu.waiting)
        cpu.state.irq_masked = True
        self.assertFalse(cpu.trigger_slot(2))
        self.assertTrue(cpu.trigger_slot(3))
        self.assertFalse(cpu.trigger_slot(3))
        retired = len(cpu.trace)
        self.assertIsNone(cpu.step())
        self.assertEqual((cpu.pc, len(cpu.trace), cpu.pending_slot3), (0x3EB3, retired, True))
        cpu.state.irq_masked = False
        before = cpu.state
        self.assertIsNone(cpu.step())
        self.assertEqual((cpu.trace[-1].pc, cpu.pc, cpu.irq_return, cpu.pending_slot3),
                         (0x000E, 0x0295, 0x3EB3, False))
        for _ in range(160):
            self.assertIsNone(cpu.step())
            if cpu.irq_return is None:
                break
        self.assertEqual((cpu.trace[-1].pc, cpu.pc, cpu.irq_return), (0x0361, 0x3EB3, None))
        self.assertEqual((cpu.state.get(22), cpu.state.lr, cpu.state.irq_shadow),
                         (before.get(22), before.lr, before.irq_shadow))
        self.assertEqual(events, [(0x7F085004, 4, True, 0x3000)])
        self.assertEqual(cpu.arm_read(0x430, 4), 0)

    def test_p7d_ssp2_level_and_mask_at_retail_poll(self):
        events = []

        def bus(*args):
            events.append(args)
            return 0

        cpu = re_fw.APU0Emulator(self.parts["apu0_code_i"], self.parts["apu0_data_i"],
                                 p7d=True, bus=bus)
        cpu.arm_write(0xA024, 4, 0x7F042000)
        cpu.ssp2_irq(True)
        cpu.probe_handshake(0x7B00A000)
        for _ in range(64):
            if cpu.waiting:
                break
            self.assertIsNone(cpu.step())
        self.assertTrue(cpu.waiting)
        retired = len(cpu.trace)
        cpu.state.irq_masked = True
        self.assertIsNone(cpu.step())
        self.assertEqual(len(cpu.trace), retired)
        cpu.ssp2_irq(False)
        cpu.state.irq_masked = False
        self.assertIsNone(cpu.step())
        self.assertEqual(len(cpu.trace), retired)

        cpu.ssp2_irq(True)
        self.assertIsNone(cpu.step())
        self.assertEqual((cpu.trace[-1].pc, cpu.irq_return, cpu.pending_slot3), (0x0016, 0x3EB3, False))
        cpu.ssp2_irq(False)
        for _ in range(192):
            self.assertIsNone(cpu.step())
            if cpu.waiting:
                break
        self.assertTrue(cpu.waiting)
        self.assertIsNone(cpu.irq_return)
        self.assertEqual(events, [(0x7F04201C, 2, False, 0)]*4)

        events.clear()
        cpu.arm_write(0x420, 4, 0)
        self.assertFalse(cpu.waiting)
        for _ in range(8):
            if cpu.pc == 0x3EBB:
                break
            self.assertIsNone(cpu.step())
        resume = cpu.pc
        self.assertEqual(resume, 0x3EBB)
        self.assertEqual(cpu.state.cc[0], re_fw.APU0Word(0))
        cpu.ssp2_irq(True)
        self.assertIsNone(cpu.step())
        self.assertEqual((cpu.trace[-1].pc, cpu.irq_return), (0x0016, resume))
        cpu.ssp2_irq(False)
        for _ in range(192):
            self.assertIsNone(cpu.step())
            if cpu.irq_return is None:
                break
        self.assertEqual((cpu.trace[-1].pc, cpu.pc, cpu.irq_return), (0x042E, resume, None))
        self.assertEqual(events, [(0x7F04201C, 2, False, 0)]*4)
        self.assertEqual(cpu.state.cc[0].known & 1, 0)
        self.assertEqual(cpu.step()["reason"], "SYMBOLIC")

    def test_apu0_live_qtest_runtime_differential(self):
        executable = os.environ.get("MC892_BOARD_QEMU")
        if not executable and (build := os.environ.get("MC892_QEMU_BUILD")):
            executable = Path(build) / "obj/qemu-system-arm"
        if not executable:
            self.skipTest("set MC892_BOARD_QEMU or MC892_QEMU_BUILD for the C/Python differential")
        cases = compare_apu0_qtest(executable)["cases"]
        self.assertEqual(len(cases), 17)
        self.assertEqual((cases["A"]["stop_pc"], cases["A"]["stop_kind"]), (0x3EB3, "runtime"))
        for name in ("request", "deferred", "slot3"):
            case = cases[name]
            self.assertEqual((case["stop_pc"], case["stop_kind"], case["stop_words"]),
                             (0x1794, "halt", (0xC09E, 0x3110)), name)
            self.assertIn(0x319E, case["runtime_path"], name)
            self.assertEqual(case["runtime_path"].count(0x10E9), 3, name)
        for name in ("deferred", "slot3"):
            mmio = cases[name]["mmio"]
            self.assertEqual([event[-1] for event in mmio if event[:2] == ("IO_WRITE", 0x4220)],
                             list(range(0x5110, 0x5120)), name)
            self.assertEqual([event[-1] for event in mmio if event[:2] == ("IO_READ", 0x4237)],
                             [0x5110, 0x5111, 0x5112], name)
        for name in ("slot3", "slot3_idle"):
            self.assertEqual(cases[name]["slots"], [(0x000E, 0x3EB3)], name)
            self.assertEqual(cases[name]["runtime_path"][:3], [0x000E, 0x0312, 0x0361], name)
        self.assertEqual(cases["slot3_idle"]["stop_pc"], 0x3EB3)
        self.assertEqual(cases["slot3_idle"]["mmio"], [("IO_WRITE", 0x0531, 0x7F085004, 4, 0x3000)])
        self.assertEqual(cases["ring"]["consumer"], 1)
        self.assertEqual(cases["ring_wrap"]["consumer"], 64)
        self.assertEqual(cases["ring_empty"]["consumer"], 0)
        for name in (name for name in cases if name.startswith("ring")):
            self.assertEqual((cases[name]["stop_pc"], cases[name]["stop_words"]), (0x2F46, (0xC72F, 0xC162)), name)
        self.assertEqual(cases["ring"]["dispatch_pc"], 0x2F39)
        for name in ("ring_b1", "ring_branch_tampered"):
            self.assertEqual(cases[name]["dispatch_pc"], 0x2F1F, name)
        self.assertEqual(cases["poll_code_tampered"]["stop_pc"], 0x3EBB)
        self.assertEqual((cases["flag_wake"]["retired"] - cases["A"]["retired"],
                          cases["flag_wake"]["stores"] - cases["A"]["stores"]), (12, 0))

    def test_apu0_retail_fill_routine_nine_lengths(self):
        base, value, sentinel = 0x98, 0xA55A, 0xB6E3
        for length in (0, 1, 2, 3, 4, 6, 8, 0x16, 0x20):
            with self.subTest(length=length):
                cpu = re_fw.APU0Emulator(self.parts["apu0_code_i"], self.parts["apu0_data_i"])
                for address in range(base-1, base+length+1):
                    cpu.arm_write(2*address, 2, sentinel)
                cpu.state.pc = 0x664C
                cpu.state.lr = re_fw.APU0Word(0)
                for reg, v in ((8, base), (9, value), (10, length)):
                    cpu.state.put(reg, re_fw.APU0Word(v))
                for _ in range(64):
                    self.assertIsNone(cpu.step())
                    if cpu.pc == 0:
                        break
                self.assertEqual(cpu.pc, 0)
                self.assertEqual([cpu.arm_read(2*a, 2) for a in range(base-1, base+length+1)],
                                 [sentinel] + [value]*length + [sentinel])
                self.assertEqual(sum(a.size//2 for a in cpu.accesses if a.kind == "W"), length)

    def test_ipu_full_scan_and_window_descriptors(self):
        report = self.report["ipu_followup"]
        scans = report["scan"]
        self.assertEqual(list(scans), list(re_fw.HOSTS))
        self.assertEqual(sum(row["bytes"] for row in scans.values()), 28704768)
        self.assertEqual([sum(row["candidate_starts"][mode] for row in scans.values())
                          for mode in ("LE32_bytewise", "T16", "T32", "A32")],
                         [28704756, 14352384, 14352380, 7176192])
        for scan in scans.values():
            for address in (0x43AA0000, 0x43AE0000):
                self.assertEqual(scan["word_offsets_by_alignment"][address], [[], [], [], []])
            for shape in ("p14_le32", "alias_le32", "sector_le32"):
                self.assertEqual(scan["table_shape_candidates"][shape], {"row_matches": [0, 0], "two_row_matches": 0})
        self.assertEqual(sum(r["table_shape_candidates"]["relative_pages_le16"]["two_row_matches"]
                             for r in scans.values()), 514)
        self.assertEqual([r["read_transfer_count"] for r in scans.values()], [39, 5, 5, 6])
        self.assertEqual(scans["postboot3"]["adr_candidates"], [(0x160AA, 0x1406077, "T32")])
        self.assertIn({"offset": 0x854910, "high16": 0x43AA, "register": 0},
                      scans["program"]["immediate_arithmetic"]["a32_movt_candidates"])
        chains = report["extended_evidence"]
        tables = chains["resource_table"], chains["pseudo_file_table"]
        self.assertEqual([(d["offset"], len(d["rows"]), d["maximum_end"]) for d in tables],
                         [(0xB1124C, 20, 0x426DFC00), (0xB4E5F8, 12, 0x42740000)])
        lens = chains["lens_directory"]
        self.assertEqual((lens["registration_load"], lens["pointer_offset"], lens["thumb_task"],
                          lens["route_offsets"][-1], lens["object_bytes"], lens["mark"]),
                         (0xE2382, 0xE24B0, 0x21D3F1, 0x257862, 9300, "CABRIOLET"))
        window = chains["window_submit"]
        self.assertEqual(window["callers"], [["program", 0x4313F2, "T32", "BL"],
                                             ["program", 0x4DF740, "T32", "BL"],
                                             ["postboot3", 0x16070, "T32", "BL"]])
        self.assertEqual(window["callback_table_offset"], 0xCAC070)
        self.assertEqual(window["callbacks"], [0x626CC1, 0x626D89, 0x626DD7, 0x626E2D])
        self.assertEqual(window["descriptors"]["HR"], window["descriptors"]["HM"])
        self.assertEqual(window["descriptors"]["HR"], window["descriptors"]["RC/NR"])
        self.assertEqual(window["descriptors"]["HR"], [[0x7B140000, 0x84068000, 0x10000], [0x7B100000, 0x84078000, 0x40000]])
        self.assertEqual((window["control_write"], window["poll_address"], window["poll_bits"]),
                         ([0x7C01F084, 0xB8], 0x7C01F020, [4, 3]))
        self.assertEqual(chains["dedicated_ipu_runtime_entry"], "UNKNOWN")

    def test_microcode_slots_and_relative_geometry(self):
        q = self.report["microcode"]["quantitative"]
        self.assertEqual(len(q["slots"]), 48)
        self.assertEqual([s["offset"] for s in q["slots"] if s["nonzero"]],
                         [0, 0x20, 0x40, 0x60, 0x80, 0xC0, 0x100, 0x140, 0x180, 0x200, 0x240, 0x280, 0x2C0])
        self.assertEqual([s["offset"] for s in q["slots"] if s["differs"]], [0x20, 0x40, 0x60, 0x80, 0xC0, 0x100])
        self.assertEqual(self.parts["rc_code"][:0x300], self.parts["nr_code"][:0x300])
        self.assertEqual(self.parts["ipu_code"][0x2E:0x30], bytes.fromhex("0030"))
        self.assertEqual([len(s["relative_candidates"]) for s in q["segments"].values()], [39, 96, 80, 5, 44])
        self.assertEqual(q["targets_in_range_by_scale"], {2: 264, 4: 256, 8: 237})
        self.assertEqual(q["aligned_targets_by_pc_bias"], {0: 21, 4: 58, 8: 46})
        for n, pcs, expected in (("ipu_code", (0x88, 0xC8, 0x108), 0x7BA),
                                 ("ipu_code", (0xC, 0x904), 0x310),
                                 ("rc_code", (0x58F0, 0x5950, 0x59D0), 0x5F58)):
            self.assertEqual({q["segments"][n]["relative_candidates"][pc]["target_pc_plus_4"] for pc in pcs}, {expected})
        self.assertEqual(q["hm_target_by_pc_origin"], {0x40: -12, 0x48: -4, 0x4C: 0})

    def test_microcode_reuse_and_public_packet_constraints(self):
        q = self.report["microcode"]["quantitative"]
        self.assertEqual(q["rc_nr_run"], {"offsets": [0xBE82, 0x6B90], "bytes": 110,
                                          "left_maximal": True, "phase_delta_mod16": 2})
        self.assertNotEqual(self.parts["rc_code"][0xBE82+110], self.parts["nr_code"][0x6B90+110])
        self.assertEqual(q["rc_nr_signatures"], {"windows": 1497, "phase_delta_mod16": {0: 1425, 2: 72}})
        scores = [[round(r["balanced_accuracy"]*100, 2) for r in s["stop_bits"].values()] for s in q["segments"].values()]
        self.assertEqual(scores, [[54.66, 55.05, 56.09], [51.90, 51.75, 52.78], [52.16, 52.21, 52.75],
                                  [53.08, 54.54, 56.17], [54.69, 53.36, 53.44]])
        self.assertEqual([len(q["segments_excluded_in_all_orders"][n]) for n in ("hexagon_v5x", "ti_c64x")], [5, 4])
        self.assertTrue(all(status == "UNKNOWN" for status in q["status"].values()))

    def test_usb_stock_tables_endpoints_and_upgrade_geometry(self):
        report = self.report["usbcharge"]["host_mcu_protocol"]
        host, mcu = report["host"], report["mcu"]
        self.assertEqual((host["channel"], host["pl011_va"], mcu["usart2"]), (2, 0x7F052000, 0x40004400))
        self.assertEqual([r["command"] for r in host["commands"]], [0, 1, 2, 3, 4, 5, 8, 7, *range(9, 36)])
        self.assertEqual(len(mcu["commands"]), 39)
        self.assertEqual(host["table_sha256"], "70c513efbbc7d015444d0ee3660b5596dfecf6aeb2e256ec7748bcd0f0bd9dbd")
        self.assertEqual(mcu["table_sha256"], "574faf89dda77b579068135f0616bf1819b73c5ca96f2241676fe85bb19b6b7d")
        self.assertEqual((report["version"]["decoded"], report["version"]["reply"]), (0x200, [3, 0, 2, 0, 0]))
        self.assertEqual(report["reverse_notifications"]["commands"], [0x30, 0x31, 0x32])
        upgrade = report["upgrade"]
        self.assertEqual((upgrade["chunks"], upgrade["full_chunks"], upgrade["tail_bytes"], upgrade["tail_length"]),
                         (270, 269, 119, 0x76))
        self.assertEqual(set(upgrade["templates"]), {0x41, 0x43})
        self.assertEqual((upgrade["full_wire_bytes"], upgrade["tail_wire_bytes"], upgrade["tail_xor"]), (259, 122, 0xD3))
        self.assertEqual(upgrade["xor_bytes_sha256"], "eadb84a5fdd4d6f4180b2800e2f891647edbe47e737b58b22bf7d66a4b80206a")
        self.assertEqual(report["interrupt_offsets"], {"I2C1": 0x10A5C, "USART4_5": 0x847A,
                                                       "USART1": 0x84B8, "USART2": 0x84C2})
        self.assertEqual(report["usart1_5"]["prefix"], [0x55, 0x43, 0x42])
        self.assertEqual((report["i2c"]["timingr"], report["i2c"]["I2C1"]["base"], report["i2c"]["I2C3"]["base"]),
                         (0x00707CBB, 0x40005400, 0x40007800))

    def test_complete_host_bodies_and_linked_tails(self):
        functions = self.report["host_functions"]
        spans = {(name, row["start"]): row for name, body in functions.items() for row in body}
        self.assertEqual((len(spans), sum(v["listing_bytes"] for v in spans.values()),
                          sum(v["reachable_rows"] for v in spans.values())), (15, 1758, 690))
        expected = {"program": [(0x392604, 0x392624, 10), (0x3946E6, 0x39487A, 159), (0x1662E0, 0x16640E, 120)],
                    "postboot3": [(0x16010, 0x16076, 40), (0x16076, 0x160A2, 18), (0x160A2, 0x160BC, 11),
                                  (0x160BC, 0x160C2, 2), (0x160C2, 0x16220, 121)]}
        for name, boundaries in expected.items():
            for start, end, count in boundaries:
                row = spans[name, start]
                data = self.parts[name][start:end]
                self.assertEqual((row["end"], row["listing_bytes"], row["linear_rows"], row["reachable_rows"]),
                                 (end, len(data), count, count))
                self.assertEqual(row["payload_sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(spans["program", 0x3946E6]["calls"][0x39474E], 0x293E60)
        self.assertEqual(spans["program", 0x163E60]["outbound_branches"], {0x163E60: 0x2962E0})
        self.assertEqual(spans["postboot1", 0xAB184]["outbound_branches"], {0xAB184: 0x277B8C})
        self.assertEqual(spans["program", 0x442F20]["calls"][0x442F62], "r2")

    def test_companion_accesses_and_two_zero_backedges(self):
        access = self.report["host_accesses"]
        self.assertEqual([(r["address"], r["read_site"]) for r in access["polls"]],
                         [(0x7B000400, 0x394754), (0x7B000404, 0x3947B2)])
        for r in access["polls"]:
            pc = r["branch_site"]
            disp, opcode = struct.unpack_from("<bB", self.parts["program"], pc)
            self.assertEqual((opcode, pc+4+2*disp, r["repeat_if_equal"], r["width"]), (0xD0, r["read_site"], 0, 4))
        self.assertEqual(access["published_pointer"], {"address": 0x7B000408, "write_site": 0x3947AE, "width": 4})
        ctl = access["control_selection"]
        self.assertEqual((ctl["zero"], ctl["nonzero"], ctl["saved_word_or"], ctl["saved_word_bic"]),
                         (0x7C14071C, 0x7C140720, [4, 8, 2], 8))
        self.assertEqual(access["shifted_word"], {"zero": 0x7C140778, "nonzero": 0x7C14077C,
                                                   "write_site": 0x166332, "right_shift": 1})

    def test_postboot_records_differ_from_the_addresses_they_contain(self):
        code, data = self.report["host_accesses"]["postboot3_records"]
        self.assertEqual((code["address"], code["fields"]), (0x04F4C778, [0x7B140000, 0x84068000, 0x10000, 0x04F4C768]))
        self.assertEqual((data["address"], data["fields"]), (0x04F4C768, [0x7B100000, 0x84078000, 0x40000, 0]))
        trace = self.report["ipu_followup"]["traced_arguments"]["postboot3"]
        self.assertEqual(trace[0x16036]["r0"], [0x43B40000, 0x43BA0000])
        self.assertEqual(trace[0x16056]["r0"], [0x43B00000, 0x43B60000])
        self.assertEqual(trace[0x16036]["target"], trace[0x16056]["target"])

    def test_ipu_relative_sources_and_vendor_directory_reader(self):
        audit = self.report["ipu_followup"]
        program, post = (audit["scan"][n] for n in ("program", "postboot3"))
        self.assertEqual([r["site"] for r in program["pc_relative_uses"]], [0x25752E, 0x257892, 0x28D804, 0x28D8C2])
        self.assertEqual([*program["aligned_seed_pools"].values()], [0x43A80000]*2)
        self.assertEqual(post["pc_relative_uses"], [])
        self.assertTrue(all(not row["thumb_movt_upper16_candidates"] for row in (program, post)))
        self.assertEqual([len(program["wide_transfer_candidates"][v]) for v in (0x277B8C, 0x60F5E6, 0x277B66)], [32, 2, 5])
        self.assertEqual(post["wide_transfer_candidates"][0xFFB184], [0x16036, 0x16056, 0x24C126, 0x24C4D4, 0x24C592])
        self.assertEqual(audit["postboot3_runtime_offset_bases"], {0x24C4D4: [0x42640000], 0x24C592: [0x42640000, 0x426E0000]})
        trace = audit["traced_arguments"]["program"]
        self.assertEqual([trace[k]["r0"] for k in (0x43137A, 0x43138A, 0x431396)], [[0x44820000], [0x44840000], [0x44880000]])
        self.assertEqual([trace[k]["r0"][0] for k in (0x4DF658, 0x4DF666, 0x4DF684, 0x4DF69A, 0x4DF6C2, 0x4DF6EE)],
                         [0x43BC0000, 0x43BE0000, 0x43C20000, 0x43F20000, 0x44020000, 0x44420000])
        bulk = audit["bulk"]
        self.assertEqual((bulk["start"], bulk["end"], bulk["tag"]), (0x43A80000, 0x44E80000, "LEICA-LENS-FILE-SOF:"))
        self.assertEqual(bulk["component_spans_relative_to_source"], {"ipu_data": [0x20000, 0x60000], "ipu_code": [0x60000, 0x70000]})
        self.assertEqual(bulk["record_reader_arm_va"], 0x6D20B0)
        self.assertEqual([r[0] for r in bulk["record_reader_arm"]], ["ldrb"]*4+["orr"]*3+["bx"])
        self.assertIsNone(audit["dedicated_ipu_call"])

    def test_member_and_selected_plaintext_digests(self):
        self.assertEqual(self.identity["member_sha256"], "1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd")
        self.assertEqual(self.identity["verified_segments"], 22)
        for name, data in self.parts.items():
            self.assertEqual(hashlib.sha256(data).hexdigest(), self.identity["segments"][name]["sha256"])

    def test_four_host_windows_independent_u32_walk(self):
        for name, high in zip(re_fw.HOSTS, (1798, 1200, 53, 111)):
            report = self.report["host"]["hosts"][name]
            words = struct.iter_unpack("<I", self.parts[name])
            counts = Counter()
            for (w,) in words:
                counts["7b"] += w >> 24 == 0x7B
                counts["7c1407"] += w >> 8 == 0x7C1407
                counts["7c15"] += w >> 16 == 0x7C15
                counts["7c16"] += w >> 16 == 0x7C16
            self.assertEqual(dict(counts), report["window_words"])
            self.assertEqual(counts["7b"], high)
        self.assertTrue(all(v == 0 for row in self.report["host"]["apu_signatures"].values() for v in row.values()))
        self.assertEqual(self.report["host"]["postboot5_candidate_strings"],
                         {0x45C4C:"NLW_dhcpc_cb=%d", 0x626B0:"USBMNT"})
        self.assertEqual([r[1:3] for r in self.report["host"]["postboot1_overlapping_halfword"]],
                         [(4,"ldrb.w"), (4,"ldrb.w")])

    def test_region_bindings_with_separate_rtti_confirmation(self):
        bindings = self.report["component_bindings"]
        self.assertEqual(bindings["alias_minus_descriptor"], 0x3EDC0000)
        self.assertEqual(len(bindings["observed"]), 14)
        b = bindings["observed"]
        self.assertEqual(b["apu0_code_i"]["buffer"], 0x84040000)
        self.assertEqual(b["hm_d_ddr"]["buffer"], self.report["hm_ddr"]["matched_base"])
        self.assertEqual(b["nr_code"]["buffer"], b["rc_code"]["buffer"])
        self.assertEqual((bindings["postboot3_code_window"], bindings["postboot3_data_window"]),
                         (0x7B140000, 0x7B100000))
        for model in bindings["ipu_prediction_only"].values():
            self.assertEqual(sum(model["aligned_literal_counts"].values()), 0)

    def test_apu_in_logical_order_independent(self):
        buf = self.parts["apu0_code_i"]
        halves = [v for (v,) in struct.iter_unpack("<H", buf)]
        logical = [v for i in range(0, len(halves), 4) for v in reversed(halves[i:i+4])]
        targets = [0x2E, 0xFB, 0x1C8, 0x295, 0x362, 0x42F]
        matrix = [logical[t:t+205] for t in targets]
        changes = [i for i, col in enumerate(zip(*matrix)) if len(set(col)) > 1]
        self.assertEqual(changes, [119,204])
        self.assertEqual([r[119] for r in matrix], list(range(0x4844, 0x4850, 2)))
        apu = self.report["apu"]
        self.assertEqual(apu["sibling_targets"], targets)
        self.assertEqual(apu["order_scores"][0]["equal_pairs"], 3055)
        self.assertEqual(apu["order_scores"][1]["equal_pairs"], 2013)
        self.assertEqual(apu["relative_hypotheses_by_pc_bias"], {0:469, 2:468})
        self.assertEqual(apu["entry_format_matches"]["arc_compact_st_s"], 7)
        self.assertEqual(apu["following_c140"], [(0,26), (0x4000,26)])

    def test_family_geometry_and_storage(self):
        f = self.report["microcode"]
        self.assertEqual(f["prefix"]["common_bytes"], 46)
        self.assertEqual(len({self.parts[n][46] for n in re_fw.MICROCODE}), 2)
        slots = {0, 32, 64, 96, 128, 192, 256, 320, 384, 512, 576, 640, 704}
        for n in re_fw.MICROCODE:
            self.assertEqual(set(f["first_768_nonzero_slots"][n]), slots)
            self.assertEqual(int.from_bytes(self.parts[n][12:16], "little"), 0x92A0C000)
        field = f["ipu_relative_field"]
        self.assertEqual(field["successive_decrements"], [0x1000,0x1000])
        self.assertEqual(field["slot_plus_scaled_field"][6], [0x7AE]*3)
        self.assertEqual(field["hm_signed_counterexample"], -12)
        self.assertEqual(set(self.parts["apu0_code_e"]), {255})
        self.assertEqual(set(self.parts["apu0_data_e"]), {255})
        self.assertEqual(set(self.parts["ipu_data"]), {0})

    def test_data_tables_and_type_origins(self):
        t = self.report["tables"]
        self.assertEqual(sum(t["rc_first_3x3"]), 0)
        for n, stride, width in (("rc_data",0x3269C,36), ("nr_data",0x24300,412)):
            data = self.parts[n]
            self.assertEqual(data[:width], data[stride:stride+width])
            self.assertFalse(any(data[width:stride]) or any(data[stride+width:]))
            self.assertEqual(t["sparse"][n]["copy_stride"], stride)
        r = self.report["hm_ddr"]
        self.assertEqual((r["matched_base"], r["distinct_names"], r["matched_pointers"]), (0x84568000,37,74))
        self.assertIn("XM4ConvKernel", r["matched_names"])
        self.assertEqual(r["runner_up_matches"], 3)

    def test_usb_coverage_vectors_and_startup(self):
        usb = self.report["usbcharge"]
        c = usb["coverage"]
        self.assertEqual((c["input_bytes"], c["listing_bytes"], c["trailing_octet"]), (68983,68982,"00"))
        self.assertEqual(c["two_byte_rows"]*2+c["four_byte_rows"]*4, c["listing_bytes"])
        vectors = usb["vectors"]
        self.assertEqual(len(vectors), 48)
        self.assertEqual([v["value"] for v in vectors],
                         list(struct.unpack_from("<48I", self.parts["usbcharge"], 16)))
        self.assertEqual(Counter(v["kind"] for v in vectors), {"handler":18,"self_loop":18,"stack":1,"zero":11})
        s = usb["startup"]
        self.assertEqual((s["packed_start"]+s["packed_bytes"], s["ram_bytes"], s["application_entry"]),
                         (68983,1212,0x4AB0))
        self.assertEqual(s["ram_sha256"], "d5de7987f1ed0100322bb4e9e4a95562f7d978974756e7340842e132ceda667e")

    def test_usb_hid_declared_and_served(self):
        hid = self.report["usbcharge"]["hid"]
        self.assertEqual([c["declared_report_bytes"] for c in hid["configurations"]], [19,19])
        self.assertEqual([c["max_power_2ma"] for c in hid["configurations"]], [250,1])
        self.assertEqual((hid["response_hex"], hid["global_usage_page"], hid["report_fields"]), ("0501",1,0))
        self.assertEqual((hid["response_cap"], hid["class_ram_offset"]), (2,0x420))

    def test_task_entries_and_graphs_are_reanchored(self):
        tasks = self.report["usbcharge"]["tasks"]
        for name, pc, n, calls, events in (("ChargingTask",0x28A0,441,51,[5,6,7,8,9,10,31]),
                                            ("UsbPortDetTask",0x1C14,85,15,[1,6,8,31])):
            t = tasks[name]
            self.assertEqual((t["entry_offset"], t["reachable_rows"], t["direct_call_sites"]), (pc,n,calls))
            self.assertEqual(t["event_low5_compares"], events)
            self.assertEqual(t["anchored_entry_op"], "push")
            self.assertEqual(t["unresolved_offsets"], [])
        self.assertEqual(tasks["ChargingTask"]["immediate_state_stores"], {0x2BE0:1, 0x2C12:0})
        self.assertEqual(tasks["UsbPortDetTask"]["immediate_state_stores"], {0x1CCA:7})

    def test_peripheral_use_sites(self):
        uses = self.report["usbcharge"]["peripheral_uses"]
        self.assertEqual((uses["gpio_port_base"], uses["gpio_input_function"]), (0x50000400,0x37E0))
        self.assertEqual((uses["i2c_handle_base_value"], uses["adc_handle_base_value"]), (0x40005400,0x40012400))
        self.assertEqual([uses["irq_wrappers"][i]["direct_calls"] for i in (12,31)], [3,1])

    def test_no_key_in_outputs(self):
        root = Path(__file__).resolve().parents[2]
        key = re_fw.upd.read_key(re_fw.stock.DEFAULT_KEY_FILE)
        payload, base = re_fw.usb_payload(self.parts["usbcharge"])
        functions, bodies = re_fw.host_bodies(self.parts)
        outputs = [json.dumps(self.report, ensure_ascii=False, indent=2).encode(), re_fw.mcu_listing(payload, base).encode(),
                   re_fw.format_host_listing(self.parts, functions, bodies).encode()]
        probe = re_fw.run_apu0_handshake_probe(self.parts["apu0_code_i"], self.parts["apu0_data_i"], 0x7B00A000)
        outputs.append(json.dumps(probe).encode())
        for file in ("research/probes/s1_coproc_re.py", "research/probes/test_re_coproc_isa.py", "docs/re-mc892-coproc-isa.md",
                     "docs/re-mc892-apu-startup.md"):
            outputs.append((root/file).read_bytes())
        variants = [key.hex(sep).encode() for sep in (" ", ":", "-")] + [key.hex().encode()]
        self.assertFalse(any(key in blob or base64.b64encode(key) in blob or any(v in blob.lower() for v in variants)
                             for blob in outputs), "key material appeared in an output")


class StockCDNN(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parts, cls.identity = re_fw.read_segments(re_fw.stock.default_firmware(), re_fw.stock.DEFAULT_KEY_FILE,
                                                       names=re_fw.MODELS)

    def test_cdnn_network_layer_table_and_original_records(self):
        self.assertEqual(self.identity["verified_segments"], 2)
        for name, size, count, classes, first, last in (
                ("hm_d_nw", 0x87B0, 117, 6, 0x555, "proposal6"),
                ("hm_d_nw_sng", 0x77E0, 97, 2, 0x465, "proposal2")):
            with self.subTest(name=name):
                data = self.parts[name]
                report = re_fw.parse_cdnn_layer_table(data)
                self.assertEqual((report["evidence"], report["target"], report["foreground_count"]),
                                 ("OFFLINE_VERIFIED", "XM4", classes))
                self.assertEqual((report["graph_offset"], report["graph_bytes"], report["layer_count_offset"]),
                                 (0x100, size, 0x12C))
                self.assertEqual((report["layer_count"], len(report["layers"])), (count, count))
                self.assertEqual((report["layers"][0]["name"], report["layers"][0]["name_offset"]), ("data", first))
                self.assertEqual(report["layers"][-1]["name"], last)
                offsets = []
                for layer in report["layers"]:
                    start, length, label = layer["offset"], layer["name_bytes"], layer["name"]
                    self.assertEqual(struct.unpack_from("<II", data, start), (0x1C, len(label)+1))
                    self.assertEqual(data[start+8:start+8+length], label.encode("ascii")+b"\0")
                    self.assertLessEqual(start+8+length, 0x100+size)
                    offsets.append(start)
                self.assertEqual(offsets, sorted(set(offsets)))

    def test_cdnn_rejects_graph_extent_record_and_count_corruption(self):
        data = self.parts["hm_d_nw"]
        for offset, value, error in ((0x114, 0xFFFFFFFF, "CDNN graph"),
                                     (0x12C, 116, "layer count"),
                                     (0x551, 6, "layer name record")):
            with self.subTest(offset=offset), self.assertRaisesRegex(ValueError, error):
                corrupt = bytearray(data)
                struct.pack_into("<I", corrupt, offset, value)
                re_fw.parse_cdnn_layer_table(corrupt)


_APU0_MMIO = re.compile(rb"APU0 MMIO_([RW]) .*?seq=(\d+) pc=(\w+) addr=(\w+) size=(\d+) value=(\w+)")


def _apu0_qtest_snapshot(executable, code, data, pointer, cpu, inputs, *, setup=(), ssp_reply=()):
    """Drive a separately built C engine over a socketpair. All diagnostics stay in RAM."""
    parent, child = socket.socketpair()
    qmp, qmp_child = socket.socketpair()
    with (parent, child, qmp, qmp_child, parent.makefile("rb") as reader,
          qmp.makefile("rb") as qmp_reader, os.fdopen(os.memfd_create("apu0-trace"), "rb") as log):
        parent.settimeout(5)
        qmp.settimeout(5)
        cmd = [f"/proc/self/fd/{executable}", "-M", "mc892", "-accel", "qtest", "-nodefaults",
               "-display", "none", "-monitor", "none", "-serial", "none", "-qtest", "stdio",
               "-qtest-log", "/dev/null", "-d", "exec",
               "-chardev", f"socket,id=control,fd={qmp_child.fileno()}",
               "-mon", "chardev=control,mode=control"]
        with subprocess.Popen(cmd, pass_fds=(executable, qmp_child.fileno()),
                              stdin=child, stdout=child, stderr=log) as proc:
            child.close()
            qmp_child.close()

            def command(line):
                parent.sendall((line+"\n").encode("ascii"))
                reply = reader.readline().rstrip()
                if reply != b"OK" and not reply.startswith(b"OK "):
                    raise AssertionError(f"qtest {line.split()[0]} failed")
                return reply[3:]

            def write(address, size, value):
                if address >= 0x7B020000:
                    cpu.arm_write_code(address - 0x7B020000, size, value)
                else:
                    cpu.arm_write(address - 0x7B000000, size, value)
                suffix = {1: "b", 2: "w", 4: "l"}[size]
                command(f"write{suffix} {address:#x} {value:#x}")

            def qmp_command(operation, **arguments):
                qmp.sendall(json.dumps({"execute": operation, "arguments": arguments}).encode() + b"\n")
                while "event" in (reply := json.loads(qmp_reader.readline())):
                    pass
                if "return" not in reply:
                    raise AssertionError(f"QMP {operation} rejected: {reply}")

            mmio = deque()

            def replay_mmio(address, size, write, value):
                if not mmio:
                    raise AssertionError(f"unexpected Python MMIO at {cpu.pc:04x}: {address:08x}")
                direction, seq, pc, addr, width, bits = mmio.popleft()
                expected = (direction == b"W", int(seq), int(pc, 16), int(addr, 16), int(width))
                actual = (write, len(cpu.trace)+1, cpu.pc, address, size)
                if actual != expected or (write and value != int(bits, 16)):
                    raise AssertionError(f"C/Python MMIO differs: {expected} {bits!r} vs {actual} {value:08x}")
                return True if write else int(bits, 16)

            def advance(retired):
                while len(cpu.trace) < retired:
                    dispatches = cpu.dispatches
                    if cpu.step() is not None or cpu.dispatches == dispatches or cpu.dispatches > 50000:
                        words = cpu.halt["words"] if cpu.halt else ()
                        raise AssertionError(f"Python stopped at {cpu.pc:04x} {words}, retirement {len(cpu.trace)}"
                                             f" before C retirement {retired}")

            try:
                if "QMP" not in json.loads(qmp_reader.readline()):
                    raise AssertionError("missing QMP greeting")
                qmp_command("qmp_capabilities")
                for addr, image in ((0x7B000000, data), (0x7B020000, code)):
                    for off in range(0, len(image), 1024):
                        block = image[off:off+1024]
                        command(f"write {addr+off:#x} {len(block)} 0x{block.hex()}")
                command("writel 0x7f020028 0x02")  # disabled, 32-bit SP804
                command("writel 0x7f020020 0x1357")
                timer = int(command("readl 0x7f020024"), 0)
                cpu.timer_read = lambda _: timer
                if cpu.p7d:
                    cpu.bus = replay_mmio
                for poke in setup:
                    write(*poke)
                ssp_input = {"path": "/machine", "property": "ssp2-frame"}
                if ssp_reply:
                    command("writel 0x7f042000 0x0f")
                    command("writel 0x7f042004 0x06")  # Enabled external-clock slave.
                    qmp_command("qom-set", **ssp_input, value=0x2987)  # A stale RX word to drain.
                command("writel 0x7c14071c 0x1f")
                command("writel 0x7c14071c 0x17")
                cursor = 0
                injected = False
                runtime_waits = 0
                checkpoints = []
                for _ in range(1024):  # covers even the all-zero 32,768-instruction window
                    command("clock_step 1000")
                    fresh = os.pread(log.fileno(), os.fstat(log.fileno()).st_size-cursor, cursor)
                    cursor += len(fresh)
                    if cpu.p7d:
                        mmio.extend(_APU0_MMIO.findall(fresh))
                    # Supply just the first reply. Host loopback fills RX behind
                    # these words and raises slot 4 during the dispatch cases.
                    if ssp_reply and b"pc=422c addr=7f081c04 size=4 value=10000001" in fresh:
                        for word in ssp_reply:
                            qmp_command("qom-set", **ssp_input, value=word)
                    if halt := next((line for line in fresh.splitlines() if b"APU0 HALT " in line), None):
                        retired = int(re.search(rb"retired=(\d+)", halt)[1])
                        advance(retired)
                        if cpu.step() is None:
                            raise AssertionError(f"Python did not halt at C retirement {retired}, PC {cpu.pc:04x}")
                        checkpoints.append((halt.decode(), cpu.halt))
                        break
                    if wait := re.search(rb"APU0 WAIT .*?pc=(\w+) back=(\w+) retired=(\d+) "
                                         rb"writes=(\d+) kind=(handshake|runtime).*", fresh):
                        poll, branch, retired = int(wait[1], 16), int(wait[2], 16), int(wait[3])
                        advance(retired)
                        if (cpu.pc, cpu.trace[-1].pc) != (poll, branch):
                            raise AssertionError("C and Python reached different poll states")
                        if wait[5] == b"handshake":
                            first = int(command("readl 0x7b000400"), 0)
                            if injected or not first or first != cpu.arm_read(0x400, 4) or cpu.arm_read(0x408, 4):
                                raise AssertionError("C and Python reached different handshake states")
                            write(0x7B000408, 4, pointer)
                            injected = True
                        else:
                            if cpu.p7d and not cpu.waiting:
                                raise AssertionError("Python did not park at the C runtime wait")
                            snapshot = cpu._snapshot(re_fw.APU0Fault("WAITING", {}))
                            checkpoints.append((wait[0].decode(), snapshot))
                            _check_apu0_sram(wait[0].decode(), cpu)
                            if runtime_waits == len(inputs):
                                command("clock_step 10000")
                                if os.fstat(log.fileno()).st_size != cursor:
                                    raise AssertionError("parked core logged activity without a bus write")
                                break
                            event = inputs[runtime_waits]
                            if event is None or isinstance(event, int):
                                slot = 3 if event is None else event
                                qmp_command("qom-set", path="/machine/apu0", property=f"trigger-slot{slot}", value=True)
                                if not cpu.trigger_slot(slot):
                                    raise AssertionError(f"Python rejected a slot-{slot} request accepted by C")
                            else:
                                for poke in event:
                                    write(*poke)
                            runtime_waits += 1
                else:
                    raise AssertionError("C engine did not stop in the probe budget")
                if runtime_waits != len(inputs):
                    raise AssertionError("C halted before receiving the runtime inputs")
                if mmio:
                    raise AssertionError("C reported MMIO transactions that Python did not execute")
                if int(command("readl 0x7f020024"), 0) != timer:
                    raise AssertionError("stopped SP804 changed during qtest")
                _check_apu0_sram(checkpoints[-1][0], cpu)
                known_bytes = 0
                for known, offsets in groupby(range(len(data)), key=lambda i: i not in cpu._symbols):
                    if known:
                        span = list(offsets)
                        start, size = span[0], len(span)
                        raw = command(f"read {0x7B000000+start:#x} {size}")
                        if bytes.fromhex(raw[2:].decode()) != cpu._data[start:start+size]:
                            raise AssertionError(f"C/Python SRAM mismatch in [{start:#x}, {start+size:#x})")
                        known_bytes += size
                return os.pread(log.fileno(), cursor, 0).decode(), checkpoints, known_bytes
            finally:
                proc.terminate()
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def _check_apu0_sram(snapshot, cpu):
    masks = bytearray(len(cpu._data))
    for offset, value in cpu._symbols.items():
        masks[offset] = ~value.known & 255
    for field, contents in (("sram", cpu._data), ("unknown", masks), ("code", cpu.code)):
        digest = re.search(rf"\b{field}=([\da-f]{{64}})", snapshot)
        if not digest or digest[1] != hashlib.sha256(contents).hexdigest():
            raise AssertionError(f"C/Python {field} differs at {cpu.pc:04x}, retirement {len(cpu.trace)}")


def _check_apu0_registers(check, text, snapshot, case):
    pc, count = re.search(r"pc=(\w+).*?retired=(\d+)", text).groups()
    check.assertEqual((int(pc, 16), int(count)), (snapshot["pc"], snapshot["executed"]), case)
    if raw := re.search(r"raw=([\da-f,]*)", text):
        words = tuple(int(x, 16) for x in raw[1].split(",") if x)
        check.assertEqual(words[:len(snapshot["words"])], snapshot["words"], case)
    target, slots, repeat, first, end, extra, mode = re.search(
        r"target=(\w+) slots=(\d+) repeat=(-?\d+) block=(\w+)\.\.(\w+)/(\d+) mode=(\w+)", text).groups()
    check.assertEqual((int(slots), int(target, 16)) if int(slots) else None, snapshot["pending"], case)
    check.assertEqual(int(repeat) if int(repeat) >= 0 else None, snapshot["repeat"], case)
    check.assertEqual((int(first, 16), int(end, 16), int(extra)) if int(end, 16) else None, snapshot["block"], case)
    first, end, extra = re.search(r"rblock=(\w+)\.\.(\w+)/(\d+)", text).groups()
    check.assertEqual((int(first, 16), int(end, 16), int(extra)) if int(end, 16) else None,
                      snapshot["register_block"], case)
    check.assertEqual(int(mode, 16), snapshot["modes"][-1] if snapshot["modes"] else 0, case)
    banks = {"R": snapshot["registers"], "LR": [snapshot["lr"]], "P": snapshot["predicates"],
             "STEP": [re_fw.APU0Word(v).record() if v is not None else {"value": 0, "known": 0}
                      for v in snapshot["step"]], **{b: snapshot[b] for b in ("CR", "XR", "I")}}
    fields = re.findall(r"\b(CR|XR|R|LR|P|STEP|I)(\d+)=([\da-f]+)/([\da-f]+)@", text)
    expected = {(tag, i) for tag, bank in banks.items()
                for i in (bank if isinstance(bank, dict) else range(len(bank)))}
    expected.update(("I", i) for i in (0x300, 0x308, 0x30C, 0x414))  # untouched I ports
    check.assertCountEqual([(tag, int(i)) for tag, i, _, _ in fields], expected, case)
    for tag, index, val, mask in fields:
        i = int(index)
        word = banks[tag].get(i, {"value": 0, "known": 0}) if tag == "I" else banks[tag][i]
        check.assertEqual((int(val, 16) & int(mask, 16), int(mask, 16)),
                          (word["value"], word["known"]), f"{case} {tag}{i}")
    return len(fields)


def compare_apu0_qtest(binary):
    """Run the stock handshake and runtime qtest differential. Return compact receipts."""
    parts, _ = re_fw.read_segments(re_fw.stock.default_firmware(), re_fw.stock.DEFAULT_KEY_FILE,
                                   names=("apu0_code_i", "apu0_data_i"))
    image, data = parts["apu0_code_i"], parts["apu0_data_i"][:65536]
    store_pattern = re.compile(r"APU0 STORE .*?seq=(\d+) pc=(\w+) len=(\d+) raw=([\da-f,]+) "
                               r"off=(\w+) size=(\d+) value=(\w+) known=(\w+)")
    ptr = 0x7B00A000
    request = (0x7B000420, 4, 1)
    host_flag = (0x7B000000 + 2 * 0x3450, 4, 1)
    bad_predicate = (0x7B020000 + 2 * (0x3EBC ^ 3), 2, 0xDA00)
    tx = tuple((0x7B00FF80+2*i, 2, 0x5110+i) for i in range(16))

    # A fixture call site enters the stock dispatcher at 2EC8. R12=1
    # selects its live-buffer path. The consumer and dispatcher are stock.
    body, wrapper, call_pc = 0x2EC8, 0x7F00, 0x3EDE
    displacement = (wrapper - (call_pc + 4)) & 0xFFFFFFFF
    ring_code = {call_pc + 2: displacement >> 16, call_pc + 3: displacement & 0xFFFF}
    ring_code.update({wrapper + i: word for i, word in enumerate(
        (0xD7E6, 0x730C, 0, 1, 0xA700, body))})

    def ring_input(opcode, read_index=0, write_index=1):
        slot = 0x7B005BB8 + 8 * (read_index & 63)
        record = tuple((slot + 2*i, 2, value) for i, value in enumerate((opcode, 0x012A, 0x9843, 0x1357)))
        return (((0x7B005FC4, 4, read_index), *record, (0x7B005DB8, 4, write_index), request),)

    cases = (("A", ptr, {}, ()), ("B", 0x7B00B000, {}, ()), ("zero", ptr, None, ()),
             ("first_imm", ptr, {0x3F25: 0x2101}, ()), ("first_reg", ptr, {0x3F29: 0xDB01}, ()),
             ("second_imm", ptr, {0x4063: 0x4300}, ()), ("request", ptr, {}, ((host_flag, request),)),
             ("deferred", ptr, {}, ((*tx, host_flag, (0x7B000430, 4, 1)),)),
             ("flag_wake", ptr, {}, (((0x7B005BAC, 1, 1),),)),
             ("poll_code_tampered", ptr, {}, ((bad_predicate,),)),
             ("ring", ptr, ring_code, ring_input(0x008F)),
             ("ring_b1", ptr, ring_code, ring_input(0x00B1)),
             ("ring_wrap", ptr, ring_code, ring_input(0x002D, 63, 64)),
             ("ring_empty", ptr, ring_code, ring_input(0x00AB, 0, 64)),
             ("ring_branch_tampered", ptr, {**ring_code, 0x2F1C: 0x1321}, ring_input(0x008F)),
             ("slot3", ptr, {}, ((*tx, host_flag, (0x7B005BAC, 4, 1)), None)),
             ("slot3_idle", ptr, {}, (None,)))
    check = unittest.TestCase()
    with open(binary, "rb") as executable:
        receipt = {"binary_sha256": hashlib.file_digest(executable, "sha256").hexdigest(), "cases": {}}
        for name, ptr, changes, inputs in cases:
            code = bytes(len(image)) if changes is None else apu0_patch(image, changes)
            cpu = re_fw.APU0Emulator(code, data, p7d=True)
            setup = (
                (ptr+0x20, 4, 0x7F081C04), (ptr+0x24, 4, 0x7F042000), (ptr+0x2C, 4, 0x7F085004),
            ) if name in ("deferred", "slot3", "slot3_idle") else ()
            ssp_reply = (0x5110, 0x5111, 0x5112) if name in ("deferred", "slot3") else ()
            try:
                log, checkpoints, known_bytes = _apu0_qtest_snapshot(
                    executable.fileno(), code, data, ptr, cpu, inputs, setup=setup, ssp_reply=ssp_reply)
            except AssertionError as error:
                raise AssertionError(f"{name}: {error}") from error
            for line, snapshot in checkpoints:
                fields = _check_apu0_registers(check, line, snapshot, name)
            writes = [a for a in cpu.accesses if a.kind == "W"]
            stores = store_pattern.findall(log)
            check.assertEqual(len(stores), len(writes), name)
            for a, (seq, site, length, raw, off, size, value, known) in zip(writes, stores):
                bits = (1 << (8*int(size)))-1
                words = tuple(int(x, 16) for x in raw.split(",")[:int(length)])
                mask = int(known, 16) & bits
                check.assertEqual((int(seq), int(site, 16), words, int(off, 16), int(size), int(value, 16) & mask, mask),
                                  (a.retirement, a.instruction.pc, a.instruction.words, 2*a.address, a.size,
                                   a.value.value, a.value.known & bits), name)
            result = {"stop_pc": cpu.pc, "stop_kind": "halt" if cpu.halt else "runtime",
                      "stores": len(writes), "known_bytes": known_bytes, "sram_bytes": len(data),
                      "fields": fields, "retired": len(cpu.trace), "checkpoints": len(checkpoints),
                      "mailboxes": (cpu.arm_read(0x400, 4), cpu.arm_read(0x404, 4)),
                      "stop_words": cpu.halt["words"][:2] if cpu.halt else (),
                      "runtime_path": [i.pc for i in cpu.trace
                                       if i.pc in (0x000E, 0x0312, 0x0361, 0x41F3, 0x319E, 0x1089, 0x10E9)],
                      "slots": [tuple(int(v, 16) for v in match)
                                for match in re.findall(r"APU0 SLOT .*?slot=3 pc=(\w+) resume=(\w+)", log)],
                      "mmio": [(a.kind, a.instruction.pc, 2*a.address, a.size, a.value.value)
                               for a in cpu.accesses if a.kind.startswith("IO_")]}
            if name.startswith("ring"):
                flow = [i.pc for i in cpu.trace]
                check.assertIn(0x12ED, flow, name)
                check.assertIn(0x2F19, flow, name)
                result["dispatch_pc"] = next((pc for pc in flow if pc in (0x2F1F, 0x2F39)), None)
                result["consumer"] = cpu.arm_read(0x5FC4, 4)
                result["record_reads"] = [a.value.value for a in cpu.accesses
                                          if a.kind == "R" and a.instruction.pc in (0x130F, 0x1316, 0x131E, 0x1322)]
                check.assertEqual(result["record_reads"], [value for _, _, value in inputs[0][1:5]]
                                  if name != "ring_empty" else [], name)
            receipt["cases"][name] = result
    return receipt


if __name__ == "__main__":
    unittest.main()
