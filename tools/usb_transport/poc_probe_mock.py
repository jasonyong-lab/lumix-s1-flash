"""In-process device model for the s1_glue.c zero-data PTP bridge."""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .lut_wire import LUT_WIRE_MAGIC, PTP_OP_DIAG_MEM, PTP_OP_LUT_STATUS, PTP_OP_LUT_STREAM
from .ptp_transport import MockPTPDeviceBackend, PTPContainer, PTP_RC_INVALID_PARAMETER

_STATE_LAYOUT = struct.Struct("<6I8H")
_LUT_LAYOUT = struct.Struct("<729I")
_PEEK_LAYOUT = struct.Struct("<4I")

# Fixed firmware allowlist windows. The mock supplies zero-filled contents.
_FIXED_RANGES = (
    (0x02C28000, 0x8000), (0x0562DCE0, 0x320), (0x7C18A000, 0x2000),
    (0x00E02000, 16), (0x01CB0000, 16),
)


@dataclass
class _GlueState:
    magic: int = LUT_WIRE_MAGIC
    poc_mode: int = 0
    upload_hits: int = 0
    last_slot_mode: int = 0
    last_total_words: int = 0
    last_orig_word0: int = 0
    last_bank_counts: tuple[int, ...] = (0,) * 8

    def encode(self) -> bytes:
        return _STATE_LAYOUT.pack(
            self.magic, self.poc_mode, self.upload_hits, self.last_slot_mode,
            self.last_total_words, self.last_orig_word0, *self.last_bank_counts,
        )


class MockZeroDataProbeBackend(MockPTPDeviceBackend):
    """Use the glue's response-only operations on a simulated address layout."""

    STATE_ADDR = 0x10000000
    CAPTURED_ADDR = 0x10001000
    SHADOW_ADDR = 0x10002000
    CUSTOM_ADDR = 0x10003000

    def __init__(self, **kwargs):
        super().__init__(diag_size=0, **kwargs)
        self.g_state = _GlueState()
        self.g_captured_orig_words = [0] * 729
        self.g_shadow_out_words = [0] * 729
        self.g_custom_lut_words = [0] * 729

    def _handle_operation(self, command: PTPContainer) -> None:
        params = command.params
        result = None
        if command.code == PTP_OP_LUT_STATUS:
            if not params:
                result = (
                    self.g_state.magic, self.g_state.upload_hits, self.g_state.poc_mode,
                    self.STATE_ADDR, self.CAPTURED_ADDR,
                )
        elif command.code == PTP_OP_LUT_STREAM:
            if len(params) == 1 and params[0] <= 4:
                self.g_state.poc_mode = params[0]
                result = (self.g_state.poc_mode, self.g_state.upload_hits)
            elif len(params) == 3 and params[0] == 0x100 and params[1] < 729:
                _, index, word = params
                self.g_custom_lut_words[index] = word
                result = (index, self.g_custom_lut_words[index])
        elif command.code == PTP_OP_DIAG_MEM:
            if len(params) == 3 and params[1] == 0:
                result = self._read_words(params[0])
        else:
            super()._handle_operation(command)
            return

        if result is None:
            self._reply(command, PTP_RC_INVALID_PARAMETER)
        else:
            self._reply(command, params=result)

    def _read_words(self, address: int) -> tuple[int, ...] | None:
        if address % 4:
            return None
        end = address + _PEEK_LAYOUT.size
        if self.STATE_ADDR <= address and end <= self.STATE_ADDR + _STATE_LAYOUT.size:
            return _PEEK_LAYOUT.unpack_from(self.g_state.encode(), address - self.STATE_ADDR)
        for base, words in (
            (self.CAPTURED_ADDR, self.g_captured_orig_words),
            (self.SHADOW_ADDR, self.g_shadow_out_words),
            (self.CUSTOM_ADDR, self.g_custom_lut_words),
        ):
            if base <= address and end <= base + _LUT_LAYOUT.size:
                index = (address - base) // 4
                return tuple(words[index:index + 4])
        if any(base <= address and end <= base + size for base, size in _FIXED_RANGES):
            return (0, 0, 0, 0)
        return None
