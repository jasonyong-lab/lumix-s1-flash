"""Deterministic VIN timing and register checks against the MC892 QEMU board."""

import subprocess
import unittest

from qemu.test_osd_sd_input import QemuBoardTestCase


class VinFieldTests(QemuBoardTestCase):
    ARM = 0x7B193448
    CONFIG = 0x7B197020
    FIELD_END = 0x7B19B008
    ICFGR12 = 0x70001C30
    ITARGETSR48 = 0x700018C0
    ISENABLER6 = 0x70001118
    ISPENDR6 = 0x70001218
    ICPENDR6 = 0x70001298
    HALF = 16_666_666

    def pending(self):
        return self.read(self.ISPENDR6) & 3

    def step(self, ns):
        self.qt(f"clock_step {ns}")

    def setup_gic(self):
        self.write(self.ITARGETSR48, 0x0101, "w")
        self.write(self.ICFGR12, 0xAA, "b")
        self.write(self.ISENABLER6, 3)

    def test_30hz_edges_require_both_writes_and_stop_on_disarm(self):
        self.setup_gic()
        self.step(4 * self.HALF)
        self.assertEqual(self.pending(), 0)
        self.write(self.ARM, 1, "b")
        self.step(4 * self.HALF)
        self.assertEqual(self.pending(), 0)
        self.write(self.CONFIG, 0x01050107)
        self.step(2 * self.HALF - 1)
        self.assertEqual(self.pending(), 0)
        self.step(1)
        self.assertEqual(self.pending(), 1)
        self.write(self.ICPENDR6, 1)
        self.step(self.HALF - 1)
        self.assertEqual(self.pending(), 0)
        self.step(1)
        self.assertEqual(self.pending(), 2)
        self.write(self.ICPENDR6, 2)
        self.step(self.HALF)
        self.assertEqual(self.pending(), 2)
        self.assertEqual(self.read(self.FIELD_END), 0)
        self.write(self.ICPENDR6, 2)
        self.step(2 * self.HALF)
        self.assertEqual(self.pending(), 1)
        self.write(self.ARM, 0)
        self.write(self.ICPENDR6, 3)
        self.step(4 * self.HALF)
        self.assertEqual(self.pending(), 0)
        self.write(self.ARM, 1)
        self.step(2 * self.HALF)
        self.assertEqual(self.pending(), 1)

    def test_registers_and_reset(self):
        control = (0x7B193400, 0x7B193404, 0x7B193408, 0x7B193410,
                   0x7B193430, 0x7B19343C, 0x7B193444)
        setup = (0x7B196800, 0x7B196914, 0x7B196950, 0x7B196968,
                 0x7B1969A4, 0x7B1969C0, 0x7B196C88)
        status = (0x7B1976AC, 0x7B1977FC, 0x7B197800, 0x7B19794C,
                  0x7B197950, 0x7B197954, self.FIELD_END)
        for address in status:
            self.assertEqual(self.read(address), 0)
        for offset, address in enumerate(control + setup):
            self.write(address, 0xA1B20000 + offset)
            self.assertEqual(self.read(address), 0xA1B20000 + offset)
            self.assertEqual(self.read(address + 2, "w"), 0xA1B2)
        self.write(self.FIELD_END, 0x12345678)
        self.assertEqual(self.read(self.FIELD_END), 0x12345678)
        outside = (0x7B19344C, 0x7B196C8C, 0x7B197024, 0x7B19B00C)
        for address in outside:
            self.write(address, 0xA55A5AA5)

        self.write(self.CONFIG, 0x01050107)
        self.setup_gic()
        self.step(4 * self.HALF)
        self.assertEqual(self.pending(), 0)
        self.write(self.ARM, 1)
        self.step(self.HALF)
        self.qmp("system_reset")
        for address in control + setup + status + (self.CONFIG, self.ARM):
            self.assertEqual(self.read(address), 0)
        for address in outside:
            self.assertEqual(self.read(address), 0xA55A5AA5)

        self.setup_gic()
        self.write(self.ARM, 1)
        self.step(4 * self.HALF)
        self.assertEqual(self.pending(), 0)

    def test_default_properties_and_rate_validation(self):
        for prop, value in (("vin", True), ("vin-hz", 30)):
            self.assertEqual(self.qmp("qom-get", path="/machine", property=prop), value)
        bad = subprocess.run([self.qemu, "-M", "mc892,vin-hz=0", "-nodefaults",
                              "-display", "none"], capture_output=True, text=True, timeout=5)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("vin-hz must be 30 or 60", bad.stderr)


if __name__ == "__main__":
    unittest.main()
