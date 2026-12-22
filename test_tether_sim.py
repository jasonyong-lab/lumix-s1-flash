"""CLI and state-transition tests for the offline DC-S1 tether simulator."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call

from tether_sim import State, TetherSimulator, TransportAdapter, parse_script


CLI = Path(__file__).with_name("tether_sim.py")


def edges(report):
    return [(transition["from"], transition["to"]) for transition in report["transitions"]]


class TetherCliTests(unittest.TestCase):
    def cli(self, *args, code=0):
        run = subprocess.run([sys.executable, "-B", CLI, *args], text=True,
                             capture_output=True, timeout=10)
        self.assertEqual(run.returncode, code, (run.stdout, run.stderr))
        self.assertNotIn("Traceback", run.stderr)
        if code == 2:
            self.assertEqual(run.stdout, "")
            self.assertIn("usage:", run.stderr)
            return run.stderr
        self.assertEqual(run.stderr, "")
        return json.loads(run.stdout)

    def script(self, contents, *, code=0):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "script.json"
            path.write_text(json.dumps(contents), encoding="utf-8")
            return self.cli("--script", path, code=code)

    def test_happy_path_and_archive(self):
        with TemporaryDirectory() as directory:
            out = Path(directory) / "archive"
            report = self.cli("--scenario", "happy-path", "--out-dir", out)
            archive = out / "tether_archive.json"
            self.assertEqual(list(out.iterdir()), [archive])
            self.assertEqual(json.loads(archive.read_text(encoding="utf-8")), report)
            self.assertEqual(self.cli("--scenario", "happy-path", "--out-dir", out), report)
            self.assertEqual(list(out.iterdir()), [archive])
        self.assertEqual(report["status"], "SIMULATED")
        self.assertEqual(report["body_sdk"], "NOT_RUN")
        self.assertEqual(report["model"], "DC-S1")
        self.assertEqual(report["usb_mode"], "PC(Tether)")
        for field in ("sdk_device_id", "usb_pid", "liveview_frame_layout", "liveview_frame_rate"):
            self.assertEqual(report[field], "UNKNOWN")
        self.assertEqual(edges(report), [
            ("DISCONNECTED", "CONNECTING"), ("CONNECTING", "CONNECTED_IDLE"),
            ("CONNECTED_IDLE", "LIVE_VIEW_ACTIVE"), ("LIVE_VIEW_ACTIVE", "CAPTURING"),
            ("CAPTURING", "LIVE_VIEW_ACTIVE"), ("LIVE_VIEW_ACTIVE", "CAPTURING"),
            ("CAPTURING", "LIVE_VIEW_ACTIVE"), ("LIVE_VIEW_ACTIVE", "CONNECTED_IDLE"),
            ("CONNECTED_IDLE", "DISCONNECTED"),
        ])
        self.assertTrue(report["first_frame_received"])
        self.assertEqual(report["final_state"], "DISCONNECTED")
        self.assertEqual(report["errors"], [])
        self.assertEqual([event["wifi_ble_available"] for event in report["events"]],
                         [False, False, False, False, False, True])
        self.assertEqual(report["saves"], [
            {"event": 2, "destination": "card", "kind": "still", "status": "SIMULATED", "file": None},
            {"event": 3, "destination": "pc", "kind": "still", "status": "SIMULATED", "file": None},
        ])

    def test_first_frame_timeout(self):
        with TemporaryDirectory() as directory:
            report = self.cli("--scenario", "first-frame-timeout", "--out-dir", directory, code=1)
            archive = Path(directory) / "tether_archive.json"
            self.assertEqual(json.loads(archive.read_text(encoding="utf-8")), report)
        self.assertEqual(edges(report)[-1], ("LIVE_VIEW_ACTIVE", "ERROR_TIMEOUT"))
        self.assertEqual(report["final_state"], "ERROR_TIMEOUT")
        self.assertFalse(report["first_frame_received"])
        self.assertFalse(report["wifi_ble_available"])
        error, = report["errors"]
        self.assertEqual(error["code"], "first_frame_timeout")
        self.assertFalse(error["recovered"])

    def test_disconnect_reconnect(self):
        report = self.cli("--scenario", "disconnect-reconnect")
        self.assertEqual(edges(report)[-3:], [
            ("LIVE_VIEW_ACTIVE", "RECONNECTING"), ("RECONNECTING", "CONNECTED_IDLE"),
            ("CONNECTED_IDLE", "LIVE_VIEW_ACTIVE"),
        ])
        self.assertTrue(report["first_frame_received"])
        self.assertEqual(report["final_state"], "LIVE_VIEW_ACTIVE")
        self.assertFalse(report["wifi_ble_available"])
        error, = report["errors"]
        self.assertEqual(error["code"], "link_lost")
        self.assertTrue(error["recovered"])

    def test_invalid_transition(self):
        report = self.cli("--scenario", "invalid-transition", code=1)
        self.assertEqual(report["final_state"], "DISCONNECTED")
        self.assertEqual(report["transitions"], [])
        self.assertEqual(report["errors"][0]["code"], "invalid_transition")
        self.assertEqual(report["events"][0]["action"], "start_live_view")

    def test_wifi_and_ble_conflicts(self):
        report = self.cli("--scenario", "wifi-conflict", code=1)
        self.assertFalse(report["wifi_ble_available"])
        self.assertEqual(report["errors"][0]["code"], "wireless_conflict")
        self.assertIn("PC(Tether)", report["errors"][0]["reason"])
        report = self.script(["enable_ble", "connect", "start_recording", "enable_ble",
                              "link_lost", "disconnect", "enable_wifi"], code=1)
        self.assertEqual([event["error_codes"] for event in report["events"]],
                         [[], [], [], ["wireless_conflict"], ["link_lost"], [], []])
        self.assertEqual([(error["code"], error["recovered"]) for error in report["errors"]],
                         [("wireless_conflict", False), ("link_lost", True)])
        self.assertIn("BLE", report["errors"][0]["reason"])
        self.assertTrue(report["wifi_ble_available"])

    def test_custom_event_array(self):
        report = self.script(["connect", "capture", "start_recording", "stop_recording",
                              "start_live_view", "start_recording", "stop_recording",
                              {"action": "capture", "destination": "pc"}, "disconnect"])
        self.assertEqual(edges(report), [
            ("DISCONNECTED", "CONNECTING"), ("CONNECTING", "CONNECTED_IDLE"),
            ("CONNECTED_IDLE", "CAPTURING"), ("CAPTURING", "CONNECTED_IDLE"),
            ("CONNECTED_IDLE", "RECORDING"), ("RECORDING", "CONNECTED_IDLE"),
            ("CONNECTED_IDLE", "LIVE_VIEW_ACTIVE"), ("LIVE_VIEW_ACTIVE", "RECORDING"),
            ("RECORDING", "LIVE_VIEW_ACTIVE"), ("LIVE_VIEW_ACTIVE", "CAPTURING"),
            ("CAPTURING", "LIVE_VIEW_ACTIVE"), ("LIVE_VIEW_ACTIVE", "DISCONNECTED"),
        ])
        self.assertEqual([save["destination"] for save in report["saves"]], ["card", "pc"])
        self.assertEqual(report["errors"], [])

    def test_custom_timeout_then_reconnect_and_receive_frame(self):
        report = self.script({
            "events": ["connect", "start_live_view", "reconnect", "start_live_view", "disconnect"],
            "first_frame_results": [False, True],
        })
        self.assertIn(("ERROR_TIMEOUT", "RECONNECTING"), edges(report))
        self.assertTrue(report["first_frame_received"])
        self.assertTrue(report["errors"][0]["recovered"])

    def test_failed_automatic_reconnect(self):
        report = self.script({"events": ["connect", "link_lost"],
                              "connect_results": [True, False]}, code=1)
        self.assertEqual(edges(report)[-2:], [
            ("CONNECTED_IDLE", "RECONNECTING"), ("RECONNECTING", "ERROR_TIMEOUT"),
        ])
        self.assertEqual([(error["code"], error["recovered"]) for error in report["errors"]],
                         [("link_lost", False), ("connect_timeout", False)])
        self.assertTrue(report["wifi_ble_available"])

    def test_initial_timeout_remains_failure_after_disconnect(self):
        report = self.script({"events": ["connect", "disconnect"],
                              "connect_results": [False]}, code=1)
        self.assertEqual(edges(report), [
            ("DISCONNECTED", "CONNECTING"), ("CONNECTING", "ERROR_TIMEOUT"),
            ("ERROR_TIMEOUT", "DISCONNECTED"),
        ])
        self.assertEqual(report["errors"][0]["code"], "connect_timeout")
        self.assertFalse(report["errors"][0]["recovered"])

    def test_wireless_stays_locked_after_live_view_timeout(self):
        report = self.script({"events": ["connect", "start_live_view", "enable_wifi", "disconnect"],
                              "first_frame_results": [False]}, code=1)
        self.assertEqual([error["code"] for error in report["errors"]],
                         ["first_frame_timeout", "wireless_conflict"])
        self.assertTrue(report["wifi_ble_available"])

    def test_cli_and_script_errors(self):
        self.cli(code=2)
        self.cli("--scenario", "unknown", code=2)
        self.cli("--scenario", "happy-path", "--script", "unused.json", code=2)
        with TemporaryDirectory() as directory:
            invalid = Path(directory) / "invalid.json"
            self.cli("--script", invalid, code=2)
            invalid.write_text("[", encoding="utf-8")
            self.cli("--script", invalid, code=2)
        for script in ({"events": "connect"}, ["unknown"], [{"action": []}],
                       [{"action": "capture", "destination": "usb"}],
                       [{"action": "connect", "destination": "pc"}],
                       {"events": [], "first_frame_results": [0]}):
            with self.subTest(script=script):
                self.script(script, code=2)

    def test_archive_write_error_preserves_simulation_report(self):
        with TemporaryDirectory() as directory:
            blocked = Path(directory) / "file"
            blocked.touch()
            report = self.cli("--scenario", "happy-path", "--out-dir", blocked, code=1)
            self.assertTrue(blocked.is_file())
        self.assertEqual(report["errors"][0]["code"], "archive_error")
        self.assertEqual(report["final_state"], "DISCONNECTED")


class TetherStateTests(unittest.TestCase):
    def test_all_transition_edges(self):
        cases = [
            ["connect", "capture", "start_recording", "stop_recording", "start_live_view", "capture",
             "start_recording", "stop_recording", "stop_live_view", "disconnect"],
            ["connect", "start_live_view", "link_lost", "start_live_view", "disconnect"],
            ["connect", "start_recording", "link_lost", "start_recording", "disconnect"],
            {"events": ["connect", "link_lost", "reconnect", "start_live_view", "link_lost", "disconnect"],
             "connect_results": [True, False, True, True], "first_frame_results": [False]},
            {"events": ["connect", "disconnect"], "connect_results": [False]},
        ]
        visited = set()
        for script in cases:
            actions, transport = parse_script(script)
            simulator = TetherSimulator(transport)
            for action in actions:
                simulator.apply(**action)
            visited.update(edges(simulator.report()))
        self.assertEqual({state.value for state in State}, {state for edge in visited for state in edge})
        self.assertEqual(visited, {
            ("DISCONNECTED", "CONNECTING"),
            ("CONNECTING", "CONNECTED_IDLE"), ("CONNECTING", "ERROR_TIMEOUT"),
            ("CONNECTED_IDLE", "LIVE_VIEW_ACTIVE"), ("CONNECTED_IDLE", "CAPTURING"),
            ("CONNECTED_IDLE", "RECORDING"), ("CONNECTED_IDLE", "RECONNECTING"),
            ("CONNECTED_IDLE", "DISCONNECTED"),
            ("LIVE_VIEW_ACTIVE", "CONNECTED_IDLE"), ("LIVE_VIEW_ACTIVE", "CAPTURING"),
            ("LIVE_VIEW_ACTIVE", "RECORDING"), ("LIVE_VIEW_ACTIVE", "ERROR_TIMEOUT"),
            ("LIVE_VIEW_ACTIVE", "RECONNECTING"), ("LIVE_VIEW_ACTIVE", "DISCONNECTED"),
            ("CAPTURING", "CONNECTED_IDLE"), ("CAPTURING", "LIVE_VIEW_ACTIVE"),
            ("RECORDING", "CONNECTED_IDLE"), ("RECORDING", "LIVE_VIEW_ACTIVE"),
            ("RECORDING", "RECONNECTING"), ("RECORDING", "DISCONNECTED"),
            ("ERROR_TIMEOUT", "RECONNECTING"), ("ERROR_TIMEOUT", "DISCONNECTED"),
            ("RECONNECTING", "CONNECTED_IDLE"), ("RECONNECTING", "ERROR_TIMEOUT"),
        })

    def test_transport_is_replaceable_and_rejections_do_not_call_it(self):
        transport = Mock(spec=TransportAdapter)
        transport.connect.return_value = True
        transport.wait_first_frame.side_effect = [False, True]
        simulator = TetherSimulator(transport)
        simulator.apply("start_live_view")
        simulator.apply("connect")
        simulator.apply("enable_wifi")
        simulator.apply("start_live_view")
        simulator.apply("reconnect")
        simulator.apply("start_live_view")
        simulator.apply("capture", destination="pc")
        simulator.apply("start_recording")
        simulator.apply("stop_recording")
        simulator.apply("stop_live_view")
        simulator.apply("disconnect")
        self.assertEqual(transport.mock_calls, [
            call.connect(), call.start_live_view(), call.wait_first_frame(), call.stop_live_view(),
            call.disconnect(), call.connect(), call.start_live_view(), call.wait_first_frame(),
            call.capture("pc"), call.start_recording(), call.stop_recording(),
            call.stop_live_view(), call.disconnect(),
        ])
        self.assertEqual([(error["code"], error["recovered"]) for error in simulator.report()["errors"]],
                         [("invalid_transition", False), ("wireless_conflict", False),
                          ("first_frame_timeout", True)])


if __name__ == "__main__":
    unittest.main()
