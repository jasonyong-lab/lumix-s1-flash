#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
S1 (MC892) 9^3 18-bit Live View LUT 离线烘焙与验收器原型
- 兼容 Python 3.9（无 PEP 604 语法）
- 硬件编码严格对齐 AVIO_ReadLUTFile (0x0056C58E) Step 23 实锤汇编
- 容器头与验收口径对照 s1/Luminol/tools/bake_s5l.py & test_lut17_qemu.py（不复制任何 S5 地址）
"""

import argparse
import json
import math
import struct
import sys
import zlib
from typing import Dict, List, Optional, Tuple

S1_SLOT_MAGIC = 0xBEEF
S1_SLOT_VER = 0x0001
S1_SLOT_BYTES = 4 + 729 * 4          # 2920 B
S1_CLAMP_MAX = 4032                  # 0x0FC0 = 63 << 6
S1_FLOAT_SCALE = float(S1_CLAMP_MAX)  # 浮点 .cube 0..1 定标上限：4032.0（非 4095.0）

S1L1_MAGIC = 0x314C3153              # "S1L1" little-endian
S1L1_HEADER_SIZE = 64
FLAG_S1_BEEF9_LV = 1 << 0            # 含 2920 B S1 18-bit 9^3 预览表
FLAG_YCBCR17_JPG = 1 << 1            # 含 17^3 8-bit Direct-YCbCr 成片表 (4913 * 4 B)
YCBCR17_BYTES = 17 ** 3 * 4
S1L1_HEADER = struct.Struct("<IHHIIIII24s12s")

DEFAULT_ROW_BASE = [0, 125, 225, 325, 405, 505, 585, 665]
DEFAULT_ROW_LEN = [125, 100, 100, 80, 100, 80, 80, 64]


class S1LutTables:
    """加载 Step 25 导出的 s1_lut_tables.json（支持离线验证与双射核验）"""

    def __init__(
        self,
        map_b74a44: List[int],
        row_base: List[int],
        row_len: List[int],
    ) -> None:
        if len(map_b74a44) != 729:
            raise ValueError("map_b74a44 必须为 729 项 u32")
        if len(row_base) != 8 or len(row_len) != 8:
            raise ValueError("row_base / row_len 必须为 8 项")
        if sum(row_len) != 729:
            raise ValueError("row_len 求和必须等于 729")

        self.map_b74a44 = map_b74a44
        self.row_base = row_base
        self.row_len = row_len
        self.dst_indices = self._build_and_verify_bijection()

    def _build_and_verify_bijection(self) -> List[int]:
        dst_list = []
        seen = set()
        for src_idx, entry in enumerate(self.map_b74a44):
            bucket = entry & 0xFFFF
            in_off = (entry >> 16) & 0xFFFF
            if bucket >= 8:
                raise ValueError(
                    "src=%d 的桶号 bucket=%d 越界 (>=8)" % (src_idx, bucket)
                )
            if in_off >= self.row_len[bucket]:
                raise ValueError(
                    "src=%d 的桶内偏移 %d 超出桶 %d 长度 %d"
                    % (src_idx, in_off, bucket, self.row_len[bucket])
                )
            dst = self.row_base[bucket] + in_off
            if dst in seen or not (0 <= dst < 729):
                raise ValueError("0x00B74A44 映射非双射: dst=%d 重复或越界" % dst)
            seen.add(dst)
            dst_list.append(dst)
        return dst_list

    @classmethod
    def from_json(cls, path: str) -> "S1LutTables":
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        # 兼容 Step 25 可能采用的键名（含 20261205 实际导出结构）
        map_raw = (
            raw.get("map_b74a44")
            or raw.get("0x00B74A44")
            or raw.get("b74a44")
            or raw.get("mapping")
        )
        if map_raw is None and isinstance(raw.get("table_0x00b74a44"), dict):
            map_raw = raw["table_0x00b74a44"].get("entries")
        if map_raw is not None:
            map_raw = [int(x, 0) if isinstance(x, str) else int(x) for x in map_raw]
        if map_raw is None:
            raise KeyError("JSON 中未找到 0x00B74A44 映射字段")
        if isinstance(map_raw[0], dict):
            map_u32 = [
                (int(item["lo16"]) & 0xFFFF) | ((int(item["hi16"]) & 0xFFFF) << 16)
                for item in map_raw
            ]
        else:
            map_u32 = [int(x) for x in map_raw]

        row_base = raw.get("row_base_2823424") or raw.get("0x02823424")
        row_len = raw.get("row_len_b74548") or raw.get("0x00B74548")
        if row_base is None and isinstance(raw.get("row_base_0x02823424"), dict):
            row_base = raw["row_base_0x02823424"].get("values")
        if row_len is None and isinstance(raw.get("row_len_0x00b74548"), dict):
            row_len = raw["row_len_0x00b74548"].get("values")
        row_base = row_base or DEFAULT_ROW_BASE
        row_len = row_len or DEFAULT_ROW_LEN
        return cls(map_u32, [int(x, 0) if isinstance(x, str) else int(x) for x in row_base],
                   [int(x, 0) if isinstance(x, str) else int(x) for x in row_len])

    @classmethod
    def synthetic_identity(cls) -> "S1LutTables":
        """仅在尚未拿到 Step 25 JSON 时用于单元自测（非真机双射表）"""
        map_u32 = []
        idx = 0
        for b in range(8):
            for off in range(DEFAULT_ROW_LEN[b]):
                map_u32.append(b | (off << 16))
                idx += 1
        assert idx == 729
        return cls(map_u32, list(DEFAULT_ROW_BASE), list(DEFAULT_ROW_LEN))


def quantize_s1_12_to_6(val_12bit: int) -> int:
    """
    严格复现 AVIO_ReadLUTFile (0x0056C720..0x0056C89C) 单通道截断与舍入:
      1) clamp to [0, 4032] (0xFC0)
      2) if (v & 0x20): v += 0x40   (lsls r2,r1,#26; bpl; add r1,#64)
      3) code6 = (v >> 6) & 0x3F
    """
    v = int(val_12bit)
    if v < 0:
        v = 0
    elif v > S1_CLAMP_MAX:
        v = S1_CLAMP_MAX
    if v & 0x20:
        v += 0x40
    return (v >> 6) & 0x3F


def pack_s1_entry(r6: int, g6: int, b6: int) -> Tuple[int, int]:
    """
    Step 23 实锤 4 B 打包公式 (0x0056C884..0x0056C8A0):
      lo16 = R6 | (B6 << 6) | ((G6 & 0x0F) << 12)
      hi16 = (G6 >> 4) & 0x03
    """
    lo16 = (r6 & 0x3F) | ((b6 & 0x3F) << 6) | ((g6 & 0x0F) << 12)
    hi16 = (g6 >> 4) & 0x03
    return lo16, hi16


def float_to_s1_12(p: float) -> int:
    """浮点 0..1 -> 12-bit 槽域：round(p * 4032.0)。

    4032 = 63 * 64 与 6-bit 码域整除，故 p = k/63 时 k*64 恰为量化边界，无累积偏置；
    4095 定标会引入 ~1.6% 的系统性高标，导致 6-bit 量化 RMSE 超界（Step 30 修正）。
    """
    v = int(round(float(p) * S1_FLOAT_SCALE))
    if v < 0:
        return 0
    if v > S1_CLAMP_MAX:
        return S1_CLAMP_MAX
    return v


def unpack_s1_entry(lo16: int, hi16: int) -> Tuple[int, int, int]:
    r6 = lo16 & 0x3F
    b6 = (lo16 >> 6) & 0x3F
    g6 = ((lo16 >> 12) & 0x0F) | ((hi16 & 0x03) << 4)
    return r6, g6, b6


def parse_cube_or_vlt(path: str):
    """解析标准 .cube（浮点 0..1）或 Panasonic .VLT（0..4095 / 0..4032 整型）。

    返回三元组 (size, rows, is_vlt)：
      - is_vlt=False: rows 为 (float, float, float)，走 4032.0 浮点定标分支
      - is_vlt=True:  rows 为 (int, int, int) 原始 12-bit 值，走 quantize_s1_12_to_6 整型直通分支
        （绝不再做 /4095 归一化后 *4032 的重定标，避免二次舍入）
    """
    size = None
    is_vlt = path.lower().endswith(".vlt")
    rows: List[Tuple[float, float, float]] = []
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = s.split()
            key = parts[0].upper()
            if key == "LUT_3D_SIZE":
                size = int(parts[1])
                continue
            if key in ("TITLE", "DOMAIN_MIN", "DOMAIN_MAX", "LUT_1D_SIZE", "LUT_3D_INPUT_RANGE"):
                continue
            if len(parts) == 3:
                try:
                    r, g, b = float(parts[0]), float(parts[1]), float(parts[2])
                except ValueError:
                    continue
                if is_vlt:
                    # .VLT 为 12-bit 整型槽域，直通给 quantize_s1_12_to_6
                    rows.append((int(round(r)), int(round(g)), int(round(b))))
                else:
                    rows.append((r, g, b))
    if size is None:
        n = round(len(rows) ** (1.0 / 3.0))
        if n ** 3 == len(rows):
            size = n
        else:
            raise ValueError("无法识别 LUT_3D_SIZE，共读入 %d 行" % len(rows))
    if len(rows) != size ** 3:
        raise ValueError("点数不匹配: 声明 %d^3=%d，实际 %d" % (size, size ** 3, len(rows)))
    return size, rows, is_vlt


def downsample_to_9cube_raw12(
    size: int,
    rows: List[Tuple[int, int, int]],
    strength: float = 1.0,
) -> List[Tuple[int, int, int]]:
    """ .VLT 整型直通分支：把 9^3 / 17^3 原始 12-bit 节点直接取到 9^3（全程整数，不归一化）

    - size == 9:  直接拷贝
    - size == 17: 取全偶坐标 (0,2,...,16)，与原厂 AVIO_ReadLUTFile 一致
    - strength < 1: 在 12-bit 槽域与恒等表 (k/8*4032 = k*504) 做整数线性混合
    """
    out: List[Tuple[int, int, int]] = []
    for ib in range(9):
        for ig in range(9):
            for ir in range(9):
                if size == 9:
                    pr, pg, pb = rows[ib * 81 + ig * 9 + ir]
                elif size == 17:
                    pr, pg, pb = rows[(ib * 2) * 289 + (ig * 2) * 17 + (ir * 2)]
                else:
                    raise ValueError(".VLT 整型直通仅支持 9^3 / 17^3，收到 %d^3" % size)
                if strength < 1.0:
                    pr = int(round(pr + (ir * 504 - pr) * strength))
                    pg = int(round(pg + (ig * 504 - pg) * strength))
                    pb = int(round(pb + (ib * 504 - pb) * strength))
                out.append((pr, pg, pb))
    return out


def sample_trilinear_rgb(
    size: int,
    grid: List[Tuple[float, float, float]],
    r: float,
    g: float,
    b: float,
) -> Tuple[float, float, float]:
    """标准 .cube 序（R 最快、G 中、B 最慢）的三线性插值，用于任意维度重采样到 9^3 / 17^3"""
    def idx(ir: int, ig: int, ib: int) -> int:
        return ib * size * size + ig * size + ir

    r = min(max(r, 0.0), 1.0) * (size - 1)
    g = min(max(g, 0.0), 1.0) * (size - 1)
    b = min(max(b, 0.0), 1.0) * (size - 1)

    r0, g0, b0 = int(math.floor(r)), int(math.floor(g)), int(math.floor(b))
    r1, g1, b1 = min(r0 + 1, size - 1), min(g0 + 1, size - 1), min(b0 + 1, size - 1)
    fr, fg, fb = r - r0, g - g0, b - b0

    out = [0.0, 0.0, 0.0]
    for db, wb in ((0, 1.0 - fb), (1, fb)):
        ib = b0 if db == 0 else b1
        for dg, wg in ((0, 1.0 - fg), (1, fg)):
            ig = g0 if dg == 0 else g1
            for dr, wr in ((0, 1.0 - fr), (1, fr)):
                ir = r0 if dr == 0 else r1
                w = wr * wg * wb
                pr, pg, pb = grid[idx(ir, ig, ib)]
                out[0] += pr * w
                out[1] += pg * w
                out[2] += pb * w
    return out[0], out[1], out[2]


def bake_ycbcr17_blob(
    size: int,
    grid_rgb: List[Tuple[float, float, float]],
    strength: float = 1.0,
) -> bytes:
    """按 JPEG 全范围 BT.601 烘焙 Direct-YCbCr，节点顺序为 Y、Cb、Cr 由快到慢。"""
    if size not in (9, 17, 33, 65) or len(grid_rgb) != size ** 3:
        raise ValueError("grid_rgb 必须包含完整的 9^3 / 17^3 / 33^3 / 65^3 RGB 表")
    if not 0.0 <= strength <= 1.0:
        raise ValueError("strength 必须在 [0, 1] 内")

    def unit(value: float) -> float:
        return min(max(value / 255.0, 0.0), 1.0)

    def code(value: float) -> int:
        return round(min(max(value, 0.0), 255.0))

    nodes = (*range(0, 256, 16), 255)
    blob = bytearray(YCBCR17_BYTES)
    input_weight = 1.0 - strength
    offset = 0
    for cr in nodes:
        for cb in nodes:
            cb_delta, cr_delta = cb - 128, cr - 128
            for y in nodes:
                r = unit(y + 1.402 * cr_delta)
                g = unit(y - 0.344136 * cb_delta - 0.714136 * cr_delta)
                b = unit(y + 1.772 * cb_delta)
                if strength != 0.0:
                    lr, lg, lb = sample_trilinear_rgb(size, grid_rgb, r, g, b)
                    r = r * input_weight + lr * strength
                    g = g * input_weight + lg * strength
                    b = b * input_weight + lb * strength

                out_y = code(255 * (0.299 * r + 0.587 * g + 0.114 * b))
                out_cb = code(128 + 255 * (-0.168736 * r - 0.331264 * g + 0.5 * b))
                out_cr = code(128 + 255 * (0.5 * r - 0.418688 * g - 0.081312 * b))
                struct.pack_into("<I", blob, offset, out_y | (out_cb << 8) | (out_cr << 16))
                offset += 4
    return bytes(blob)


def downsample_to_9cube(
    size: int,
    grid: List[Tuple[float, float, float]],
    strength: float = 1.0,
) -> List[Tuple[float, float, float]]:
    """
    生成标准 R 最快序的 9^3 浮点表：
    - size == 9: 直接拷贝
    - size == 17: 与原厂 AVIO_ReadLUTFile 一致，取全偶坐标 (0,2,...,16)
    - 其他维度 (如 33^3 / 65^3): 在 9 节点 (k/8) 上做三线性采样
    - 支持 strength in [0, 1] 与恒等表线性混合
    """
    out: List[Tuple[float, float, float]] = []
    for ib in range(9):
        fb = ib / 8.0
        for ig in range(9):
            fg = ig / 8.0
            for ir in range(9):
                fr = ir / 8.0
                if size == 9:
                    pr, pg, pb = grid[ib * 81 + ig * 9 + ir]
                elif size == 17:
                    pr, pg, pb = grid[(ib * 2) * 289 + (ig * 2) * 17 + (ir * 2)]
                else:
                    pr, pg, pb = sample_trilinear_rgb(size, grid, fr, fg, fb)
                if strength < 1.0:
                    pr = fr + (pr - fr) * strength
                    pg = fg + (pg - fg) * strength
                    pb = fb + (pb - fb) * strength
                out.append((pr, pg, pb))
    return out


def bake_s1_slot_blob(
    grid9_rgb: Optional[List[Tuple[float, float, float]]],
    tables: S1LutTables,
    raw12: Optional[List[Tuple[int, int, int]]] = None,
) -> bytes:
    """
    严格对齐 AVIO_ReadLUTFile (0x0056C58E) + 0x0056C360:
      - .VLT / .cube 源文件顺序: src_pos = 81*ib + 9*ig + ir (R 最快, G 中, B 最慢)
      - 0x00B74A44 查表索引:    tbl_idx = 81*ig + 9*ib + ir (56c380..56c396 实锤)

    两条互斥的输入分支（避免 .VLT 被 /4095 归一化后再 *4032 的二次重定标）：
      - raw12 非空: 12-bit 整型直通 → quantize_s1_12_to_6(raw)
      - 否则:      浮点 0..1 → round(p * 4032.0) → quantize_s1_12_to_6(...)
    """
    if raw12 is not None:
        if len(raw12) != 729:
            raise ValueError("raw12 必须为 729 项")
    elif grid9_rgb is None or len(grid9_rgb) != 729:
        raise ValueError("grid9_rgb 必须为 729 项")

    slots: List[Optional[Tuple[int, int]]] = [None] * 729
    for ib in range(9):
        for ig in range(9):
            for ir in range(9):
                if raw12 is not None:
                    sr, sg, sb = raw12[ib * 81 + ig * 9 + ir]
                    r6 = quantize_s1_12_to_6(sr)
                    g6 = quantize_s1_12_to_6(sg)
                    b6 = quantize_s1_12_to_6(sb)
                else:
                    pr, pg, pb = grid9_rgb[ib * 81 + ig * 9 + ir]
                    r6 = quantize_s1_12_to_6(float_to_s1_12(pr))
                    g6 = quantize_s1_12_to_6(float_to_s1_12(pg))
                    b6 = quantize_s1_12_to_6(float_to_s1_12(pb))

                dst_idx = tables.dst_indices[ig * 81 + ib * 9 + ir]
                slots[dst_idx] = pack_s1_entry(r6, g6, b6)

    buf = bytearray(S1_SLOT_BYTES)
    struct.pack_into("<HH", buf, 0, S1_SLOT_MAGIC, S1_SLOT_VER)
    for i, entry in enumerate(slots):
        assert entry is not None
        struct.pack_into("<HH", buf, 4 + i * 4, entry[0], entry[1])
    return bytes(buf)


def decode_s1_slot_blob(
    blob: bytes,
    tables: S1LutTables,
) -> List[Tuple[int, int, int]]:
    if len(blob) != S1_SLOT_BYTES:
        raise ValueError("长度错误: %d != %d" % (len(blob), S1_SLOT_BYTES))
    magic, ver = struct.unpack_from("<HH", blob, 0)
    if magic != S1_SLOT_MAGIC or ver != S1_SLOT_VER:
        raise ValueError("槽头非法: magic=0x%04X ver=0x%04X" % (magic, ver))

    out: List[Tuple[int, int, int]] = [(0, 0, 0)] * 729
    for ib in range(9):
        for ig in range(9):
            for ir in range(9):
                dst_idx = tables.dst_indices[ig * 81 + ib * 9 + ir]
                lo16, hi16 = struct.unpack_from("<HH", blob, 4 + dst_idx * 4)
                out[ib * 81 + ig * 9 + ir] = unpack_s1_entry(lo16, hi16)
    return out


def pack_s1l1_container(title: str, slot_blob: bytes, ycbcr17_blob: bytes = b"") -> bytes:
    """
    对照 Luminol S5L1 的 64 B 头封装（CRC32 覆盖 [0x40, EOF)）:
      +0x00 u32 magic ('S1L1')
      +0x04 u16 version (1)
      +0x06 u16 flags (bit0=BEEF9_LV, bit1=YCBCR17_JPG)
      +0x08 u32 crc32
      +0x0C u32 lv_offset (0x40)
      +0x10 u32 lv_size (2920)
      +0x14 u32 ycbcr_offset
      +0x18 u32 ycbcr_size
      +0x1C 24 B title (ASCII, 0-padded)
      +0x34 12 B reserved
    """
    if len(slot_blob) != S1_SLOT_BYTES:
        raise ValueError("slot_blob 必须为 2920 B")
    flags = FLAG_S1_BEEF9_LV
    y_off = 0
    y_sz = len(ycbcr17_blob)
    if y_sz > 0:
        flags |= FLAG_YCBCR17_JPG
        y_off = S1L1_HEADER_SIZE + S1_SLOT_BYTES
    payload = slot_blob + ycbcr17_blob
    crc = zlib.crc32(payload) & 0xFFFFFFFF
    title_b = title.encode("ascii", errors="ignore")[:24].ljust(24, b"\x00")
    hdr = S1L1_HEADER.pack(
        S1L1_MAGIC,
        1,
        flags,
        crc,
        S1L1_HEADER_SIZE,
        S1_SLOT_BYTES,
        y_off,
        y_sz,
        title_b,
        b"\x00" * 12,
    )
    assert len(hdr) == S1L1_HEADER_SIZE
    return hdr + payload


def verify_s1l1_container(data: bytes) -> Tuple[str, bytes]:
    if len(data) < S1L1_HEADER_SIZE + S1_SLOT_BYTES:
        raise ValueError("容器过短")
    magic, ver, flags, crc, lv_off, lv_sz, _, _, title_b, _ = S1L1_HEADER.unpack_from(data)
    if magic != S1L1_MAGIC or ver != 1:
        raise ValueError("非法 S1L1 头")
    calc_crc = zlib.crc32(data[S1L1_HEADER_SIZE:]) & 0xFFFFFFFF
    if calc_crc != crc:
        raise ValueError("CRC32 校验失败: expect=0x%08X got=0x%08X" % (crc, calc_crc))
    if not (flags & FLAG_S1_BEEF9_LV) or lv_sz != S1_SLOT_BYTES:
        raise ValueError("缺少 2920 B LiveView 表")
    return title_b.rstrip(b"\x00").decode("ascii"), data[lv_off : lv_off + lv_sz]


def unpack_s1l1_container(blob: bytes) -> Tuple[str, bytes, bytes]:
    """严格校验 v1 布局，返回 (title, slot_blob, ycbcr17_blob)，缺省成片表为 b''。"""
    title, slot_blob = verify_s1l1_container(blob)
    _, _, flags, _, lv_off, lv_sz, y_off, y_sz, _, _ = S1L1_HEADER.unpack_from(blob)
    known_flags = FLAG_S1_BEEF9_LV | FLAG_YCBCR17_JPG
    if flags & ~known_flags:
        raise ValueError("S1L1 含未知 flags")
    if lv_off != S1L1_HEADER_SIZE:
        raise ValueError("S1L1 LiveView 表偏移错误")

    lv_end = lv_off + lv_sz
    expected_y = (lv_end, YCBCR17_BYTES) if flags & FLAG_YCBCR17_JPG else (0, 0)
    if (y_off, y_sz) != expected_y:
        raise ValueError("S1L1 Direct-YCbCr 表偏移或长度错误")
    if len(blob) != lv_end + y_sz:
        raise ValueError("S1L1 容器长度错误")
    return title, slot_blob, blob[lv_end:]


# ==================== 内置验收套件（对照 Luminol test_lut17_qemu.py） ====================

def make_identity_9cube() -> List[Tuple[float, float, float]]:
    return [
        (ir / 8.0, ig / 8.0, ib / 8.0)
        for ib in range(9)
        for ig in range(9)
        for ir in range(9)
    ]


def make_teal_orange_9cube() -> List[Tuple[float, float, float]]:
    """合成 Cinema TealOrange 9^3 浮点真值，用于量化色差基准"""
    grid = []
    for ib in range(9):
        b = ib / 8.0
        for ig in range(9):
            g = ig / 8.0
            for ir in range(9):
                r = ir / 8.0
                luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
                # 暗部偏青、亮部偏橙，平滑 S 曲线
                s_luma = luma * luma * (3.0 - 2.0 * luma)
                dr = 0.14 * (s_luma - 0.35)
                dg = 0.04 * (0.5 - abs(s_luma - 0.5))
                db = -0.16 * (s_luma - 0.45)
                grid.append((
                    min(max(r + dr, 0.0), 1.0),
                    min(max(g + dg, 0.0), 1.0),
                    min(max(b + db, 0.0), 1.0),
                ))
    return grid


def run_selftest(tables: S1LutTables) -> None:
    print("=== S1 9^3 18-bit LUT 验收套件 (轴序已锁定: src=81*ib+9*ig+ir, tbl=81*ig+9*ib+ir) ===")

    # 1. 4032 边界防回卷测试
    assert quantize_s1_12_to_6(0) == 0
    assert quantize_s1_12_to_6(31) == 0
    assert quantize_s1_12_to_6(32) == 1          # bit5=1 -> +64 -> 96>>6 = 1
    assert quantize_s1_12_to_6(4031) == 63       # 0xFBF + 0x40 = 0xFFF -> 63
    assert quantize_s1_12_to_6(4032) == 63       # 0xFC0 bit5=0 -> 63 (绝不回卷到 0)
    assert quantize_s1_12_to_6(4095) == 63       # 被 clamp 到 4032 -> 63
    print("[PASS] 1. 4032(0xFC0) 截断与 bit5 舍入防溢出校验")

    # 2. 恒等 9^3 往返零误差测试（浮点 4032 定标分支 + .VLT 整型直通分支逐字节一致）
    id_grid = make_identity_9cube()
    id_blob = bake_s1_slot_blob(id_grid, tables)
    id_dec = decode_s1_slot_blob(id_blob, tables)
    max_err_id = 0
    for (r, g, b), (r6, g6, b6) in zip(id_grid, id_dec):
        er = abs(quantize_s1_12_to_6(float_to_s1_12(r)) - r6)
        eg = abs(quantize_s1_12_to_6(float_to_s1_12(g)) - g6)
        eb = abs(quantize_s1_12_to_6(float_to_s1_12(b)) - b6)
        max_err_id = max(max_err_id, er, eg, eb)
    assert max_err_id == 0
    # 恒等节点 k/8 在 4032 定标下恰为整数 k*504；整型直通分支必须产出完全相同字节
    id_raw12 = [(ir * 504, ig * 504, ib * 504)
                for ib in range(9) for ig in range(9) for ir in range(9)]
    id_blob_raw12 = bake_s1_slot_blob(None, tables, raw12=id_raw12)
    assert id_blob_raw12 == id_blob, "整型直通分支与浮点 4032 分支字节不一致"
    # 反例守卫：若误用 4095 定标，k*504 的相邻节点会落进不同 6-bit 桶
    assert abs(float_to_s1_12(1.0) - 4032) == 0 and float_to_s1_12(1.0) != 4095
    print("[PASS] 2. 恒等 9^3 编解码往返零误差 (max_err=0, len=%d B；raw12 直通与浮点 4032 路径逐字节一致)"
          % len(id_blob))

    # 3. Cinema TealOrange 100% / 50% RMSE 与 float64 真值对比（归一化到 8-bit 0..255 口径）
    to_grid = make_teal_orange_9cube()
    for pct in (100, 50):
        mixed = downsample_to_9cube(9, to_grid, strength=pct / 100.0)
        blob = bake_s1_slot_blob(mixed, tables)
        dec = decode_s1_slot_blob(blob, tables)
        sq = 0.0
        for (r, g, b), (r6, g6, b6) in zip(mixed, dec):
            for f_true, q6 in ((r, r6), (g, g6), (b, b6)):
                diff_255 = (f_true * 255.0) - (q6 * (255.0 / 63.0))
                sq += diff_255 * diff_255
        rmse_255 = math.sqrt(sq / (729 * 3))
        assert rmse_255 < 2.0, "6-bit 量化 RMSE 异常偏高: %.4f" % rmse_255
        print("[PASS] 3. TealOrange %3d%% 6-bit 量化 RMSE = %.3f / 255 (< 2.0 理论界)" % (pct, rmse_255))

    # 4. S1L1 容器封装与 CRC32 损坏负例测试
    pkg = pack_s1l1_container("TEAL_ORANGE_V1", id_blob)
    title, extracted = verify_s1l1_container(pkg)
    assert title == "TEAL_ORANGE_V1" and extracted == id_blob
    corrupted = bytearray(pkg)
    corrupted[-1] ^= 0x01
    try:
        verify_s1l1_container(bytes(corrupted))
        raise AssertionError("损坏容器未被拒绝")
    except ValueError:
        pass
    print("[PASS] 4. S1L1 容器封装、解包与 CRC32 损坏拒绝负例")

    # 5. 双射完整性（已在 S1LutTables.__init__ 断言）
    print("[PASS] 5. 729 点八分区映射双射完整性 (8 桶合计 %d 点)" % sum(tables.row_len))


def main() -> int:
    ap = argparse.ArgumentParser(description="S1 9^3 18-bit LUT 离线烘焙与验收器")
    ap.add_argument("--tables", help="Step 25 导出的 s1_lut_tables.json（缺失时仅允许 --selftest 用合成表）")
    ap.add_argument(
        "--axis-order",
        choices=("std_rgb", "swap_gb"),
        default="std_rgb",
        help="已废弃：Step 25 实锤锁定 std_rgb 语义，传 swap_gb 仅告警",
    )
    ap.add_argument("--input", help="输入 .cube 或 .VLT 文件")
    ap.add_argument("--strength", type=float, default=1.0, help="LUT 强度 0.0..1.0")
    ap.add_argument("--out-raw", help="输出 2920 B 裸槽文件")
    ap.add_argument("--out-s1l", help="输出 S1L1 容器文件")
    ap.add_argument("--with-ycbcr17", action="store_true", help="在 S1L1 中附加 17^3 Direct-YCbCr 表")
    ap.add_argument("--title", default="CUSTOM_LUT", help="S1L1 标题 (<=24 ASCII)")
    ap.add_argument("--selftest", action="store_true", help="运行 5 项内置验收测试")
    args = ap.parse_args()

    if args.axis_order != "std_rgb":
        print("WARN: --axis-order=%s 已失效；轴序固定为 src=81*ib+9*ig+ir / tbl=81*ig+9*ib+ir"
              % args.axis_order, file=sys.stderr)

    if args.tables:
        tables = S1LutTables.from_json(args.tables)
    else:
        if not args.selftest:
            print("ERROR: 正式烘焙必须通过 --tables 提供 Step 25 导出的真实 0x00B74A44 映射表", file=sys.stderr)
            return 2
        print("WARN: 未提供 --tables，使用合成顺序表仅验证打包/舍入/容器逻辑")
        tables = S1LutTables.synthetic_identity()

    if args.selftest:
        run_selftest(tables)

    if args.input:
        size, rows, is_vlt = parse_cube_or_vlt(args.input)
        if is_vlt:
            # 整型直通分支：12-bit 原始值全程不归一化
            grid9_raw12 = downsample_to_9cube_raw12(size, rows, strength=args.strength)
            blob = bake_s1_slot_blob(None, tables, raw12=grid9_raw12)
            print("输入: .VLT %d^3 整型直通 (branch=raw12, 无 /4095 重定标)" % size)
        else:
            grid9 = downsample_to_9cube(size, rows, strength=args.strength)
            blob = bake_s1_slot_blob(grid9, tables)
            print("输入: .cube %d^3 浮点 4032.0 定标 (branch=float)" % size)
        ycbcr17_blob = b""
        if args.out_s1l and args.with_ycbcr17:
            grid_rgb = rows
            if is_vlt:
                # 成片表采样使用 0..1 RGB，预览槽的整数路径保持原样。
                grid_rgb = [
                    tuple(min(max(channel, 0), S1_CLAMP_MAX) / S1_FLOAT_SCALE for channel in row)
                    for row in rows
                ]
            ycbcr17_blob = bake_ycbcr17_blob(size, grid_rgb, strength=args.strength)
        if args.out_raw:
            with open(args.out_raw, "wb") as f:
                f.write(blob)
            print("已写入裸槽: %s (%d B)" % (args.out_raw, len(blob)))
        if args.out_s1l:
            pkg = pack_s1l1_container(args.title, blob, ycbcr17_blob)
            with open(args.out_s1l, "wb") as f:
                f.write(pkg)
            print("已写入 S1L1: %s (%d B)" % (args.out_s1l, len(pkg)))

    return 0


if __name__ == "__main__":
    sys.exit(main())
