"""Regression tests for S1Deployer.apply_lut() safe staging address selection.

Prevents the DC-S1 Stage-2 v2 self-overwrite crash where a v1-sized (2,984 B)
.s1l file was uploaded to legacy S1L_STAGE_BASE (0x00E06000), overwriting
stage2_v2.bin .text (lut_apply_s1l / push_liveview_beef9) and hard-crashing
the camera on 0x3A sub=0x03.
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

TOOLS_USB = Path(__file__).resolve().parents[1]
if str(TOOLS_USB) not in sys.path:
    sys.path.insert(0, str(TOOLS_USB))

import s1_hw_deploy as dep_mod  # noqa: E402


def _make_valid_v1_s1l() -> bytes:
    lv = struct.pack("<HH", dep_mod.LV_MAGIC, dep_mod.LV_VERSION) + bytes(dep_mod.S1L1_LV_BYTES - 4)
    crc = zlib.crc32(lv) & 0xFFFFFFFF
    hdr = struct.pack(
        "<IHHIIIIII32s",
        dep_mod.S1L1_MAGIC,
        1,
        dep_mod.S1L1_FLAG_BEEF9_LV,
        crc,
        dep_mod.S1L1_HDR_BYTES,
        dep_mod.S1L1_LV_BYTES,
        0,
        0,
        0,
        b"TEST_V1_LUT".ljust(32, b"\x00"),
    )
    assert len(hdr) == dep_mod.S1L1_HDR_BYTES
    return hdr + lv


class _FakeDeployer(dep_mod.S1Deployer):
    def __init__(self, words: Dict[int, int]):
        super().__init__(dep_mod.Transport())
        self.words = dict(words)
        self.writes: List[Tuple[int, int]] = []
        self.rpcs: List[Tuple[int, int, int]] = []

    def read32(self, addr: int) -> int:
        return self.words.get(addr, 0xFFFFFFFF)

    def block_write_rpc(self, dst_addr: int, data: bytes) -> int:
        self.writes.append((dst_addr, len(data)))
        return (len(data) + dep_mod.MAX_RPC_CHUNK - 1) // dep_mod.MAX_RPC_CHUNK

    def rpc_cmd(self, sub: int, arg8: int = 0, length: int = 0, arg32: int = 0) -> Dict[str, Any]:
        self.rpcs.append((sub, arg8, length))
        return {"rc": 0, "active_slot": 1, "initialized": 1, "apply_ok": 1}


def test_apply_v1_s1l_with_stage2_v2_uses_v2_stage_base(tmp_path: Path):
    s1l = tmp_path / "tealorange_v1.s1l"
    s1l.write_bytes(_make_valid_v1_s1l())

    dep = _FakeDeployer(
        {
            dep_mod.V2_CTX_MAGIC_VA: dep_mod.V2_MAGIC,
            dep_mod.V2_CTX_STAGE_VA: dep_mod.S1L_V2_STAGE_BASE,
            dep_mod.S1L_STAGE_BASE: 0xE92D4FF0,  # live Stage-2 v2 .text
        }
    )
    res = dep.apply_lut(s1l)
    assert res["ok"] is True
    assert res["stage_dst"] == f"0x{dep_mod.S1L_V2_STAGE_BASE:08X}"
    assert dep.writes == [(dep_mod.S1L_V2_STAGE_BASE, dep_mod.S1L_MAX_BYTES)]
    assert dep.rpcs == [(dep_mod.RPC_SUB_LUT_APPLY, 0x7, dep_mod.S1L_MAX_BYTES)]


def test_apply_v1_s1l_refuses_to_overwrite_legacy_stage2_v2_text(tmp_path: Path):
    s1l = tmp_path / "tealorange_v1.s1l"
    s1l.write_bytes(_make_valid_v1_s1l())

    dep = _FakeDeployer(
        {
            dep_mod.V2_CTX_MAGIC_VA: 0x00000000,  # legacy Stage-2 v2 without reserved[0]
            dep_mod.S1L_STAGE_BASE: 0xB5F04604,   # ARM Thumb code in 0x00E06000!
        }
    )
    with pytest.raises(dep_mod.SafetyRefusal, match="0x00E06000"):
        dep.apply_lut(s1l)
    assert dep.writes == []
    assert dep.rpcs == []


def test_apply_v1_s1l_with_stage2_v1_keeps_legacy_stage_base(tmp_path: Path):
    s1l = tmp_path / "tealorange_v1.s1l"
    s1l.write_bytes(_make_valid_v1_s1l())

    for probe_val in (0xFFFFFFFF, dep_mod.S1L1_MAGIC):
        dep = _FakeDeployer(
            {
                dep_mod.V2_CTX_MAGIC_VA: 0x00000000,
                dep_mod.S1L_STAGE_BASE: probe_val,
            }
        )
        res = dep.apply_lut(s1l)
        assert res["ok"] is True
        assert res["stage_dst"] == f"0x{dep_mod.S1L_STAGE_BASE:08X}"
        assert dep.writes == [(dep_mod.S1L_STAGE_BASE, dep_mod.S1L_MAX_BYTES)]
