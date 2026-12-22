"""Byte-level SPI peer for the two digital BIS gyro axes.

The command and register layouts follow Epson XV7001BB_AE_Ver.1.01. This
models the addressed configuration, status, temperature and rate transfers
used by the H8 firmware. A caller supplies samples and owns bus timing.
"""

from dataclasses import dataclass, field


# Reset value and mask of the defined configuration fields.
_SETTINGS = {
    0x01: (0x21, 0x72),
    0x02: (0x06, 0x3F),
    0x03: (0x00, 0x07),
    0x0B: (0x01, 0x04),
    0x1C: (0x4B, 0x6C),
}


@dataclass
class GyroAxis:
    """Supply a signed 24-bit angular rate and optional signed temperature code."""

    rate: int = 0
    temperature: int | None = None
    registers: dict[int, int] = field(
        default_factory=lambda: {address: value for address, (value, _) in _SETTINGS.items()},
        init=False,
    )

    def read(self, address: int) -> bytes:
        if address == 0x04:
            # ProcOK reports temperature data availability independently of angular rate.
            return bytes((0x04 if self.temperature is None else 0x0C,))
        if address == 0x08 and self.temperature is not None:
            width = {0: 8, 1: 10, 2: 12}.get(self.registers[0x1C] >> 5 & 3)
            if width is not None:
                size = (width + 7) // 8
                code = self.temperature & ((1 << width) - 1)
                return (code << (size * 8 - width)).to_bytes(size, "big")
        if address == 0x0A:
            rate = self.rate.to_bytes(3, "big", signed=True)
            return rate if self.registers[0x0B] & 4 else rate[:2]
        if address in self.registers:
            return bytes((self.registers[address],))
        return b""

    def write(self, address: int, value: int) -> None:
        if address in _SETTINGS:
            default, mask = _SETTINGS[address]
            self.registers[address] = (default & ~mask) | (value & mask)


class EpsonGyroSPI:
    """Two-axis 4-wire SPI. A returned None is an undriven MISO byte."""

    def __init__(self, first: GyroAxis | None, second: GyroAxis | None):
        self.axes = (first, second)
        self._selected = False
        self._index = 0
        self._targets: tuple[GyroAxis | None, ...] = ()
        self._address = 0
        self._write = False
        self._reply: tuple[int | None, ...] = ()

    def select(self, active: bool) -> None:
        if self._selected == active:
            return
        self._selected = active
        self._index = 0
        self._targets = ()
        self._reply = ()

    def transfer(self, value: int) -> int | None:
        if not 0 <= value <= 0xFF:
            raise ValueError("SPI transfer requires a byte")
        if not self._selected:
            return None

        index = self._index
        self._index += 1
        if index == 0:
            slave = (value >> 5) & 3
            self._address = value & 0x1F
            self._write = (value & 0x80) == 0
            if self._write:
                self._targets = self.axes if slave == 0 else self.axes[slave - 1:slave]
            else:
                self._reply = self._read(slave)
            return None
        if self._write and index == 1:
            for axis in self._targets:
                if axis is not None:
                    axis.write(self._address, value)
        if index <= len(self._reply):
            return self._reply[index - 1]
        return None

    def _read(self, slave: int) -> tuple[int | None, ...]:
        if slave:
            axis = self.axes[slave - 1] if slave <= len(self.axes) else None
            return tuple(axis.read(self._address)) if axis is not None else ()
        if self._address != 0x0A:
            return ()
        rates = [axis.read(self._address) if axis is not None else None for axis in self.axes]
        size = next((len(rate) for rate in rates if rate is not None), 0)
        if size == 0:
            return ()
        if any(rate is not None and len(rate) != size for rate in rates):
            raise ValueError("global gyro reads require a shared angular rate format")
        return tuple(
            value for rate in rates
            for value in (rate if rate is not None else (None,) * size)
        )
