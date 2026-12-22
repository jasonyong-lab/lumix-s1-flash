"""In-memory format fixtures and mandatory MC892 V2.40 integration tests."""

import base64
from collections import Counter
import gzip
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import unittest
from unittest.mock import patch
import zlib

import s1_rootfs_inspector as si


ROOT = Path(__file__).resolve().parents[2]
FIRMWARE = Path(os.environ.get("S1_FIRMWARE", si.default_firmware()))
KEY = Path(os.environ.get("S1_KEY_FILE", "/home/user/github-project/lumix/S1/S1-key.txt"))
DELIVERABLES = ("research/probes/s1_rootfs_inspector.py", "research/probes/test_re_linux_ipc_usb.py", "docs/re-mc892-linux-ipc-usb.md")


def metadata(payload, raw=False):
    stored = payload if raw else zlib.compress(payload)
    return struct.pack("<H", len(stored) | (0x8000 if raw else 0)) + stored


def squash_fixture():
    # A long sparse file uses a compressed block, a hole and a shared fragment.
    # The root inode straddles the 8192-byte boundary. Two names share inode 1.
    block = 4096
    file_data = bytes(range(256)) * 16
    stored = zlib.compress(file_data)
    raw_file = b"/literal"
    tail = zlib.compress(b"abcTAILxyz")
    image = bytearray(96)
    image += stored + raw_file + tail
    inode_table = len(image)
    inodes = bytearray()
    refs = {}

    def put(num, kind, body):
        refs[num] = len(inodes)
        inodes.extend(struct.pack("<4H2I", kind, 0o755, 0, 0, 0, num) + body)

    put(1, 9, struct.pack("<3Q4I2I", 96, 2 * block + 4, block, 2, 0, 3,
                          0xffffffff, len(stored), 0))
    put(2, 3, struct.pack("<2I", 1, 4) + b"data")
    put(3, 5, struct.pack("<II", 1, (123 << 8) | 3))
    put(4, 2, struct.pack("<5I", 96 + len(stored), si.NO_FRAGMENT, 0, len(raw_file),
                          (1 << 24) | len(raw_file)))
    put(5, 3, struct.pack("<2I", 1, 4000) + b"a" * 4000)
    padding = 8184 - len(inodes) - 24
    put(6, 3, struct.pack("<2I", 1, padding) + b"b" * padding)
    entries = [(1, 2, b"alias"), (1, 2, b"data"), (3, 5, b"device"),
               (4, 2, b"literal"), (5, 3, b"long1"), (6, 3, b"long2"), (2, 3, b"ref")]
    directory = bytearray(struct.pack("<3I", len(entries) - 1, 0, 3))
    for num, kind, name in entries:
        directory.extend(struct.pack("<HhHH", refs[num], num - 3, kind, len(name) - 1) + name)
    put(7, 8, struct.pack("<4I2HI", 2, len(directory) + 3, 0, 7, 0, 0, 0xffffffff))
    image += metadata(inodes[:8192]) + metadata(inodes[8192:], raw=True)
    dir_table = len(image)
    image += metadata(directory)
    frag_page = len(image)
    image += metadata(struct.pack("<QII", 96 + len(stored) + len(raw_file), len(tail), 0))
    frag_table = len(image)
    image += struct.pack("<Q", frag_page)
    export_page = len(image)
    image += metadata(struct.pack("<7Q", *refs.values()), raw=True)
    export_table = len(image)
    image += struct.pack("<Q", export_page)
    id_page = len(image)
    image += metadata(struct.pack("<I", 0), raw=True)
    id_table = len(image)
    image += struct.pack("<Q", id_page)
    struct.pack_into("<5I6H8Q", image, 0, 0x73717368, 7, 0, block, 1, 1, 12, 0x80, 1, 4, 0,
                     refs[7], len(image), id_table, 2**64 - 1, inode_table, dir_table,
                     frag_table, export_table)
    return bytes(image), file_data + bytes(block) + b"TAIL"


def elf_fixture():
    names = b"\0.shstrtab\0.dynstr\0.dynsym\0.dynamic\0.text\0.bss\0"
    strings = b"\0libfixture.so\0mock_open\0"
    symbols = bytes(16) + struct.pack("<IIIBBH", strings.index(b"mock_open"), 0, 0, 18, 0, 0)
    dynamic = struct.pack("<4I", 1, 1, 0, 0)
    interp = b"/ld-fixture.so\0"
    image = bytearray(84)
    image += interp
    sections = [bytes(40)]
    for name, typ, blob, link, stride in (
            (".shstrtab", 3, names, 0, 0), (".dynstr", 3, strings, 0, 0),
            (".dynsym", 11, symbols, 2, 16), (".dynamic", 6, dynamic, 2, 8),
            (".text", 1, b"\0\0\xa0\xe1", 0, 0), (".bss", 8, b"", 0, 0)):
        size = 1 << 15 if typ == 8 else len(blob)
        sections.append(struct.pack("<10I", names.index(name.encode()), typ, 0, 0, len(image),
                                    size, link, 0, 1, stride))
        image += blob
    shoff = len(image)
    image += b"".join(sections)
    struct.pack_into("<16sHH5I6H", image, 0, b"\x7fELF\x01\x01\x01", 2, 40, 1, 0,
                     52, shoff, 0x05000000, 52, 32, 1, 40, len(sections), 1)
    struct.pack_into("<8I", image, 52, 3, 84, 0, 0, len(interp), len(interp), 4, 1)
    return bytes(image)


def private_hits(blobs):
    # Only return a hit count. Assertions never render a key or matching bytes.
    key = si.upd.read_key(KEY)
    token = key.hex().encode("ascii")
    spellings = [key, KEY.read_bytes(), base64.b64encode(key)]
    for text in (token, token.upper()):
        spellings.extend([text, text.decode().encode("utf-16le"), text.decode().encode("utf-16be")])
    return sum(any(t in blob for t in spellings)
               or any(t in blob.lower() for t in (token, token[:8], token[-8:])) for blob in blobs)


