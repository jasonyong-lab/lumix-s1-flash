import math
import struct
import unittest

from sdk.plugins.hud import plugin as hud
from sdk.plugins.lut import plugin as lut
from sdk.plugins.ptp import plugin as ptp
from sdk.plugins.video import plugin as video
from sdk.registry.verify import sdk_table
from sdk.tests.fixtures import exercise, frame, grid, snapshots, transaction


class HudTests(unittest.TestCase):
    def test_tcb_and_events_are_recomputed(self):
        report, = exercise(hud, None, snapshots(1)["snapshots"])
        self.assertEqual(report["counts"], {"live": 7, "active_vendor_non_dormant": 5,
                                            "threadx_ready": 3, "current_on_core": 1})
        self.assertEqual(report["event_flags"], {"99": 1, "100": 7})
        self.assertEqual(report["key_tasks"]["001"]["saved_sp_used_bytes"], 128)
        self.assertEqual(report["key_tasks"]["001"]["fill_high_water_bytes"], 320)
        self.assertTrue(report["task001_wait_marker"])

    def test_tick_wrap_and_missing_sample_break_the_chain(self):
        frames = snapshots(0xFFFFFFFE, 3, 0, 20)["snapshots"]
        del frames[2]["tick"]
        result = [r["tick"] for r in exercise(hud, None, frames)]
        self.assertEqual((result[1]["delta"], result[1]["wrapped"]), (5, True))
        self.assertEqual(result[2]["value"], "UNKNOWN")
        self.assertEqual(result[3]["delta"], "UNKNOWN")

    def test_tick_reset_out_of_order_and_bad_address(self):
        frames = snapshots(100, 90, 101, 102, 103)["snapshots"]
        frames[2]["elapsed"] = 0
        frames[3]["tick"]["address"] = 2
        frames[4]["tick"]["value"] = True
        out = [r["tick"] for r in exercise(hud, None, frames)]
        self.assertTrue(all(r["delta"] == "UNKNOWN" for r in out))
        self.assertEqual([r["value"] for r in out], [100, 90, 101, "UNKNOWN", "UNKNOWN"])

    def test_bad_index_duplicate_or_out_of_range(self):
        sample, = snapshots(7)["snapshots"]
        rows = sample["threadx"]["tasks"]
        rows[0]["index_pointer"] ^= 4
        rows[4]["id"] = -1
        rows[5] = rows[58].copy()
        report, = exercise(hud, None, [sample])
        self.assertEqual(report["invalid_tcb_indices"], 3)
        self.assertEqual(report["key_tasks"]["001"]["status"], "UNKNOWN")
        self.assertEqual(report["key_tasks"]["059"]["status"], "UNKNOWN")
        self.assertEqual(report["counts"]["live"], "UNKNOWN")
        self.assertEqual(report["task001_wait_marker"], "UNKNOWN")

    def test_unreliable_fill_is_unknown_even_with_a_supplied_value(self):
        sample, = snapshots(1)["snapshots"]
        rows = sample["threadx"]["tasks"]
        rows[0]["stack_status"] = "no_fill_prefix"
        rows[58]["fill_high_water_bytes"] = 7  # Below the independently computed saved SP use.
        rows[101]["stack_top_inclusive"] = 0xFFFFFFFF
        sample["boot_causality"]["event_flags"]["100"]["bitmap_address"] += 4
        sample["boot_causality"]["task001_saved_stack"]["match_addresses"] = [0x3000500]
        result, = exercise(hud, None, [sample])
        for tid in ("001", "059", "102"):
            self.assertEqual(result["key_tasks"][tid]["fill_high_water_bytes"], "UNKNOWN")
        self.assertEqual(result["key_tasks"]["001"]["saved_sp_used_bytes"], 128)
        self.assertEqual(result["event_flags"]["100"], "UNKNOWN")
        self.assertEqual(result["task001_wait_marker"], "UNKNOWN")

    def test_unavailable_threadx_stays_unknown(self):
        result, = exercise(hud, None, [{"threadx": {"status": "unavailable", "slots": 294}}])
        self.assertEqual(result["slots"], 294)
        self.assertEqual(result["counts"]["live"], "UNKNOWN")
        self.assertEqual(result["key_tasks"]["291"]["status"], "UNKNOWN")


