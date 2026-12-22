"""BIS boot transport qtests through guest-visible SSP0 and GPIO."""

from base64 import b64decode
from hashlib import sha256

from qemu.mc892_bis_image import ELF_HEADER, PROGRAM_HEADER, build_h8s_elf
from qemu.test_osd_sd_input import QemuBoardTestCase


class BISBoardTests(QemuBoardTestCase):
    ssp = 0x7f040000
    cs = 0x7f080090
    ready = 0x7f081c00

    def configure(self):
        self.write(self.ssp, 0x1c7, "w")
        self.write(self.ssp + 4, 2, "w")

    def power(self):
        self.write(0x7f080418, 0x10000001)
        self.write(0x7f080044, 0x10000001)

    def state(self):
        return self.qmp("qom-get", path="/machine/mc892-bis", property="state")

    def boot_image(self):
        return self.qmp("qom-get", path="/machine/mc892-bis", property="boot-image")

    def burst(self, values, *, cs=None):
        if cs is not None:
            self.write(cs, 0x10000000)
        for value in values:
            self.write(self.ssp + 8, value, "w")
            self.read(self.ssp + 8, "w")
        if cs is not None:
            self.write(cs, 0x10000001)

    def packet(self, opcode, parameter=0):
        for byte in bytes((opcode,)) + parameter.to_bytes(3, "little") + b"\xa0":
            self.burst((byte,), cs=self.cs)

    def preamble(self):
        # program 0x26f62e sends these from the table at 0xcdca34.
        for opcode, parameter in (
            (0xf5, 2), (0xf4, 1), (0xf0, 0x30000), (0xf2, 0x9077),
            (0xf3, 1), (0xf0, 0x30001), (0xf1, 1), (0xf2, 0x9033), (0xf2, 0x9011),
        ):
            self.packet(opcode, parameter)

    def test_boot_pins_and_three_windows_use_separate_cs_bursts(self):
        self.configure()
        initial = self.state()
        self.assertFalse(initial["ready"])
        self.assertTrue(self.read(self.ready, "b") & 0x10)
        self.write(0x7f080418, 1)
        self.write(0x7f080044, 0x10000001)
        self.assertTrue(self.read(self.ready, "w") & 0x10)
        self.power()
        self.assertFalse(self.read(self.ready) & 0x10)
        # The other SSP0 chip select and clocks with both CS lines idle
        # cannot put bytes into the BIS boot command parser.
        self.burst((0x24, 0x40), cs=0x7f080094)
        self.burst((0xf5, 0x02, 0, 0, 0xa0))
        self.preamble()
        windows = []
        for n, (address, mode) in enumerate(((0x200, 0x21), (0xffd000, 0x23), (0xffe000, 0x22)), 1):
            payload = bytes(range(n * 4))
            windows.append((address, payload))
            self.packet(0xe3, address)
            self.packet(0xe4, len(payload))
            self.packet(0xe1, mode << 8 | 0x11)
            for start in range(0, len(payload), 4):
                self.burst(payload[start:start + 4], cs=self.cs)
            self.packet(0x66)
            self.packet(0x67)
            self.assertEqual(self.state()["windows"][n - 1], {
                "address": address, "declared": len(payload), "received": len(payload),
                "sha256": sha256(payload).hexdigest(),
            })
        self.packet(0xe5, 0x200)
        self.assertFalse(self.state()["launch-accepted"])
        with self.assertRaisesRegex(ValueError, "accepted E2 launch"):
            self.boot_image()
        self.packet(0xe2)
        self.assertTrue(self.state()["launch-accepted"])
        self.assertFalse(self.state()["rejected"])
        image = self.boot_image()
        self.assertEqual(image["entry"], 0x200)
        self.assertEqual([(window["address"], b64decode(window["data"], validate=True))
                          for window in image["windows"]], windows)
        elf = build_h8s_elf(image)
        ident, kind, machine, version, entry, table, *_ = ELF_HEADER.unpack_from(elf)
        self.assertEqual((ident[:7], kind, machine, version, entry),
                         (b"\x7fELF\x01\x02\x01", 2, 46, 1, 0x200))
        for i, (address, payload) in enumerate(windows):
            kind, offset, va, pa, length, size, _, _ = PROGRAM_HEADER.unpack_from(
                elf, table + i * PROGRAM_HEADER.size)
            self.assertEqual((kind, va, pa, length, size),
                             (1, address, address, len(payload), len(payload)))
            self.assertEqual(elf[offset:offset + length], payload)
        self.qmp("system_reset")
        self.assertEqual(self.state(), initial)
        with self.assertRaisesRegex(ValueError, "accepted E2 launch"):
            self.boot_image()

    def test_rejects_bad_address_length_and_cs_burst(self):
        for case in ("address", "length", "burst"):
            with self.subTest(case=case):
                self.configure()
                self.power()
                self.preamble()
                self.packet(0xe3, 0xffd000 if case == "address" else 0x200)
                if case != "address":
                    self.packet(0xe4, 0x10000 if case == "length" else 8)
                if case == "burst":
                    self.packet(0xe1, 0x2111)
                    self.burst(bytes(3), cs=self.cs)
                self.assertTrue(self.state()["rejected"])
                self.assertFalse(self.state()["launch-accepted"])
                self.assertEqual(self.state()["windows"][0]["received"], 0)
                self.write(0x7f080418, 0x10000000)
                self.assertFalse(self.state()["rejected"])
                self.assertTrue(self.read(self.ready, "w") & 0x10)
