"""V2.40 input tables and state decoding, checked against the retail container."""

import struct
import unittest

from s1_input_map import (
    ADC_CHANNELS, ADC_KEYS, DRIVE_DIAL_SAMPLES, GPIO_PADS, KEY_NAMES,
    MODE_ADC, MODE_DIAL_SAMPLES, MODE_PRIMARY, NAVIGATION_LADDER, Q274_SIZE,
    RAW_KEY_MAP, SELECTOR_ADC, adc_register, cook_key_mask, decode_center_ladder,
    decode_drive_dial, decode_mode_dial, decode_navigation_ladder,
    decode_play_ladder, decode_q274, decode_rotary_step, stock_tables,
)
from s1_rtos_probe import key_sample


class InputMapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tables = stock_tables()

    def test_stock_adc_pointers(self):
        self.assertEqual(self.tables["adc_registers"],
                         [tuple(adc_register(bank, ch) for ch in channels)
                          for bank, channels in enumerate(ADC_CHANNELS)])
        self.assertEqual(sum(map(len, ADC_CHANNELS)), 23)
        self.assertEqual(adc_register(*SELECTOR_ADC), 0x7F030038)
        self.assertEqual(adc_register(0, 6), 0x7F03002C)
        self.assertEqual(adc_register(1, 26), 0x7F03102C)
        self.assertRaises(ValueError, adc_register, 1, 19)
        self.assertRaises(ValueError, adc_register, -1, 27)
        self.assertEqual(set(self.tables["gpio_pads"]), {hex(pad) for pad in GPIO_PADS})
        self.assertEqual(self.tables["gpio_pads"]["0x7f081c2c"], 0x169)
        bank, primary, secondary = MODE_ADC
        self.assertEqual((adc_register(bank, primary), adc_register(bank, secondary)),
                         (0x7F03101C, 0x7F031028))

    def test_stock_key_table_and_combination(self):
        self.assertEqual(self.tables["raw_key_map"], RAW_KEY_MAP)
        self.assertEqual(self.tables["key_names"], KEY_NAMES)
        self.assertEqual(KEY_NAMES[cook_key_mask(0x800)], "KEY_PLAY")
        self.assertEqual(KEY_NAMES[cook_key_mask(0x100)], "KEY_CENTER")
        self.assertEqual(cook_key_mask(0x2), 0x300)
        self.assertEqual(cook_key_mask(0x800 | 0x100 | 0x80), 0xE0)

    def test_play_display_and_release_boundaries(self):
        for sample, raw in ((0, 0x800), (340, 0x800), (341, 0),
                            (682, 0), (683, 0x80), (1023, 0x80)):
            with self.subTest(sample=sample):
                self.assertEqual(decode_play_ladder(sample), raw)
        for name, logical in (("play", 0x40), ("display", 0x80)):
            bank, channel, down, up = ADC_KEYS[name]
            self.assertEqual((bank, channel), (1, 26))
            self.assertEqual(cook_key_mask(decode_play_ladder(down)), logical)
            self.assertEqual(decode_play_ladder(up), 0)
        self.assertRaises(ValueError, decode_play_ladder, 1024)
        self.assertEqual(decode_play_ladder(512, pad_high=False), 0x400)
        self.assertEqual(decode_play_ladder(683, pad_high=False), 0x480)

    def test_center_and_navigation_ladders(self):
        self.assertEqual(self.tables["navigation_centers"],
                         tuple(center for center, _ in sorted(NAVIGATION_LADDER)))
        for name, logical in (("center", 0x20), ("q-menu", 0x4000), ("function-3", 0x400000)):
            _, _, down, up = ADC_KEYS[name]
            self.assertEqual(cook_key_mask(decode_center_ladder(down)), logical)
            self.assertEqual(decode_center_ladder(up), 0)
        for name, logical in (("up", 8), ("down", 1), ("left", 2)):
            _, _, down, up = ADC_KEYS[name]
            self.assertEqual(cook_key_mask(decode_navigation_ladder(down)), logical)
            self.assertEqual(decode_navigation_ladder(up, held=0x20), 0)
        self.assertEqual(decode_navigation_ladder(602, held=0x10), 0x10)

    def test_mode_dial_priority_boundaries_and_retention(self):
        self.assertEqual(self.tables["mode_centers"], tuple(center for center, _ in MODE_PRIMARY[1:]))
        codes = {"a": 17, "p": 16, "ia": 11, "c2": 26, "s": 18, "m": 13, "movie": 23, "c1": 24}
        for position, code in codes.items():
            with self.subTest(position=position):
                self.assertEqual(decode_mode_dial(*MODE_DIAL_SAMPLES[position], 255), code)
        self.assertEqual(decode_mode_dial(56, 184, 255), 17)
        self.assertEqual(decode_mode_dial(57, 184, 255), 13)
        self.assertEqual(decode_mode_dial(128, 184, 255), 16)
        self.assertEqual(decode_mode_dial(615, 0, 255), 22)
        self.assertEqual(decode_mode_dial(1023, 1023, 24), 24)
        self.assertRaises(ValueError, decode_mode_dial, -1, 184, 255)

    def test_drive_dial_defaults(self):
        self.assertEqual(self.tables["drive_center"], DRIVE_DIAL_SAMPLES["self"])
        for sample, code in ((0, 3), (56, 3), (57, 2), (100, 4), (212, 4),
                             (261, 7), (373, 7), (374, 2), (434, 0), (546, 0),
                             (616, 2), (728, 2), (1023, 2)):
            with self.subTest(sample=sample):
                self.assertEqual(decode_drive_dial(sample), code)

    def test_rotary_sign_and_reverse_flag(self):
        self.assertEqual(tuple(decode_rotary_step(p) for p in range(4)), (1, -1, -1, 1))
        self.assertEqual(tuple(decode_rotary_step(16 | p) for p in range(4)), (-1, 1, 1, -1))

    def test_selector_direction_and_gap(self):
        thresholds = self.tables["selector_threshold_rows"]
        codes = self.tables["selector_codes"]
        self.assertEqual(key_sample(thresholds, 192, 400, 0, codes), (0x800000, 3))
        self.assertEqual(key_sample(thresholds, 192, 0, 0, codes), (0x800000, 2))
        self.assertEqual(key_sample(thresholds, 400, 192, 3, codes), (0, 0))
        self.assertEqual(key_sample(thresholds, 1023, 620, 2, codes), (0x1000000, 2))

    def test_q274_field_offsets_and_length(self):
        payload = bytearray(Q274_SIZE)
        struct.pack_into("<4I", payload, 0, 0x40, 0x20, 0x8, 0x10)
        struct.pack_into("<I", payload, 0x34, 0x805)
        payload[0x3D], payload[0x30] = 0x0D, 0x41
        struct.pack_into("<bB4b", payload, 0x3E, -7, 255, 2, -3, 0, 4)
        self.assertEqual(decode_q274(payload), {
            "held": 0x40, "press": 0x20, "repeat": 0x8, "release": 0x10,
            "mode": 0x0D, "drive_nibble": 4, "selector": 5, "pad_1c2c_level": 1,
            "dial_deltas": (-7, 2, -3, 0, 4),
        })
        self.assertRaises(ValueError, decode_q274, payload[:-1])


if __name__ == "__main__":
    unittest.main()
