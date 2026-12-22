"""Synthetic codec controls and stock MC892 V2.40 disassembly checks."""

import json
import struct
import subprocess
import sys
import unittest
from pathlib import Path

import s1_battery_re as battery


ROOT = Path(__file__).resolve().parents[2]


class CodecTests(unittest.TestCase):
    lengths = {0: {"tx": 4, "rx": 10}, 0x0C: {"tx": 4, "rx": 7},
               0x14: {"tx": 4, "rx": 5}, 0x15: {"tx": 4, "rx": 3},
               0x17: {"tx": 4, "rx": 2}, 0x1F: {"tx": 4, "rx": 17},
               0x23: {"tx": 8, "rx": 1}}

    def test_lookup_honors_pointer_table_and_complete_text(self):
        text = "This battery cannot\nbe used"
        data = text.encode("utf-16le") + b"\x00\x00"
        data += (text + " here").encode("utf-16le") + b"\x00\x00"
        base = 0x0F000000
        matches = battery.find_text(data, [base + 1, base + 54, base, base + len(data)],
                                    1, battery.WARNING, base=base)
        self.assertEqual(matches, [{"index": 2, "language_id": 1, "pointer": base,
                                   "text_offset": 0, "text": text}])

    def test_request_codec_short_and_long(self):
        short = battery.encode_request(self.lengths, 0x0C)
        self.assertEqual(short, bytes.fromhex("0c 00 00 00"))
        self.assertEqual(battery.parse_request(self.lengths, short), (0x0C, bytes(3)))
        payload = bytes(range(1, 8))
        long = battery.encode_request(self.lengths, 0x23, payload)
        self.assertEqual(long, b"\x23" + payload)
        self.assertEqual(battery.parse_request(self.lengths, long), (0x23, payload))

    def test_request_errors(self):
        for frame in (b"", b"\x23" + bytes(3), b"\x24" + bytes(3), b"\x00" + bytes(4)):
            with self.subTest(frame=frame), self.assertRaises(ValueError):
                battery.parse_request(self.lengths, frame)
        with self.assertRaises(ValueError):
            battery.encode_request(self.lengths, 0x00, b"\0")

    def test_adc_codec_byte_order_scaling_and_saturation(self):
        frame = b"\0" + struct.pack(">4H", 1800, 999, 65535, 65535) + b"\x51"
        decoded = battery.decode_reply(self.lengths, 0, frame)
        self.assertEqual(decoded["samples"], [1800, 999, 65535, 65535])
        self.assertEqual(decoded["scaled"], [990, 269, 1023, 1023])
        self.assertEqual((decoded["selector"], decoded["status"]), (1, 0x51))

    def test_status_decoders_keep_distinct_byte_orders(self):
        cases = (
            (0x0C, "0c 12 34 56 a0 bc df", "status_words", [0x15456, 0xABCDF]),
            (0x14, "14 01 23 45 67", "status_word", 0x01234567),
            (0x15, "15 12 34", "status_word", 0x3412),
            (0x17, "17 02", "status_byte", 2),
        )
        for opcode, frame, key, expected in cases:
            with self.subTest(opcode=opcode):
                self.assertEqual(battery.decode_reply(self.lengths, opcode, bytes.fromhex(frame))[key],
                                 expected)

    def test_1f_forward_and_error_frame(self):
        for prefix, expected in ((0, True), (0xFF, False)):
            frame = bytes((0x1F, prefix)) + bytes(15)
            self.assertIs(battery.decode_reply(self.lengths, 0x1F, frame)["host_forwards"], expected)
        self.assertEqual(battery.decode_reply(self.lengths, 0x17, b"\xfe\0\0\0"),
                         {"opcode": 0x17, "error": True})
        for frame in (b"", b"\xfe\0", b"\x15\0", b"\x17\0\0"):
            with self.subTest(frame=frame), self.assertRaises(ValueError):
                battery.decode_reply(self.lengths, 0x17, frame)

    def test_spi_codec(self):
        self.assertEqual(battery.spi_frame(0x424), bytes.fromhex("04 25 ff"))
        self.assertEqual(battery.spi_frame(0x424, 0x80), bytes.fromhex("04 24 80"))
        self.assertEqual(battery.spi_reply(bytes.fromhex("ff ff 80")), 0x80)
        for reg in (0x425, -2, 0x10000):
            with self.subTest(reg=reg), self.assertRaises(ValueError):
                battery.spi_frame(reg)
        with self.assertRaises(ValueError):
            battery.spi_reply(b"\0\0")

    def test_capstone_supports_a32_and_thumb(self):
        with battery.Disassembler() as dis:
            arm = battery.instruction(dis, bytes.fromhex("1e ff 2f e1"), 0x4000, 0x4000,
                                      thumb=False)
            thumb = battery.instruction(dis, bytes.fromhex("70 47"), 0x8000, 0x8000)
            literal = battery.instruction(dis, bytes.fromhex("00 48 70 47 00 20 05 7f"),
                                          0x1000, 0x1000)
        self.assertEqual((arm["op"], arm["args"], arm["size"]), ("bx", "lr", 4))
        self.assertEqual((thumb["op"], thumb["args"], thumb["size"]), ("bx", "lr", 2))
        self.assertEqual((literal["literal_va"], literal["literal"]), (0x1004, 0x7F052000))


class StockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = battery.inspect()

    def test_stock_string_and_six_section_xref_census(self):
        self.assertEqual(self.report["input"]["verified_segments"], 8)
        self.assertEqual(self.report["input"]["segments"]["osdover"]["index"], 19)
        row = self.report["string"]
        self.assertEqual((row["language_id"], row["index"], row["slots"]), (1, 0x142, 12358))
        self.assertEqual((row["slot_offset"], row["text_offset"], row["pointer"]),
                         (0x2FE874, 0x5172FA, 0x0F5172FA))
        xrefs = self.report["xref_candidates"]["segments"]
        self.assertEqual(set(xrefs), {"program", *(f"postboot{i}" for i in range(1, 6))})
        self.assertIn(0x102390A, [hit["va"] for hit in xrefs["postboot1"]["movw"]])
        self.assertTrue(all(not row["pointer_words"] for row in xrefs.values()))
        self.assertEqual(self.report["xref_candidates"]["message_124304_le32"],
                         dict.fromkeys(xrefs, []))

    def test_arm_dialog_route_and_mode_confirmations(self):
        dlg = self.report["dialog"]
        self.assertEqual(dlg["id"], 0x4F)
        self.assertEqual(dlg["program_registration"]["message_id"], 0x124304)
        self.assertEqual(dlg["program_registration"]["selected_id_address"], 0x026C6A94)
        self.assertEqual(dlg["overlay_transfer"]["stage_address"], 0x028EFE84)
        self.assertEqual(dlg["overlay_transfer"]["copy_va"], 0xF612C4)
        self.assertEqual(dlg["overlay_transfer"]["destination"], 0x04973AA4)
        self.assertEqual(dlg["postboot1"]["outer_table_row_va"], 0x1156ED0)
        self.assertEqual(dlg["postboot1"]["case_va"], 0x1023906)
        self.assertEqual(dlg["hardware_to_message_124304"], "UNKNOWN")
        mode = self.report["mode_1017"]
        self.assertEqual((mode["byte"], mode["init"], mode["exact_guard"]), (0x026D21FC, 12, 15))
        self.assertEqual(mode["power_interaction"]["state"], 0x026CE720)
        self.assertEqual(mode["power_interaction"]["direct_q115_response_if_nonzero"], 0x369E92)
        self.assertEqual([event["mask"] for event in mode["confirmations"]], [1, 2])

    def test_arm_peripheral_anchors_and_task_ids(self):
        anchors = self.report["instruction_anchors"]["arm"]
        self.assertIn((0x2D5154, "strh"), [(row["va"], row["op"]) for row in anchors["uart_transport"]])
        self.assertEqual(self.report["ssp3"]["mmio"], 0x7F043000)
        self.assertEqual(self.report["adc"]["result_va"], 0x7F030040)
        self.assertEqual(self.report["i2c"]["bases"], [0x7F058000 + i * 0x100 for i in range(5)])
        self.assertEqual(self.report["i2c"]["power_down_write"]["address7"], 0x30)
        self.assertEqual(self.report["i2c"]["power_down_write"]["data"], [1, 0x10])
        self.assertEqual({row["id"]: row["entry"] for row in self.report["tasks"]},
                         {1: 0x22464A, 17: 0x2D3A4C, 24: 0x224DC2, 26: 0x2D8A36,
                          226: 0x2E9A82, 240: 0xF617A4, 292: 0x2BD81C})

    def test_stm32_handlers_and_transport_anchors(self):
        uart = self.report["uart"]
        self.assertEqual(uart["mcu_link_base"], 0x08000C00)
        self.assertEqual(uart["mcu_usart2"], 0x40004400)
        self.assertEqual(uart["mcu_table_offset"], 0x103F4)
        commands = uart["commands"]
        expected = [
            ("00", 4, 10, 0x6568), ("0C", 4, 7, 0x686C), ("14", 4, 5, 0x6AE4),
            ("15", 4, 3, 0x6B00), ("16", 4, 1, 0x6B38), ("17", 4, 2, 0x6B44),
            ("18", 8, 1, 0x6B74), ("19", 4, 1, 0x6B78), ("1A", 4, 1, 0x6D6A),
            ("1B", 4, 1, 0x6D78), ("1C", 4, 1, 0x6DBA), ("1D", 4, 1, 0x6E1E),
            ("1E", 4, 1, 0x6E50), ("1F", 4, 17, 0x6F74), ("20", 8, 1, 0x6B98),
            ("21", 8, 1, 0x6BBE), ("22", 8, 1, 0x6BDC), ("23", 8, 1, 0x6C14),
        ]
        self.assertEqual(set(commands), {key for key, *_ in expected})
        for key, tx, rx, offset in expected:
            with self.subTest(opcode=key):
                got = commands[key]
                self.assertEqual((got["tx"], got["rx"], got["mcu_handler_offset"]), (tx, rx, offset))
                self.assertEqual(got["handler"]["va"], 0x08000C00 + offset)
        anchors = self.report["instruction_anchors"]["stm32"]
        self.assertIn((0x6456, "blx", "r2"), [(a["offset"], a["op"], a["args"]) for a in anchors])
        self.assertIn((0x6524, "blx", "r6"), [(a["offset"], a["op"], a["args"]) for a in anchors])

    def test_json_cli_agrees_with_python_api(self):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "research/probes/s1_battery_re.py"), "--json"],
                                cwd=ROOT, capture_output=True, text=True, check=True, timeout=30)
        self.assertEqual(result.stderr, "")
        actual = json.loads(result.stdout)
        self.assertEqual(actual, self.report)
        self.assertEqual(actual["schema"], "mc892.power_battery.v1")
        self.assertEqual(actual["dialog"]["runtime_retest"], "NOT_RUN")
        self.assertNotIn("S1-key.txt", result.stdout)
        self.assertNotIn("decrypted_blob", result.stdout)


if __name__ == "__main__":
    unittest.main()
