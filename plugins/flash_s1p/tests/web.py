# SPDX-License-Identifier: GPL-2.0-only
"""Headless, file-only UI regression. Run in a fresh test profile."""
import argparse
import base64
import html
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build import OUT
from make_viewer import make_viewer


def browser():
    for cmd in ("chromium", "google-chrome", "chrome", "msedge"):
        if found := shutil.which(cmd):
            return found
    for root, rel in (("ProgramFiles", "Google/Chrome/Application/chrome.exe"),
                      ("ProgramFiles(x86)", "Microsoft/Edge/Application/msedge.exe")):
        if root in os.environ and (Path(os.environ[root])/rel).is_file():
            return str(Path(os.environ[root])/rel)
    raise OSError("Install Chromium or use --browser")


def page_test(app, screen, script=""):
    page = OUT / f"preview-{screen}.html"
    png = OUT / f"preview-{screen}.png"
    content = make_viewer()
    if script:
        content = content.replace("</body>", "<script>\n" + script + "\n</script></body>")
    # Chrome enforces a 500px minimum window even when capturing a narrower
    # PNG. A fixed CSS viewport inside a frame tests the real 390px layout.
    if screen.startswith("400,"):
        content = content.replace("document.body.dataset.", "parent.document.body.dataset.")
        content = ('<!doctype html><html><body style="margin:0"><iframe width="390" height="900" '
                   'style="border:0" srcdoc="' + html.escape(content,quote=True) + '"></iframe></body></html>')
    page.write_text(content, encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="browser-", dir=OUT, ignore_cleanup_errors=True) as user:
        cmd = [app, "--headless", "--disable-gpu", "--no-first-run", "--disable-extensions",
               "--no-default-browser-check", "--disable-background-networking", "--disable-sync",
               "--disable-component-update", "--disable-breakpad", "--disable-crash-reporter",
               "--disable-default-apps", "--disable-features=Translate,OptimizationHints",
               "--user-data-dir=" + user, "--window-size=" + screen, "--virtual-time-budget=20000",
               "--dump-dom", "--screenshot=" + str(png), page.as_uri()]
        p = subprocess.run(cmd, capture_output=True, timeout=70, cwd=OUT)
    dom = p.stdout.decode("utf-8", errors="replace")
    if p.returncode or 'data-verified="ok"' not in dom or not png.is_file():
        print(dom[:450], dom[dom.find("<body"):dom.find("<body")+300])
        raise RuntimeError(f"Viewer regression at {screen}: {p.stderr[-700:]!r}")
    print("PASS", screen, png.name)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser")
    app = ap.parse_args().browser or browser()
    start = """
function check(v,msg) {
  if (!v) {
    document.body.dataset.error = msg;
    throw new Error(msg);
  }
}
function done() {
  check(document.documentElement.scrollWidth <= window.innerWidth+1, "overflow");
  document.body.dataset.verified = 'ok';
}
"""
    demo = """
el("demo").click();
check(logs.length===2 && el("list").children.length===2, "demo");
check(el("detail").textContent.includes("+30") && el("detail").textContent.includes("−87"), "metrics");
el("filter").value="main";
el("filter").onchange({target:el("filter")});
check(el("rows").children.length===3,"filter");
el("list").children[0].click();
check(el("detail").textContent.includes("132"), "switch");
el("list").children[1].click();
done();
"""
    page_test(app, "1360,1140", start + demo)
    page_test(app, "400,915", start + demo)
    page_test(app, "1250,775", start + 'check(!el("empty").hidden, "empty"); done();')
    page_test(app, "1230,875", start + """
// Step virtual time incrementally so asynchronous image decoding can
// finish before the headless browser serializes the DOM.
const waitForDecode=setInterval(()=>{
  if (document.body.dataset.verified || document.body.dataset.error) clearInterval(waitForDecode);
}, 2);
(async () => {
  const raw=Uint8Array.from(atob(simulated[0]), c=>c.charCodeAt(0));
  const file = new File([raw],'<h4>bad</h4>.SFT');
  await loadFiles([file]);
  check(logs.length===1 && !el("list").querySelector("h4"),"filename");
  await loadFiles([file]);
  check(!el("alert").hidden && logs.length===1, "duplicate");
  raw[120]^=1;
  await loadFiles([new File([raw],"bad.SFT")]);
  check(el("alert").textContent.includes("CRC") && logs.length===1, "broken log");
  clearLogs();tab(true);
  function jpg(name,y) {
    const c=document.createElement("canvas");
    c.width=400;c.height=300;
    const g=c.getContext("2d");
    g.fillStyle="#2e4841";g.fillRect(0,0,400,300);
    g.fillStyle="rgb("+y+","+y+","+y+")";
    g.fillRect(140,105,120,90);
    const raw=Uint8Array.from(atob(c.toDataURL("image/jpeg",.99).split(",")[1]), n=>n.charCodeAt(0));
    return new File([raw],name,{type:"image/jpeg"});
  }
  const inputs = [jpg("test10.jpg",50),jpg("test9.jpg",155),jpg("test8.jpg",180)];
  await loadPhotos(inputs);
  check(photos.length===3, el("alert").textContent);
  check(photos[0].name==="test8.jpg" && photos[2].name==="test10.jpg","order");
  check(photos.map((p,i)=>Math.abs(p.mean-[180,155,50][i])).every(n=>n<3),"mean");
  document.querySelector(".move").click();
  check(photos[0].name==="test9.jpg","swap");
  await loadPhotos([inputs[0],inputs[1],new File([raw],"not-jpeg.jpg")]);
  check(!el("alert").hidden && photos[0].name==="test9.jpg", "bad input");
  message();done();
})().catch(e=>{document.body.dataset.error=e.message;});
""")

    # In-memory list and actual plugin, plus a data-only Core header fixture.
    import hashlib
    import struct
    import zlib
    def encoded(data):
        return base64.b64encode(data).decode("ascii")
    mock = b"test-only_LUTISTA_CORE_2_5\0"
    buffer = struct.pack("<IHHIIIIII32s", 0x4b443153, 2, 5, 0xe00000, 0xe00001, len(mock),
                         0,zlib.crc32(mock),0,hashlib.sha256(mock).digest()) + mock
    script = """
const pending=setInterval(()=>{
  if (document.body.dataset.verified || document.body.dataset.error) clearInterval(pending);
}, 2);
(async () => {
  tab(false,true);
  const toFile=(name,text)=>new File([Uint8Array.from(atob(text),c=>c.charCodeAt(0))],name);
  const source=toFile("FLASH.S1P","__PLUGIN__"), dk=toFile("S1_DK.BIN","__DK__");
  await loadCard([source,dk,new File(["# Note"], "S1_PLUG.LST")]);
  check(!!el("saveList"),"append "+el("cardStatus").innerText);
  await loadCard([source,dk,new File(["FLASH.S1P"],"S1_PLUG.LST")]);
  check(!el("saveList") && el("cardStatus").innerText.includes("无需合并"),"already present");
  await loadCard([dk,new File(["OTHER.S1P"],"S1_PLUG.LST")]);
  check(el("cardStatus").textContent.includes("缺少 OTHER.S1P"),"absent");
  await loadCard([dk,new File(["# clean"],"S1_PLUG.LST")]);
  check(!!el("saveList"),"clean");
  done();
})().catch(e=>{document.body.dataset.error=e.message;});
"""
    page_test(app, "1180,860", start + script.replace("__DK__",encoded(buffer)).replace(
        "__PLUGIN__",encoded((OUT/"FLASH.S1P").read_bytes())))
