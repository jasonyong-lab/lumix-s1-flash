"""Offline unit & behavioral tests for DC-S1 MNT USB deploy and S1L1 LUT baking."""

from __future__ import annotations

import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from typing import Dict, List

from tools.lut_codec import s1_lut_bake as bakemod
from tools.usb_transport import s1_hw_deploy as depmod


def _make_reply16(opcode: int, payload: bytes) -> bytes:
    f = bytearray(16)
    f[0] = 0x08
    f[1] = 0x00
    f[2] = 0xFF
    f[3] = opcode & 0xFF
    f[4 : 4 + len(payload)] = payload
    f[14] = depmod.reply_checksum(bytes(f))
    f[15] = 0x00
    return bytes(f)


def _make_reply_block(data1024: bytes) -> bytes:
    assert len(data1024) == 1024
    f = bytearray(1030)
    f[0] = 0x01
    f[1] = 0x00
    f[2] = 0xFF
    f[3] = 0x05
    f[4:1028] = data1024
    f[1028] = depmod.reply_checksum(bytes(f))
    f[1029] = 0x00
    return bytes(f)


def _make_dummy_s1l(title: str, fill_byte: int, corrupt: bool = False) -> bytes:
    lv = bytearray(depmod.S1L1_LV_BYTES)
    struct.pack_into("<HH", lv, 0, depmod.LV_MAGIC, depmod.LV_VERSION)
    for i in range(4, len(lv)):
        lv[i] = (fill_byte + i) & 0xFF
    crc = zlib.crc32(lv) & 0xFFFFFFFF
    hdr = struct.pack(
        "<IHHIIIII24s12s",
        depmod.S1L1_MAGIC,
        1,
        depmod.S1L1_FLAG_BEEF9_LV,
        crc,
        64,
        len(lv),
        0,
        0,
        title.encode("ascii")[:24].ljust(24, b"\x00"),
        b"\x00" * 12,
    )
    blob = bytearray(hdr + lv)
    if corrupt:
        blob[-1] ^= 0x01
    return bytes(blob)


