"""CLI tests for the read-only UPD inspector and its optional local sample."""

import gzip
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZIP_DEFLATED, ZipFile
import zlib

from qemu.s1_hle_runner import FIRMWARE as STOCK_FIRMWARE, KEY_FILE as STOCK_KEY_FILE


ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT / "inspect_container.py"
FIRMWARE = ROOT / STOCK_FIRMWARE[0]
if not FIRMWARE.is_file():
    FIRMWARE = STOCK_FIRMWARE[1]
KEY_FILE = ROOT.parent.parent / "S1/S1-key.txt"
if not KEY_FILE.is_file():
    KEY_FILE = STOCK_KEY_FILE
FAKE_KEY = bytes(range(16))
DIGEST_REGION = bytes(range(64))

# Fixed answers from an independent byte-oriented forward AES implementation:
# key 00..0f, four full rounds plus one final round, CBC with no padding.
LOAD = b"LOAD" + bytes(range(44))
LOAD_CIPHER = bytes.fromhex(
    "dea98c1ffa656e4d87ef3d78a53298b0e58c0142b11926e99307926a6488daff"
    "f50491bb2f231a6df6e8a28c21808b31"
)
SQUASH = b"hsqs" + bytes(24) + struct.pack("<HH", 4, 0) + bytes(64)
SQUASH_CIPHER = bytes.fromhex(
    "d4267f4591af138fda02a3c2be82e89d0ecf9e6ea2c0dbe00befecfeb8aeeecc"
    "43a7004e297f820fe7003199bf039a88abe0d9ab6376c250c878c6e312b4ca29"
    "50d9d746d24acbfe2914771f63d1837714aaf031d473e1eb5e95a150191063df"
)


def fdt():
    names = b"compatible\0"
    value = b"test,board\0test,soc\0"
    tree = (struct.pack(">5I", 1, 0, 3, len(value), 0) + value
            + struct.pack(">2I", 2, 9))
    strings_offset = 56 + len(tree)
    header = struct.pack(">10I", 0xd00dfeed, strings_offset + len(names),
                         56, strings_offset, 40, 17, 16, 0, len(names), len(tree))
    return header + bytes(16) + tree + names


def crc(image):
    struct.pack_into("<I", image, 0x40, zlib.crc32(image[0x200:]))


def fixture():
    dtb = fdt()
    parts = [
        ("tree", dtb, dtb, 2, bytes(16)),
        ("loader", LOAD, LOAD_CIPHER, 3, bytes(range(16, 32))),
        ("empty", b"", b"", 2, bytes(16)),
        ("root", SQUASH, SQUASH_CIPHER, 3, bytes(range(32, 48))),
    ]
    first = 0x400
    length = sum(len(plain) for _, plain, *_ in parts)
    image = bytearray(0x200 + first + length)
    struct.pack_into("<4sII16sHH", image, 0, b"UPD\0", 0x200, 0x200, b"MC892", 0x0240, 0x0240)
    struct.pack_into("<II", image, 0x38, 0x200, first + length)
    image[0x2a0:0x2e0] = image[:0x40]
    image[0x200:0x209] = b"panasonic"
    image[0x220:0x260] = DIGEST_REGION
    struct.pack_into("<III", image, 0x2e0, first, length, len(parts))
    offset = first
    for i, (name, plain, stored, flag, iv) in enumerate(parts):
        pos = 0x2ec + 0x5c * i
        struct.pack_into("<12s4I", image, pos, name.encode(), offset, len(plain), 0x1000*i, flag)
        image[pos+0x1c:pos+0x3c] = hashlib.sha256(plain).digest()
        image[pos+0x3c:pos+0x4c] = iv
        image[0x200+offset:0x200+offset+len(stored)] = stored
        offset += len(stored)
    crc(image)
    return image


def run(*args):
    return subprocess.run([sys.executable, "-B", str(SCRIPT), *map(str, args)],
                          capture_output=True, timeout=30)