class FormatTests(unittest.TestCase):
    def test_thumb_branches_and_literal_use_instruction_pc(self):
        # BL +0, B.W +0 and a backward BEQ. A 16-bit literal uses a word-aligned PC.
        source = bytes.fromhex("00f000f8 00f000b8 fcd0 0149 00000000 00000000")
        self.assertEqual(si._thumb_bl_target(source, 0), 4)
        self.assertEqual(si._thumb_wide_target(source, 4, link=False), 8)
        self.assertEqual(si._thumb_short_branch(source, 8, equal=True), 4)
        self.assertEqual(si._thumb_literal(source, 10, 1), 16)
        with self.assertRaises(si.FormatError):
            si._thumb_bl_target(source, 4)
        with self.assertRaises(si.FormatError):
            si._thumb_literal(source, 10, 0)

    def test_raw_image_cli_via_stdin(self):
        image, expected = squash_fixture()
        cmd = [sys.executable, "-B", str(ROOT / DELIVERABLES[0]), "--image", "/dev/stdin"]
        proc = subprocess.run([*cmd, "read", "/alias"], input=gzip.compress(image),
                              capture_output=True, timeout=10)
        self.assertEqual((proc.returncode, proc.stderr), (0, b""))
        self.assertEqual(proc.stdout, expected)
        proc = subprocess.run([*cmd, "list"], input=image[:95], capture_output=True, timeout=10)
        self.assertEqual((proc.returncode, proc.stdout), (1, b""))
        self.assertNotIn(b"Traceback", proc.stderr)

    def test_root_straddles_metadata_hardlink_sparse_and_fragments(self):
        raw, expected = squash_fixture()
        for blob in (raw, gzip.compress(raw) + bytes(16)):
            fs = si.SquashFS(blob)
            self.assertEqual((fs.inode_count, len(fs.entries), fs.export_checked), (7, 8, True))
            self.assertEqual(fs.read_file("/data"), expected)
            self.assertEqual(fs.read_file("alias"), expected)
            self.assertEqual(fs.read_file("/literal"), b"/literal")
            self.assertEqual(fs.entries["/ref"].target, "data")
            node = next(row for row in fs.listing() if row["path"] == "/device")
            self.assertEqual((node["major"], node["minor"]), (123, 3))
            with self.assertRaisesRegex(ValueError, "regular file"):
                fs.read_file("/ref")
            with self.assertRaises(FileNotFoundError):
                fs.read_file("../../etc/passwd")

    def test_geometry_fragment_export_and_truncation(self):
        raw, _ = squash_fixture()
        for offset, fmt, value in ((20, "<H", 6), (22, "<H", 20),
                                   (40, "<Q", len(raw) + 1), (80, "<Q", len(raw))):
            with self.subTest(offset=offset):
                wrong = bytearray(raw)
                struct.pack_into(fmt, wrong, offset, value)
                with self.assertRaises(si.FormatError):
                    si.SquashFS(wrong)
        wrong = bytearray(raw)
        index, = struct.unpack_from("<Q", raw, 88)
        page, = struct.unpack_from("<Q", raw, index)
        struct.pack_into("<Q", wrong, page + 2, 123)
        with self.assertRaisesRegex(si.FormatError, "export table"):
            si.SquashFS(wrong)
        with self.assertRaises(si.FormatError):
            si.SquashFS(gzip.compress(raw)[:-5])

    def test_lzo_dictionary_overlap_and_limits(self):
        self.assertEqual(si.lzo1x(b"\x15abcd\x6c\0\x11\0\0", 8), b"abcdabcd")
        repeat = b"\x12A\x20\x03\0\0\x11\0\0"
        self.assertEqual(si.lzo1x(repeat, 37), b"A" * 37)
        for blob, limit in ((repeat, 36), (repeat[:-1], 37), (b"\x40\xff\x11\0\0", 64),
                            (repeat + b"\0", 37)):
            with self.assertRaises(si.FormatError):
                si.lzo1x(blob, limit)

    def test_elf_linked_strings_sections_and_needed(self):
        raw = elf_fixture()
        info = si.elf_metadata(raw)
        self.assertEqual((info["machine"], info["interpreter"]), (40, "/ld-fixture.so"))
        self.assertEqual(info["needed"], ["libfixture.so"])
        self.assertEqual(info["dynamic_symbols"], [
            dict(name="mock_open", type=2, binding=1, defined=False)])
        self.assertEqual(info["sections"][-1]["size"], 1 << 15)
        shoff, = struct.unpack_from("<I", raw, 32)
        for offset in (shoff + 3 * 40 + 24, shoff + 3 * 40 + 36, shoff + 5 * 40 + 16):
            wrong = bytearray(raw)
            struct.pack_into("<I", wrong, offset, 0xffffffff)
            with self.assertRaises(si.FormatError):
                si.elf_metadata(wrong)

    def test_usb_counts_vs_magic_only(self):
        device = bytes.fromhex("120100020000004034127856000101020301")
        if_ep = bytes.fromhex("09040000010601010007058102400000")
        config = bytes.fromhex("090219000101008000") + if_ep
        wire = si.usb_wire_tables(device + config, vid=0x1234)
        self.assertEqual(wire["device_descriptors"][0]["pid"], 0x5678)
        self.assertEqual(wire["configurations"][0]["interfaces"][0]["class_triplet"], "06/01/01")
        self.assertEqual(si.usb_wire_tables(config[:-1])["configurations"], [])
        ffs = struct.pack("<4I", 3, 16 + len(if_ep), 1, 2) + if_ep
        parsed, = si.functionfs_descriptors(ffs)
        self.assertEqual(parsed["speeds"]["FS"][0]["endpoints"][0]["max_packet"], 64)
        self.assertEqual(si.functionfs_descriptors(ffs[:-1]), [])
        wrong = bytearray(ffs)
        wrong[20] = 2  # bNumEndpoints exceeds the one endpoint record.
        self.assertEqual(si.functionfs_descriptors(wrong), [])


