"""Regression tests for repository verification. All synthetic keys are fake."""
import base64
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import s1_verify_repo as verify


def invoke(root, *args):
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        result = verify.main([*args, "--json"], root)
    return result, json.loads(stdout.getvalue()), stdout.getvalue(), stderr.getvalue()


class TempWorkspace(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="mc892-p6h-", dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)

    def write(self, path, data):
        target = self.work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            target.write_text(data, encoding="utf-8")
        else:
            target.write_bytes(data)
        return target


class HygieneTests(TempWorkspace):
    def git(self, root, *args):
        command = ["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                   "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args]
        result = subprocess.run(command, cwd=root, capture_output=True, check=False, timeout=15)
        self.assertEqual(result.returncode, 0, f"fixture git {args[0]} failed")
        return result.stdout

    def init_repo(self, name):
        root = self.work / name
        self.write(f"{name}/.gitignore", "/firmware/\n*-key.txt\n*.key\n")
        self.write(f"{name}/tracked.txt", "baseline\n")
        self.git(root, "init", "-q")
        self.git(root, "add", ".")
        self.git(root, "commit", "-qm", "fixture")
        return root

    def setUp(self):
        super().setUp()
        self.root = self.init_repo("project")
        self.luminol = self.init_repo("reference")
        self.key = bytes([251, 255, 240, 84, 137, 46, 63, 104, 70, 148, 188, 29, 194, 205, 157, 19])
        self.key_file = self.write("external-key.txt", b"fixture: " + self.key.hex().encode() + b"\n")
        expected = self.git(self.luminol, "rev-parse", "HEAD").decode().strip()
        patcher = patch.object(verify, "LUMINOL_HEAD", expected)
        patcher.start()
        self.addCleanup(patcher.stop)

    def audit(self, key_file=None, *options):
        return invoke(self.root, "hygiene", "--luminol", str(self.luminol),
                      "--key-file", str(key_file or self.key_file), *options)

    def test_clean_missing_key_and_malformed_key(self):
        code, report, _, stderr = self.audit()
        self.assertEqual((code, report["status"], stderr), (0, "PASS", ""))
        self.assertEqual([report[f"{source}_scan"]["matches"]
                          for source in ("tracked", "index", "untracked", "diff")], [0] * 4)
        self.assertTrue(report["main_status_porcelain_empty"])
        self.assertTrue(report["luminol_status_porcelain_empty"])
        code, report, _, stderr = self.audit(self.work / "missing")
        self.assertEqual((code, report["status"], stderr), (1, "SKIPPED_NO_KEY_FILE", ""))
        self.assertEqual(report["tracked_scan"]["status"], "SKIPPED_NO_KEY_FILE")
        malformed = self.write("malformed", b"invalid and private")
        code, report, output, stderr = self.audit(malformed)
        self.assertEqual((code, report["tracked_scan"]["status"], stderr), (1, "INVALID_KEY_FILE", ""))
        self.assertFalse("invalid and private" in output)

    def test_detect_all_encodings_and_never_echo_payload_or_excerpt(self):
        key = self.key
        digits = str.join(",", map(str, key)).encode("ascii")
        variants = {
            "raw_bytes": key,
            "hex": key.hex().encode(),
            "hex-upper": key.hex().upper().encode(),
            "raw_bytes_head8": key[:8],
            "raw_bytes_tail8": key[-8:],
            "hex_head8": key[:8].hex().encode(),
            "hex_tail8": key[-8:].hex().upper().encode(),
            "utf16le_hex": key.hex().encode("utf-16le"),
            "utf16be_hex": key.hex().upper().encode("utf-16be"),
            "base64": base64.b64encode(key),
            "base64_urlsafe": base64.urlsafe_b64encode(key).rstrip(b"="),
            "decimal_array": digits,
            "delimited_hex_array": ",".join(f"0x{byte:02x}" for byte in key).encode(),
        }
        for label, data in variants.items():
            self.write(f"project/{label}.dat", b"first line\n" + data + b" \n")
        secret_name = key.hex() + ".txt"
        self.write(f"project/{secret_name}", b"private test marker\n")
        self.git(self.root, "add", ".")
        code, report, stdout, stderr = self.audit()
        self.assertEqual((code, report["status"], stderr), (1, "FAIL", ""))
        self.assertEqual(report["git_diff_cached_check"], "FAIL")
        for scan in ("tracked_scan", "diff_scan"):
            hits = {(row["file"], row["line"], row["encoding"]) for row in report[scan]["hits"]}
            for label in variants:
                with self.subTest(scan=scan, encoding=label):
                    expected = "hex" if label == "hex-upper" else label
                    self.assertIn((f"{label}.dat", 2, expected), hits)
            self.assertTrue(all(set(row) == {"file", "line", "encoding"} for row in report[scan]["hits"]))
        self.assertTrue(any(hit["file"] == "[REDACTED]" for hit in report["tracked_scan"]["hits"]))
        human_stdout, human_stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(human_stdout), redirect_stderr(human_stderr):
            verify.main(["hygiene", "--key-file", str(self.key_file), "--luminol", str(self.luminol)], self.root)
        for output in (stdout, stderr, human_stdout.getvalue(), human_stderr.getvalue()):
            encoded = output.encode("utf-8")
            for payload in variants.values():
                self.assertFalse(payload in encoded or json.dumps(payload.decode("latin1"))[1:-1] in output,
                                 "report echoed a synthetic private value")
            self.assertFalse("private test marker" in output)

    def test_index_untracked_and_deleted_diff(self):
        self.write("project/tracked.txt", self.key + b"\n")
        self.git(self.root, "add", "tracked.txt")
        self.write("project/tracked.txt", "working copy is clean\n")
        self.write("project/new.txt", self.key.hex())
        code, report, _, _ = self.audit()
        self.assertEqual(code, 1)
        self.assertEqual(report["tracked_scan"]["matches"], 0)
        self.assertGreater(report["index_scan"]["matches"], 0)
        self.assertGreater(report["untracked_scan"]["matches"], 0)
        self.assertGreater(report["diff_scan"]["matches"], 0)

        self.git(self.root, "commit", "-qm", "synthetic leakage")
        self.write("project/tracked.txt", "working copy is clean\n")
        self.git(self.root, "add", "tracked.txt")
        code, report, _, _ = self.audit()
        self.assertEqual(code, 1)
        self.assertEqual(report["index_scan"]["matches"], 0)
        self.assertTrue(any(row["file"] == "tracked.txt" and row["line"] == 1
                            for row in report["diff_scan"]["hits"]))

    def test_sensitive_path_ignore_rule_and_dirty_reference(self):
        self.write("project/.gitignore", "/firmware/*\n!/firmware/S1___V24.zip\n")
        self.write("project/nested/sensitive.bin", "not a key")
        self.git(self.root, "add", "nested/sensitive.bin")
        self.write("reference/untracked.txt", "dirty")
        code, report, _, _ = self.audit()
        self.assertEqual(code, 1)
        self.assertEqual(report["tracked_firmware_key_bin_paths"], 1)
        self.assertEqual(report["sensitive_paths"], ["nested/sensitive.bin"])
        self.assertEqual(report["git_check_ignore"], "FAIL")
        self.assertFalse(report["luminol_status_porcelain_empty"])


