"""MC892 power-controller qtests and USBCHARGE reply tests."""

import unittest

from qemu import mc892_usbcharge_sim as usb
from qemu.test_osd_sd_input import QemuBoardTestCase
from s1_battery_re import decode_reply, spi_frame, spi_reply


class USBChargeBatteryTests(unittest.TestCase):
    def test_empty_slots_use_the_firmware_no_report_sentinel(self):
        device = usb.USBCharge()
        commands = {0x1F: {"rx": 17}}
        for selector in (1, 2):
            frame = bytes((0x1F, selector, 0, 0))
            self.assertEqual(device.feed(frame[:3]), b"")
            reply = device.feed(frame[3:])
            self.assertEqual(reply, b"\x1f\xff" + bytes(15))
            self.assertFalse(decode_reply(commands, 0x1F, reply)["host_forwards"])

    def test_record_selection_copies_both_slots(self):
        first = bytearray(range(16))
        second = bytes(range(16, 32))
        device = usb.USBCharge(battery_records=(first, second))
        first[0] = 0xff
        self.assertEqual(device.feed(b"\x1f\x02\0\0\x1f\x01\0\0"),
                         b"\x1f" + second + b"\x1f" + bytes(range(16)))
        for records in ((), (second,), (second, bytes(15)), (16, second)):
            with self.subTest(records=records), self.assertRaises(ValueError):
                usb.USBCharge(battery_records=records)

    def test_rejected_selectors_preserve_stream_framing(self):
        device = usb.USBCharge()
        for opcode, bad in ((0x19, 2), (0x1E, 2), (0x1F, 0), (0x1F, 3)):
            with self.subTest(opcode=opcode, selector=bad):
                frame = bytes((opcode, bad, 0, 0))
                self.assertEqual(device.feed(frame + b"\x14\0\0\0"),
                                 b"\xfe\0\0\0\x14\0\0\0\0")
                self.assertEqual(device.pending, b"")


class BatteryBoardTests(QemuBoardTestCase):
    ssp = 0x7f043000
    cs = 0x7f081c0c

    def ssp_configure(self):
        self.write(self.ssp, 7, "w")
        self.write(self.ssp + 4, 2, "w")

    def spi_transfer(self, frame, *, select=True):
        if select:
            self.write(self.cs, 0x10000001)
        for byte in frame:
            self.write(self.ssp + 8, byte, "w")
        result = bytes(self.read(self.ssp + 8, "w") for _ in frame)
        if select:
            self.write(self.cs, 0x10000000)
        return result

    def test_all_evidenced_ssp3_registers_and_sparse_gaps(self):
        self.ssp_configure()
        registers = (0x041a, 0x041c, *range(0x0420, 0x0440, 2), 0x044c, 0x045a, 0x0488)
        for index, reg in enumerate(registers):
            self.assertEqual(self.spi_transfer(spi_frame(reg, 0x40 + index)), bytes(3))
        for index, reg in enumerate(registers):
            with self.subTest(register=hex(reg)):
                self.assertEqual(self.spi_transfer(spi_frame(reg)), b"\0\0" + bytes((0x40 + index,)))
        for reg in (0x0418, 0x041e, 0x0440, 0x0486, 0x048a, 0xfffe):
            self.spi_transfer(spi_frame(reg, 0xff))
            self.assertEqual(self.spi_transfer(spi_frame(reg)), bytes(3))

    def test_ssp3_status_rmw_incomplete_select_and_reset(self):
        self.ssp_configure()
        self.spi_transfer(spi_frame(0x0438, 0x82))
        self.spi_transfer(spi_frame(0x0438, 0x20), select=False)
        self.spi_transfer(spi_frame(0x0438, 0x20)[:2])
        status = spi_reply(self.spi_transfer(spi_frame(0x0438)))
        self.assertEqual(status, 0x82)
        self.spi_transfer(spi_frame(0x0438, status & ~0x80) + b"\x80")
        self.assertEqual(spi_reply(self.spi_transfer(spi_frame(0x0438))), 0x02)

        self.qmp("system_reset")
        self.ssp_configure()
        self.assertEqual(spi_reply(self.spi_transfer(spi_frame(0x0438))), 0)

    def test_i2c0_sleep_command_and_ack_boundaries(self):
        def start(base, address):
            self.write(base, 0xa0)
            self.write(base + 4, 0xd0)
            self.write(base + 0x0c, address)
            self.write(base + 4, 0xb0 if address & 1 else 0xf0)
            self.assertEqual(self.read(base) & 0x10, 0x10)
            return self.read(base + 4) & 1

        def send(base, byte):
            self.write(base + 0x0c, byte)
            self.write(base, 0xa0)
            self.assertEqual(self.read(base) & 0x10, 0x10)
            return self.read(base + 4) & 1

        def stop(base):
            self.write(base + 4, 0xd0)
            self.write(base + 4, 0xc0)
            self.write(base, 0xa0)
            self.assertEqual(self.read(base) & 0x10, 0)

        i2c0, i2c1 = 0x7f058000, 0x7f058100
        self.assertEqual(start(i2c0, 0x60), 0)
        self.assertEqual(send(i2c0, 0x01), 0)
        self.assertEqual(send(i2c0, 0x10), 0)
        self.assertEqual(send(i2c0, 0x10), 1)
        stop(i2c0)

        self.assertEqual(start(i2c0, 0x60), 0)
        self.assertEqual(send(i2c0, 0x01), 0)
        stop(i2c0)
        self.assertEqual(start(i2c0, 0x60), 0)
        self.assertEqual(send(i2c0, 0x10), 1)
        stop(i2c0)
        for base, addr in ((i2c0, 0x61), (i2c0, 0x62), (i2c1, 0x60)):
            with self.subTest(base=hex(base), addr=addr):
                self.assertEqual(start(base, addr), 1)
                stop(base)

    def test_battery_adc_and_keypad_conversion_ownership(self):
        adc0, adc1 = 0x7f030000, 0x7f031000
        self.qmp("qom-set", path="/machine", property="battery-adc", value=0x285)
        self.write(adc0 + 0x0c, 0x800)
        self.assertEqual(self.read(adc0 + 0x40), 0)
        self.write(adc0, 1)
        self.assertEqual(self.read(adc0 + 0x40), 0x285)
        self.assertEqual((self.read(adc0) | self.read(adc0 + 0x58)) & 1, 0)

        self.qmp("qom-set", path="/machine/mc892-sd-input", property="set_adc_sample",
                 value={"bank": 1, "ch": 20, "value": 387})
        self.write(adc1 + 0x0c, 1)
        self.write(adc1, 1)
        self.assertEqual(self.read(adc1 + 0x14), 387)
        self.assertEqual(self.read(adc0 + 0x40), 0x285)


if __name__ == "__main__":
    unittest.main()