class MC892Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The local firmware and external key are mandatory for this acceptance test.
        cls.parts = si.read_segments(FIRMWARE, KEY)
        cls.one, cls.two = (si.SquashFS(cls.parts[k]) for k in si.ROOTFS)
        cls.report = si.summarize(cls.parts)

    def test_real_segments_and_kernel(self):
        expected = {
            "program": "1fd2db11a58b265755a019dd4df6f0183f6d59a61c16485408d589393cca0f06",
            "postboot5": "8d54c74c4eaf5551aad10aa341bca756e1818899ae431e6ccde194d50c09b063",
            "dtb": "d70a6ba5647d982e006c342f5079a79b89375675bc633f4a17ded3803a9b59f2",
            "zimage": "33bcd3d059f1344a545a35d324b33f8be083a6b12f6b0df02b0f41d0387ac529",
            "rootfs1": "96f849f84d4774a1e5c4c69f27125aab93829ec8fe9a06edb8688e43b29d08c7",
            "rootfs2": "8a34bbf275711ee531d03c8a879150378bec950e8b2859e6147163cbc4edbdb1",
        }
        self.assertEqual({k: si.upd.sha256(v) for k, v in self.parts.items()}, expected)
        k = self.report["kernel"]
        self.assertEqual((k["linux"], k["gzip_offset"], k["kernel_size"]), ("3.18.18", 0x406f, 5187520))
        self.assertEqual(k["kernel_sha256"], "f6a11cac6f92a813cd4fad67488f941b49fb416eccc494e9a4b4b8f698519c1c")
        tree = self.report["device_tree"]
        self.assertEqual(tree["root"], "/dev/mtdblock0")
        self.assertEqual(tree["usb_role"]["value"], "peripheral")

    def test_retail_kallsyms_and_driver_inventory(self):
        kernel = self.report["kernel"]
        self.assertEqual(kernel["kallsyms"], dict(
            count=31120, marker_count=122, addresses_offset=0x39dac0, count_offset=0x3bc100,
            names_offset=0x3bc110, markers_offset=0x414850, token_table_offset=0x414a40,
            token_index_offset=0x414dd0))
        self.assertEqual(kernel["ikconfig"], "NOT_FOUND")
        self.assertEqual({name: kernel["built_in_drivers"][name] for name in (
            "tun_init", "tun_chr_ioctl", "loopback_net_init", "populate_rootfs", "usb_udc_init")},
            dict(tun_init=0xc04af060, tun_chr_ioctl=0xc01e6850, loopback_net_init=0xc01e4828,
                 populate_rootfs=0xc049b080, usb_udc_init=0xc04af0f8))
        self.assertTrue({"veth_init", "inet_init", "inet6_init", "cfg80211_init", "sdio_register_driver",
                         "tty_init", "pty_init", "pvc03v_pcie_probe"}.issubset(kernel["built_in_drivers"]))
        drivers = self.report["driver_inventory"]
        self.assertEqual(drivers["module_counts"], {"rootfs1": 8, "rootfs2": 70})
        self.assertTrue(all(path.startswith("rootfs2:") for path in drivers["transport_modules"]))
        self.assertEqual({Path(path).stem for path in drivers["transport_modules"]}, {
            "dwc3", "dwc3-pvc03v", "g_ffs", "u_serial", "usb_f_fs", "usb_f_acm", "usb_mem",
            "libcomposite", "configfs", "pvc_sdio", "mtk_hif_sdio", "mtk_stp_bt",
            "mtk_stp_sdio", "mtk_stp_wmt", "mtk_wmt_wifi", "wlan_gen3",
        })
        self.assertEqual(drivers["driver_families"], {
            name: dict(status="NOT_FOUND", kallsyms=[], modules=[]) for name in (
                "pl011_8250", "slip_ppp", "virtio", "ethernet_nic", "usb_host_nic", "usb_ecm_ncm_rndis",
                "pcie_wifi")
        })

    def test_kallsyms_rejects_invalid_index_markers_and_address_order(self):
        image, _ = si._unpack_zimage(self.parts["zimage"])
        _, rows = si.recover_kallsyms(image)
        self.assertEqual((rows[0], rows[-1]), ((0xc0008240, "T", "asm_do_IRQ"),
                                               (0xc04b5290, "T", "_einittext")))
        for offset, message in ((0x39dac4, "address order"), (0x414854, "name marker"),
                                (0x414dd2, "token index")):
            with self.subTest(offset=hex(offset)):
                changed = bytearray(image)
                changed[offset] ^= 1
                with self.assertRaisesRegex(si.FormatError, message):
                    si.recover_kallsyms(changed)

    def test_every_inode_and_regular_file(self):
        expected = ((self.one, 566, 181, 5762988, "e31f1cf2c0eec67acb62e348298cf029f319cc16cf58f6073c2dcb3692e7f33a"),
                    (self.two, 451, 391, 21689887, "c676507d9650ecbbea0c4f687227f71070664116500d23b21dd05e58da2d91e7"))
        for fs, inodes, regular, total, digest in expected:
            self.assertEqual((len(fs.entries), fs.inode_count, fs.compression), (inodes, inodes, 3))
            self.assertTrue(fs.export_checked)
            ledger = hashlib.sha256()
            sizes = []
            for path, node in fs.entries.items():
                if node.kind == "file":
                    data = fs.read_file(path)
                    self.assertEqual(len(data), node.size, path)
                    sizes.append(len(data))
                    ledger.update(path.encode() + b"\0" + hashlib.sha256(data).digest())
            self.assertEqual((len(sizes), sum(sizes), ledger.hexdigest()), (regular, total, digest))

    def test_report_contains_both_complete_inventories(self):
        report = (ROOT / DELIVERABLES[2]).read_text()
        fence = chr(96) * 3
        for label, fs in (("rootfs1", self.one), ("rootfs2", self.two)):
            marker = f"<!-- inventory {label} -->\n{fence}text\n"
            rows = report.split(marker, 1)[1].split("\n" + fence, 1)[0].splitlines()[1:]
            entries = fs.listing()
            self.assertEqual(len(rows), len(entries))
            for line, entry in zip(rows, entries):
                inode, kind, mode, detail, path = line.split("\t")
                self.assertEqual((int(inode), kind, mode, path), (
                    entry["inode"], entry["kind"], entry["mode"], entry["path"]))
                if kind in ("block", "char"):
                    self.assertEqual(detail, f"{entry['major']}:{entry['minor']}")
                else:
                    self.assertEqual(detail, str(entry.get("target", entry.get("size", "-"))))

    def test_boot_ipc_modules_and_pci(self):
        self.assertEqual(self.report["rfs2_links"], dict(count=156, absent_targets=[]))
        for path, line in (("/etc/inittab", b"pci:3:wait:/etc/init.d/pcistart"),
                           ("/etc/inittab", b"rcS:12345:wait:/etc/init.d/rcS"),
                           ("/etc/init.d/rcS", b"/etc/init.d/S??*"),
                           ("/etc/init.d/pcistart", b"./pcictrl&"),
                           ("/etc/init.d/netstart", b"-r /dev/mtdblock1 /mnt/rfs2"),
                           ("/etc/init.d/S10-ifup", b"./nwa&")):
            self.assertIn(line, self.one.read_file(path))
        ipc = self.report["ipc"]
        self.assertEqual(ipc["modules_file"], ["cpu_iccdrv", "cpu_icsmdrv"])
        ids = {n["path"]: (n["major"], n["minor"]) for n in ipc["nodes"]}
        for i in range(16):
            self.assertEqual(ids[f"/dev/icc{i}"], (123, i))
        self.assertEqual((ids["/dev/icsm"], ids["/dev/pvc_pci_power"]), ((124, 0), (126, 0)))
        self.assertTrue(any("description=Inter CPU Shared Memory driver" in fields
                            for fields in ipc["modules"].values()))
        modules = self.report["filesystems"]
        self.assertEqual(Counter(r["kind"] for r in modules["rootfs1"]["modules"]), {"file": 8, "symlink": 1})
        self.assertEqual(len(modules["rootfs2"]["modules"]), 70)

    def test_icc_minor_owners_and_unix_peers(self):
        census = self.report["ipc"]["channel_map"]
        self.assertEqual(census["elf_counts"], {"rootfs1": 93, "rootfs2": 350})
        self.assertEqual(census["elf_types"]["rootfs2"], {"ET_REL": 70, "ET_EXEC": 84, "ET_DYN": 196})
        lib, shm = ("rootfs1:/usr/pvc/lib/" + n for n in ("libicc.so", "libicsm.so"))
        nwa, usbd = "rootfs1:/usr/pvc/bin/nwa", "rootfs2:/usr/pvc/bin/usbd"
        self.assertEqual(census["literal_paths"], {lib: ["/dev/icc", "/dev/icc0"], shm: ["/dev/icsm"]})
        self.assertEqual(census["libraries"][shm], {"node": "/dev/icsm", "open_offset": 0x990})
        self.assertEqual((census["libraries"][lib]["format"], census["libraries"][lib]["minor_mask"]),
                         ("%s%d", 0x3fff))
        self.assertEqual(set(census["callers"]), {nwa, usbd})
        calls = census["callers"]
        self.assertEqual([(r["file_offset"], r["argument"], r["minor"], r["branch"])
                          for r in (calls[nwa][0], calls[usbd][0])],
                         [(0x23e4, 0xc001, 1, "BL"), (0x9770, 0xc002, 2, "B")])
        self.assertEqual((calls[nwa][1]["file_offset"], calls[nwa][1]["symbol"],
                          calls[nwa][1]["handle_offset"]), (0x23f4, "CPU_Icsm_Open", 316))
        channels = census["channels"]
        self.assertEqual([(r["node"], r["major"], r["minor"]) for r in channels],
                         [(f"/dev/icc{i}", 123, i) for i in range(16)])
        self.assertEqual([r["owners"] for r in channels], [[lib], [nwa], [usbd]] + [[] for _ in range(13)])
        self.assertTrue(all(r["status"] == "NO_FIXED_OWNER_OBSERVED" for r in channels[3:]))
        peers = {"psm": "psm_cgi", "ptpip": "ptpip", "link": "nws_link", "picm": "psm_picmate",
                 "lvdp": "psm_lvdp", "bt": "nwa", "nws": "nws_psm", "pcictrl": "nwa"}
        for name, suffix in peers.items():
            part = "rootfs1" if name == "pcictrl" else "rootfs2"
            row = census["applications"][part + ":/usr/pvc/bin/" + name]
            self.assertEqual(row["imports"], [])
            self.assertIn("/tmp/unix_sockstream_" + suffix, row["unix_path_literals"])

    def test_icc_argument_is_decoded_at_the_branch(self):
        path = "/usr/pvc/bin/nwa"
        data = bytearray(self.one.read_file(path))
        info = si.elf_metadata(data)
        data[0x23e0] = 7  # Same API and PLT relocation, different MOVW operand.
        rows = si._icc_calls(data, info, ["CPU_Icc_Open"])
        self.assertEqual([(r["argument"], r["minor"]) for r in rows], [(0xc007, 7)])
        struct.pack_into("<I", data, 0x23e0, 0xe1a00004)  # mov r0,r4: dynamic
        self.assertEqual(si._icc_calls(data, info, ["CPU_Icc_Open"])[0]["argument_status"], "UNKNOWN")

    def test_icc0_ring_and_icsm_ioctl_directory(self):
        protocol = self.report["ipc"]["protocol_catalog"]
        self.assertEqual((protocol["status"], protocol["hardware"]), ("DISASM_VERIFIED", "NOT_RUN"))
        icc, shm = protocol["icc"], protocol["icsm"]
        self.assertEqual([icc[k] for k in ("physical_address", "mapped_bytes", "header_magic", "header_byte_2",
                                         "ring_header_bytes", "frame_header_bytes", "frame_alignment",
                                         "destination_cpu_shift", "channel_mask", "valid_channel_range",
                                         "sgir_base", "sgir_cpu_stride", "sgi_id", "icc1_sgir_values")],
                         [0x80001000, 0x1000, 0x10c0, 0, 8, 4, 4, 14, 0x3fff, [1, 15],
                          0x70001f00, 0x8000, 14, [0x4000e, 0x8000e]])
        self.assertEqual([(r["source_cpu"], r["destination_cpu"], r["offset"], r["size"]) for r in icc["rings"]], [
            (0, 1, 0x18, 16), (0, 2, 0x28, 16), (0, 3, 0x38, 736),
            (1, 0, 0x318, 16), (1, 2, 0x328, 16), (1, 3, 0x338, 16),
            (2, 0, 0x348, 16), (2, 1, 0x358, 16), (2, 3, 0x368, 736),
            (3, 0, 0x648, 736), (3, 1, 0x928, 16), (3, 2, 0x938, 736),
        ])
        self.assertEqual([shm[k] for k in ("physical_address", "mapped_bytes", "metadata_length",
                                         "lock_physical_address", "lock_linux_va", "ioctl_block_bytes")],
                         [0x80002000, 0x2000, 0x28, 0x60200, 0xfe002200, 20])
        self.assertEqual(shm["pools"], [
            dict(pool=0, metadata_offset=8, physical_address=0x80004000,
                 block_size=512, block_count=8, initial_bitmap=0xffffff00),
            dict(pool=1, metadata_offset=24, physical_address=0x80005000,
                 block_size=512, block_count=8, initial_bitmap=0xffffff00),
        ])
        self.assertEqual({r["code"]: (r["node"], r["argument_bytes"]) for r in protocol["ioctls"]}, {
            0xc0085c03: ("/dev/icc0", 8), 0x5c01: ("/dev/icc1-15", 4),
            0x5c02: ("/dev/icc1-15", 4), 0x5c04: ("/dev/icc1-15", 4),
            0xc0145d01: ("/dev/icsm", 20), 0x40145d02: ("/dev/icsm", 20),
            0x80145d03: ("/dev/icsm", 20), 0x40085d04: ("/dev/icsm", 8),
        })

    def test_icc1_notification_and_event_directory(self):
        protocol = self.report["ipc"]["protocol_catalog"]
        icc1 = protocol["icc1"]
        self.assertEqual((icc1["notification_bytes"], icc1["event_bytes"]), (20, 488))
        self.assertEqual(icc1["notification_fields"], protocol["icsm"]["ioctl_block_fields"])
        self.assertEqual(icc1["notification_fields"], dict(pool_u16=0, physical_address_u32=4, length_u32=8))
        self.assertEqual(icc1["event_fields"], dict(command_u32=0, control_u32=4))
        self.assertEqual([(r["source_cpu"], r["destination_cpu"], r["frame_tag"], r["pool"])
                          for r in icc1["transfers"]], [(3, 2, 0x8001, 1), (2, 3, 0xc001, 0)])
        cases = {
            "linux_to_rtos": [0x5000, 0x5003, 0x500d, 0x500f],
            "rtos_to_linux": [0x5001, 0x5004, 0x5005, 0x5006, 0x5007, 0x5009, 0x500c, 0x500e],
            "linux_local": [0x5008],
            "unknown": [0x5002, 0x500a, 0x500b, 0x5011, 0x5012, 0x5013],
            "rtos_common_send": [0x12000, 0x13000, 0x13002, 0x13003, 0x14000],
        }
        self.assertEqual({r["code"]: r["direction"] for r in icc1["events"]},
                         {code: direction for direction, codes in cases.items() for code in codes})
        self.assertEqual([(r["code"], r["source"], r["anchor_va"], r["control_word"])
                          for r in icc1["events"] if "control_word" in r],
                         [(0x5003, "nwa", 0x11b7c, 2), (0x500d, "dfs", 0x11488, 2),
                          (0x500f, "nwa", 0x117a0, 2)])
        self.assertEqual(icc1["dfs_socket"], "/tmp/unix_sockstream_nwa")
        self.assertEqual(icc1["event_parameter_offsets"]["0x500c"],
                         [0x10, 0x14, 0x18, 0x1c, 0x20, 0x22, 0x24, 0x26])

    def test_icc2_frame_and_dispatch_directory(self):
        icc2 = self.report["ipc"]["protocol_catalog"]["icc2"]
        self.assertEqual((icc2["frame_bytes"], icc2["usbd_read_limit"], icc2["open_argument"],
                          icc2["usbd_write_tag"], icc2["rtos_write_tag"]), (120, 128, 0xc002, 1, 0xc002))
        self.assertEqual(icc2["fields"], dict(command_u32=0, category_u32=4, word_2_u32=8,
                                              word_3_u32=12, parameters=16))
        self.assertEqual([r["command"] for r in icc2["incoming"]], list(range(24)))
        self.assertEqual([r["target_va"] for r in icc2["incoming"]], [
            0x1a95c, 0x1a2a0, 0x1ab88, 0x1a69c, 0x1a42c, 0x1abd0, 0x1a6f8, 0x1a78c,
            0x1a820, 0x1a8b4, 0x1a194, 0x1adb8, 0x1a194, 0x1a520, 0x1a584, 0x1a610,
            0x1a4b8, 0x1a194, 0x1a194, 0x1a3b8, 0x1ab34, 0x1a218, 0x1aad8, 0x1a91c,
        ])
        self.assertEqual([r["command"] for r in icc2["incoming"] if not r["dispatched"]], [10, 12, 17, 18])
        self.assertEqual(icc2["command_4_copy"], dict(offset=16, bytes=100))
        self.assertEqual(icc2["observed_reply_category"], 1)
        self.assertEqual([(r["command"], r["category"], r["call_va"], r["copy_bytes"])
                          for r in icc2["proactive_outgoing"]],
                         [(4, 2, 0x1b9fc, 100), (10, 2, 0x19b30, None), (12, 2, 0x19af0, None),
                          (17, 2, 0x1d5a8, 8), (18, 2, 0x1d60c, 8)])

    def test_protocol_catalog_rejects_changed_binary_anchors(self):
        program, post = (self.parts[name] for name in ("program", "postboot5"))
        for va, message in ((0xd183d0, "pool descriptors"), (0x6b48f4, "instruction sequence")):
            with self.subTest(program_va=hex(va)):
                changed = bytearray(program)
                changed[va - 0x130000] ^= 1
                with self.assertRaisesRegex(si.FormatError, message):
                    si.ipc_protocol_catalog(changed, post, self.one, self.two)
        for fs, path, section, address, message in (
            (self.one, "/lib/modules/3.18.18/extra/cpu_iccdrv.ko", ".text", 0x18a4, "ARM instruction"),
            (self.one, "/lib/modules/3.18.18/extra/cpu_icsmdrv.ko", ".text", 0x5a4, "ARM instruction"),
            (self.one, "/usr/pvc/bin/nwa", ".text", 0x124e4, "ARM instruction"),
            (self.one, "/usr/pvc/bin/dfs", ".text", 0x11488, "ARM instruction"),
            (self.two, "/usr/pvc/bin/usbd", ".text", 0x1a1c8, "ICC2 dispatch table"),
        ):
            with self.subTest(path=path):
                read = fs.read_file
                changed = bytearray(read(path))
                sec = next(r for r in si.elf_metadata(changed)["sections"] if r["name"] == section)
                changed[sec["offset"] + address - sec["address"]] ^= 1
                with patch.object(fs, "read_file", side_effect=lambda name: changed if name == path else read(name)):
                    with self.assertRaisesRegex(si.FormatError, message):
                        si.ipc_protocol_catalog(program, post, self.one, self.two)

    def test_menu_camera_cgi_and_elf(self):
        menu = self.report["menu"]
        self.assertEqual(menu["menuset"], dict(model="S1", version="2.0", date="20210520"))
        self.assertEqual((menu["tags"]["item"], len(menu["languages"]), len(menu["command_types"])), (732, 11, 37))
        self.assertEqual(menu["command_modes"], {"setsetting": 668})
        for name, size in (("psm", 426000), ("ptpip", 40632), ("usbd", 63176)):
            path = "/usr/pvc/bin/" + name
            self.assertEqual(self.one.entries[path].target, "/mnt/rfs2" + path)
            info = si.elf_metadata(self.two.read_file(path))
            self.assertEqual((info["machine"], info["size"], info["interpreter"]), (40, size, "/lib/ld-linux.so.3"))
            self.assertEqual(len(info["sections"]), 30)
        psm = self.report["elf"]["rootfs2:/usr/pvc/bin/psm"]
        self.assertEqual(psm["sha256"], "fd72bb54008a4be99715029aceb173f7bb9c252ad5d9b551551f9cb38d3138a4")
        self.assertIn("libexpat.so.1", psm["needed"])
        self.assertIn(b'"/tmp/cam.fcgi.socket"', self.one.read_file("/etc/lighttpd.conf"))
        self.assertEqual(psm["string_offsets"]["/tmp/unix_sockstream_psm_cgi"], 0x6447c)
        elf = self.report["elf"]["rootfs2:/usr/pvc/bin/usbd"]
        self.assertTrue(any(s["name"] == "CPU_Icc_Open" and not s["defined"] for s in elf["dynamic_symbols"]))

    def test_usb_static_ids_and_interface_descriptors(self):
        usb = self.report["usb"]
        ids = usb["id_arguments"]
        self.assertEqual(ids["direct_call_count"], 6)
        self.assertEqual([(row["vid"], row["pid_argument"]) for row in ids["fixed"]],
                         [(0x04da, p) for p in (0xfffe, 0x2381, 0x2370, 0x2372)])
        self.assertEqual(ids["conditional"], dict(offset=0x6bcf4, vid=0x04da, default_pid=0x2374,
                                                 comparison=3, equal_pid=0x2382))
        self.assertEqual(usb["configfs_defaults"]["idProduct"], 0x2372)
        self.assertTrue(all(not v["device_descriptors"] and not v["configurations"]
                            for v in usb["wire_tables"].values()))
        groups = usb["functionfs"]
        self.assertEqual([(s["langid"], s["text"]) for s in usb["functionfs_strings"]],
                         [(0x409, v) for v in ("HID", "MNT", "MSC", "PTP")])
        self.assertEqual([(g["offset"], g["speeds"]["FS"][0]["class_triplet"]) for g in groups],
                         [(0xda78, "03/00/00"), (0xe130, "ff/a0/b0"),
                          (0xe60c, "08/06/50"), (0xe678, "06/01/01")])
        for speed, max_packet in (("FS", 64), ("HS", 512), ("SS", 1024)):
            eps = groups[-1]["speeds"][speed][0]["endpoints"]
            self.assertEqual([(e["address"], e["transfer"], e["max_packet"]) for e in eps],
                             [(2, "bulk", max_packet), (0x81, "bulk", max_packet), (0x83, "interrupt", 64)])
        self.assertEqual([d["type"] for d in groups[-1]["descriptors"]["SS"]], [4, 5, 48, 5, 48, 5, 48])
        broken = bytearray(self.parts["postboot5"])
        broken[ids["conditional"]["offset"] + 8] ^= 1
        with self.assertRaises(si.FormatError):
            si.usb_id_arguments(broken)

    def test_tether_tables_and_ptpip(self):
        tether = self.report["tether"]
        tables = tether["standard_operation_tables"]
        self.assertEqual([(t["offset"], len(t["standard_prefix"])) for t in tables],
                         [(0xa6280, 16), (0xa62ac, 17), (0xa6350, 16)])
        self.assertEqual([t["adjacent_extension_codes"] for t in tables],
                         [[], [0x9801, 0x9802, 0x9803, 0x9805], [0x9102, 0x9103, 0x9104]])
        self.assertTrue(all(0x1014 in t["standard_prefix"] for t in tables))
        self.assertIn("netmw_ptp_Operation_Response_cb", tether["postboot5_strings"])
        listener = tether["ptpip_listener"]
        self.assertEqual((listener["address"], listener["port"], listener["status"], listener["live_connection"]),
                         ("0.0.0.0", 15740, "DISASM_VERIFIED", "NOT_RUN"))
        self.assertEqual(listener["address_zero_store_file_offset"], 0x6530)
        self.assertEqual(listener, self.report["ipc"]["protocol_catalog"]["ptpip_listener"])
        probe = tether["ptpip_probe_response"]
        self.assertEqual((probe["offset"], probe["length"], probe["packet_type"], probe["bytes_le"]),
                         (0x8330, 8, 14, "08 00 00 00 0e 00 00 00"))
        self.assertEqual(tether["usb_response_capture"], "NOT_RUN")
        wave4 = tether["wave4"]
        self.assertEqual((wave4["preferred"], wave4["qemu"], wave4["camera"]), ("DIAG_SHIM", "NOT_RUN", "NOT_RUN"))
        self.assertEqual(wave4["guest_endpoint"], dict(address="127.0.0.1", port=15740))
        self.assertEqual(wave4["routes"], ["DIAG_SHIM", "DWC3_PERIPHERAL", "SDIO_WLAN", "PCIE_NIC"])
        self.assertEqual(wave4["slirp_alone"], "REQUIRES_GUEST_NIC")

    def test_ptpip_rejects_nonzero_address_source(self):
        data = bytearray(self.two.read_file("/usr/pvc/bin/ptpip"))
        struct.pack_into("<I", data, 0x6528, 0xe3a03001)  # mov r3,#1 before sin_addr store
        with self.assertRaises(si.FormatError):
            si._ptpip_evidence(data)

    def test_getdeviceinfo_array_selection(self):
        tether = self.report["tether"]
        cap = tether["capabilities"]
        self.assertEqual((cap["opcode"], cap["selector_offset"]), (0x1001, 0x76daa))
        self.assertEqual([(r["table_offset"], r["selection_call"], r["builder_offset"], r["literal_pool"],
                           r["copy_bytes"], r["zero_padding"]) for r in cap["arrays"]],
                         [(0xa6280, 0x76db8, 0x75fac, 0x76244, 32, 0),
                          (0xa62ac, 0x76dd0, 0x76398, 0x76730, 44, 2),
                          (0xa6350, 0x76dca, 0x76770, 0x76b78, 40, 2)])
        for off in (0x76ca0, 0x76730, 0x7677c):
            changed = bytearray(self.parts["postboot5"])
            changed[off] ^= 1
            with self.subTest(off=off), self.assertRaises(si.FormatError):
                si.ptp_capability_evidence(changed, tether["standard_operation_tables"])

    def test_extension_handlers_and_parameter_widths(self):
        ext = self.report["tether"]["extensions"]
        cases = ext["operations"]
        self.assertEqual([(r["opcode"], r["array_entry"], r["call_offset"], r["handler_offset"])
                          for r in cases], [
            (0x9102, 0xa6370, 0x76fd6, 0x72a92), (0x9103, 0xa6372, 0x76fdc, 0x72a58),
            (0x9104, 0xa6374, 0x76fea, 0x72952), (0x9801, 0xa62ce, 0x76ea0, 0x74a48),
            (0x9802, 0xa62d0, 0x76ea8, 0x74920), (0x9803, 0xa62d2, 0x76eb0, 0x73f56),
            (0x9805, 0xa62d4, 0x76ec8, 0x73eac)])
        self.assertEqual([[(f["offset"], f["width"]) for f in row["command_fields"]] for row in cases],
                         [[(12, 4)], [], [(8, 4)], [(12, 4)], [(12, 4), (16, 4)],
                          [(12, 4), (16, 4)], [(12, 4), (16, 2), (20, 4), (24, 4), (28, 4)]])
        self.assertEqual(ext["open_response"], dict(ok=0x2001, invalid_parameter=0x201d, parameter=0x10001))
        self.assertEqual(ext["close_response"], dict(ok=0x2001, session_not_open=0x2003))
        body = ext["vendor_data"]
        self.assertEqual(body["initialized_payload_words_le"], [0x10001, 0x07e30002, 20, 0, 0, 0, 3, 0xfffff011])
        self.assertEqual((body["initialized_payload_bytes"], body["initialized_container_bytes"]), (32, 44))
        query = ext["props_supported_example"]
        self.assertEqual((query["format"], query["table_offset"], query["data_container_bytes"]), (0x3800, 0xa6338, 38))
        self.assertEqual(query["properties"], [0xdc01, 0xdc02, 0xdc03, 0xdc04, 0xdc07, 0xdc0b,
                                               0xdc41, 0xdc44, 0xdc87, 0xdc88, 0xdcd3])
        for off in (0x76cf2, 0x76eb2, 0x73ed0 + 1, 0x786a0, 0x6ef6e):
            changed = bytearray(self.parts["postboot5"])
            changed[off] ^= 0x80
            with self.subTest(off=off), self.assertRaises(si.FormatError):
                si.ptp_extension_evidence(changed, self.report["tether"]["standard_operation_tables"])

    def test_mnt_pid_mode_translation_and_linux_slot(self):
        mnt = self.report["usb"]["mnt"]
        self.assertEqual(mnt["function_row"], dict(index=2, offset=0xdd24, module="usb_f_fs",
                                                   function="ffs", interface="mnt", use_ffs=1))
        self.assertEqual((mnt["label"], mnt["mount_path"], mnt["descriptor_offset"], mnt["strings_offset"],
                          mnt["class_triplet"], mnt["flags"]), ("MNT", "/tmp/mnt", 0xe130, 0xe118, "ff/a0/b0", 0x47))
        self.assertEqual(mnt["descriptor_counts"], {"FS": 4, "HS": 4, "SS": 7})
        link = mnt["pid_binding"]
        self.assertEqual((link["rtos_mode"], link["vid"], link["pid"], link["conversion_pair"],
                          link["linux_function_index"], link["live_enumeration"]),
                         (4, 0x04da, 0x2370, 0xa6230, 2, "NOT_RUN"))
        ptp = self.report["usb"]["still_imaging_mode"]
        self.assertEqual((ptp["rtos_mode"], ptp["pid"], ptp["linux_function_index"], ptp["linux_function_row"],
                          ptp["mount_path"], ptp["descriptor_offset"], ptp["class_triplet"]),
                         (3, 0x2382, 3, 0xdd34, "/tmp/ptp", 0xe678, "06/01/01"))
        bad = bytearray(self.parts["postboot5"])
        bad[link["conversion_pair"] + 4] = 3  # Point at the neighboring Linux PTP row.
        with self.assertRaises(si.FormatError):
            si.mnt_pid_evidence(bad, self.report["tether"]["capabilities"], mnt)

    def test_functionfs_ep0_and_controller_state(self):
        mnt = self.report["usb"]["mnt"]
        ep0, udc = mnt["ep0_event"], mnt["udc_state"]
        self.assertEqual((ep0["read_limit"], ep0["stride"], ep0["type_offset"], ep0["setup_type"]), (64, 12, 8, 4))
        self.assertEqual([(f["name"], f["offset"], f["width"]) for f in ep0["setup_fields"]],
                         [("bmRequestType", 0, 1), ("bRequest", 1, 1), ("wValue", 2, 2),
                          ("wIndex", 4, 2), ("wLength", 6, 2)])
        self.assertEqual((udc["mode"], udc["fread_limit"], udc["table_offset"]), ("r", 256, 0xdd64))
        self.assertTrue(udc["path"].endswith("/udc/7c200000.dwc3/state"))
        self.assertEqual([(r["value"], r["name"]) for r in udc["states"]], list(enumerate((
            "not attached", "attached", "powered", "reconnecting", "unauthenticated", "default",
            "addressed", "configured", "suspended"))))
        self.assertEqual(mnt["vendor_status_bulk_header"], "UNKNOWN")

    def test_cli_roundtrips_and_private_outputs(self):
        base = [sys.executable, "-B", str(ROOT / DELIVERABLES[0]), "--firmware", str(FIRMWARE),
                "--key-file", str(KEY)]

        def invoke(*args, expected=0):
            proc = subprocess.run([*base, *args], capture_output=True, timeout=30)
            self.assertEqual(private_hits((proc.stdout, proc.stderr)), 0, "private output match")
            self.assertEqual(proc.returncode, expected)
            return proc.stdout

        for fs, name in ((self.one, "rootfs1"), (self.two, "rootfs2")):
            self.assertEqual(json.loads(invoke("--part", name, "list")), fs.listing())
        self.assertEqual(invoke("read", "/etc/init.d/netstart"), self.one.read_file("/etc/init.d/netstart"))
        path = "/usr/pvc/bin/psm"
        data = invoke("--part", "rootfs2", "read", path)
        self.assertTrue(data == self.two.read_file(path))
        self.assertEqual(json.loads(invoke("--part", "rootfs2", "elf", path)), si.elf_metadata(data))
        self.assertEqual(json.loads(invoke("summary")), self.report)
        self.assertEqual(invoke("read", path, expected=1), b"")

    def test_deliverables_private_scan(self):
        self.assertEqual(private_hits((ROOT / name).read_bytes() for name in DELIVERABLES),
                         0, "private content match in deliverables")

    def test_wrong_key_returns_no_plaintext(self):
        cmd = [sys.executable, "-B", str(ROOT / DELIVERABLES[0]), "--firmware", str(FIRMWARE),
               "--key-file", "/dev/stdin", "read", "/etc/inittab"]
        fake = b"00112233445566778899aabbccddeeff"
        proc = subprocess.run(cmd, input=fake, capture_output=True, timeout=30)
        self.assertEqual((proc.returncode, proc.stdout), (1, b""))
        self.assertIn(b"SHA-256 mismatch", proc.stderr)
        self.assertNotIn(fake, proc.stderr.lower())
        self.assertEqual(private_hits((proc.stderr,)), 0)


if __name__ == "__main__":
    unittest.main()