class LinkTests(TempWorkspace):
    def test_paths_anchors_references_and_code(self):
        self.write("PERFORMANCE_GOALS.md", "")
        self.write("HANDOVER.md", "")
        self.write("docs/deep/a(b).txt", "")
        self.write("docs/deep/中文 文件.md", """# 标题 _很好_ + `A_B`
## Repeated
## Repeated-1
## Repeated
Heading, Setext
---------------
<a id="custom-anchor"></a>
> ```markdown
> ## Hidden
> [fake](no-file.md)
> ```
~~~txt
## Also Hidden
[fake](no-file.md)
~~~

    [fake](no-file.md)

`[fake](no-file.md)`

<!-- [fake](no-file.md) -->
""")
        self.write("README.md", """# Intro
[match](<docs/deep/中文 文件.md#标题-很好--a_b> "title")
[encoded](docs/deep/%E4%B8%AD%E6%96%87%20%E6%96%87%E4%BB%B6.md#repeated-2)
[setext](<docs/deep/中文 文件.md#heading-setext>)
[custom](<docs/deep/中文 文件.md#custom-anchor>)
[same](#intro)
[through reference][local]
[balanced](docs/deep/a(b).txt)
[escaped](docs/deep/a\\(b\\).txt)
[external](https://example.invalid/something#ignored)
[broken](missing.md)
[bad anchor](<docs/deep/中文 文件.md#hidden>)
[tmp](/tmp/missing.md)
[home](/home/private/secret.md)
[windows](C:/Users/someone/file.md)
<a href="missing-html.md">broken</a>
[local]: docs/deep/a(b).txt
[undefined-path]: missing-reference.md
""")
        code, report, stdout, stderr = invoke(self.work, "links")
        self.assertEqual((code, report["documents"], stderr), (1, 4, ""))
        self.assertEqual([(item["line"], item["kind"]) for item in report["issues"]], [
            (11, "MISSING_TARGET"), (12, "MISSING_ANCHOR"), (13, "TMP_LINK"),
            (14, "ABSOLUTE_LOCAL_PATH"), (15, "ABSOLUTE_LOCAL_PATH"),
            (16, "MISSING_TARGET"), (18, "MISSING_TARGET"),
        ])
        self.assertNotIn("/home/private", stdout)
        self.assertNotIn("/tmp/missing.md", stdout)
        self.assertNotIn("no-file.md", stdout)


