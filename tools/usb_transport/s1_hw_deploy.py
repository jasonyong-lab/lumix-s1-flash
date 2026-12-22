#!/usr/bin/env python3
"""Panasonic Lumix DC-S1 (MC892 V2.40) Real-Hardware USB MNT Deploy & Live LUT Tool.

Hardened for real Cortex-A7 hardware (Step 39) while preserving QEMU R43 compatibility.
Safety discipline modeled after s1/Luminol/tools/s5_usb_deploy.py (NO S5 addresses reused):
  - Read-only by default: `exchange()` blocks write opcodes (0x9C, 0x3A) unless explicitly
    invoked through `exchange_write()`.
  - Never flashes NAND or modifies persistent EEPROM. All hooks & LUTs live in volatile RAM;
    power-cycling the camera or running `uninstall` / `restore-ram` reverts 100% to stock.
  - `install` enforces a 3-way hard gate:
      1) Exact confirmation token `--confirm LIVE_RAM_S1_V24`
      2) Verified 513 KiB live EEPROM backup (`--backup-dir`) whose recomputed SHA-256s
         match `eeprom_backup_manifest.json`
      3) Live `probe` confirming DC-S1 identity ("Panasonic"/"DC-S1"/"S1___"),
         untouched trampoline 0x01C53C60 (F7FE BCCE), known cold hook 0x01C52600
         (E92D 4FF1 or already F5B1 9528), and verified LUT slot pointers
         0x026CE0FC[1..2] == 0x00166C00 / 0x00167800.
  - Real-hardware Cortex-A7 cache safety:
      * Cold hook site 0x01C52600 (5.7 KiB away from hot 0x01C53C6A dispatcher I-Cache line)
      * Mandatory 128 KiB read-only 0x5C sweep across eep_fix (4x 32 KiB 4-way L1 D-Cache)
        after 0x9C Stage-1/hook writes so dirty lines reach L2 (PoU) before first 0x3A jump
      * Self-contained Stage-1 + SMP ICIALLUIS/BPIALLIS + slot D-Cache Clean in Stage-2
      * Atomic `sub=0x07 (UNHOOK_SELF)` restores 0x01C52600 + SMP I-Cache sync on uninstall

Subcommands:
  list                                    List connected 04DA:2370 cameras (PyUSB)
  probe                                   Read-only identity & safety verification
  backup-eeprom --out-dir DIR             Dump 6 live EEPROM mirrors (513 KiB) + manifest
  install --backup-dir DIR --confirm ...  Install hardened Stage-1/Stage-2 & run LUT_INIT
  status                                  Query resident LUT context via 0x3A sub=0x06
  apply-lut FILE.s1l [--out-mask 0x7]     Verify CRC32, upload .s1l, hot-switch ping-pong slot
  bypass [--out-mask 0x7]                 Clean Type-0 off (stock preview)
  demo-triad --identity A --color B       3-state G1 visual test: off -> identity -> color -> off
  uninstall                               LUT_SHUTDOWN + UNHOOK_SELF + 0x9B verification
  restore-ram --snapshot JSON             Emergency host-side 0x9C restore from snapshot
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import socket
import struct
import sys
import time
import zlib

if __package__:
    from . import flash_trace
else:
    import flash_trace
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

# --------------------------------------------------------------------------- #
# Verified MC892 V2.40 protocol & memory constants (Steps 23..39)
# --------------------------------------------------------------------------- #
VID = 0x04DA
PID = 0x2370
EP_OUT = 0x01
EP_IN = 0x81               # Verified bulk IN 512 B (0x82 is 64 B interrupt IN)
DWC3_QOM = "/machine/mc892-dwc3"

OP_GATE = 0x06
OP_BLOCK = 0x5C
OP_READ16 = 0x9B
OP_WRITE16 = 0x9C
OP_RPC = 0x3A              # 58 dec -> 0x01C53C60 -> cold 0x01C52600

READ_ONLY_OPCODES = frozenset({OP_GATE, OP_BLOCK, OP_READ16})
WRITE_OPCODES = frozenset({OP_WRITE16, OP_RPC})

RPC_SUB_BLOCK_WRITE = 0x01
RPC_SUB_LUT_INIT = 0x02
RPC_SUB_LUT_APPLY = 0x03
RPC_SUB_LUT_BYPASS = 0x04
RPC_SUB_LUT_SHUTDOWN = 0x05
RPC_SUB_GET_STATUS = 0x06
RPC_SUB_UNHOOK_SELF = 0x07
RPC_SUB_JPG_ENABLE = 0x10
RPC_SUB_LAYER_LOAD = 0x11
RPC_SUB_LAYER_PCT = 0x12
RPC_SUB_CHAIN_COMMIT = 0x13
RPC_SUB_JPG_DIAG = 0x14
RPC_SUB_REC_UNLIMIT = 0x15
RPC_SUB_UI_ENABLE = 0x16
RPC_SUB_SD_RESCAN = 0x17
RPC_SUB_VID_400M = 0x18

REPLY_LEN_HALFWORD = 16
REPLY_LEN_BLOCK = 1030
BLOCK_DATA_LEN = 1024
FORBIDDEN_TX_LEN = 31      # 0x1C4E752 diverts len==31 to control request branch
MAX_RPC_CHUNK = 960        # 12 B hdr + 960 B = 972 B <= 1024 B safe budget

CONFIRM_TOKEN = "LIVE_RAM_S1_V24"
MANIFEST_NAME = "eeprom_backup_manifest.json"
SNAPSHOT_NAME = "unlock_snapshot.json"

# Resident memory window 0x00E04000..0x00E06C00 (0x2C00, RW+X section 0x00E15C06)
RESIDENT_BASE = 0x00E04000
STAGE1_BASE = 0x00E04054
STAGE1_MAX_BYTES = 88
STAGE2_BASE = 0x00E040AC
STAGE2_MAX_BYTES = 1540
STAGE2_V2_MAX_BYTES = 48980              # 0x00E040AC..0x00E10000
S1L_STAGE_BASE = 0x00E06000
S1L_MAX_BYTES = 2984
S1L_V2_STAGE_BASE = 0x00E38000           # 24 KiB staging for v1 & v2 .s1l when Stage-2 v2 is active
S1L_V2_MAX_BYTES = 24576
V2_CTX_MAGIC_VA = RESIDENT_BASE + 0x38   # g_ctx->reserved[0] == V2_MAGIC ("S1V2")
V2_CTX_STAGE_VA = RESIDENT_BASE + 0x3C   # g_ctx->reserved[1] == STAGE_S1L_V2 (0x00E38000)
V2_MAGIC = 0x32563153
V2_ARENA_CHECK_BASE = 0x00E06C00         # Must be 0xFF-erased on live camera before v2 install
V2_ARENA_CHECK_END = 0x00E3E000

# Cold hook site & untouched trampoline
TRAMPOLINE_VA = 0x01C53C60
TRAMPOLINE_STOCK_HW = (0xF7FE, 0xBCCE)   # b.w 0x01C52600
HOOK_SITE_VA = 0x01C52600
HOOK_STOCK_HW = (0xE92D, 0x4FF1)         # stmdb sp!, {r0, r4..fp, lr}

# LUT slot pointers & identity anchors
SLOT_PTR_TABLE_VA = 0x026CE0FC
EXPECTED_SLOT1_VA = 0x00166C00
EXPECTED_SLOT2_VA = 0x00167800
REGION_WORD_VA = 0x00165C26              # OW-A page 174 +0x26
EEP_FIX_IDENT_VA = 0x001CC000            # +0x00 Panasonic, +0x20 DC-S1, +0x40 S1___
EEP_ACT_A_MARK_VA = 0x001D01FE           # expected 0x1234
EEP_ACT_B_MARK_VA = 0x001D03FE           # expected 0x1234

# Live EEPROM RAM mirror coordinates (docs/re-mc892-eeprom-cal.md)
EEPROM_512K_BASE = 0x00150000
EEPROM_512K_SIZE = 512 * 1024            # ow_a + ow_b + adj + fix
EEPROM_ACT_BASE = 0x001D0000
EEPROM_ACT_SIZE = 1024                   # act_a (512 B) + act_b (512 B)
EEPROM_REGIONS = (
    ("eep_ow_a",  0x00150000, 128 * 1024, "eep_ow_a_128k.bin", "Operational settings mirror A"),
    ("eep_ow_b",  0x00170000, 128 * 1024, "eep_ow_b_128k.bin", "Operational settings mirror B"),
    ("eep_adj",   0x00190000, 128 * 1024, "eep_adj_128k.bin",  "CRITICAL unique per-body factory calibration"),
    ("eep_fix",   0x001B0000, 128 * 1024, "eep_fix_128k.bin",  "Fixed factory config & display SPI init tables"),
    ("eep_act_a", 0x001D0000,        512, "eep_act_a_512b.bin", "Activation mirror A (SFU2, marker 0x1234 @ +0x1FE)"),
    ("eep_act_b", 0x001D0200,        512, "eep_act_b_512b.bin", "Activation mirror B (SFU2, marker 0x1234 @ +0x1FE)"),
)

# Read-only 128 KiB sweep across eep_fix (4x Cortex-A7 32 KiB 4-way L1 D-Cache)
DCACHE_EVICT_BASE = 0x001B0000
DCACHE_EVICT_BYTES = 128 * 1024

# .s1l container constants
S1L1_MAGIC = 0x314C3153
S1L1_HDR_BYTES = 64
S1L1_LV_BYTES = 2920
S1L1_YCBCR17_BYTES = 4913 * 4
S1L1_FLAG_BEEF9_LV = 1 << 0
S1L1_FLAG_YCBCR17_JPG = 1 << 1
LV_MAGIC = 0xBEEF
LV_VERSION = 1


class ProtocolError(RuntimeError):
    """Service-mode frame violated MC892 V2.40 protocol contract."""


class TransportError(RuntimeError):
    """USB or QMP transport failure."""


class SafetyRefusal(RuntimeError):
    """Hard safety gate refused an unsafe or unauthorized operation."""


# --------------------------------------------------------------------------- #
# Thumb-2 B.W encoder/decoder (self-checked against verified Step 36/37 anchor)
# --------------------------------------------------------------------------- #
def encode_thumb2_bw(pc_addr: int, target_addr: int) -> Tuple[int, int]:
    """Encode Thumb-2 T4 B.W (unconditional +/-16 MiB) into (hw1, hw2)."""
    offset = target_addr - (pc_addr + 4)
    if offset & 1:
        raise ValueError(f"B.W offset must be halfword aligned: {offset:#x}")
    if not (-16777216 <= offset <= 16777214):
        raise ValueError(f"B.W offset out of +/-16 MiB range: {offset}")
    val = offset & 0x1FFFFFF
    s = (val >> 24) & 1
    i1 = (val >> 23) & 1
    i2 = (val >> 22) & 1
    j1 = ((~i1) ^ s) & 1
    j2 = ((~i2) ^ s) & 1
    imm10 = (val >> 12) & 0x3FF
    imm11 = (val >> 1) & 0x7FF
    hw1 = 0xF000 | (s << 10) | imm10
    hw2 = 0x9000 | (j1 << 13) | (j2 << 11) | imm11
    return hw1, hw2


def decode_thumb2_bw(pc_addr: int, hw1: int, hw2: int) -> int:
    """Decode Thumb-2 T4 B.W (hw1, hw2) back to absolute target address."""
    if (hw1 & 0xF800) != 0xF000 or (hw2 & 0xD000) != 0x9000:
        raise ValueError(f"Not a Thumb-2 T4 B.W: 0x{hw1:04X} 0x{hw2:04X}")
    s = (hw1 >> 10) & 1
    imm10 = hw1 & 0x3FF
    j1 = (hw2 >> 13) & 1
    j2 = (hw2 >> 11) & 1
    imm11 = hw2 & 0x7FF
    i1 = (~(j1 ^ s)) & 1
    i2 = (~(j2 ^ s)) & 1
    val = (s << 24) | (i1 << 23) | (i2 << 22) | (imm10 << 12) | (imm11 << 1)
    if s:
        val -= 1 << 25
    return (pc_addr + 4) + val


HOOK_PATCH_HW = encode_thumb2_bw(HOOK_SITE_VA, STAGE1_BASE)
assert HOOK_PATCH_HW == (0xF5B1, 0x9528), f"unexpected B.W encoding: {HOOK_PATCH_HW}"
assert decode_thumb2_bw(HOOK_SITE_VA, *HOOK_PATCH_HW) == STAGE1_BASE
assert decode_thumb2_bw(TRAMPOLINE_VA, *TRAMPOLINE_STOCK_HW) == HOOK_SITE_VA


# --------------------------------------------------------------------------- #
# Checksums, container verification & frame builders
# --------------------------------------------------------------------------- #
def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _non_trivial_bytes(data: bytes) -> int:
    return sum(1 for b in data if b not in (0x00, 0xFF))


def reply_checksum(frame: bytes) -> int:
    return sum(frame[1:-2]) & 0xFF


def check_tx_length(frame: bytes) -> None:
    if len(frame) == FORBIDDEN_TX_LEN:
        raise ProtocolError(
            "REFUSED: 31-byte frame is diverted by 0x1C4E752 to the control-request branch"
        )
    if len(frame) > 1024:
        raise ProtocolError(f"REFUSED: frame length {len(frame)} exceeds 1024 B safe ceiling")


def build_gate(value: int = 0) -> bytes:
    if not 0 <= value <= 4:
        raise ValueError(f"gate must be 0..4, got {value}")
    frame = bytes([0x01, 0x00, 0xFF, OP_GATE, 0x01, value])
    check_tx_length(frame)
    return frame


def build_read16(addr: int) -> bytes:
    if not (0 <= addr <= 0xFFFFFFFF) or (addr & 1):
        raise ValueError(f"0x9B requires even u32 address, got {addr:#010x}")
    frame = bytes([0x01, 0x00, 0xFF, OP_READ16]) + struct.pack("<I", addr)
    check_tx_length(frame)
    return frame


def build_write16(addr: int, value: int) -> bytes:
    if not (0 <= addr <= 0xFFFFFFFF) or (addr & 1):
        raise ValueError(f"0x9C requires even u32 address, got {addr:#010x}")
    if not (0 <= value <= 0xFFFF):
        raise ValueError(f"0x9C value out of u16 range: {value:#x}")
    frame = bytes([0x01, 0x00, 0xFF, OP_WRITE16]) + struct.pack("<IH", addr, value)
    check_tx_length(frame)
    return frame


def build_block_read(start: int, end: int, halfword: bool = True) -> bytes:
    if not (0 <= start <= end <= 0xFFFFFFFF):
        raise ValueError(f"invalid block range {start:#x}..{end:#x}")
    frame = bytes([0x01, 0x00, 0xFF, OP_BLOCK]) + struct.pack("<II", start, end)
    frame += bytes([0x01 if halfword else 0x00])
    check_tx_length(frame)
    return frame


def build_rpc_block_write(dst: int, data: bytes) -> bytes:
    """Build 0x3A sub=0x01 block-write frame; pads 1 trailing zero if wire len == 31."""
    if not (0 <= dst <= 0xFFFFFFFF):
        raise ValueError(f"dst out of u32 range: {dst:#x}")
    if len(data) > MAX_RPC_CHUNK:
        raise ValueError(f"chunk {len(data)} > MAX_RPC_CHUNK ({MAX_RPC_CHUNK})")
    hdr = bytes([0x01, 0x00, 0xFF, OP_RPC, RPC_SUB_BLOCK_WRITE, 0x00])
    frame = hdr + struct.pack("<HI", len(data), dst) + data
    if len(frame) == FORBIDDEN_TX_LEN:
        # Keep header `len` exact while padding wire frame from 31 B -> 32 B.
        frame += b"\x00"
    check_tx_length(frame)
    return frame


def build_rpc_cmd(sub: int, arg8: int = 0, length: int = 0, arg32: int = 0) -> bytes:
    """Build 12 B 0x3A Stage-2 RPC command frame."""
    if sub == RPC_SUB_BLOCK_WRITE:
        raise ValueError("use build_rpc_block_write() for sub=0x01")
    frame = bytes([0x01, 0x00, 0xFF, OP_RPC, sub & 0xFF, arg8 & 0xFF])
    frame += struct.pack("<HI", length & 0xFFFF, arg32 & 0xFFFFFFFF)
    check_tx_length(frame)
    return frame


def verify_s1l_bytes(data: bytes, allow_v2: bool = True) -> Dict[str, Any]:
    """Host-side pre-flight validation of an .s1l container (v1 2984 B or v2 22636 B)."""
    if len(data) < S1L1_HDR_BYTES + S1L1_LV_BYTES:
        raise ValueError(f".s1l too short: {len(data)} B")
    max_len = S1L_V2_MAX_BYTES if allow_v2 else S1L_MAX_BYTES
    if len(data) > max_len:
        raise ValueError(f".s1l length {len(data)} exceeds staging buffer {max_len} B")
    magic, ver, flags, exp_crc, lv_off, lv_sz, y_off, y_sz, title_b, _ = struct.unpack_from(
        "<IHHIIIII24s12s", data, 0
    )
    if magic != S1L1_MAGIC or ver != 1:
        raise ValueError(f"invalid S1L1 header: magic={magic:#010x} ver={ver}")
    if (flags & S1L1_FLAG_BEEF9_LV) == 0:
        raise ValueError(f"S1L1 missing BEEF9_LV flag: flags={flags:#06x}")
    if lv_sz != S1L1_LV_BYTES or lv_off < S1L1_HDR_BYTES or lv_off + lv_sz > len(data):
        raise ValueError(f"invalid lv range: off={lv_off} size={lv_sz}")
    has_ycbcr17 = bool(flags & S1L1_FLAG_YCBCR17_JPG)
    if has_ycbcr17:
        if not allow_v2:
            raise ValueError("dual-payload YCbCr17 .s1l requires Stage-2 v2")
        if y_sz != S1L1_YCBCR17_BYTES or y_off < S1L1_HDR_BYTES or y_off + y_sz > len(data):
            raise ValueError(f"invalid ycbcr17 range: off={y_off} size={y_sz}")
    elif len(data) > S1L_MAX_BYTES:
        raise ValueError(f"single-payload .s1l length {len(data)} exceeds {S1L_MAX_BYTES} B")
    calc_crc = zlib.crc32(data[S1L1_HDR_BYTES:]) & 0xFFFFFFFF
    if calc_crc != exp_crc:
        raise ValueError(f"S1L1 CRC32 mismatch: expect={exp_crc:#010x} got={calc_crc:#010x}")
    lv_magic, lv_ver = struct.unpack_from("<HH", data, lv_off)
    if lv_magic != LV_MAGIC or lv_ver != LV_VERSION:
        raise ValueError(f"invalid 2920 B payload header: {lv_magic:#06x} v{lv_ver}")
    return {
        "title": title_b.rstrip(b"\x00").decode("ascii", errors="replace"),
        "size": len(data),
        "has_ycbcr17": has_ycbcr17,
        "crc32": f"0x{calc_crc:08X}",
        "sha256": sha256_bytes(data),
    }


# --------------------------------------------------------------------------- #
# Reply parsers
# --------------------------------------------------------------------------- #
def _check_reply_checksum16(reply: bytes, label: str) -> None:
    if len(reply) != REPLY_LEN_HALFWORD:
        raise ProtocolError(f"{label}: reply len {len(reply)} != 16")
    if reply[14] != reply_checksum(reply):
        raise ProtocolError(
            f"{label}: bad checksum 0x{reply[14]:02x} != 0x{reply_checksum(reply):02x} ({reply.hex()})"
        )
    if reply[15] != 0x00:
        raise ProtocolError(f"{label}: non-zero terminator 0x{reply[15]:02x} ({reply.hex()})")


def validate_gate_reply(reply: bytes) -> int:
    _check_reply_checksum16(reply, "0x06")
    if reply[3] != 0x36:
        raise ProtocolError(f"0x06 unexpected opcode 0x{reply[3]:02x}: {reply.hex()}")
    return reply[4]


def validate_read16_reply(reply: bytes, addr: int) -> int:
    _check_reply_checksum16(reply, f"0x9B@{addr:#010x}")
    if reply[3] == 0x01:
        raise ProtocolError(f"0x9B@{addr:#010x} refused (gate not cleared: {reply.hex()})")
    if reply[3] != 0x36:
        raise ProtocolError(f"0x9B@{addr:#010x} bad opcode 0x{reply[3]:02x}: {reply.hex()}")
    return struct.unpack_from("<H", reply, 4)[0]


def validate_write16_reply(reply: bytes, addr: int, val: int) -> None:
    _check_reply_checksum16(reply, f"0x9C@{addr:#010x}")
    if reply[3] != 0x01 or reply[4] != 0x00:
        raise ProtocolError(f"0x9C@{addr:#010x}={val:#06x} rejected: {reply.hex()}")


def validate_block_reply(reply: bytes, addr: int) -> bytes:
    if len(reply) != REPLY_LEN_BLOCK:
        raise ProtocolError(f"0x5C@{addr:#010x} reply len {len(reply)} != 1030")
    if reply[3] != 0x05:
        raise ProtocolError(f"0x5C@{addr:#010x} bad opcode 0x{reply[3]:02x}: {reply[:16].hex()}")
    if reply[1028] != reply_checksum(reply):
        raise ProtocolError(
            f"0x5C@{addr:#010x} checksum 0x{reply[1028]:02x} != 0x{reply_checksum(reply):02x}"
        )
    return bytes(reply[4 : 4 + BLOCK_DATA_LEN])


def validate_rpc_block_reply(reply: bytes, dst: int) -> None:
    _check_reply_checksum16(reply, f"0x3A:blk@{dst:#010x}")
    if reply[3] != 0x01 or reply[4] != 0x00:
        raise ProtocolError(f"0x3A block write rejected at {dst:#010x}: {reply.hex()}")


def parse_rpc_status_reply(reply: bytes, sub: int) -> Dict[str, Any]:
    _check_reply_checksum16(reply, f"0x3A:sub{sub:#04x}")
    if reply[3] != 0x36:
        raise ProtocolError(f"0x3A sub={sub:#04x} unexpected reply: {reply.hex()}")
    rc = struct.unpack_from("<i", reply, 4)[0]
    active_slot = reply[8]
    initialized = reply[9]
    apply_ok = struct.unpack_from("<H", reply, 10)[0]
    return {
        "rc": rc,
        "active_slot": active_slot,
        "initialized": initialized,
        "apply_ok": apply_ok,
        "raw_hex": reply.hex(),
    }


# --------------------------------------------------------------------------- #
# Transports (Base + PyUSB real hardware + QEMU DWC3)
# --------------------------------------------------------------------------- #
class Transport:
    name = "base"
    uses_handshake = True

    def open(self) -> "Transport":
        return self

    def close(self) -> None:
        pass

    def __enter__(self) -> "Transport":
        return self.open()

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def prepare(self, index: int) -> None:
        pass

    def bulk_out(self, data: bytes) -> None:
        raise NotImplementedError

    def bulk_in(self, length: int) -> bytes:
        raise NotImplementedError

    def _enforce_policy(self, frame: bytes, allow_write: bool) -> None:
        check_tx_length(frame)
        op = frame[3]
        if op in WRITE_OPCODES:
            if not allow_write:
                raise SafetyRefusal(
                    f"REFUSED: write opcode 0x{op:02X} blocked on read-only path"
                )
        elif op not in READ_ONLY_OPCODES:
            raise SafetyRefusal(f"REFUSED: opcode 0x{op:02X} is not allow-listed")

    def exchange(self, frame: bytes, reply_length: int, *, allow_write: bool = False) -> bytes:
        self._enforce_policy(frame, allow_write)
        if self.uses_handshake:
            try:
                self.prepare(0)
            except Exception as exc:
                raise TransportError(f"prepare(0) failed: {exc}") from exc
        try:
            self.bulk_out(frame)
        except Exception as exc:
            raise TransportError(f"bulk_out(len={len(frame)}) failed: {exc}") from exc
        head = b""
        reply = b""
        for step in range(6):
            if self.uses_handshake:
                try:
                    self.prepare(1)
                except Exception as exc:
                    raise TransportError(f"prepare(1)#{step} failed: {exc}") from exc
            try:
                chunk = self.bulk_in(reply_length)
            except Exception as exc:
                raise TransportError(f"bulk_in(len={reply_length})#{step} failed: {exc}") from exc
            if len(chunk) == reply_length:
                reply = chunk
                break
            if self.uses_handshake and len(chunk) == 1:
                head = chunk
                continue
            raise TransportError(f"short IN reply: {len(chunk)}/{reply_length}")
        if len(reply) != reply_length:
            raise TransportError(f"short IN reply after retries: {len(reply)}/{reply_length}")
        if self.uses_handshake and head and reply[0] != head[0]:
            raise ProtocolError(
                f"reply kind 0x{reply[0]:02x} != announced kind 0x{head[0]:02x}"
            )
        return reply

    def exchange_write(self, frame: bytes, reply_length: int) -> bytes:
        return self.exchange(frame, reply_length, allow_write=True)


def _import_pyusb():
    try:
        import usb.core  # type: ignore
        import usb.util  # type: ignore
        return usb.core, usb.util
    except ImportError as exc:
        raise TransportError(
            "pyusb is required for real DC-S1 USB (04DA:2370) access.\n"
            "Install with: pip install pyusb\n"
            "  Linux:   libusb-1.0 + udev rule for 04da:2370 (or run with sudo)\n"
            "  macOS:   brew install libusb && pip install pyusb\n"
            "  Windows: Zadig WinUSB on 04DA:2370 Interface 0 + libusb-1.0.dll"
        ) from exc


def _get_pyusb_backend():
    """Locate libusb-1.0 backend, with automatic libusb-package fallback on Windows."""
    try:
        import usb.backend.libusb1 as _libusb1  # type: ignore

        be = _libusb1.get_backend()
        if be is not None:
            return be
    except Exception:
        pass
    try:
        import libusb_package  # type: ignore

        return libusb_package.get_libusb1_backend()
    except Exception:
        return None


class PyUSBTransport(Transport):
    """Real DC-S1 hardware USB transport (04DA:2370, EP OUT 0x01 / IN 0x81)."""

    name = "pyusb-04da:2370"

    def __init__(
        self,
        out_ep: int = EP_OUT,
        in_ep: int = EP_IN,
        timeout_ms: int = 4000,
        settle: float = 0.002,
        retries: int = 2,
        serial: Optional[str] = None,
    ):
        self.out_ep = out_ep
        self.in_ep = in_ep
        self.timeout_ms = timeout_ms
        self.settle = settle
        self.retries = retries
        self.serial = serial
        self._usb_core, self._usb_util = _import_pyusb()
        self.dev = None
        self._claimed = False

    def open(self) -> "PyUSBTransport":
        be = _get_pyusb_backend()
        find_kw: Dict[str, Any] = {"find_all": True, "idVendor": VID, "idProduct": PID}
        if be is not None:
            find_kw["backend"] = be
        devs = list(self._usb_core.find(**find_kw) or [])
        if self.serial:
            devs = [d for d in devs if getattr(d, "serial_number", None) == self.serial]
        if not devs:
            raise TransportError(
                "No Panasonic DC-S1 (04DA:2370) detected.\n"
                "Verify camera is powered ON in MNT mode and USB cable carries VBUS+data.\n"
                "(Windows note: wait 3-8s after large transfers for USB re-enumeration; "
                "MNT idle auto-disconnect can occur in ~30-60s on Windows or ~4-7 min on Linux.)"
            )
        if len(devs) != 1:
            raise TransportError(
                f"Expected 1 camera (04DA:2370), found {len(devs)}; pass --serial to select one"
            )
        dev = devs[0]
        try:
            cfg = dev.get_active_configuration()
        except self._usb_core.USBError:
            dev.set_configuration(1)
            cfg = dev.get_active_configuration()
        intf = cfg[(0, 0)]
        try:
            if dev.is_kernel_driver_active(intf.bInterfaceNumber):
                dev.detach_kernel_driver(intf.bInterfaceNumber)
        except (NotImplementedError, self._usb_core.USBError):
            pass
        self._usb_util.claim_interface(dev, intf.bInterfaceNumber)
        self.dev = dev
        self._claimed = True
        return self

    def close(self) -> None:
        if self.dev is not None:
            if self._claimed:
                try:
                    self._usb_util.release_interface(self.dev, 0)
                except self._usb_core.USBError:
                    pass
                self._claimed = False
            self._usb_util.dispose_resources(self.dev)
            self.dev = None

    def _clear_halts(self) -> None:
        if self.dev is None:
            return
        for ep in (self.out_ep, self.in_ep):
            try:
                self.dev.clear_halt(ep)
            except self._usb_core.USBError:
                pass

    def prepare(self, index: int) -> None:
        assert self.dev is not None
        n = self.dev.ctrl_transfer(0x40, 0x00, 0x0000, index, b"", timeout=self.timeout_ms)
        if n not in (0, None):
            raise TransportError(f"unexpected prepare({index}) reply len: {n}")

    def bulk_out(self, data: bytes) -> None:
        assert self.dev is not None
        written = self.dev.write(self.out_ep, data, timeout=self.timeout_ms)
        if written != len(data):
            raise TransportError(f"short bulk OUT: {written}/{len(data)}")
        if self.settle > 0:
            time.sleep(self.settle)

    def bulk_in(self, length: int) -> bytes:
        assert self.dev is not None
        data = bytes(self.dev.read(self.in_ep, length, timeout=self.timeout_ms))
        if len(data) > 64 and self.settle > 0:
            time.sleep(self.settle * 2.0)
        return data

    def exchange(self, frame: bytes, reply_length: int, *, allow_write: bool = False) -> bytes:
        self._enforce_policy(frame, allow_write)
        # Only retry idempotent read-only frames automatically; write frames fail fast.
        max_tries = (1 + self.retries) if not allow_write else 1
        last_exc: Optional[Exception] = None
        first_exc: Optional[Exception] = None
        for attempt in range(max_tries):
            try:
                return super().exchange(frame, reply_length, allow_write=allow_write)
            except (self._usb_core.USBError, TransportError) as exc:
                last_exc = exc
                if first_exc is None:
                    first_exc = exc
                # Only clear_halt on explicit pipe stall (EPIPE / errno 32);
                # clearing an un-halted DWC3 EP desyncs data toggle and causes EIO.
                cause = exc.__cause__ if isinstance(exc, TransportError) and exc.__cause__ else exc
                if getattr(cause, "errno", None) == 32:
                    self._clear_halts()
                elif attempt + 1 < max_tries and self.dev is not None:
                    # Drain any stale unread IN reply before re-issuing prepare(0)
                    try:
                        self.dev.read(self.in_ep, REPLY_LEN_BLOCK, timeout=150)
                    except self._usb_core.USBError:
                        pass
                if attempt + 1 < max_tries:
                    time.sleep(0.05)
        detail = f"first={first_exc}; last={last_exc}" if str(first_exc) != str(last_exc) else str(last_exc)
        raise TransportError(f"USB exchange failed after {max_tries} attempt(s): {detail}") from last_exc


class QMPClient:
    def __init__(self, path: str | Path, timeout: float = 30.0):
        self.path = str(path)
        self.timeout = timeout
        self.sock: Optional[socket.socket] = None
        self.stream = None
        self.seq = 0

    def open(self) -> "QMPClient":
        deadline = time.monotonic() + self.timeout
        while True:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self.timeout)
            try:
                sock.connect(self.path)
                break
            except OSError:
                sock.close()
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        self.sock = sock
        self.stream = sock.makefile("rwb")
        greeting = json.loads(self.stream.readline())
        if "QMP" not in greeting:
            raise TransportError("missing QMP greeting")
        self.command("qmp_capabilities")
        return self

    def close(self) -> None:
        if self.stream is not None:
            try:
                self.stream.close()
            finally:
                self.stream = None
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    def command(self, name: str, **arguments: Any) -> Any:
        assert self.stream is not None
        self.seq += 1
        req = {"execute": name, "arguments": arguments, "id": self.seq}
        self.stream.write((json.dumps(req) + "\n").encode())
        self.stream.flush()
        while True:
            line = self.stream.readline()
            if not line:
                raise TransportError(f"QMP closed during {name}")
            rep = json.loads(line)
            if "event" in rep:
                continue
            if "error" in rep:
                raise TransportError(f"{name}: {rep['error']['desc']}")
            if rep.get("id") != self.seq:
                raise TransportError(f"unexpected QMP reply id for {name}")
            return rep["return"]


class QemuDwc3Transport(Transport):
    """QEMU mc892 DWC3 host-slot transport (for offline regression)."""

    name = "qemu-dwc3"

    def __init__(
        self,
        qmp_path: str | Path,
        out_ep: int = EP_OUT,
        in_ep: int = EP_IN,
        timeout: float = 5.0,
        qom_path: str = DWC3_QOM,
    ):
        self.qmp = QMPClient(qmp_path)
        self.out_ep = out_ep
        self.in_ep = in_ep
        self.timeout = timeout
        self.qom_path = qom_path

    @staticmethod
    def physical_ep(addr: int) -> int:
        return 2 * (addr & 0x0F) + (1 if addr & 0x80 else 0)

    def open(self) -> "QemuDwc3Transport":
        self.qmp.open()
        return self

    def close(self) -> None:
        self.qmp.close()

    def _poll(self, physical: int, deadline: float) -> Dict[str, Any]:
        prop = f"host-ep{physical}"
        while True:
            res = self.qmp.command("qom-get", path=self.qom_path, property=prop)
            if res["status"] != "pending" or time.monotonic() >= deadline:
                return res
            time.sleep(0.002)

    def _submit(self, physical: int, token: str, payload: Any) -> None:
        val = {"token": "in", "length": payload} if token == "in" else {"token": token, "data": payload.hex()}
        self.qmp.command("qom-set", path=self.qom_path, property=f"host-ep{physical}", value=val)

    def prepare(self, index: int) -> None:
        deadline = time.monotonic() + self.timeout
        self._submit(0, "setup", struct.pack("<BBHHH", 0x40, 0x00, 0x0000, index, 0))
        r0 = self._poll(0, deadline)
        if r0["status"] != "ok" or r0["actual"] != 8:
            raise TransportError(f"EP0 setup failed: {r0}")
        self._submit(1, "in", 0)
        r1 = self._poll(1, deadline)
        if r1["status"] != "ok":
            raise TransportError(f"EP0 status failed: {r1}")

    def bulk_out(self, data: bytes) -> None:
        phys = self.physical_ep(self.out_ep)
        self._submit(phys, "out", data)
        res = self._poll(phys, time.monotonic() + self.timeout)
        if res["status"] != "ok" or res["actual"] != len(data):
            raise TransportError(f"OUT ep{self.out_ep:#04x}: {res}")

    def bulk_in(self, length: int) -> bytes:
        phys = self.physical_ep(self.in_ep)
        self._submit(phys, "in", length)
        res = self._poll(phys, time.monotonic() + self.timeout)
        if res["status"] != "ok":
            raise TransportError(f"IN ep{self.in_ep:#04x}: {res}")
        data = bytes.fromhex(res["data"])
        if len(data) != res["actual"]:
            raise TransportError(f"IN ep{self.in_ep:#04x}: malformed completion")
        return data


# --------------------------------------------------------------------------- #
# Core S1 Deployer
# --------------------------------------------------------------------------- #
class S1Deployer:
    def __init__(self, transport: Transport):
        self.tx = transport
        self.counters: Dict[str, int] = {"frames_out": 0, "bytes_out": 0, "frames_in": 0, "bytes_in": 0}

    def _ex(self, frame: bytes, reply_len: int, *, write: bool = False) -> bytes:
        rep = self.tx.exchange_write(frame, reply_len) if write else self.tx.exchange(frame, reply_len)
        self.counters["frames_out"] += 1
        self.counters["bytes_out"] += len(frame)
        self.counters["frames_in"] += 1
        self.counters["bytes_in"] += len(rep)
        return rep

    # -- Read-only primitives ---------------------------------------------- #
    def unlock_gate(self) -> int:
        rep = self._ex(build_gate(0), REPLY_LEN_HALFWORD, write=False)
        gate = validate_gate_reply(rep)
        if gate != 0:
            raise ProtocolError(f"0x06 failed to clear gate: got {gate}")
        return gate

    def read16(self, addr: int) -> int:
        rep = self._ex(build_read16(addr), REPLY_LEN_HALFWORD, write=False)
        return validate_read16_reply(rep, addr)

    def read32(self, addr: int) -> int:
        if addr & 3:
            raise ValueError(f"read32 requires 4-byte alignment: {addr:#010x}")
        lo = self.read16(addr)
        hi = self.read16(addr + 2)
        return lo | (hi << 16)

    def read_block(self, addr: int) -> bytes:
        if addr & 0x3FF:
            raise ValueError(f"0x5C requires 1 KiB alignment: {addr:#010x}")
        try:
            rep = self._ex(build_block_read(addr, addr + BLOCK_DATA_LEN), REPLY_LEN_BLOCK, write=False)
        except TransportError as exc:
            raise TransportError(f"0x5C@0x{addr:08X}: {exc}") from exc
        return validate_block_reply(rep, addr)

    def read_bytes(
        self,
        addr: int,
        length: int,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> bytes:
        if length <= 0:
            return b""
        aligned = addr & ~0x3FF
        skip = addr - aligned
        span = ((skip + length + BLOCK_DATA_LEN - 1) // BLOCK_DATA_LEN) * BLOCK_DATA_LEN
        out = bytearray()
        for off in range(0, span, BLOCK_DATA_LEN):
            out += self.read_block(aligned + off)
            if progress_cb is not None:
                progress_cb(min(length, max(0, len(out) - skip)), length)
        return bytes(out[skip : skip + length])

    def evict_l1_dcache(self) -> Dict[str, Any]:
        """Read 128 KiB of read-only eep_fix via 0x5C to evict Cortex-A7 32 KiB 4-way L1 D-Cache."""
        t0 = time.monotonic()
        blocks = DCACHE_EVICT_BYTES // BLOCK_DATA_LEN
        for i in range(blocks):
            self.read_block(DCACHE_EVICT_BASE + i * BLOCK_DATA_LEN)
        return {
            "base": f"0x{DCACHE_EVICT_BASE:08X}",
            "bytes": DCACHE_EVICT_BYTES,
            "blocks": blocks,
            "seconds": round(time.monotonic() - t0, 4),
        }

    # -- Write primitives (explicit write=True only) ----------------------- #
    def write16(self, addr: int, val: int, *, verify: bool = True) -> int:
        try:
            rep = self._ex(build_write16(addr, val), REPLY_LEN_HALFWORD, write=True)
        except TransportError as exc:
            raise TransportError(f"0x9C@0x{addr:08X}=0x{val:04X}: {exc}") from exc
        validate_write16_reply(rep, addr, val)
        if verify:
            rb = self.read16(addr)
            if rb != val:
                raise ProtocolError(
                    f"0x9C read-back mismatch at {addr:#010x}: wrote {val:#06x} read {rb:#06x}"
                )
        return val

    def write_bytes_9c(self, addr: int, data: bytes) -> int:
        if (addr & 1) or (len(data) & 1):
            raise ValueError(f"0x9C write requires even addr & length: {addr:#010x} len={len(data)}")
        written = 0
        for off in range(0, len(data), 2):
            val = struct.unpack_from("<H", data, off)[0]
            self.write16(addr + off, val, verify=False)
            written += 1
        rb = self.read_bytes(addr, len(data))
        if rb != data:
            raise ProtocolError(
                f"0x5C read-back mismatch after 0x9C write at {addr:#010x}: "
                f"{sha256_bytes(rb)} != {sha256_bytes(data)}"
            )
        return written

    def block_write_rpc(self, dst: int, data: bytes, *, chunk_size: int = MAX_RPC_CHUNK) -> int:
        if chunk_size <= 0 or chunk_size > MAX_RPC_CHUNK:
            raise ValueError(f"invalid chunk_size {chunk_size}")
        chunks = 0
        for off in range(0, len(data), chunk_size):
            chunk = data[off : off + chunk_size]
            frame = build_rpc_block_write(dst + off, chunk)
            try:
                rep = self._ex(frame, REPLY_LEN_HALFWORD, write=True)
            except TransportError as exc:
                raise TransportError(
                    f"block_write_rpc chunk={chunks} dst=0x{dst + off:08X} len={len(chunk)}: {exc}"
                ) from exc
            validate_rpc_block_reply(rep, dst + off)
            chunks += 1
        return chunks

    def rpc_cmd(self, sub: int, arg8: int = 0, length: int = 0, arg32: int = 0) -> Dict[str, Any]:
        frame = build_rpc_cmd(sub, arg8=arg8, length=length, arg32=arg32)
        try:
            rep = self._ex(frame, REPLY_LEN_HALFWORD, write=True)
        except TransportError as exc:
            raise TransportError(f"0x3A:sub=0x{sub:02X}: {exc}") from exc
        return parse_rpc_status_reply(rep, sub)

    # -- High-level operations --------------------------------------------- #
    def probe(self) -> Dict[str, Any]:
        """Read-only camera identity, hook state, and slot-table verification."""
        gate = self.unlock_gate()

        ident = self.read_bytes(EEP_FIX_IDENT_VA, 0x50)
        vendor_str = ident[0x00:0x10].split(b"\x00", 1)[0].decode("ascii", errors="replace")
        model_str = ident[0x20:0x30].split(b"\x00", 1)[0].decode("ascii", errors="replace")
        prefix_str = ident[0x40:0x48].split(b"\x00", 1)[0].decode("ascii", errors="replace")

        act_a_mark = self.read16(EEP_ACT_A_MARK_VA)
        act_b_mark = self.read16(EEP_ACT_B_MARK_VA)
        region_word = self.read16(REGION_WORD_VA)

        tramp_hw = (self.read16(TRAMPOLINE_VA), self.read16(TRAMPOLINE_VA + 2))
        hook_hw = (self.read16(HOOK_SITE_VA), self.read16(HOOK_SITE_VA + 2))
        slot0_ptr = self.read32(SLOT_PTR_TABLE_VA)
        slot1_ptr = self.read32(SLOT_PTR_TABLE_VA + 4)
        slot2_ptr = self.read32(SLOT_PTR_TABLE_VA + 8)

        is_dc_s1 = (vendor_str == "Panasonic" and model_str == "DC-S1" and prefix_str == "S1___")
        trampoline_stock = (tramp_hw == TRAMPOLINE_STOCK_HW)
        hook_is_stock = (hook_hw == HOOK_STOCK_HW)
        hook_is_installed = (hook_hw == HOOK_PATCH_HW)
        slots_verified = (slot1_ptr == EXPECTED_SLOT1_VA and slot2_ptr == EXPECTED_SLOT2_VA)

        return {
            "transport": self.tx.name,
            "gate_cleared": gate == 0,
            "vendor": vendor_str,
            "model": model_str,
            "fw_prefix": prefix_str,
            "is_dc_s1_mc892": is_dc_s1,
            "eep_act_markers": [f"0x{act_a_mark:04X}", f"0x{act_b_mark:04X}"],
            "eep_act_valid": (act_a_mark == 0x1234 and act_b_mark == 0x1234),
            "region_word_0x165c26": f"0x{region_word:04X}",
            "trampoline_0x01c53c60": [f"0x{tramp_hw[0]:04X}", f"0x{tramp_hw[1]:04X}"],
            "trampoline_stock": trampoline_stock,
            "hook_0x01c52600": [f"0x{hook_hw[0]:04X}", f"0x{hook_hw[1]:04X}"],
            "hook_state": "installed" if hook_is_installed else ("stock" if hook_is_stock else "unknown"),
            "slot_ptrs": {
                "slot0": f"0x{slot0_ptr:08X}",
                "slot1": f"0x{slot1_ptr:08X}",
                "slot2": f"0x{slot2_ptr:08X}",
            },
            "slots_verified": slots_verified,
            "ready_for_install": (
                is_dc_s1 and trampoline_stock and (hook_is_stock or hook_is_installed) and slots_verified
            ),
        }

    def backup_eeprom(
        self,
        out_dir: Path,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> Dict[str, Any]:
        """Read-only 513 KiB live EEPROM backup (all 6 partitions) + SHA-256 manifest."""
        out_dir = out_dir.resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        info = self.probe()
        if not info["is_dc_s1_mc892"]:
            raise SafetyRefusal(
                f"REFUSED: target does not identify as Panasonic DC-S1 ({info['vendor']}/{info['model']})"
            )

        live_512k = self.read_bytes(EEPROM_512K_BASE, EEPROM_512K_SIZE, progress_cb=progress_cb)
        act_1k = self.read_bytes(EEPROM_ACT_BASE, EEPROM_ACT_SIZE)

        slices = {
            "eep_ow_a": live_512k[0x00000:0x20000],
            "eep_ow_b": live_512k[0x20000:0x40000],
            "eep_adj":  live_512k[0x40000:0x60000],
            "eep_fix":  live_512k[0x60000:0x80000],
            "eep_act_a": act_1k[0x000:0x200],
            "eep_act_b": act_1k[0x200:0x400],
        }

        if _non_trivial_bytes(slices["eep_adj"]) == 0:
            raise SafetyRefusal("eep_adj (0x00190000) is all 0x00/0xFF — refusing to mark backup valid!")
        if _non_trivial_bytes(slices["eep_fix"]) == 0 or b"DC-S1\x00" not in slices["eep_fix"][0x1C020:0x1C030]:
            raise SafetyRefusal("eep_fix (0x001B0000) missing DC-S1 signature — backup invalid!")
        if struct.unpack_from("<H", slices["eep_act_a"], 0x1FE)[0] != 0x1234:
            raise SafetyRefusal("eep_act_a missing 0x1234 marker at +0x1FE!")
        if struct.unpack_from("<H", slices["eep_act_b"], 0x1FE)[0] != 0x1234:
            raise SafetyRefusal("eep_act_b missing 0x1234 marker at +0x1FE!")

        files_meta: Dict[str, Any] = {}
        full_path = out_dir / "eep_live_512k.bin"
        full_path.write_bytes(live_512k)
        files_meta["eep_live_512k"] = {
            "filename": full_path.name,
            "base_addr": f"0x{EEPROM_512K_BASE:08X}",
            "size_bytes": len(live_512k),
            "non_trivial_bytes": _non_trivial_bytes(live_512k),
            "sha256": sha256_bytes(live_512k),
            "desc": "Contiguous 512 KiB live EEPROM RAM mirror (ow_a + ow_b + adj + fix)",
        }

        for name, addr, size, fname, desc in EEPROM_REGIONS:
            blob = slices[name]
            assert len(blob) == size
            p = out_dir / fname
            p.write_bytes(blob)
            files_meta[name] = {
                "filename": fname,
                "base_addr": f"0x{addr:08X}",
                "size_bytes": size,
                "non_trivial_bytes": _non_trivial_bytes(blob),
                "sha256": sha256_bytes(blob),
                "desc": desc,
            }

        manifest = {
            "schema_version": 1,
            "camera": "DC-S1 (MC892 V2.40)",
            "created_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "transport": info["transport"],
            "probe": info,
            "files": files_meta,
        }
        mpath = out_dir / MANIFEST_NAME
        mpath.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        ok, errs, _ = verify_backup_manifest(out_dir)
        if not ok:
            raise SafetyRefusal("Backup self-verification FAILED: " + "; ".join(errs))
        return {"ok": True, "out_dir": str(out_dir), "manifest_path": str(mpath), "manifest": manifest}

    def install_resident(
        self,
        backup_dir: Path,
        confirm: str,
        stage1_bin: bytes,
        stage2_bin: bytes,
        snapshot_path: Optional[Path] = None,
        v2: bool = False,
        force_v2_arena: bool = False,
    ) -> Dict[str, Any]:
        """Triple-gated volatile RAM install of hardened Stage-1 + Stage-2 (v1 or v2) + LUT_INIT."""
        if confirm != CONFIRM_TOKEN:
            raise SafetyRefusal(
                f"REFUSED: install modifies volatile camera RAM. Pass --confirm {CONFIRM_TOKEN}."
            )
        ok, errs, _ = verify_backup_manifest(backup_dir)
        if not ok:
            raise SafetyRefusal(
                "REFUSED: verified 513 KiB EEPROM backup is MANDATORY before RAM writes: "
                + "; ".join(errs)
            )
        if not (0 < len(stage1_bin) <= STAGE1_MAX_BYTES) or (len(stage1_bin) & 1):
            raise ValueError(f"stage1.bin must be even and <= {STAGE1_MAX_BYTES} B (got {len(stage1_bin)})")
        s2_limit = STAGE2_V2_MAX_BYTES if v2 else STAGE2_MAX_BYTES
        if not (0 < len(stage2_bin) <= s2_limit):
            hint = "; pass --v2 when installing Stage-2 v2" if (not v2 and len(stage2_bin) <= STAGE2_V2_MAX_BYTES) else ""
            raise ValueError(f"stage2.bin must be <= {s2_limit} B (got {len(stage2_bin)}{hint})")

        pre = self.probe()
        if not pre["ready_for_install"]:
            raise SafetyRefusal(f"REFUSED: live probe failed safety checks: {json.dumps(pre)}")

        v2_arena_verified = False
        if v2 and pre["hook_state"] == "stock" and not force_v2_arena:
            arena_len = V2_ARENA_CHECK_END - V2_ARENA_CHECK_BASE
            arena = self.read_bytes(V2_ARENA_CHECK_BASE, arena_len)
            if any(b != 0xFF for b in arena):
                first_bad = next(i for i, b in enumerate(arena) if b != 0xFF)
                raise SafetyRefusal(
                    f"REFUSED: v2 RAM arena 0x{V2_ARENA_CHECK_BASE + first_bad:08X} is not 0xFF-erased "
                    f"(got 0x{arena[first_bad]:02X})"
                )
            v2_arena_verified = True

        snap_file = (snapshot_path or (backup_dir / SNAPSHOT_NAME)).resolve()
        if not snap_file.exists():
            hook_orig = bytes(
                struct.pack("<HH", self.read16(HOOK_SITE_VA), self.read16(HOOK_SITE_VA + 2))
            )
            res_orig = self.read_bytes(RESIDENT_BASE, 0x700)
            snap_doc = {
                "schema_version": 1,
                "tool": "s1_hw_deploy",
                "created_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                "transport": pre["transport"],
                "backup_manifest": str((backup_dir / MANIFEST_NAME).resolve()),
                "regions": [
                    {
                        "name": "cold_hook_0x01c52600",
                        "addr": f"0x{HOOK_SITE_VA:08X}",
                        "length": len(hook_orig),
                        "sha256": sha256_bytes(hook_orig),
                        "data_hex": hook_orig.hex(),
                    },
                    {
                        "name": "resident_0x00e04000_0x700",
                        "addr": f"0x{RESIDENT_BASE:08X}",
                        "length": len(res_orig),
                        "sha256": sha256_bytes(res_orig),
                        "data_hex": res_orig.hex(),
                    },
                ],
            }
            snap_file.parent.mkdir(parents=True, exist_ok=True)
            snap_file.write_text(json.dumps(snap_doc, indent=2) + "\n", encoding="utf-8")

        # 1-3. If Stage-1 & cold hook are already resident and byte-identical, reuse them
        #      without burning 175 redundant 0x9C/0x5C transactions; otherwise install + evict.
        stage1_reused = False
        if pre["hook_state"] == "installed":
            if self.read_bytes(STAGE1_BASE, len(stage1_bin)) == stage1_bin:
                stage1_reused = True
        if stage1_reused:
            s1_hw = 0
            evict_info = {"skipped": True, "reason": "stage1_already_resident"}
        else:
            # 1. Write Stage-1 stub via 0x9C + 0x5C read-back verify
            s1_hw = self.write_bytes_9c(STAGE1_BASE, stage1_bin)
            # 2. Patch cold hook 0x01C52600 -> b.w 0x00E04054 (0xF5B1, 0x9528)
            self.write16(HOOK_SITE_VA, HOOK_PATCH_HW[0], verify=True)
            self.write16(HOOK_SITE_VA + 2, HOOK_PATCH_HW[1], verify=True)
            # 3. Mandatory 128 KiB read-only 0x5C sweep to evict Cortex-A7 L1 D-Cache to L2 (PoU)
            evict_info = self.evict_l1_dcache()
        # 4. Upload Stage-2 via self-contained Stage-1 block-write (0x3A sub=0x01) + SHA verify
        s2_chunks = self.block_write_rpc(STAGE2_BASE, stage2_bin)
        s2_rb = self.read_bytes(STAGE2_BASE, len(stage2_bin))
        if s2_rb != stage2_bin:
            raise ProtocolError(
                f"Stage-2 read-back mismatch: {sha256_bytes(s2_rb)} != {sha256_bytes(stage2_bin)}"
            )
        # 5. Probe GET_STATUS + run LUT_INIT
        st_pre = self.rpc_cmd(RPC_SUB_GET_STATUS)
        st_init = self.rpc_cmd(RPC_SUB_LUT_INIT)
        if st_init["rc"] != 0 or st_init["initialized"] != 1:
            raise ProtocolError(f"LUT_INIT failed: {st_init}")

        return {
            "ok": True,
            "snapshot_path": str(snap_file),
            "stage1_halfwords": s1_hw,
            "stage1_sha256": sha256_bytes(stage1_bin),
            "hook_patched": [f"0x{HOOK_PATCH_HW[0]:04X}", f"0x{HOOK_PATCH_HW[1]:04X}"],
            "dcache_evict": evict_info,
            "stage2_chunks": s2_chunks,
            "stage2_sha256": sha256_bytes(stage2_bin),
            "status_before_init": st_pre,
            "status_after_init": st_init,
            "v2": v2,
            "v2_arena_verified_ff": v2_arena_verified,
        }

    def _resolve_s1l_stage_dst(self, s1l_len: int) -> int:
        """Choose a safe .s1l staging address without ever overwriting Stage-2 v2 .text!

        Stage-2 v2 .text spans 0x00E040AC..0x00E0FFFF, which directly overlaps legacy
        S1L_STAGE_BASE (0x00E06000). Writing a v1-sized (2,984 B) .s1l to 0x00E06000
        while Stage-2 v2 is resident corrupts lut_apply_s1l() and hard-crashes the camera.
        """
        if s1l_len > S1L_MAX_BYTES:
            return S1L_V2_STAGE_BASE
        v2_magic = self.read32(V2_CTX_MAGIC_VA)
        if v2_magic == V2_MAGIC:
            v2_stage = self.read32(V2_CTX_STAGE_VA)
            if 0x00E20000 <= v2_stage <= (V2_ARENA_CHECK_END - S1L_V2_MAX_BYTES) and (v2_stage & 3) == 0:
                return v2_stage
            return S1L_V2_STAGE_BASE
        probe_word = self.read32(S1L_STAGE_BASE)
        if probe_word not in (0xFFFFFFFF, S1L1_MAGIC):
            raise SafetyRefusal(
                f"REFUSED: 0x{S1L_STAGE_BASE:08X} holds non-staging data (0x{probe_word:08X}, "
                f"likely resident Stage-2 v2 .text); refusing to overwrite live code! "
                f"Re-install updated stage2_v2.bin (which stages both v1 and v2 .s1l at "
                f"0x{S1L_V2_STAGE_BASE:08X}) or pass a dual-payload v2 .s1l (--with-ycbcr17)."
            )
        return S1L_STAGE_BASE

    def apply_lut(self, s1l_path: Path, out_mask: int = 0x7) -> Dict[str, Any]:
        raw = s1l_path.read_bytes()
        meta = verify_s1l_bytes(raw, allow_v2=True)
        stage_dst = self._resolve_s1l_stage_dst(len(raw))
        chunks = self.block_write_rpc(stage_dst, raw)
        st = self.rpc_cmd(RPC_SUB_LUT_APPLY, arg8=out_mask & 0x7, length=len(raw))
        if st["rc"] != 0:
            raise ProtocolError(f"LUT_APPLY returned rc={st['rc']}: {st}")
        return {"ok": True, "file": str(s1l_path), "stage_dst": f"0x{stage_dst:08X}", "s1l": meta, "chunks": chunks, "status": st}

    def jpg_bake(self, enable: bool) -> Dict[str, Any]:
        st = self.rpc_cmd(RPC_SUB_JPG_ENABLE, arg8=1 if enable else 0)
        if st["rc"] != 0:
            raise ProtocolError(f"JPG_ENABLE({enable}) returned rc={st['rc']}: {st}")
        return {"ok": True, "enabled": enable, "status": st}

    def layer_load(self, layer_idx: int, s1l_path: Path) -> Dict[str, Any]:
        if not (0 <= layer_idx < 3):
            raise ValueError(f"layer_idx must be 0..2 (got {layer_idx})")
        raw = s1l_path.read_bytes()
        meta = verify_s1l_bytes(raw, allow_v2=True)
        if not meta["has_ycbcr17"]:
            raise ValueError(f"{s1l_path} does not contain 17^3 Direct-YCbCr payload (--with-ycbcr17)")
        chunks = self.block_write_rpc(S1L_V2_STAGE_BASE, raw)
        st = self.rpc_cmd(RPC_SUB_LAYER_LOAD, arg8=layer_idx, length=len(raw))
        if st["rc"] != 0:
            raise ProtocolError(f"LAYER_LOAD({layer_idx}) returned rc={st['rc']}: {st}")
        return {"ok": True, "layer": layer_idx, "file": str(s1l_path), "s1l": meta, "chunks": chunks, "status": st}

    def layer_pct(self, layer_idx: int, pct: int) -> Dict[str, Any]:
        if not (0 <= layer_idx < 3):
            raise ValueError(f"layer_idx must be 0..2 (got {layer_idx})")
        if not (0 <= pct <= 100):
            raise ValueError(f"pct must be 0..100 (got {pct})")
        st = self.rpc_cmd(RPC_SUB_LAYER_PCT, arg8=layer_idx, length=pct)
        if st["rc"] != 0:
            raise ProtocolError(f"LAYER_PCT({layer_idx}, {pct}) returned rc={st['rc']}: {st}")
        return {"ok": True, "layer": layer_idx, "pct": pct, "status": st}

    def chain_commit(self, out_mask: int = 0x7) -> Dict[str, Any]:
        st = self.rpc_cmd(RPC_SUB_CHAIN_COMMIT, arg8=out_mask & 0x7)
        if st["rc"] != 0:
            raise ProtocolError(f"CHAIN_COMMIT returned rc={st['rc']}: {st}")
        return {"ok": True, "out_mask": out_mask & 0x7, "status": st}

    def rec_unlimit(self, enable: bool) -> Dict[str, Any]:
        st = self.rpc_cmd(RPC_SUB_REC_UNLIMIT, arg8=1 if enable else 0)
        if st["rc"] != 0:
            raise ProtocolError(f"REC_UNLIMIT({enable}) returned rc={st['rc']}: {st}")
        return {"ok": True, "enabled": enable, "status": st}

    def ui_enable(self, mode_arg: int) -> Dict[str, Any]:
        st = self.rpc_cmd(RPC_SUB_UI_ENABLE, arg8=mode_arg)
        if st["rc"] != 0:
            raise ProtocolError(f"UI_ENABLE({mode_arg}) returned rc={st['rc']}: {st}")
        return {"ok": True, "mode_arg": mode_arg, "status": st}

    def sd_rescan(self) -> Dict[str, Any]:
        st = self.rpc_cmd(RPC_SUB_SD_RESCAN)
        if st["rc"] < 0:
            raise ProtocolError(f"SD_RESCAN returned rc={st['rc']}: {st}")
        return {"ok": True, "catalog_count": st["rc"], "status": st}

    def vid_400m(self, enable: bool) -> Dict[str, Any]:
        st = self.rpc_cmd(RPC_SUB_VID_400M, arg8=1 if enable else 0)
        if st["rc"] != 0:
            raise ProtocolError(f"VID_400M({enable}) returned rc={st['rc']}: {st}")
        return {"ok": True, "enabled": enable, "status": st}

    def ui_diag(self) -> Dict[str, Any]:
        syms_path = Path(__file__).resolve().parents[2] / "sdk" / "runtime" / "mnt_lut_v2" / "build" / "stage2_v2.syms"
        syms: Dict[str, int] = {}
        for line in syms_path.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 4:
                syms[parts[3]] = int(parts[0], 16)
        g_v2_va = syms.get("g_v2")
        g_ui_va = syms.get("g_ui")
        if g_v2_va is None:
            raise RuntimeError(f"g_v2 symbol not found in {syms_path}")
        raw = self.read_bytes(g_v2_va, 76)
        words = struct.unpack_from("<19I", raw, 0)
        t0 = time.monotonic()
        egl0, key0 = words[7], words[8]
        time.sleep(0.5)
        raw2 = self.read_bytes(g_v2_va + 28, 8)
        egl1, key1 = struct.unpack_from("<2I", raw2, 0)
        dt = max(time.monotonic() - t0, 1e-3)

        ui_mode = self.read_bytes(g_ui_va + 34, 4)[0] if g_ui_va is not None else None
        disp_mode = self.read_bytes(0x026D1C64, 4)[0]
        gui_scr_id = self.read16(0x04973AA8)
        touch_hw = (self.read16(0x00224D6A), self.read16(0x00224D6C))
        avio_hw = (self.read16(0x004D4136), self.read16(0x004D4138))
        hb_hw = (self.read16(0x002BD8AC), self.read16(0x002BD8AE))
        rs_hw = (self.read16(0x00F708F8), self.read16(0x00F708FA))
        om_hw = (self.read16(0x005CAFD4), self.read16(0x005CAFD6))
        osd_char_hw = (self.read16(0x01032B0E), self.read16(0x01032B10))
        osd_str_hw = (self.read16(0x01032B40), self.read16(0x01032B42))
        ui_ctx = struct.unpack_from("<16I", self.read_bytes(0x026D22A8, 64), 0)
        pb1_cb = self.read32(0x04795DA4 + 20)
        touch_sw = self.read32(syms["g_touch_swallowed"]) if "g_touch_swallowed" in syms else None
        touch_raw = self.read32(syms["g_touch_last_raw"]) if "g_touch_last_raw" in syms else None
        touch_st = self.read32(syms["g_touch_last_st"]) if "g_touch_last_st" in syms else None
        hb_hooked = self.read32(syms["g_hb_hooked"]) if "g_hb_hooked" in syms else None
        hb_calls = self.read32(syms["g_hb_calls"]) if "g_hb_calls" in syms else None
        ui_dirty = self.read32(syms["g_ui_dirty"]) if "g_ui_dirty" in syms else None

        # Video 400M live diagnostics (read-only)
        sys_freq_4cb742 = self.read32(0x026D934C)
        pal_flag_2904609 = self.read_bytes(0x02904609, 4)[0]
        rec_fmt_byte = self.read_bytes(0x02903950 + 0xD2, 4)[0]
        mov_qid_cur = self.read16(0x028FF950 + 0x4914)
        clf_8f = self.read32(0x0058EB44 + (0x8F - 2) * 4)
        w3_400m_ram = {
            "0x8F": self.read32(0x026D4904 + 12),
            "0x84": self.read32(0x026D4684 + 12),
            "0x9B": self.read32(0x026D4A94 + 12),
        }
        vid_ptrs = {
            "ntsc_a": f"0x{self.read32(0x004E4A0C):08X}",
            "mixed":  f"0x{self.read32(0x004E4A10):08X}",
            "24hz":   f"0x{self.read32(0x004E4A14):08X}",
            "pal_a":  f"0x{self.read32(0x004E4A18):08X}",
            "ui_a":   f"0x{self.read32(0x004173B8):08X}",
        }
        vis_400m: Dict[str, str] = {}
        ui_a_ptr = self.read32(0x004173B8)
        if 0x00E00000 <= ui_a_ptr < 0x03000000:
            tbl_raw = self.read_bytes(ui_a_ptr, 128 * 8)
            want_q = {0x8F, 0x93, 0x96, 0x84, 0x8A, 0x8C, 0x9B, 0x9E, 0xA1}
            for i in range(128):
                q, fl = struct.unpack_from("<HH", tbl_raw, i * 8)
                if q == 0xFFFF:
                    break
                if (q & 0x7FFF) in want_q and (q & 0x8000) == 0:
                    vis_400m[f"0x{q:02X}"] = f"flags=0x{fl:04X}(vis={fl & 0xFF})"

        return {
            "ok": True,
            "g_v2_va": f"0x{g_v2_va:08X}",
            "ui_mode": ui_mode,
            "disp_mode_0x026D1C64": disp_mode,
            "gui_screen_id_0x04973AA8": f"0x{gui_scr_id:04X}",
            "egl_fps_est": round((egl1 - egl0) / dt, 1),
            "egl_delta_05s": egl1 - egl0,
            "key_delta_05s": key1 - key0,
            "hooks_hw": {
                "touch": [f"0x{touch_hw[0]:04X}", f"0x{touch_hw[1]:04X}"],
                "avio":  [f"0x{avio_hw[0]:04X}", f"0x{avio_hw[1]:04X}"],
                "hb_2bd8ac": [f"0x{hb_hw[0]:04X}", f"0x{hb_hw[1]:04X}"],
                "rs_f708f8": [f"0x{rs_hw[0]:04X}", f"0x{rs_hw[1]:04X}"],
                "om_5cafd4": [f"0x{om_hw[0]:04X}", f"0x{om_hw[1]:04X}"],
                "osd_char_1032b0e": [f"0x{osd_char_hw[0]:04X}", f"0x{osd_char_hw[1]:04X}"],
                "osd_str_1032b40":  [f"0x{osd_str_hw[0]:04X}", f"0x{osd_str_hw[1]:04X}"],
            },
            "hb_hooked": hb_hooked,
            "hb_calls": hb_calls,
            "ui_dirty": ui_dirty,
            "pb1_draw_cb": f"0x{pb1_cb:08X}",
            "ui_disp_ctx_0x026D22A8": {
                "w0_flags": f"0x{ui_ctx[0]:08X}",
                "w2_pend": f"0x{ui_ctx[2]:08X}",
                "w3_inflight": ui_ctx[3],
                "w10_gui_en": ui_ctx[10],
                "w12_dirty30": ui_ctx[12],
                "w13_mask34": f"0x{ui_ctx[13]:08X}",
            },
            "vid_diag": {
                "sys_freq_0x026D934C": sys_freq_4cb742,
                "pal_flag_0x02904609": pal_flag_2904609,
                "rec_fmt_byte": rec_fmt_byte,
                "mov_qid_cur": f"0x{mov_qid_cur:04X}",
                "clf_0x8F": f"0x{clf_8f:08X}",
                "w3_400m_ram": w3_400m_ram,
                "ptrs": vid_ptrs,
                "vis_400m": vis_400m,
            },
            "touch_swallowed": touch_sw,
            "touch_last_xy": [touch_raw & 0xFFFF, (touch_raw >> 16) & 0xFFFF] if touch_raw is not None else None,
            "touch_last_st": touch_st,
            "ui_enabled": words[4],
            "ui_hooked": words[5],
            "ui_busy": words[6],
            "egl_calls": egl1,
            "key_calls": key1,
            "last_sw": words[9],
            "last_sh": words[10],
            "last_key_pkt": [f"0x{w:08X}" for w in words[11:17]],
            "last_dial_bytes": {
                "0x3E": struct.unpack("<b", bytes([words[17] & 0xFF]))[0],
                "0x40..0x43": list(struct.unpack("<4b", struct.pack("<I", words[18]))),
            },
        }

    def jpg_diag(self) -> Dict[str, Any]:
        st = self.rpc_cmd(RPC_SUB_JPG_DIAG)
        syms_path = Path(__file__).resolve().parents[2] / "sdk" / "runtime" / "mnt_lut_v2" / "build" / "stage2_v2.syms"
        g_v2_va = None
        if syms_path.is_file():
            for line in syms_path.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) >= 4 and parts[3] == "g_v2":
                    g_v2_va = int(parts[0], 16)
                    break
        extra: Dict[str, Any] = {}
        if g_v2_va is not None:
            cdu_a_hw = (self.read16(0x0059D7FE), self.read16(0x0059D800))
            cdu_b_hw = (self.read16(0x0065E054), self.read16(0x0065E056))
            cdu_c_w = self.read32(0x014FE50C)
            manifest_path = syms_path.parent / "stage2_v2.manifest.json"
            if not manifest_path.is_file():
                raise ProtocolError("local Stage-2 manifest missing; cannot verify g_v2 layout")
            try:
                local_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                image_path = Path(local_manifest["files"]["bin"]["path"])
                image = image_path.read_bytes()
                expected_hash = local_manifest["files"]["bin"]["sha256"]
            except (OSError, KeyError, json.JSONDecodeError) as exc:
                raise ProtocolError(f"invalid local Stage-2 manifest: {exc}") from exc
            if hashlib.sha256(image).hexdigest() != expected_hash:
                raise ProtocolError("local Stage-2 binary does not match its manifest")
            if self.read_bytes(0x00E040AC, len(image)) != image:
                raise ProtocolError("resident build differs from local Stage-2; refusing g_v2 layout read")
            raw = self.read_bytes(g_v2_va, 0x180)
            hdr = struct.unpack_from("<40I", raw, 0)
            if hdr[0] != 0x32563153:
                raise ProtocolError("unexpected g_v2 layout magic")
            extra = {
                "layout_verified": True,
                "site_a_hw": [f"0x{cdu_a_hw[0]:04X}", f"0x{cdu_a_hw[1]:04X}"],
                "site_b_hw": [f"0x{cdu_b_hw[0]:04X}", f"0x{cdu_b_hw[1]:04X}"],
                "site_c_w": f"0x{cdu_c_w:08X}",
                "jpg_enabled": hdr[1],
                "cdu_hooked": hdr[2],
                "active_lut_ready": hdr[21],
                "layer_ready": list(hdr[22:25]),
                "layer_pct": list(hdr[25:28]),
                "calls_a": hdr[28],
                "calls_b": hdr[29],
                "calls_c": hdr[30],
                "jpg_baked_mem": hdr[31],
                "last_skip": hdr[32],
                "prev_size": f"{hdr[35]}x{hdr[36]}",
                "sample_before": f"0x{hdr[37]:06X}",
                "sample_after": f"0x{hdr[38]:06X}",
                "diag_wr": hdr[39],
            }
            recs = []
            for idx in range(8):
                off = 40 * 4 + idx * 28
                site, status, fmt48, cached, w, h, ys, cs, ya, ca, yva, cva = struct.unpack_from("<4B4H4I", raw, off)
                if w or h or status or site:
                    recs.append({
                        "idx": idx, "site": chr(site) if 32 <= site < 127 else site,
                        "status": status,
                        "fmt": "NV16" if (fmt48 & 1) else "NV12",
                        "mode": (fmt48 >> 1) & 7,
                        "enc_kind": (fmt48 >> 4) & 7,
                        "cached": cached, "size": f"{w}x{h}",
                        "strides": f"{ys}/{cs}",
                        "y_addr": f"0x{ya:08X}", "c_addr": f"0x{ca:08X}",
                        "y_va": f"0x{yva:08X}", "c_va": f"0x{cva:08X}",
                    })
            extra["diag"] = recs
        return {"ok": True, "jpg_baked": st["rc"], "status": st, **extra}

    def bypass(self, out_mask: int = 0x7) -> Dict[str, Any]:
        st = self.rpc_cmd(RPC_SUB_LUT_BYPASS, arg8=out_mask & 0x7)
        if st["rc"] != 0:
            raise ProtocolError(f"LUT_BYPASS returned rc={st['rc']}: {st}")
        return {"ok": True, "status": st}

    def uninstall(self, verify_v2: bool = False) -> Dict[str, Any]:
        """Cleanly shut down LUT/CDU/6K state, unhook 0x01C52600 with SMP cache sync, and verify via 0x9B."""
        self.unlock_gate()
        pre_hw0 = self.read16(HOOK_SITE_VA)
        pre_hw1 = self.read16(HOOK_SITE_VA + 2)
        if (pre_hw0, pre_hw1) == HOOK_STOCK_HW:
            return {
                "ok": True,
                "already_stock": True,
                "hook_verified_stock": [f"0x{pre_hw0:04X}", f"0x{pre_hw1:04X}"],
            }
        st = self.rpc_cmd(RPC_SUB_UNHOOK_SELF)
        if st["rc"] != 0:
            raise ProtocolError(f"UNHOOK_SELF returned rc={st['rc']}: {st}")
        hw0 = self.read16(HOOK_SITE_VA)
        hw1 = self.read16(HOOK_SITE_VA + 2)
        if (hw0, hw1) != HOOK_STOCK_HW:
            raise ProtocolError(
                f"Post-unhook verify failed at 0x{HOOK_SITE_VA:08X}: got 0x{hw0:04X} 0x{hw1:04X}"
            )
        out: Dict[str, Any] = {
            "ok": True,
            "unhook_reply": st,
            "hook_verified_stock": [f"0x{hw0:04X}", f"0x{hw1:04X}"],
        }
        if verify_v2:
            cdu_a = (self.read16(0x0059D7FE), self.read16(0x0059D800))
            cdu_b = (self.read16(0x0065E054), self.read16(0x0065E056))
            cdu_c = self.read32(0x014FE50C)
            rec_in = self.read16(0x013F9B4A)
            rec_out = self.read16(0x013F78B2)
            egl1 = (self.read16(0x00F72698), self.read16(0x00F7269A))
            egl2 = (self.read16(0x00F6B2DC), self.read16(0x00F6B2DE))
            keyf = (self.read16(0x00403C8C), self.read16(0x00403C8E))
            touchp = (self.read16(0x00224D6A), self.read16(0x00224D6C))
            om_hw = (self.read16(0x005CAFD4), self.read16(0x005CAFD6))
            hb_hw = (self.read16(0x002BD8AC), self.read16(0x002BD8AE))
            osd_char = (self.read16(0x01032B0E), self.read16(0x01032B10))
            osd_str = (self.read16(0x01032B40), self.read16(0x01032B42))
            aviop = (self.read16(0x004D4136), self.read16(0x004D4138))
            out["cdu_site_a_stock"] = (cdu_a == (0xF042, 0xFC6F))
            out["cdu_site_b_stock"] = (cdu_b == (0xF782, 0xF844))
            out["cdu_site_c_stock"] = (cdu_c == 0xFAC386F3)
            out["rec_cap_stock"] = (rec_in == 0x462C and rec_out == 0xD104)
            out["avio_plane_stock"] = (aviop == (0xF098, 0xF93A))
            out["ui_hooks_stock"] = (
                egl1 == (0xF41C, 0xDFA3) and egl2 == (0xF424, 0xD981) and
                keyf == (0xF7FF, 0xFF6F) and touchp == (0xF355, 0xFDED) and
                om_hw == (0xF08A, 0xF877) and hb_hw == (0xF2C6, 0xFE40) and
                osd_char == (0xF243, 0x0245) and osd_str == (0xF243, 0x0145)
            )
            vid_ptrs = (
                self.read32(0x004E4A0C), self.read32(0x004E4A10),
                self.read32(0x004E4A14), self.read32(0x004E4A18),
                self.read32(0x004ADB48), self.read32(0x004ADB4C),
                self.read32(0x004173B8), self.read32(0x004173BC),
                self.read32(0x0058EB44 + (0x8F - 2) * 4),
            )
            recq_hw = (
                self.read16(0x003FB0FA), self.read16(0x003FB0FC),
                self.read16(0x0041812E), self.read16(0x00418130),
                self.read16(0x0062AAF4), self.read16(0x0062AAF6),
            )
            w3_stock = (
                self.read32(0x026D4904 + 12),
                self.read32(0x026D4684 + 12),
                self.read32(0x026D4A94 + 12),
            )
            out["vid_400m_stock"] = (
                vid_ptrs == (0x00C405F8, 0x00C4066E, 0x00C4072C, 0x00C40964,
                             0x00C405F8, 0x00C40964, 0x026B1390, 0x026B1700, 0x00000372) and
                recq_hw == (0xF01B, 0xFFDD, 0xF7FE, 0xBFC3, 0xF5EC, 0xFAE0) and
                w3_stock == (3, 3, 3)
            )
            if not (out["cdu_site_a_stock"] and out["cdu_site_b_stock"] and out["cdu_site_c_stock"] and
                    out["rec_cap_stock"] and out["avio_plane_stock"] and out["ui_hooks_stock"] and
                    out["vid_400m_stock"]):
                raise ProtocolError(f"Post-unhook v2 verify failed: {out}")
        return out

    def restore_ram(self, snapshot_path: Path) -> Dict[str, Any]:
        """Emergency host-side 0x9C restore from unlock_snapshot.json (hook first, then resident)."""
        snap = json.loads(snapshot_path.read_text(encoding="utf-8"))
        regions = snap.get("regions")
        if not isinstance(regions, list) or not regions:
            raise ValueError(f"Invalid snapshot: {snapshot_path}")
        out = []
        for reg in regions:
            addr = int(reg["addr"], 16)
            data = bytes.fromhex(reg["data_hex"])
            if sha256_bytes(data) != reg["sha256"]:
                raise ProtocolError(f"Snapshot region {reg['name']} SHA-256 mismatch!")
            n_hw = self.write_bytes_9c(addr, data)
            out.append({"name": reg["name"], "addr": reg["addr"], "halfwords": n_hw})
        evict_info = self.evict_l1_dcache()
        return {"ok": True, "snapshot": str(snapshot_path), "restored": out, "dcache_evict": evict_info}


def verify_backup_manifest(backup_dir: Path) -> Tuple[bool, List[str], Optional[Dict[str, Any]]]:
    errors: List[str] = []
    mpath = backup_dir / MANIFEST_NAME
    if not mpath.is_file():
        return False, [f"Missing {mpath} — run `backup-eeprom --out-dir {backup_dir}` first"], None
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return False, [f"Invalid manifest JSON: {exc}"], None
    if manifest.get("schema_version") != 1:
        errors.append(f"Unsupported schema_version: {manifest.get('schema_version')!r}")
    files = manifest.get("files")
    if not isinstance(files, dict):
        return False, ["Manifest missing 'files' dict"], manifest
    for req in ("eep_live_512k", "eep_ow_a", "eep_ow_b", "eep_adj", "eep_fix", "eep_act_a", "eep_act_b"):
        if req not in files:
            errors.append(f"Manifest missing required entry '{req}'")
    for key, info in files.items():
        fname = info.get("filename")
        exp_sz = info.get("size_bytes")
        exp_sha = info.get("sha256")
        if not fname or not isinstance(exp_sz, int) or not isinstance(exp_sha, str):
            errors.append(f"Incomplete metadata for '{key}'")
            continue
        fpath = backup_dir / fname
        if not fpath.is_file():
            errors.append(f"Missing backup file: {fpath}")
            continue
        if fpath.stat().st_size != exp_sz:
            errors.append(f"Size mismatch for {fname}: expected {exp_sz}, got {fpath.stat().st_size}")
            continue
        got_sha = sha256_file(fpath)
        if got_sha != exp_sha:
            errors.append(f"SHA-256 mismatch for {fname}: expected {exp_sha}, got {got_sha}")
    if not errors and "eep_adj" in files:
        if _non_trivial_bytes((backup_dir / files["eep_adj"]["filename"]).read_bytes()) == 0:
            errors.append("eep_adj backup is all 0x00/0xFF")
    return (len(errors) == 0), errors, manifest


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def cmd_list(args: argparse.Namespace) -> int:
    usb_core, _ = _import_pyusb()
    be = _get_pyusb_backend()
    find_kw: Dict[str, Any] = {"find_all": True, "idVendor": VID, "idProduct": PID}
    if be is not None:
        find_kw["backend"] = be
    devs = list(usb_core.find(**find_kw) or [])
    items = []
    for d in devs:
        try:
            ser = d.serial_number
        except Exception:
            ser = None
        items.append({"vid": f"0x{d.idVendor:04X}", "pid": f"0x{d.idProduct:04X}",
                      "bus": d.bus, "address": d.address, "serial": ser})
    if args.json:
        print(json.dumps({"devices": items, "count": len(items)}, indent=2))
    elif not items:
        print("No Panasonic DC-S1 (04DA:2370) detected.")
        return 1
    else:
        for it in items:
            print(f"{it['vid']}:{it['pid']} bus={it['bus']} addr={it['address']} serial={it['serial']!r}")
    return 0 if items else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--transport", choices=("pyusb", "qemu"), default="pyusb")
    p.add_argument("--qmp", help="QEMU QMP unix socket (when --transport qemu)")
    p.add_argument("--qom", default=DWC3_QOM)
    p.add_argument("--out-ep", default=f"0x{EP_OUT:02x}")
    p.add_argument("--in-ep", default=f"0x{EP_IN:02x}")
    p.add_argument("--timeout", type=float, default=2.0)
    p.add_argument("--settle", type=float, default=0.002)
    p.add_argument("--serial", help="PyUSB camera serial selector")
    p.add_argument("--json", action="store_true", help="JSON output")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List 04DA:2370 cameras")
    sub.add_parser("probe", help="Read-only camera identity & safety check")

    bkp = sub.add_parser("backup-eeprom", help="Read-only 513 KiB live EEPROM backup (6 partitions)")
    bkp.add_argument("--out-dir", type=Path, required=True)

    inst = sub.add_parser("install", help="Triple-gated install of Stage-1/Stage-2 + LUT_INIT")
    inst.add_argument("--backup-dir", type=Path, required=True)
    inst.add_argument("--confirm", required=True, help=f"Must be {CONFIRM_TOKEN}")
    _default_build = Path(__file__).resolve().parents[2] / "sdk" / "runtime" / "mnt_lut" / "build"
    inst.add_argument("--stage1", type=Path, default=_default_build / "stage1.bin")
    inst.add_argument("--stage2", type=Path, default=None)
    inst.add_argument("--v2", action="store_true", help="Install Stage-2 v2 (JPEG 17^3 + Multi-LUT + 6K rec toggle)")
    inst.add_argument("--enable-ui", action="store_true", help="Also enable Lumix S1 Mod in-camera UI in the same USB session (requires --v2)")
    inst.add_argument("--force-v2-arena", action="store_true", help="Skip 0xFF arena check when re-installing after uninstall without reboot")
    inst.add_argument("--snapshot", type=Path, help="Optional custom unlock_snapshot.json path")

    sub.add_parser("status", help="Query resident LUT status via 0x3A sub=0x06")

    app = sub.add_parser("apply-lut", help="Upload & activate an .s1l LUT in real time (v1 or dual-payload v2)")
    app.add_argument("s1l", type=Path)
    app.add_argument("--out-mask", type=lambda s: int(s, 0), default=0x7, help="bit0=LCD, bit1=EVF, bit2=HDMI")

    jb = sub.add_parser("jpg-bake", help="Toggle Stage-2 v2 still-JPEG 17^3 CDU baking (0x3A sub=0x10)")
    jb_g = jb.add_mutually_exclusive_group(required=True)
    jb_g.add_argument("--on", action="store_true")
    jb_g.add_argument("--off", action="store_true")

    ll = sub.add_parser("layer-load", help="Load a dual-payload .s1l into multi-LUT layer 0..2 (0x3A sub=0x11)")
    ll.add_argument("--layer", type=int, choices=(0, 1, 2), required=True)
    ll.add_argument("s1l", type=Path)

    lp = sub.add_parser("layer-pct", help="Set independent strength 0..100%% for layer 0..2 (0x3A sub=0x12)")
    lp.add_argument("--layer", type=int, choices=(0, 1, 2), required=True)
    lp.add_argument("--pct", type=int, required=True)

    cc = sub.add_parser("chain-commit", help="Compose 0..2 layers into active 17^3 + 9^3 Live View (0x3A sub=0x13)")
    cc.add_argument("--out-mask", type=lambda s: int(s, 0), default=0x7)

    ru = sub.add_parser("rec-unlimit", help="Toggle Stage-2 v2 6K/4K RAM-only duration cap unlock (0x3A sub=0x15)")
    ru_g = ru.add_mutually_exclusive_group(required=True)
    ru_g.add_argument("--on", action="store_true")
    ru_g.add_argument("--off", action="store_true")

    ui = sub.add_parser("ui", help="Toggle or show in-camera OpenVG HUD & FN14 Right UI (0x3A sub=0x16)")
    ui_g = ui.add_mutually_exclusive_group(required=True)
    ui_g.add_argument("--on", action="store_true")
    ui_g.add_argument("--off", action="store_true")
    ui_g.add_argument("--show", choices=("bar", "panel", "hide"), help="Force UI overlay state immediately")

    flash_trace.register(sub)
    sub.add_parser("ui-diag", help="Read live OpenVG & key-hook diagnostic counters from RAM")

    sub.add_parser("sd-rescan", help="Scan A:\\LUT\\*.S1L and B:\\LUT\\*.S1L on SD/CFexpress into UI catalog (0x3A sub=0x17)")

    v4 = sub.add_parser("vid-400m", help="Toggle pure-RAM 400 Mb/s 4:2:2 10-bit ALL-Intra MOV modes (0x3A sub=0x18)")
    v4_g = v4.add_mutually_exclusive_group(required=True)
    v4_g.add_argument("--on", action="store_true")
    v4_g.add_argument("--off", action="store_true")

    sub.add_parser("jpg-diag", help="Query Stage-2 v2 still-JPEG baked count & CDU ring diagnostics")

    ka = sub.add_parser("keepalive", help="Read-only USB keepalive loop (Ctrl+C to stop before running commands)")
    ka.add_argument("--interval", type=float, default=20.0, help="Seconds between read-only pings (default 20s)")

    byp = sub.add_parser("bypass", help="Clean Type-0 off (restore stock preview)")
    byp.add_argument("--out-mask", type=lambda s: int(s, 0), default=0x7)

    demo = sub.add_parser("demo-triad", help="G1 visual 3-state test: off -> identity -> color -> off")
    demo.add_argument("--identity", type=Path, required=True)
    demo.add_argument("--color", type=Path, required=True)
    demo.add_argument("--out-mask", type=lambda s: int(s, 0), default=0x7)
    demo.add_argument("--pause", type=float, default=3.0, help="Seconds between states")

    un = sub.add_parser("uninstall", help="LUT_SHUTDOWN + UNHOOK_SELF + 0x9B verification")
    un.add_argument("--v2", action="store_true", help="Also verify CDU Site A/B & 6K duration bytes are stock")

    rst = sub.add_parser("restore-ram", help="Emergency host-side 0x9C restore from snapshot")
    rst.add_argument("--snapshot", type=Path, required=True)

    return p


def open_transport(args: argparse.Namespace) -> Transport:
    out_ep = int(args.out_ep, 0)
    in_ep = int(args.in_ep, 0)
    if args.transport == "qemu":
        if not args.qmp:
            raise SystemExit("--qmp is required when --transport qemu")
        return QemuDwc3Transport(args.qmp, out_ep=out_ep, in_ep=in_ep, timeout=args.timeout, qom_path=args.qom)
    return PyUSBTransport(
        out_ep=out_ep, in_ep=in_ep, timeout_ms=int(args.timeout * 1000),
        settle=args.settle, serial=args.serial,
    )


def cmd_keepalive(args: argparse.Namespace) -> int:
    """Pure read-only USB keepalive loop; opens/pings/closes each cycle so Ctrl+C leaves USB clean."""
    interval = max(2.0, float(args.interval))
    count = 0
    print(f"[keepalive] Started read-only DC-S1 USB keepalive (interval={interval:.1f}s). Press Ctrl+C to stop.", flush=True)
    try:
        while True:
            ts = dt.datetime.now().strftime("%H:%M:%S")
            try:
                with open_transport(args) as tx:
                    dep = S1Deployer(tx)
                    gate = dep.unlock_gate()
                    mark = dep.read16(EEP_ACT_A_MARK_VA)
                count += 1
                print(f"[{ts}] keepalive #{count} OK (gate={gate}, mark=0x{mark:04X})", flush=True)
            except (TransportError, ProtocolError, OSError) as exc:
                print(f"[{ts}] keepalive WARN: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\n[keepalive] Stopped cleanly.", flush=True)
        return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "list":
        return cmd_list(args)
    if args.command == "keepalive":
        return cmd_keepalive(args)
    try:
        with open_transport(args) as tx:
            dep = S1Deployer(tx)
            if args.command == "probe":
                res = dep.probe()
            elif args.command == "backup-eeprom":
                def _prog(done: int, total: int) -> None:
                    if not args.json and (done % (32 * 1024) == 0 or done == total):
                        print(f"  read {done // 1024:3d} / {total // 1024} KiB", flush=True)
                res = dep.backup_eeprom(args.out_dir, progress_cb=_prog)
            elif args.command == "install":
                if args.stage2 is None:
                    _base = Path(__file__).resolve().parents[2] / "sdk" / "runtime"
                    s2_path = (_base / "mnt_lut_v2" / "build" / "stage2_v2.bin") if args.v2 else (_base / "mnt_lut" / "build" / "stage2.bin")
                else:
                    s2_path = args.stage2
                if args.enable_ui and not args.v2:
                    raise ValueError("--enable-ui requires --v2")
                res = dep.install_resident(
                    args.backup_dir, args.confirm,
                    args.stage1.read_bytes(), s2_path.read_bytes(),
                    snapshot_path=args.snapshot, v2=args.v2,
                    force_v2_arena=args.force_v2_arena,
                )
                if args.enable_ui:
                    res["ui_enable"] = dep.ui_enable(1)
            elif args.command == "status":
                res = dep.rpc_cmd(RPC_SUB_GET_STATUS)
            elif args.command == "apply-lut":
                res = dep.apply_lut(args.s1l, out_mask=args.out_mask)
            elif args.command == "jpg-bake":
                res = dep.jpg_bake(enable=args.on)
            elif args.command == "layer-load":
                res = dep.layer_load(args.layer, args.s1l)
            elif args.command == "layer-pct":
                res = dep.layer_pct(args.layer, args.pct)
            elif args.command == "chain-commit":
                res = dep.chain_commit(out_mask=args.out_mask)
            elif args.command == "rec-unlimit":
                res = dep.rec_unlimit(enable=args.on)
            elif args.command == "ui":
                if args.off:
                    mode_arg = 0
                elif args.on:
                    mode_arg = 1
                elif args.show == "bar":
                    mode_arg = 2
                elif args.show == "panel":
                    mode_arg = 3
                else:
                    mode_arg = 4
                res = dep.ui_enable(mode_arg)
            elif args.command == "flash-trace":
                res = flash_trace.device(dep, args)
            elif args.command == "ui-diag":
                res = dep.ui_diag()
            elif args.command == "sd-rescan":
                res = dep.sd_rescan()
            elif args.command == "vid-400m":
                res = dep.vid_400m(enable=args.on)
            elif args.command == "jpg-diag":
                res = dep.jpg_diag()
            elif args.command == "bypass":
                res = dep.bypass(out_mask=args.out_mask)
            elif args.command == "demo-triad":
                steps = []
                steps.append(("bypass_start", dep.bypass(out_mask=args.out_mask)))
                if args.pause > 0:
                    time.sleep(args.pause)
                steps.append(("identity", dep.apply_lut(args.identity, out_mask=args.out_mask)))
                if args.pause > 0:
                    time.sleep(args.pause)
                steps.append(("color", dep.apply_lut(args.color, out_mask=args.out_mask)))
                if args.pause > 0:
                    time.sleep(args.pause)
                steps.append(("bypass_end", dep.bypass(out_mask=args.out_mask)))
                res = {"ok": True, "steps": [{"stage": k, "result": v} for k, v in steps]}
            elif args.command == "uninstall":
                res = dep.uninstall(verify_v2=args.v2)
            elif args.command == "restore-ram":
                res = dep.restore_ram(args.snapshot)
            else:
                raise ValueError(f"unknown command: {args.command}")
            res["counters"] = dep.counters
    except (SafetyRefusal, ProtocolError, TransportError, ValueError, OSError) as exc:
        err = {"ok": False, "command": args.command, "error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps(err, indent=2) if args.json else f"ERROR: {err['error']}", file=sys.stderr)
        return 2

    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