class _MockS1CameraTransport(depmod.Transport):
    """In-memory behavioral model of DC-S1 MC892 V2.40 MNT + Stage-1/Stage-2."""

    name = "mock-dc-s1-v24"
    uses_handshake = True

    def __init__(self, *, valid_identity: bool = True):
        self.mem: Dict[int, bytearray] = {}
        self.gate = 1
        self.prepare_calls: List[int] = []
        self.evict_blocks_seen: List[int] = []
        self.pending_reply: bytes = b""
        self.in_stage = 0
        self.lut_initialized = 0
        self.active_slot = 0
        self.apply_ok = 0
        self.bypass_calls = 0
        self.slot_snapshots: Dict[int, bytes] = {}

        self._alloc(0x00150000, 512 * 1024 + 1024, fill=0x00)
        self._alloc(0x00E04000, 0x2C00, fill=0xFF)
        self._alloc(0x01C52400, 0x1A00, fill=0x00)
        self._alloc(0x026CE000, 0x200, fill=0x00)

        self._write_mem(0x0019001C, b"\xFF\xFF\x60\x12\x60\x12\x2A\x01")
        if valid_identity:
            self._write_mem(0x001CC000, b"Panasonic\x00")
            self._write_mem(0x001CC020, b"DC-S1\x00")
            self._write_mem(0x001CC040, b"S1___\x00")
        else:
            self._write_mem(0x001CC000, b"OtherCorp\x00")
            self._write_mem(0x001CC020, b"DC-XX\x00")
            self._write_mem(0x001CC040, b"XX___\x00")
        self._write_mem(0x001D01FE, struct.pack("<H", 0x1234))
        self._write_mem(0x001D03FE, struct.pack("<H", 0x1234))
        self._write_mem(depmod.REGION_WORD_VA, struct.pack("<H", 0x0002))
        self._write_mem(depmod.TRAMPOLINE_VA, struct.pack("<HH", *depmod.TRAMPOLINE_STOCK_HW))
        self._write_mem(depmod.HOOK_SITE_VA, struct.pack("<HH", *depmod.HOOK_STOCK_HW))
        self._write_mem(
            depmod.SLOT_PTR_TABLE_VA,
            struct.pack("<III", 0x00166000, depmod.EXPECTED_SLOT1_VA, depmod.EXPECTED_SLOT2_VA),
        )

    def _alloc(self, base: int, size: int, fill: int = 0) -> None:
        self.mem[base] = bytearray([fill]) * size

    def _find_region(self, addr: int, length: int):
        for base, buf in self.mem.items():
            if base <= addr and addr + length <= base + len(buf):
                return buf, addr - base
        raise AssertionError(f"Mock memory fault at 0x{addr:08X} len={length}")

    def _read_mem(self, addr: int, length: int) -> bytes:
        buf, off = self._find_region(addr, length)
        return bytes(buf[off : off + length])

    def _write_mem(self, addr: int, data: bytes) -> None:
        buf, off = self._find_region(addr, len(data))
        buf[off : off + len(data)] = data

    def _hook_active(self) -> bool:
        hw = struct.unpack("<HH", self._read_mem(depmod.HOOK_SITE_VA, 4))
        return hw == depmod.HOOK_PATCH_HW

    def prepare(self, index: int) -> None:
        self.prepare_calls.append(index)
        if index == 0:
            self.in_stage = 0

    def bulk_out(self, data: bytes) -> None:
        assert len(data) != depmod.FORBIDDEN_TX_LEN
        op = data[3]
        if op == depmod.OP_GATE:
            if data[4] != 0 and data[5] <= 4:
                self.gate = data[5]
            self.pending_reply = _make_reply16(0x36, bytes([self.gate]))
        elif op == depmod.OP_READ16:
            addr = struct.unpack_from("<I", data, 4)[0]
            if self.gate != 0:
                self.pending_reply = _make_reply16(0x01, bytes([0x01]))
            else:
                val = struct.unpack("<H", self._read_mem(addr, 2))[0]
                self.pending_reply = _make_reply16(0x36, struct.pack("<H", val))
        elif op == depmod.OP_WRITE16:
            addr, val = struct.unpack_from("<IH", data, 4)
            self._write_mem(addr, struct.pack("<H", val))
            self.pending_reply = _make_reply16(0x01, bytes([0x00]))
        elif op == depmod.OP_BLOCK:
            start, end = struct.unpack_from("<II", data, 4)
            assert end - start == 1024
            if depmod.DCACHE_EVICT_BASE <= start < depmod.DCACHE_EVICT_BASE + depmod.DCACHE_EVICT_BYTES:
                self.evict_blocks_seen.append(start)
            self.pending_reply = _make_reply_block(self._read_mem(start, 1024))
        elif op == depmod.OP_RPC:
            if not self._hook_active():
                self.pending_reply = _make_reply16(0x3B, b"\x00")
                return
            sub = data[4]
            length, dst = struct.unpack_from("<HI", data, 6)
            if sub == depmod.RPC_SUB_BLOCK_WRITE:
                payload = data[12 : 12 + length]
                assert len(payload) == length
                self._write_mem(dst, payload)
                self.pending_reply = _make_reply16(0x01, bytes([0x00]))
            else:
                rc = 0
                if sub == depmod.RPC_SUB_LUT_INIT:
                    self.slot_snapshots[1] = self._read_mem(depmod.EXPECTED_SLOT1_VA, depmod.S1L1_LV_BYTES)
                    self.slot_snapshots[2] = self._read_mem(depmod.EXPECTED_SLOT2_VA, depmod.S1L1_LV_BYTES)
                    self.lut_initialized = 1
                    self.active_slot = 0
                elif sub == depmod.RPC_SUB_LUT_APPLY:
                    if not self.lut_initialized:
                        rc = -1
                    else:
                        staged = self._read_mem(depmod.S1L_STAGE_BASE, length)
                        try:
                            depmod.verify_s1l_bytes(staged)
                            nxt = 2 if self.active_slot == 1 else 1
                            dst_slot = depmod.EXPECTED_SLOT2_VA if nxt == 2 else depmod.EXPECTED_SLOT1_VA
                            self._write_mem(dst_slot, staged[64 : 64 + depmod.S1L1_LV_BYTES])
                            self.active_slot = nxt
                            self.apply_ok += 1
                        except ValueError:
                            rc = -7
                elif sub == depmod.RPC_SUB_LUT_BYPASS:
                    self.active_slot = 0
                    self.bypass_calls += 1
                elif sub == depmod.RPC_SUB_LUT_SHUTDOWN:
                    self._write_mem(depmod.EXPECTED_SLOT1_VA, self.slot_snapshots[1])
                    self._write_mem(depmod.EXPECTED_SLOT2_VA, self.slot_snapshots[2])
                    self.lut_initialized = 0
                    self.active_slot = 0
                elif sub == depmod.RPC_SUB_UNHOOK_SELF:
                    if self.lut_initialized:
                        self._write_mem(depmod.EXPECTED_SLOT1_VA, self.slot_snapshots[1])
                        self._write_mem(depmod.EXPECTED_SLOT2_VA, self.slot_snapshots[2])
                        self.lut_initialized = 0
                        self.active_slot = 0
                    self._write_mem(depmod.HOOK_SITE_VA, struct.pack("<HH", *depmod.HOOK_STOCK_HW))
                body = struct.pack("<iBBH", rc, self.active_slot, self.lut_initialized, self.apply_ok)
                self.pending_reply = _make_reply16(0x36, body)
        else:
            raise AssertionError(f"unexpected opcode {op:#04x}")

    def bulk_in(self, length: int) -> bytes:
        assert self.pending_reply
        if self.in_stage == 0:
            self.in_stage = 1
            return self.pending_reply[:1]
        self.in_stage = 0
        rep = self.pending_reply
        self.pending_reply = b""
        return rep