class RegistryTests(TempWorkspace):
    def test_checked_in_sdk_verifier_and_drift(self):
        for path in (*verify.REQUIRED_REGISTRIES, "sdk/registry/verify.py", "sdk/include/mc892_sdk.h"):
            self.write(path, (verify.ROOT / path).read_bytes())
        code, report, _, _ = invoke(self.work, "registries")
        self.assertEqual((code, report["status"]), (0, "PASS"))

        v24 = self.work / "registry/mc892_v24.json"
        data = json.loads(v24.read_bytes())
        data["partitions"].pop()
        data["static_analysis"]["program_symbols"]["review"]["graphics_tables"][0]["records"].pop()
        self.write(v24.relative_to(self.work), json.dumps(data))
        runtime = self.work / "registry/mc892_runtime_snapshot.json"
        data = json.loads(runtime.read_bytes())
        data["snapshots"]["cpu3_handoff"]["threadx"]["tasks"].pop()
        self.write(runtime.relative_to(self.work), json.dumps(data))
        self.write("registry/additional.json", '{"same":1,"same":2}')
        self.write("sdk/registry/malformed.json", '{"nan": NaN}')
        (self.work / "registry/mc892_hw_map.json").unlink()
        code, report, _, _ = invoke(self.work, "registries")
        self.assertEqual(code, 1)
        self.assertEqual({key: row["status"] for key, row in report["checks"].items()}, {
            "partitions": "DRIFT", "tcbs": "DRIFT", "egl_vg": "DRIFT", "sdk_self_check": "FAIL",
        })
        self.assertEqual({row["file"]: row["status"] for row in report["files"] if row["status"] != "PASS"}, {
            "registry/mc892_hw_map.json": "MISSING_FILE", "registry/additional.json": "INVALID_JSON",
            "sdk/registry/malformed.json": "INVALID_JSON",
        })


