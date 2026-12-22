"""Synthetic format checks and real MC892 V2.40 / QEMU 11.1.3 acceptance tests."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zlib

from qemu import s1_hle_runner as hle


ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "qemu/s1_hle_runner.py"
DOC = ROOT / "docs/re-mc892-qemu-boot.md"


def cli(*args):
    return subprocess.run([sys.executable, "-B", str(CLI), *map(str, args)],
                          cwd=ROOT, capture_output=True, timeout=90)


def assert_private(case, streams):
    key = hle.upd.read_key(hle.KEY_FILE)
    token = key.hex().encode("ascii")
    for content in streams:
        # Report only a boolean on failure. Neither a key nor matching output belongs in a traceback.
        case.assertFalse(key in content or any(part in content.lower()
                         for part in (token, token[:8], token[-8:])), "private key material detected")


def fdt_fixture():
    names = b"#address-cells\0#size-cells\0reg\0compatible\0"

    def prop(name, value):
        header = struct.pack(">3I", 3, len(value), names.index(name.encode() + b"\0"))
        return header + value + bytes(-len(value) % 4)

    def node(name):
        raw = name.encode() + b"\0"
        return struct.pack(">I", 1) + raw + bytes(-len(raw) % 4)

    tree = (node("") + prop("compatible", b"test,board\0") + prop("#address-cells", struct.pack(">I", 2))
            + prop("#size-cells", struct.pack(">I", 1)) + node("memory@100000000")
            + prop("reg", struct.pack(">3I", 1, 0, 0x1000)) + struct.pack(">3I", 2, 2, 9))
    header = struct.pack(">10I", 0xD00DFEED, 56 + len(tree) + len(names), 56, 56 + len(tree),
                         40, 17, 16, 0, len(names), len(tree))
    return header + bytes(16) + tree + names


class Formats(unittest.TestCase):
    def test_arm_vectors_and_literal(self):
        self.assertEqual(hle.branch_target(0xEA000011, 0), 0x4C)
        self.assertEqual(hle.branch_target(0xEAFFFFFE, 0x48), 0x48)
        self.assertEqual(hle.pc_literal(struct.pack("<3I", 0xE59FF000, 0, 0x8300), 0), 0x8300)
        with self.assertRaises(ValueError):
            hle.branch_target(0xEB000011, 0)
        with self.assertRaises(ValueError):
            hle.pc_literal(bytes(12), 0)

    def test_load_copy_and_zero(self):
        def header(words):
            return b"LOAD" + struct.pack("<6I", *words) + bytes(12)

        args = [0x3004, 0x3010, 0x3000, 0x3004, 0x201C, 0x2020]
        result = hle.parse_load(header(args), 0x2000)
        self.assertEqual((result["copy_bytes"], result["zero_bytes"]), (4, 12))
        self.assertEqual(result["copy_source_offsets"], [28, 32])
        for index, value in ((0, 0x3000), (1, 0x3000), (2, 0x3001), (5, 0x2030)):
            with self.subTest(index=index), self.assertRaises(ValueError):
                bad = args.copy()
                bad[index] = value
                hle.parse_load(header(bad), 0x2000)
        for start, end in ((0x2000, 0x2004), (0x2028, 0x202C)):
            with self.assertRaisesRegex(ValueError, "outside"):
                hle.parse_load(header([*args[:4], start, end]), 0x2000)
        with self.assertRaises(ValueError):
            hle.parse_load(b"LOAD", 0x2000)

    def test_descriptor_table_and_empty_sections(self):
        base = 0x3000
        part = b"LOAD" + struct.pack("<6I", *(4 * [0x1000]), base + 28, base + 28)
        row = struct.pack("<4I", 0x40000000, base, base, len(part))
        parts = dict.fromkeys(hle.POSTBOOT, part)
        with patch.object(hle, "POSTBOOT_TABLE", 0):
            info = hle.parse_postboot(row * 5, parts)
            self.assertEqual(info["postboot5"]["copy_bytes"], 0)
            self.assertEqual(info["postboot5"]["descriptor_offset"], 64)
            with self.assertRaisesRegex(ValueError, "truncated"):
                hle.parse_postboot(row * 4, parts)
            with self.assertRaisesRegex(ValueError, "descriptor"):
                hle.parse_postboot(row * 5, {**parts, "postboot5": part + b"x"})

    def test_fdt_reg_above_four_gib(self):
        tree = hle.parse_dtb(fdt_fixture())
        self.assertEqual(tree["nodes"]["/memory@100000000"]["reg"], [[0x100000000, 4096]])
        self.assertEqual(tree["nodes"]["/"]["compatible"], ["test,board"])

    def test_fdt_bad_bounds_names_tokens(self):
        fixture = fdt_fixture()
        pos, strings = struct.unpack_from(">2I", fixture, 8)
        for offset, value in ((4, len(fixture) + 1), (8, pos + 1), (32, len(fixture)),
                              (pos + 12, 0xFFFF), (pos + 16, 0xFFFFFFFF), (strings - 4, 0)):
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                bad = bytearray(fixture)
                struct.pack_into(">I", bad, offset, value)
                hle.parse_dtb(bad)

    def test_output_rejects_partial_guard_table_and_crc_errors(self):
        cases = (("synthetic", 1, b"abc"),)
        guard = struct.pack("<I", hle.GUARD)
        raw = guard + hle.reference_tables() + guard + struct.pack("<2I", 0, zlib.crc32(b"abc"))
        for offset, message in ((0, "beyond"), (65540, "beyond"), (4 + 3 * 16384 + 4095 * 4, "L1"),
                                (65544, "CRC32"), (65548, "CRC32")):
            with self.subTest(offset=offset), self.assertRaisesRegex(ValueError, message):
                bad = bytearray(raw)
                bad[offset] ^= 1
                hle.compare_results(bad, cases)
        for wrong in (raw[:-1], raw + b"x"):
            with self.assertRaisesRegex(ValueError, "result"):
                hle.compare_results(wrong, cases)

    def test_qemu_lookup_order(self):
        with TemporaryDirectory(dir=ROOT) as td:
            root = Path(td)
            bins = [root / name for name in ("explicit", "env", "relative", "absolute", "qemu-system-arm")]
            for path in bins:
                path.touch(mode=0o700)
            with patch.object(hle, "QEMU_PATHS", tuple(bins[2:4])), patch.dict(
                    os.environ, {"S1_QEMU": str(bins[1]), "PATH": td}):
                self.assertEqual(hle.find_qemu(bins[0]), bins[0])
                self.assertEqual(hle.find_qemu(), bins[1])
                del os.environ["S1_QEMU"]
                self.assertEqual(hle.find_qemu(), bins[2])
                bins[2].unlink()
                self.assertEqual(hle.find_qemu(), bins[3])
                bins[3].unlink()
                self.assertEqual(hle.find_qemu(), bins[4])
                with self.assertRaises(FileNotFoundError):
                    hle.find_qemu(root / "missing-override")

    def test_timeout_validation(self):
        for invalid in ("0", "-1", "nan", "inf"):
            proc = cli("verify", "--timeout", invalid)
            self.assertEqual(proc.returncode, 2)
            self.assertIn(b"finite and positive", proc.stderr)
            self.assertFalse(proc.stdout)


class StockFirmware(unittest.TestCase):
    def checked_json(self, *args):
        proc = cli(*args)
        assert_private(self, (proc.stdout, proc.stderr))
        self.assertEqual(proc.returncode, 0, "stock CLI failed")
        self.assertFalse(proc.stderr)
        return json.loads(proc.stdout)

    def test_real_static_boot_chain(self):
        info = self.checked_json("inspect")
        self.assertEqual(info["status"], "OFFLINE_VERIFIED")
        self.assertEqual(info["container"]["component_count"], 53)
        self.assertEqual(len(info["components"]), 15)
        for name, reset, next_pc in (("loader1", 0x4C, 0x70029D00),
                                     ("loader2", 0x4C, 0x7B100000), ("loader3", 0x50, 0x330)):
            self.assertEqual(info["loaders"][name]["vector_targets"][0], reset)
            self.assertEqual(info["loaders"][name]["target"], next_pc)
        self.assertEqual(info["program"]["cores_0_to_2_entry"], 0x130004)
        self.assertEqual(info["program"]["first_word_target"], 0x6D2CD0)
        self.assertEqual(info["dram_sleep"]["thumb_entry"], 0x70028001)
        self.assertEqual(info["zboot"], {"mpidr_mask": 0xF03, "dtb": 0x83FFF000, "zimage": 0x83C00000})
        for name, base, copy, zero in zip(hle.POSTBOOT, (0xF50000, 0x13D0000, 0x13F0000, 0x1BD0000, 0x1BF0000),
                                          (0x8618C, 0, 0x321680, 0, 0xB70C),
                                          (0x180400, 0, 0x81D2C0, 0, 0x100AA0)):
            row = info["postboot"][name]
            self.assertEqual((row["image_base"], row["copy_bytes"], row["zero_bytes"]), (base, copy, zero))
        nodes = info["dtb"]["nodes"]
        self.assertEqual((len(nodes), nodes["/"]["compatible"]), (24, ["panasonic,pvc03v"]))
        self.assertEqual(nodes["/cpus/cpu@3"]["reg"], [[3, 0]])
        self.assertEqual(nodes["/memory@1F0000000"]["reg"], [[0x1F0000000, 0x8000000]])
        self.assertEqual(info["zimage"]["linux_version"], "3.18.18")
        self.assertEqual([info["rootfs"][n]["bytes_used"] for n in ("rootfs1", "rootfs2")],
                         [2950869, 9775976])

    def test_real_qemu_arm_thumb_and_kernel(self):
        info = self.checked_json("verify", "--timeout", "30")
        self.assertEqual((info["status"], info["version"], info["machine"], info["cpu"], info["accelerator"]),
                         ("QEMU_VERIFIED", "QEMU emulator version 11.1.3", "none", "cortex-a7", "tcg"))
        scenarios = info["scenarios"]
        self.assertEqual([s["status"] for s in scenarios.values()], ["QEMU_VERIFIED"] * 3)
        l1 = scenarios["loader3_l1"]
        self.assertEqual((l1["tables"], l1["words_compared"], l1["guard_words_checked"]), (4, 16384, 2))
        self.assertEqual(l1["qemu_sha256"], "ac34f8c18acece602b75a63947d33680b3b532643eca85277afeb7c84d34fd95")
        self.assertEqual(l1["qemu_sha256"], l1["python_sha256"])
        cases = scenarios["program_crc32"]["cases"]
        self.assertEqual([c["qemu_crc32"] for c in cases], ["00000000", "cbf43926", "29058c73", "48830b6a"])
        self.assertEqual(cases[-1]["bytes"], 90225664)
        self.assertEqual(cases[-1]["qemu_crc32"], info["container"]["outer_crc32"])
        self.assertTrue(all(c["qemu_crc32"] == c["python_crc32"] and c["return_code"] == 0 for c in cases))
        kernel = scenarios["zimage_inflate"]
        self.assertEqual(kernel["bytes_compared"], 5187520)
        self.assertEqual(kernel["qemu_sha256"], "f6a11cac6f92a813cd4fad67488f941b49fb416eccc494e9a4b4b8f698519c1c")
        self.assertEqual(kernel["qemu_sha256"], kernel["python_sha256"])
        self.assertIn(0x5878EC, info["translated_pcs"]["loader3_and_program"])
        self.assertIn(0x2BE4, info["translated_pcs"]["zimage"])

    def test_real_timeout_has_no_result_and_cleans_up(self):
        # Isolate this run's cleanup check from any concurrent verification in the worktree.
        out, err = io.StringIO(), io.StringIO()
        with TemporaryDirectory() as td, patch.object(tempfile, "tempdir", td):
            with patch.object(sys, "argv", [str(CLI), "verify", "--timeout", "0.01"]), \
                    redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as stop:
                hle.main()
            self.assertEqual(stop.exception.code, 124)
            self.assertEqual(list(Path(td).iterdir()), [])
        assert_private(self, (out.getvalue().encode(), err.getvalue().encode()))
        self.assertFalse(out.getvalue())
        self.assertIn("timeout", err.getvalue())

    def test_wrong_key_and_wrong_image_fail_before_guest(self):
        from test_container import fixture

        with TemporaryDirectory(dir=ROOT) as td:
            wrong_image = Path(td) / "synthetic.upd"
            wrong_image.write_bytes(fixture())
            wrong_key = Path(td) / "synthetic.key"
            wrong_key.write_text("00" * 16)
            for option, path, message in (("--firmware", wrong_image, b"member SHA-256"),
                                          ("--key-file", wrong_key, b"plaintext SHA-256")):
                with self.subTest(option=option):
                    proc = cli("verify", option, path)
                    assert_private(self, (proc.stdout, proc.stderr))
                    self.assertEqual(proc.returncode, 1)
                    self.assertFalse(proc.stdout)
                    self.assertIn(message, proc.stderr)

    def test_requested_files_contain_no_private_key(self):
        assert_private(self, (path.read_bytes() for path in (CLI, DOC, Path(__file__))))

    def test_zero_exit_without_guest_evidence_is_rejected(self):
        with TemporaryDirectory(dir=ROOT) as td:
            silent = Path(td) / "silent"
            silent.write_text("#!/bin/sh\ncase \"$1\" in --version) echo 'QEMU emulator version 11.1.3';; esac\n")
            silent.chmod(0o700)
            proc = cli("verify", "--qemu", silent)
            assert_private(self, (proc.stdout, proc.stderr))
            self.assertEqual(proc.returncode, 1)
            self.assertFalse(proc.stdout)
            self.assertIn(b"missing QEMU instruction trace or semihosting result", proc.stderr)


if __name__ == "__main__":
    unittest.main()
