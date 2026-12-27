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
    # The new menu moves both captures by 390 TK / 30 UI ticks.
    # Every relative interval and non-clock event field is unchanged.
    "A":"05f3e6384eb416833e3053adec838af3994b141bf5cf1333ea54568b6f715bb0",
    "B":"517badd0506cc06fdac63402bed618c9d73fd217ad4f7c3696216705f86b600e",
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