class SuiteTests(TempWorkspace):
    def test_discovery_only_filters_and_flags(self):
        self.write("test_one.py", "raise AssertionError('dry-run imported this')")
        self.write("qemu/test_device.py", "")
        self.write("sdk/tests/test_sdk.py", "")
        self.write("elsewhere/test_hidden.py", "")
        code, report, _, _ = invoke(self.work, "tests", "--dry-run")
        self.assertEqual((code, report["status"], report["suite_count"], report["totals"]),
                         (0, "DRY_RUN", 3, None))
        self.assertEqual([row["suite"] for row in report["suites"]],
                         ["test_one", "qemu.test_device", "sdk/tests"])
        self.assertEqual(report["suites"][-1]["command"][1:], [
            "-B", "-m", "unittest", "discover", "-s", "sdk/tests", "-v",
        ])
        build = self.work / "build"
        board = build / "qemu"
        code, report, _, _ = invoke(self.work, "tests", "--dry-run", "--suite", "qemu.*",
                                    "--qemu-build", str(build), "--board-qemu", str(board))
        self.assertEqual((code, report["suite_count"], report["qemu"], report["build"]),
                         (0, 1, str(board), str(build)))
        code, report, _, _ = invoke(self.work, "tests", "--dry-run", "--suite", "missing")
        self.assertEqual((code, report["suite_count"], report["unmatched_filters"]), (1, 0, ["missing"]))

    def test_actual_unittest_counts_and_environment(self):
        build = self.work / "custom-build"
        board = self.work / "custom-qemu"
        self.write("test_outcomes.py", f"""import os
import unittest
class Outcomes(unittest.TestCase):
    def test_pass(self):
        self.assertEqual(os.environ["MC892_QEMU_BUILD"], {str(build)!r})
        self.assertEqual(os.environ["MC892_BOARD_QEMU"], {str(board)!r})
    def test_fail(self):
        for i in range(2):
            with self.subTest(i=i):
                self.fail("child output stays private")
    def test_error(self):
        raise RuntimeError()
    @unittest.skip("skip")
    def test_skip(self):
        pass
""")
        code, report, stdout, stderr = invoke(self.work, "tests", "--qemu-build", str(build),
                                               "--board-qemu", str(board))
        self.assertEqual((code, report["status"], stderr), (1, "FAIL", ""))
        self.assertEqual(report["totals"], dict(zip(verify.COUNT_FIELDS, (4, 1, 2, 1, 1, 0, 0))))
        self.assertNotIn("child output", stdout)
        self.assertGreaterEqual(report["suites"][0]["elapsed_s"], 0)

    def test_all_continues_after_failed_sections(self):
        code, report, _, stderr = invoke(self.work, "--all", "--dry-run")
        self.assertEqual((code, report["status"], stderr), (2, "ERROR", ""))
        self.assertEqual(set(report) - {"status"}, set(verify.SECTIONS))


class RealRepositoryTests(unittest.TestCase):
    def test_real_hygiene_links_and_registries_without_full_test_run(self):
        code, report, _, stderr = invoke(verify.ROOT, "hygiene")
        self.assertEqual(stderr, "")
        self.assertEqual(report["git_diff_check"], "PASS")
        self.assertEqual(report["git_diff_cached_check"], "PASS")
        self.assertEqual(report["tracked_firmware_key_bin_paths"], 0)
        self.assertGreaterEqual(report["tracked_files"], 117)
        for scan in ("tracked_scan", "index_scan", "untracked_scan", "diff_scan"):
            self.assertEqual(report[scan]["matches"], 0)
        if verify.LUMINOL.is_dir():
            self.assertTrue(report["luminol_status_porcelain_empty"])
            self.assertEqual(report["luminol_head"], verify.LUMINOL_HEAD)
            self.assertEqual(code, 0 if verify.KEY_FILE.is_file() else 1)
        else:
            self.assertIn({"kind": "LUMINOL_GIT_ERROR"}, report["errors"])
        code, report, _, stderr = invoke(verify.ROOT, "links")
        self.assertEqual((code, stderr), (int(bool(report["issues"])), ""))
        self.assertGreaterEqual(report["documents"], 30)
        self.assertGreaterEqual(report["links"], 400)
        self.assertFalse(any(row["kind"] == "DOCUMENT_READ_ERROR" for row in report["issues"]))
        code, report, _, stderr = invoke(verify.ROOT, "registries")
        self.assertEqual((code, report["status"], stderr), (0, "PASS", ""))


if __name__ == "__main__":
    unittest.main()
