# SPDX-License-Identifier: GPL-2.0-only
"""Check the actual built-in uploader -> loopback collector -> verified Agent ZIP."""
from pathlib import Path
import argparse
import hashlib
import json
import secrets
import sys
import tempfile
import threading
import zipfile
import zlib

import export_agent
import server

HERE = Path(__file__).resolve().parent
BUILD = HERE.parent / "plugins/flash_s1p/build"


def flash_page(elf):
    offset = 0
    while (offset := elf.find(b"\x1f\x8b\x08", offset)) >= 0:
        try:
            page = zlib.decompressobj(31).decompress(elf[offset:], 512*1024)
            if b'id="flash-core"' in page:
                return page.decode("utf8")
        except zlib.error:
            pass
        offset += 1
    raise ValueError("no embedded FLASH app")


class Prefix(server.FlashCollectorHandler):
    def _path(self):
        path = super()._path()
        return path[6:] if path.startswith("/flash/api/") else ""


def run_roundtrip(sdk, dest):
    sys.path.insert(0, str(sdk / "tools"))
    import test_flash_uploader as web
    page = flash_page((BUILD/"upstream/S1_WEB.ELF").read_bytes())
    expected = web.BUILD._flash_collector_url()
    assert "var BUILD_COLLECTOR = " + web.BUILD._js_string_for_html(expected) + ";" in page
    files = {"A:\\FL00000"+tag+".SFT": (BUILD/("simulated-"+tag+".SFT")).read_bytes()
             for tag in ("A", "B")}
    entries = [{"name": name[3:], "size": len(data), "dir": 0} for name, data in files.items()]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)/"private-data"
        token = secrets.token_urlsafe(24)
        svc = server.create_server(server.CollectorConfig(host="127.0.0.1", port=0,
                                  data_dir=root, tokens=(token,)))
        svc.RequestHandlerClass = Prefix
        thread = threading.Thread(target=svc.serve_forever, daemon=True)
        thread.start()
        camera = web.CameraServer(files, entries)
        try:
            # Test only the local service, using the same URL prefix as a gateway.
            local = f"http://127.0.0.1:{svc.server_address[1]}/flash"
            driver = """
(async function(){
 const el=id=>document.getElementById(id);
 const pause=()=>new Promise(r=>setTimeout(r,25));
 const wait=async ok=>{for(let i=0;i<500;i++){if(ok())return;await pause();}throw Error("timeout");};
 const input=(n,v)=>{el(n).value=v;el(n).dispatchEvent(new Event("input",{bubbles:true}));};
 await wait(()=>document.body.dataset.validation==="done");
 if(el("collectorBase").value!==EXPECTED)throw Error("embedded default");
 el("settings").open=true;
 input("collectorBase",LOCAL);
 input("uploadToken",TEMP_CODE);
 el("saveSettings").click();
 if(el("collectorHost").textContent!==new URL(LOCAL).host+"/flash")throw Error("target");
 input("metaTester","SYNTHETIC");
 input("metaNotes","仿真 A/B，非真机。");
 input("metaIso","400");
 el("toggleAll").click();
 if(!el("uploadBtn").disabled)throw Error("missing consent gate");
 el("consent").click();
 el("uploadBtn").click();
 await wait(()=>document.querySelectorAll('[data-upload="success"]').length===2);
 document.querySelector(".file-card .pick").click();
 el("uploadBtn").click();
 await wait(()=>document.body.dataset.uploading==="false" && document.body.innerText.includes("幂等"));
 document.body.dataset.testStatus="pass";
})().catch(e=>document.body.dataset.testError=e.message);
""".replace("EXPECTED",json.dumps(expected.rstrip("/"))).replace("LOCAL", json.dumps(local))
            driver = driver.replace("TEMP_CODE",json.dumps(token))
            camera.flash_page = web.instrument(page,driver)
            result = web.run_chrome(web.find_browser(),camera.origin+"/flash",Path(tmp)/"screen.png")
            dom = result.stdout.decode("utf8",errors="replace")
            if result.returncode or 'data-test-status="pass"' not in dom:
                raise RuntimeError("local browser: "+web.dom_error(dom))
            assert all(r["method"]=="GET" for r in camera.requests)
            assert export_agent.export(root, dest, synthetic=True)==2
            assert export_agent.verify(dest)==2
            with zipfile.ZipFile(dest) as z:
                manifest = json.loads(z.read("manifest.json"))
                assert manifest["synthetic"] and token.encode() not in z.read("manifest.json")
                assert sorted(r["seen_count"] for r in manifest["records"])==[1,2]
                for rec in manifest["records"]:
                    assert rec["meta"]["tester"]=="SYNTHETIC" and rec["meta"]["iso"]==400
                for data in files.values():
                    key = hashlib.sha256(data).hexdigest()
                    assert z.read("raw/"+key+".SFT")==data
            print("PASS embedded page, two uploads + duplicate, verified synthetic archive")
        finally:
            camera.close()
            svc.shutdown()
            svc.server_close()
            thread.join(timeout=5)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk",type=Path)
    parser.add_argument("sample_zip",type=Path)
    args=parser.parse_args()
    run_roundtrip(args.sdk.resolve(),args.sample_zip)