def assert_private(case, proc, key):
    # A failing assertion must never render either the secret or captured data.
    hex_key = key.hex().encode()
    for stream in (proc.stdout, proc.stderr):
        leaked = key in stream or any(fragment in stream.lower()
                                      for fragment in (hex_key, hex_key[:8], hex_key[-8:]))
        case.assertFalse(leaked, "secret detected in captured output")


class ContainerCLI(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.image = self.root / "test.bin"
        self.image.write_bytes(fixture())
        self.key = self.root / "test.key"
        self.key.write_text("Synthetic AES key: " + FAKE_KEY.hex() + "\n")

    def failure(self, code, marker, *args):
        proc = run(*args)
        assert_private(self, proc, FAKE_KEY)
        self.assertEqual(proc.returncode, code)
        self.assertEqual(proc.stdout, b"")
        self.assertIn(marker, proc.stderr)
        self.assertNotIn(b"Traceback", proc.stderr)

    def test_bin_and_zip_both_modes(self):
        archive = self.root / "test.zip"
        original = self.image.read_bytes()
        with ZipFile(archive, "w", ZIP_DEFLATED) as out:
            out.writestr("../never-extract.bin", original)
        for path in (self.image, archive):
            for keyed in (False, True):
                with self.subTest(path=path.suffix, keyed=keyed):
                    proc = run(path, *(["--key-file", self.key] if keyed else []))
                    assert_private(self, proc, FAKE_KEY)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(proc.stderr, b"")
                    report = json.loads(proc.stdout)
                    self.assertEqual(report["verified_entries"], 4 if keyed else 2)
                    self.assertEqual(report["status"], "OFFLINE_VERIFIED" if keyed else "PARTIALLY_VERIFIED")
                    self.assertEqual((report["total_entries"], report["skipped_entries"]), (4, 0 if keyed else 2))
                    self.assertEqual((report["container_id"], report["version"]), ("MC892", "2.4.0"))
                    self.assertEqual(report["sha256"], hashlib.sha256(original).hexdigest())
                    self.assertEqual(report["digest_region"], {
                        "nonzero": True, "sha256": hashlib.sha256(DIGEST_REGION).hexdigest()})
                    tree, loader, empty, root = report["entries"]
                    self.assertEqual(tree["format"], "FDT")
                    self.assertEqual(tree["compatible"], ["test,board", "test,soc"])
                    self.assertEqual((tree["flag"], tree["iv_nonzero"], tree["offset"]), (2, False, 0x400))
                    self.assertEqual(empty["format"], "empty")
                    self.assertEqual((loader["flag"], loader["flash_addr"], loader["iv_nonzero"]), (3, 4096, True))
                    if keyed:
                        self.assertEqual([loader["format"], root["format"]], ["LOAD", "SquashFS 4.0"])
                    else:
                        for entry in (loader, root):
                            self.assertEqual(entry["status"], "SKIPPED_NO_KEY")
                            self.assertNotIn("format", entry)
        self.assertEqual(self.image.read_bytes(), original)
        self.assertEqual(set(self.root.iterdir()), {self.image, self.key, archive})

    def test_crc_and_duplicate(self):
        image = fixture()
        image[0x40] ^= 1
        self.image.write_bytes(image)
        self.failure(1, b"CRC32", self.image)
        image[0x2ac] ^= 1
        crc(image)
        self.image.write_bytes(image)
        self.failure(1, b"duplicate", self.image)

    def test_header_checks(self):
        for offset, marker in ((0, b"UPD"), (4, b"format"), (8, b"format"), (12, b"ID"),
                               (0x1c, b"BCD"), (0x38, b"base"), (0x3c, b"length"), (0x200, b"panasonic")):
            with self.subTest(offset=offset):
                image = fixture()
                image[offset] = 0xff
                image[0x2a0:0x2e0] = image[:0x40]
                crc(image)
                self.image.write_bytes(image)
                self.failure(1, marker, self.image)

    def test_table_bounds_and_flags(self):
        table = 0x2ec
        for offset, value, marker in (
            (0x2e0, 0, b"descriptor"), (0x2e4, 0, b"descriptor"), (0x2e8, 1000, b"descriptor"),
            (table+0x0c, 0x401, b"noncontiguous"), (table+0x10, 0xffffffff, b"bounds"),
            (table+0x18, 4, b"flag"), (table+0x5c+0x10, 47, b"CBC"),
            (table+3*0x5c+0x10, 80, b"cover"),
        ):
            with self.subTest(offset=offset):
                image = fixture()
                struct.pack_into("<I", image, offset, value)
                crc(image)
                self.image.write_bytes(image)
                self.failure(1, marker, self.image)

    def test_component_sha_and_wrong_key(self):
        # Recompute the outer CRC so these mutations actually exercise SHA-256.
        for offset, options in ((0x600, []), (-1, ["--key-file", self.key])):
            image = fixture()
            image[offset] ^= 1
            crc(image)
            self.image.write_bytes(image)
            self.failure(1, b"SHA-256 mismatch", self.image, *options)
        self.image.write_bytes(fixture())
        wrong = bytes(reversed(FAKE_KEY))
        self.key.write_text(wrong.hex())
        proc = run(self.image, "--key-file", self.key)
        assert_private(self, proc, wrong)
        self.assertEqual(proc.returncode, 1)
        self.assertIn(b"SHA-256 mismatch", proc.stderr)
        self.assertFalse(proc.stdout)

    def test_bad_arguments_and_missing_files(self):
        self.failure(1, b"No such file", self.root / "absent.bin")
        self.failure(2, b"expected", self.root / "sample.txt")
        self.failure(1, b"No such file", self.image, "--key-file", self.root / "absent.key")
        self.failure(2, b"argument", self.image, "--key-file")
        for content in (FAKE_KEY.hex() + "a", "z" * 32, (FAKE_KEY.hex() + "\n") * 2):
            self.key.write_text(content)
            self.failure(2, b"hexadecimal", self.image, "--key-file", self.key)

    def test_zip_member_count(self):
        archive = self.root / "bad.zip"
        for names in ([], ["folder/"], ["first.bin", "second.bin"]):
            with ZipFile(archive, "w") as out:
                for name in names:
                    out.writestr(name, b"")
            self.failure(1, b"exactly one", archive)

    def test_format_hints(self):
        from inspect_container import identify
        linux = bytes(0x24) + struct.pack("<I", 0x016f2818) + gzip.compress(b"Linux version 3.18.test (build)")
        self.assertEqual(identify(linux), {"format": "ARM zImage", "linux_version": "3.18.test"})
        self.assertEqual(identify(b"FDL Font\0")["format"], "FDL Font")
        self.assertEqual(identify(b"CDNN")["format"], "CDNN")
        self.assertEqual(identify(bytes(32))["format"], "all_zero")
        self.assertEqual(identify(b"ThreadX FreeRTOS")["hints"], ["ThreadX", "FreeRTOS"])


class RealContainer(unittest.TestCase):
    @unittest.skipUnless(FIRMWARE.is_file() and KEY_FILE.is_file(), "local S1 V2.4 firmware and key required")
    def test_mc892_v24(self):
        proc = run(FIRMWARE, "--key-file", KEY_FILE)
        token, = re.findall(rb"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])", KEY_FILE.read_bytes())
        assert_private(self, proc, bytes.fromhex(token.decode("ascii")))
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual((report["container_id"], report["version"]), ("MC892", "2.4.0"))
        self.assertEqual((report["verified_entries"], report["total_entries"]), (53, 53))
        self.assertEqual(report["status"], "OFFLINE_VERIFIED")
        self.assertEqual([e["status"] for e in report["entries"]], ["OFFLINE_VERIFIED"] * 53)


if __name__ == "__main__":
    unittest.main()
