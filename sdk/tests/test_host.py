import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sdk.host.input import MAX_SNAPSHOTS, freeze, parse_json, read_bytes
from sdk.host.manifest import load_manifest, validate
from sdk.host.runtime import ascii_hud, run, run_plugin
from sdk.host.worker import execute
from sdk.registry.verify import MEMBER_SHA256, ROOT
from sdk.tests.fixtures import grid, snapshots, transaction

REAL = Path("/home/user/github-project/lumix/s1/build/e2e-logs/mc892-t1a-causality-check/runtime_state.json")


class HostTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)

    def write(self, filename, doc):
        path = self.tmp / filename
        path.write_text(json.dumps(doc))
        return path

    def test_lifecycle_order_and_render_copy(self):
        events = []
        plugin = SimpleNamespace(
            init=lambda value: events.append(("init", value)) or {},
            tick=lambda state, snapshot: events.append(("tick", snapshot)) or state.update(value=snapshot),
            render=lambda state: events.append(("render", state["value"])) or state,
            deinit=lambda state: events.append(("deinit", state.pop("value"))))
        report = execute(plugin, 19, [1, 2])
        self.assertEqual(events, [("init", 19), ("tick", 1), ("render", 1), ("tick", 2),
                                  ("render", 2), ("deinit", 2)])
        self.assertEqual(report, {"status": "OK", "reports": [{"value": 1}, {"value": 2}]})

    def test_tick_and_deinit_failures_preserve_primary_error(self):
        def fail(*_):
            raise ValueError("internal value")

        plugin = SimpleNamespace(init=lambda _: {}, tick=fail, render=fail, deinit=fail)
        report = execute(plugin, None, [{}])
        self.assertEqual(report, {"status": "FAILED", "stage": "tick", "error": "ValueError",
                                  "cleanup_failure": {"stage": "deinit", "error": "ValueError"}})

    def test_init_failure_and_oversized_output(self):
        called = []
        plugin = SimpleNamespace(init=lambda _: 1 / 0, tick=lambda *_: None,
                                 render=lambda _: {"value": "x" * 512}, deinit=called.append)
        self.assertEqual(execute(plugin, None, [{}])["stage"], "init")
        self.assertEqual(called, [])
        plugin.init = lambda _: "allocated"
        self.assertEqual(execute(plugin, None, [{}], output_limit=256)["stage"], "render")
        self.assertEqual(called, ["allocated"])

    def test_worker_timeout_is_isolated(self):
        with patch("sdk.host.runtime.subprocess.run", side_effect=subprocess.TimeoutExpired("worker", 1)):
            self.assertEqual(run_plugin("video", load_manifest()["video"], {}, [None]),
                             {"status": "FAILED", "stage": "worker", "error": "TIMEOUT"})

    def test_worker_render_nonfinite_and_deinit(self):
        called = []
        plugin = SimpleNamespace(init=lambda _: {}, tick=lambda *_: None,
                                 render=lambda _: {"not_finite": float("nan")}, deinit=called.append)
        self.assertEqual(execute(plugin, None, [{}])["stage"], "render")
        self.assertEqual(called, [{}])

    def test_nested_snapshot_is_immutable(self):
        source = {"rows": [{"count": 3}]}
        view = freeze(source)
        with self.assertRaises(TypeError):
            view["rows"][0]["count"] = 4
        with self.assertRaises(AttributeError):
            view["rows"].append({})
        self.assertEqual(source["rows"][0]["count"], 3)

    def test_manifest_paths_versions_flags_and_caps(self):
        manifest_path = ROOT / "sdk/host/manifest.json"
        baseline = manifest_path.read_text()
        for group, key, value in (("abi", "major", 2), ("abi", "minor", True), ("abi", "size", {"ilp32": 31}),
                                  ("target", "member_sha256", "f" * 64), ("hud", "caps", 8),
                                  ("hud", "guest_code_injected", True),
                                  ("hud", "debugger_memory_writes", 0), ("hud", "path", "../other.py")):
            with self.subTest(key=key):
                doc = json.loads(baseline)
                block = doc["plugins"]["hud"] if group == "hud" else doc[group]
                block[key] = value
                with self.assertRaises(ValueError):
                    validate(doc)
        doc = json.loads(baseline)
        doc["plugins"]["../hud"] = doc["plugins"].pop("hud")
        with self.assertRaises(ValueError):
            validate(doc)

    def test_json_errors_and_file_bound(self):
        for data in (b'{"a":0,"a":1}', b'{"x":NaN}', b'{"x":1e999}', b'\xff'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                parse_json(data)
        path = self.write("large.json", list(range(100)))
        with self.assertRaisesRegex(ValueError, "bounded regular file"):
            read_bytes(path, 10)

    def test_incorrect_guest_provenance_is_rejected(self):
        for key, value in (("debugger_memory_writes", True), ("guest_code_injected", 0),
                           ("firmware_sha256", "0" * 64)):
            doc = snapshots(2)
            doc["snapshots"][0][key] = value
            result = run({"hud": self.write("bad.json", doc), "video": None})
            self.assertEqual(result["plugins"]["hud"]["stage"], "input")
            self.assertEqual(result["plugins"]["video"]["status"], "OK")

    def test_invalid_snapshot_size_and_machine(self):
        for doc in ({"machine": "wrong", "snapshots": [{}]}, {"machine": "mc892", "snapshots": []},
                    {"machine": "mc892", "snapshots": [{}] * (MAX_SNAPSHOTS + 1)}):
            result = run({"hud": self.write("invalid.json", doc)})
            self.assertEqual(result["plugins"]["hud"]["stage"], "input")

    def test_observer_mismatch(self):
        doc = snapshots(3)
        doc.update(run_id="fixture", pid=4, qemu_version="QEMU", accelerator="tcg",
                   vcpus=4, nand_sha256="0" * 64)
        header = {k: v for k, v in doc.items() if k != "snapshots"}
        header.update(kind="run", nand_sha256="1" * 64)
        report = run({"hud": self.write("runtime_state.json", doc)},
                     observer_events=self.write("events.jsonl", header))
        self.assertEqual(report["plugins"]["hud"]["stage"], "input")

    def test_sequential_workers_and_negative_plugin_input(self):
        doc = snapshots(0xFFFFFFFE, 2)
        doc["firmware_sha256"] = MEMBER_SHA256
        sample = self.write("runtime_state.json", doc)
        lut_path = self.write("grid.json", {"size": 9, "samples": grid(9, lambda x, y, z: [x, y, z])})
        ptp_path = self.tmp / "capture.ptp"
        ptp_path.write_bytes(transaction(0x1016, params=(0x5010,), data=b"\0"))
        result = run({"video": None, "ptp": ptp_path, "lut": lut_path, "hud": sample})
        self.assertEqual(list(result["plugins"]), ["hud", "lut", "ptp", "video"])
        self.assertIs(result["debugger_memory_writes"], False)
        self.assertIs(result["guest_code_injected"], False)
        report = result["plugins"]
        self.assertEqual([row["status"] for row in report.values()], ["OK", "OK", "FAILED", "OK"])
        self.assertEqual((report["ptp"]["stage"], report["ptp"]["error"]), ("tick", "WriteOpcodeRejected"))
        self.assertIn("99=0x1 100=0x7", ascii_hud(report["hud"]))
        self.assertEqual(report["hud"]["reports"][1]["tick"]["delta"], 4)
        self.assertEqual(report["lut"]["reports"][0]["retained_points"], 729)

    def test_all_four_workers_render_successfully(self):
        sample = self.write("runtime_state.json", snapshots(100))
        lut_path = self.write("grid.json", {"size": 17, "samples": grid(17, lambda x, y, z: [x, y, z])})
        ptp_path = self.tmp / "capture.ptp"
        ptp_path.write_bytes(transaction(0x9804, params=(5, 0xDC01), response=0x2005))
        report = run({"hud": sample, "lut": lut_path, "ptp": ptp_path, "video": None})["plugins"]
        self.assertTrue(all(p["status"] == "OK" for p in report.values()))
        self.assertEqual(report["lut"]["reports"][0]["comparison_points"], 4913)
        self.assertEqual(report["ptp"]["reports"][0]["transactions"][0]["status"], "REJECTED_WRITE_OPCODE")
        self.assertEqual(report["video"]["reports"][0]["body_test"], "NOT_RUN")

    def test_real_qemu_replay_when_present_with_offline_fallback(self):
        if REAL.is_file():
            source, events = REAL, REAL.with_name("events.jsonl")
            pre = hashlib.sha256(source.read_bytes()).hexdigest(), source.stat().st_mtime_ns
            report = run({"hud": source}, observer_events=events if events.is_file() else None)["plugins"]["hud"]
            self.assertEqual(report["status"], "OK")
            self.assertEqual(report["input"]["observer_provenance"],
                             "MATCHED_OBSERVER_RUN" if events.is_file() else "UNKNOWN")
            self.assertEqual(pre, (hashlib.sha256(source.read_bytes()).hexdigest(), source.stat().st_mtime_ns))
            self.assertEqual(report["input"]["sha256"], pre[0])
            sample, = report["reports"]
            self.assertEqual(sample["counts"], {"live": 294, "active_vendor_non_dormant": 90,
                                                "threadx_ready": 25, "current_on_core": 3})
            tasks = sample["key_tasks"]
            self.assertEqual((tasks["001"]["state"], tasks["001"]["saved_sp_used_bytes"]), (4, 424))
            self.assertEqual((tasks["059"]["priority"], tasks["059"]["running_cpu"]), (0x30, 0))
            self.assertEqual([(tasks[t]["threadx_state"], tasks[t]["running_cpu"]) for t in ("102", "103")],
                             [(0, None), (0, None)])
            self.assertEqual([tasks[t]["state"] for t in ("288", "291")], [16, 16])
            self.assertTrue(sample["task001_wait_marker"])
            self.assertEqual(sample["event_flags"], {"99": 1, "100": 7})
            self.assertEqual(sample["tick"]["value"], "UNKNOWN")
        else:
            sample = self.write("runtime_state.json", snapshots(5))
            result = run({"hud": sample})["plugins"]["hud"]
            self.assertEqual(result["reports"][0]["counts"]["live"], 7)
            self.assertEqual(result["input"]["observer_provenance"], "DECLARED_READ_ONLY")

    def test_cli_hud_and_registry_check(self):
        sample = self.write("runtime_state.json", snapshots(200))
        proc = subprocess.run([sys.executable, "-B", "-m", "sdk.host.runtime", "--snapshot", str(sample),
                               "--format", "ascii"], cwd=ROOT, capture_output=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(b"tick@0x026e9e58=200", proc.stdout)
        proc = subprocess.run([sys.executable, "-B", "-m", "sdk.host.runtime", "--verify-only"],
                              cwd=ROOT, capture_output=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["firmware"]["member_check"], "REGISTRY_PINNED")