class TestMntLiveLut(unittest.TestCase):
    def test_thumb2_bw_anchors(self):
        self.assertEqual(depmod.encode_thumb2_bw(0x01C53C60, 0x00E04054), (0xF5B0, 0x91F8))
        self.assertEqual(depmod.encode_thumb2_bw(0x01C53C60, 0x01C52600), (0xF7FE, 0xBCCE))
        self.assertEqual(depmod.encode_thumb2_bw(0x01C52600, 0x00E04054), (0xF5B1, 0x9528))
        self.assertEqual(depmod.decode_thumb2_bw(0x01C52600, 0xF5B1, 0x9528), 0x00E04054)

    def test_forbidden_31_byte_guard(self):
        frame = depmod.build_rpc_block_write(0x00E040AC, b"A" * 19)
        self.assertEqual(len(frame), 32)
        self.assertEqual(struct.unpack_from("<H", frame, 6)[0], 19)
        with self.assertRaises(depmod.ProtocolError):
            depmod.check_tx_length(b"\x01\x00\xff\x3a" + b"\x00" * 27)

    def test_readonly_policy_and_safety_gates(self):
        tx = _MockS1CameraTransport()
        with self.assertRaises(depmod.SafetyRefusal):
            tx.exchange(depmod.build_write16(0x00E04054, 0x1234), 16, allow_write=False)
        with self.assertRaises(depmod.SafetyRefusal):
            tx.exchange(depmod.build_rpc_cmd(depmod.RPC_SUB_GET_STATUS), 16, allow_write=False)

        stage1 = b"\x00\xbf" * 40
        stage2 = b"\x00\xbf" * 600
        with tempfile.TemporaryDirectory() as td:
            bdir = Path(td) / "bkp"
            d = depmod.S1Deployer(tx)
            with self.assertRaises(depmod.SafetyRefusal):
                d.install_resident(bdir, "WRONG", stage1, stage2)
            with self.assertRaises(depmod.SafetyRefusal):
                d.install_resident(bdir, depmod.CONFIRM_TOKEN, stage1, stage2)
            d.backup_eeprom(bdir)
            adj = bdir / "eep_adj_128k.bin"
            raw = bytearray(adj.read_bytes())
            raw[0] ^= 0xFF
            adj.write_bytes(raw)
            with self.assertRaises(depmod.SafetyRefusal):
                d.install_resident(bdir, depmod.CONFIRM_TOKEN, stage1, stage2)

    def test_mock_full_lifecycle(self):
        stage1 = bytes((i * 3) & 0xFF for i in range(80))
        stage2 = bytes((i * 7 + 1) & 0xFF for i in range(1340))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bdir = root / "eeprom_backup"
            id_s1l = root / "id.s1l"
            to_s1l = root / "tealorange.s1l"
            bad_s1l = root / "corrupt.s1l"
            id_s1l.write_bytes(_make_dummy_s1l("IDENTITY", 0x10))
            to_s1l.write_bytes(_make_dummy_s1l("TEAL_ORANGE", 0x55))
            bad_s1l.write_bytes(_make_dummy_s1l("CORRUPT", 0x99, corrupt=True))

            tx = _MockS1CameraTransport()
            d = depmod.S1Deployer(tx)
            self.assertTrue(d.probe()["ready_for_install"])
            self.assertTrue(d.backup_eeprom(bdir)["ok"])

            tx.evict_blocks_seen.clear()
            inst = d.install_resident(bdir, depmod.CONFIRM_TOKEN, stage1, stage2)
            self.assertTrue(inst["ok"])
            expected_sweep = [depmod.DCACHE_EVICT_BASE + i * 1024 for i in range(128)]
            self.assertEqual(tx.evict_blocks_seen[-128:], expected_sweep)
            self.assertEqual(inst["status_after_init"]["initialized"], 1)

            self.assertEqual(d.apply_lut(id_s1l)["status"]["active_slot"], 1)
            self.assertEqual(d.apply_lut(to_s1l)["status"]["active_slot"], 2)
            with self.assertRaises(ValueError):
                d.apply_lut(bad_s1l)
            self.assertEqual(d.bypass()["status"]["active_slot"], 0)

            un = d.uninstall()
            self.assertTrue(un["ok"])
            self.assertEqual(un["hook_verified_stock"], ["0xE92D", "0x4FF1"])
            self.assertTrue(d.restore_ram(Path(inst["snapshot_path"]))["ok"])

    def test_s1_lut_bake_selftest_and_container_roundtrip(self):
        tables = bakemod.S1LutTables.synthetic_identity()
        bakemod.run_selftest(tables)
        blob = bakemod.bake_s1_slot_blob(bakemod.make_teal_orange_9cube(), tables)
        pkg = bakemod.pack_s1l1_container("TEAL_ORANGE_100", blob)
        meta = depmod.verify_s1l_bytes(pkg)
        self.assertEqual(meta["title"], "TEAL_ORANGE_100")
        self.assertEqual(meta["size"], 2984)


if __name__ == "__main__":
    unittest.main()
