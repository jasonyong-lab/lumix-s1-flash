# SPDX-License-Identifier: GPL-2.0-only
"""Create a synthetic A/B handoff from the ARM integration fixtures, offline."""
from pathlib import Path
import hashlib
import json
import subprocess
import sys
import tempfile
import zipfile

from export_agent import export, verify
from server import CollectorStorage, validate_sft

if __name__ == "__main__":
    dest = Path(sys.argv[1])
    base = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)/"data"
        store = CollectorStorage(root)
        for tag in "ABA":
            body = (base.parent/"plugins/flash_s1p/build"/f"simulated-{tag}.SFT").read_bytes()
            validate_sft(body)
            key = hashlib.sha256(body).hexdigest()
            store.save(key, body, json.dumps({"schema": 1, "tester": "SYNTHETIC",
                       "iso": 400, "notes": "ARM simulation only. Not a camera measurement."}))
        assert export(root, dest, synthetic=True) == 2
    assert verify(dest) == 2
    with zipfile.ZipFile(dest) as z:
        data = json.loads(z.read("manifest.json"))
        assert data["synthetic"] and sum(r["seen_count"] for r in data["records"]) == 3
    result = subprocess.run([sys.executable, "-I", "-B", str(base/"export_agent.py"),
                             str(dest), "--analyze"], capture_output=True, check=True)
    summary = json.loads(result.stdout.splitlines()[-1])
    assert summary["invalid"] == summary["flagged"] == 0
    assert summary["simulated_b_minus_a_ticks"] == [23, 30, -3]
    print("PASS verified synthetic A/B handoff with one duplicate")