class LutTests(unittest.TestCase):
    def test_identity_retains_exact_even_grid(self):
        curve = lambda x, y, z: (252*x, 252*y, 252*z)
        report = lut.analyze(17, grid(17, curve))
        self.assertEqual((report["input_points"], report["retained_points"], report["comparison_points"]),
                         (4913, 729, 4913))
        self.assertEqual(report["grid9_xyz_x_fastest"], tuple(grid(9, lambda x, y, z: curve(2*x, 2*y, 2*z))))
        self.assertTrue(all(row == {"max_abs_error": 0, "rmse": 0}
                            for row in report["channel_errors"].values()))

    def test_quadratic_per_channel_error(self):
        result = lut.analyze(17, grid(17, lambda x, y, z: (x*x, 2*y*y, 3*z*z)))["channel_errors"]
        for name, expected in zip("RGB", (1, 2, 3)):
            self.assertEqual(result[name]["max_abs_error"], expected)
            self.assertAlmostEqual(result[name]["rmse"], expected * math.sqrt(8/17))

    def test_odd_coordinate_step_and_upper_clamp(self):
        def curve(x, y, z):
            return (4096, 1000, 500) if (x | y | z) & 1 else (0, 0, 0)

        report = lut.analyze(17, grid(17, curve))
        self.assertEqual(report["upper_clipped_channels"], {"R": 4184, "G": 0, "B": 0})
        self.assertEqual(set(report["grid9_xyz_x_fastest"]), {(0, 0, 0)})
        for name, expected in zip("RGB", (4032, 1000, 500)):
            self.assertEqual(report["channel_errors"][name]["max_abs_error"], expected)
            self.assertAlmostEqual(report["channel_errors"][name]["rmse"], expected * math.sqrt(4184/4913))

    def test_native_nine_grid_clips_upper_only(self):
        text = "# sample\r\nLUT_3D_SIZE 9\r\n\r\n" + "-7 4032 4033\r\n" * 729
        report, = exercise(lut, text, [None])
        self.assertEqual(report["grid9_xyz_x_fastest"][728], [-7, 4032, 4032])
        self.assertEqual(report["channel_errors"], "UNKNOWN")
        self.assertEqual(report["upper_clipped_channels"]["B"], 729)

    def test_invalid_grid_size_count_range_type_and_vlt_rows(self):
        for size, rows in ((3, []), (17, [(0, 0, 0)] * 4912),
                           (9, [(0, 0, 0)] * 729 + [(1, 1, 1)]),
                           (9, [(False, 0, 0)] * 729), (9, [(1 << 31, 0, 0)] * 729)):
            with self.subTest(size=size, length=len(rows)), self.assertRaises(ValueError):
                lut.analyze(size, rows)
        with self.assertRaisesRegex(ValueError, "RGB row"):
            lut.vlt_grid("LUT_3D_SIZE 17\n1 2 corrupt\n")


