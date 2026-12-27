# SPDX-License-Identifier: GPL-2.0-only
"""Build and smoke-test the offline transfer kit using only pinned ARM fixtures."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent/"plugins/flash_s1p"
FIXTURES = {
    "A":"20570f95b9838585452634d1124989e4d14735089fedf1aeac4a5475ee71119e",
    # Stop-and-save adds two menu moves before B. Absolute clocks move
    # by 156 TK / 12 UI ticks. The captured events and relative gaps match.
    "B":"2df6fc54ad957d695d81f68af818d2172ed661a6b1c40f11b3932bbfee9bd3e6",
}


def build(dest):
    for tag, key in FIXTURES.items():
        blob = (PLUGIN/"build"/f"simulated-{tag}.SFT").read_bytes()
        if hashlib.sha256(blob).hexdigest() != key:
            raise ValueError("unexpected simulation data")
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        demo = stage/"SIMULATED-AB.zip"
        subprocess.run([sys.executable,"-B",str(HERE/"check_export_demo.py"),str(demo)], check=True)
        with zipfile.ZipFile(demo) as z:
            m = json.loads(z.read("manifest.json"))
            if (not m["synthetic"] or {r["id"] for r in m["records"]} != set(FIXTURES.values())):
                raise ValueError("unexpected sample")
        files = {n:(HERE/n).read_bytes() for n in
                 ("export_agent.py","analyze_agent.js","AGENT-EXPORT.md")}
        files["sft.js"] = (PLUGIN/"viewer/sft.js").read_bytes()
        files["COPYING"] = (HERE.parent/"LICENSES/GPL-2.0.txt").read_bytes()
        for name, data in files.items():
            (stage/name).write_bytes(data)
        files[demo.name] = demo.read_bytes()
        cli = [sys.executable,"-I","-B",str(stage/"export_agent.py"),str(demo)]
        result = subprocess.run([*cli,"--analyze"],capture_output=True,check=True,cwd=stage)
        files["SIMULATED-analysis.jsonl"] = result.stdout
        files["SHA256SUMS.txt"] = "".join(
            f"{hashlib.sha256(b).hexdigest()}  {n}\n" for n,b in files.items()).encode("ascii")
        with zipfile.ZipFile(dest,"x",zipfile.ZIP_DEFLATED) as z:
            for n,b in files.items():
                z.writestr(n,b)
        with zipfile.ZipFile(dest) as z:
            if z.testzip() or z.namelist()!=list(files) or any(z.read(n)!=b for n,b in files.items()):
                raise ValueError("kit round trip failed")
        print("PASS standalone Agent kit", hashlib.sha256(dest.read_bytes()).hexdigest())


if __name__=="__main__":
    build(Path(sys.argv[1]))
