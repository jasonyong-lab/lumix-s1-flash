"""Read-only data handoff and verification regression tests."""
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import export_agent as agent
from test_collector import make_sft, collector


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root/"data"
        self.dest = self.root/"snapshot.zip"
        self.db = collector.CollectorStorage(self.path)

    def save(self, body, meta=None):
        key = hashlib.sha256(body).hexdigest()
        self.db.save(key, body, json.dumps(meta) if meta else None)
        return key

    def test_duplicate_and_unrelated_files(self):
        body = make_sft(512)
        key = self.save(body, {"notes":"实验，=文本", "schema":1})
        self.save(body, {"notes":"ignored on duplicate"})
        self.save(make_sft(1))
        (self.path/"private.env").write_text("private")
        (self.path/"files/ignore.sft").write_text("private")
        self.assertEqual(agent.export(self.path, self.dest), 2)
        self.assertEqual(agent.verify(self.dest), 2)
        if os.name != "nt":
            self.assertEqual(self.dest.stat().st_mode & 0o777, 0o600)
        with zipfile.ZipFile(self.dest) as z:
            self.assertEqual(len(z.namelist()), 6)
            m = json.loads(z.read("manifest.json"))
            rec = next(t for t in m["records"] if t["id"] == key)
            self.assertEqual(rec["seen_count"], 2)
            self.assertEqual(rec["meta"]["notes"], "实验，=文本")
            self.assertEqual(z.read(f"raw/{key}.SFT"), body)
            self.assertEqual(len(z.read(f"events/{key}.csv").splitlines()), 513)
            self.assertFalse(m["synthetic"])
        self.assertEqual(agent.export(self.path, self.root/"one.zip", key), 1)
        with self.assertRaises(ValueError):
            agent.export(self.path, self.dest)

    def test_empty_unknown_and_traversal(self):
        self.assertEqual(agent.export(self.path, self.dest), 0)
        for key in ("a"*64, "../bad", "A"*64, ""):
            with self.assertRaises(ValueError):
                agent.export(self.path, self.root/"unknown.zip", key)
        self.assertFalse((self.root/"unknown.zip").exists())
        with self.assertRaises(ValueError):
            agent.export(self.path, self.path/"bad.zip")

    def test_corrupt_missing_and_bad_crc_never_publish(self):
        key = self.save(make_sft())
        blob = self.db.blob_path(key)
        blob.write_bytes(b"x"*len(make_sft()))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            agent.export(self.path, self.dest)
        blob.unlink()
        with self.assertRaisesRegex(ValueError, "missing"):
            agent.export(self.path, self.dest)
        bad = self.save(make_sft(crc_delta=1))
        with self.assertRaisesRegex(ValueError, "CRC"):
            agent.export(self.path, self.dest, bad)
        self.assertFalse(self.dest.exists())

    def test_modified_zip_and_extra_member(self):
        key = self.save(make_sft())
        agent.export(self.path, self.dest)
        with zipfile.ZipFile(self.dest) as src:
            for name in ["../../external", f"events/{key}.csv", f"raw/{key}.SFT"]:
                changed = self.root/"changed.zip"
                with zipfile.ZipFile(changed,"w") as z:
                    for n in src.namelist():
                        if n != name:
                            z.writestr(n, src.read(n))
                    z.writestr(name, b"bad")
                with self.assertRaises(ValueError):
                    agent.verify(changed)

    def test_backend_download_and_digest(self):
        key = self.save(make_sft())
        cli = [sys.executable, "-I", "-B", agent.__file__]
        result = subprocess.run([*cli, "--data", str(self.path), "--stdout", "--id", key],
                                capture_output=True, check=True)
        self.assertTrue(result.stdout.startswith(b"PK"))
        self.dest.write_bytes(result.stdout)
        digest = hashlib.sha256(result.stdout).hexdigest()
        self.assertIn(digest.encode(), result.stderr)
        check = [*cli, str(self.dest), "--verify", "--sha256"]
        subprocess.run([*check, digest], check=True, capture_output=True)
        self.assertNotEqual(subprocess.run([*check, "0"*64], capture_output=True).returncode, 0)
        missing = subprocess.run([*cli, "--data", str(self.path), "--stdout", "--id", "0"*64],
                                 capture_output=True)
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(missing.stdout, b"")

    def test_uncommitted_row_is_invisible(self):
        self.save(make_sft())
        conn = sqlite3.connect(self.db.db_path)
        self.addCleanup(conn.close)
        conn.execute("UPDATE uploads SET seen_count=5")
        agent.export(self.path, self.dest)
        with zipfile.ZipFile(self.dest) as z:
            self.assertEqual(json.loads(z.read("manifest.json"))["records"][0]["seen_count"],1)
        conn.rollback()


if __name__ == "__main__":
    unittest.main()