def ptp_string(value):
    data = value.encode("utf-16-le")
    return bytes([len(data) // 2 + 1]) + data + b"\0\0"


def vendor_body():
    return struct.pack("<8I", 0x10001, 0x07E30002, 20, 0, 0, 0, 3, 0xFFFFF011)


class PtpTests(unittest.TestCase):
    def test_1001_get_device_info(self):
        data = (struct.pack("<HIH", 100, 6, 110) + ptp_string("MTP") + struct.pack("<H", 0)
                + struct.pack("<IHH", 2, 0x1001, 0x9104) + struct.pack("<4I", 0, 0, 0, 0)
                + ptp_string("Panasonic") + ptp_string("DC-S1") + ptp_string("2.40") + b"\0")
        row, = ptp.replay(transaction(0x1001, txid=0, data=data))
        self.assertEqual(row["data"]["operations"], [0x1001, 0x9104])
        self.assertEqual(row["data"]["model"], "DC-S1")

    def test_vendor_9102_9103_and_44_byte_9104(self):
        active = transaction(0x9102, txid=1, params=(0x10001,), response_params=(0x10001,))
        query = transaction(0x9104, txid=2, data=vendor_body())
        close = transaction(0x9103, txid=3)
        report, = exercise(ptp, (active + query + close).hex(), [None])
        self.assertEqual(report["camera_execution"], "NOT_RUN")
        self.assertEqual(len(query), 12 + 44 + 12)
        rows = report["transactions"]
        self.assertEqual([r["opcode"] for r in rows], [0x9102, 0x9104, 0x9103])
        self.assertEqual(rows[0]["response_params"], [0x10001])
        self.assertEqual(rows[1]["data"]["words_le32"][-1], 0xFFFFF011)

    def test_device_property_description_and_read_value(self):
        code = 0x5001
        desc = struct.pack("<HHBBBBHBBB", code, 2, 0, 20, 58, 2, 3, 20, 58, 100)
        wire = transaction(0x1014, params=(code,), data=desc) + transaction(0x1015, 11, (code,), data=b"\x3a")
        a, b = ptp.replay(wire)
        self.assertEqual(a["data"]["values"], [20, 58, 100])
        self.assertEqual(b["data"], {"data_type": 2, "value": 58, "type_basis": "capture_property_descriptor"})

    def test_object_property_queries(self):
        props = [0xDC01, 0xDC02, 0xDC03, 0xDC04, 0xDC07, 0xDC0B, 0xDC41, 0xDC44, 0xDC87, 0xDC88, 0xDCD3]
        a = transaction(0x9801, 1, (0x3800,), struct.pack("<I11H", len(props), *props))
        b = transaction(0x9802, 2, (0xDC01, 0x3800), struct.pack("<HHBIIB", 0xDC01, 6, 0, 0, 1, 0))
        c = transaction(0x9803, 3, (17, 0xDC01), struct.pack("<I", 1000))
        d = transaction(0x9805, 4, (17, 0xABCD3800, 0xFFFFFFFF, 0, 1),
                        struct.pack("<IIHHI", 1, 17, 0xDC01, 6, 1000))
        result = ptp.replay(a + b + c + d)
        self.assertEqual(result[0]["data"], {"object_format": 0x3800, "properties": props})
        self.assertEqual(result[1]["data"]["group"], 1)
        self.assertEqual(result[2]["data"]["value"], 1000)
        self.assertEqual(result[3]["arguments"]["object_format"], 0x3800)
        self.assertEqual(result[3]["data"]["properties"], [dict(handle=17, code=0xDC01, data_type=6, value=1000)])

    def test_property_without_description_keeps_type_unknown(self):
        row, = ptp.replay(transaction(0x9803, 3, (5, 0xDC01), struct.pack("<I", 42)))
        self.assertEqual(row["data"], {"data_type": "UNKNOWN", "bytes": 4, "hex_prefix": "2a000000"})

    def test_9804_default_replay_and_write_refusal(self):
        rejected, = ptp.replay(transaction(0x9804, params=(5, 0xDC01), response=0x2005))
        self.assertEqual((rejected["status"], rejected["dispatch"]), ("REJECTED_WRITE_OPCODE", "DEFAULT"))
        for candidate in (transaction(0x9804, params=(5, 0xDC01)),
                          transaction(0x9804, params=(5, 0xDC01), data=b"\0", response=0x2005),
                          transaction(0x1016, params=(0x5001,), data=b"\0"),
                          transaction(0x100D, data=b"\0"), transaction(0x9806)):
            with self.assertRaisesRegex(ValueError, "write opcode"):
                ptp.replay(candidate)
        with self.assertRaisesRegex(ValueError, "allowlist"):
            ptp.replay(transaction(0x9999))

    def test_invalid_length_txid_order_or_truncation(self):
        good = transaction(0x9104, data=vendor_body())
        invalid = {
            "length": struct.pack("<I", 11) + good[4:],
            "header": good[:10],
            "truncated body": good[:12 + 44 - 1],
            "truncated PTP transaction": good[:-12],
            "transaction ID": good[:-12] + frame(3, 0x2001, 0),
            "opcode mismatch": good[:12] + frame(2, 0x1001, 10, vendor_body()) + good[-12:],
            "before prior response": good[:12] + good,
            "parameter": transaction(0x9104, params=(1,), data=vendor_body()),
            "data phase": transaction(0x9104),
        }
        for message, data in invalid.items():
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                ptp.replay(data)

    def test_bad_dataset_width_counts_and_trailing_bytes(self):
        bad = [
            (0x9104, (), b"\0" * 31), (0x9104, (), b"\0" * 32),
            (0x9801, (0x3800,), struct.pack("<IH", 11, 0xDC01)),
            (0x9801, (0x3800,), struct.pack("<IH", 0, 0xDC01)),
            (0x9805, (17, 0x3800, 0, 0, 1), struct.pack("<IIHH", 1, 17, 0xDC01, 0x1234)),
        ]
        for opcode, params, body in bad:
            with self.subTest(opcode=opcode, length=len(body)), self.assertRaises(ValueError):
                ptp.replay(transaction(opcode, params=params, data=body))


class VideoTests(unittest.TestCase):
    def test_actual_readout_qids_encoder_cadences_and_membership(self):
        report, = exercise(video, sdk_table("video_v24.json"), [None])
        expected = {0x2F, 0x33, 0x35, 0x3B, 0x3E, 0x41, 0x46, 0x49, 0x4C,
                    0x84, 0x8A, 0x8C, 0x8F, 0x93, 0x96, 0x9B, 0x9E, 0xA1}
        self.assertEqual({row["qid"] for row in report["all_i_400m_qids"]}, expected)
        self.assertTrue(all(row["template_membership"] == [] for row in report["all_i_400m_qids"]))
        self.assertEqual(report["remote_400m_values"], [])
        self.assertEqual(report["remote_quality_count"], 56)
        self.assertEqual(len(report["all_i_encoder_rows"]), 12)
        self.assertEqual({e["profile"]["cadence"] for e in report["all_i_encoder_rows"]},
                         {"24000/1001", "24", "25", "30000/1001"})
        self.assertEqual(report["body_test"], "NOT_RUN")

    def test_template_membership_is_computed(self):
        data = sdk_table("video_v24.json")
        # Replace a QID exclusive to NTSC to preserve template and union cardinalities.
        data["templates"]["ntsc"]["qids"][9] = 0x2F
        row = video.analyze(data)
        self.assertEqual(row["all_i_template_hits"], 1)
        self.assertEqual(row["all_i_400m_qids"][0]["template_membership"], ["ntsc"])

    def test_hdmi_raw_label_and_numeric_raster_matches(self):
        hdmi = video.analyze(sdk_table("video_v24.json"))["hdmi_raw"]
        rows = {(r["width"], r["height"]): r for r in hdmi["rasters"]}
        self.assertEqual(rows[5888, 3312]["geometry_indices"], [[6, 2]])
        self.assertEqual(rows[4128, 2176]["nominal_fps"], [24, 25, 30, 50, 60])
        self.assertEqual(len(rows[3536, 2656]["geometry_indices"]), 7)
        self.assertEqual(len(hdmi["display_labels"]), 12)
        self.assertEqual(hdmi["qid_to_wire_pixels"], "UNKNOWN")
        self.assertEqual(hdmi["body_test"], "NOT_RUN")

    def test_bad_encoder_binding_and_fake_body_status(self):
        data = sdk_table("video_v24.json")
        data["all_i_qids"][0]["format"]["profile_indices"][0] = 999
        with self.assertRaisesRegex(ValueError, "binding"):
            video.analyze(data)
        data = sdk_table("video_v24.json")
        data["body_test"] = "PASS"
        with self.assertRaisesRegex(ValueError, "identity"):
            video.analyze(data)
