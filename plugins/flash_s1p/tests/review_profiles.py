# SPDX-License-Identifier: GPL-2.0-only
"""Test the assembled local ZIPs, including their standalone preflight pages."""
import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile
import zlib

from arm import Core, OUT, STATE, CAM
from web import browser
from review_bundle import MODES, archive_name, profile


def check_archive(sd, direct, target, name):
    wifi = name != MODES[0]
    with zipfile.ZipFile(target / archive_name(name)) as z:
        card = {n[8:]: z.read(n) for n in z.namelist() if n.startswith("sd_card/")}
        assert card == profile(sd, direct, name)
        assert not any(n.upper().endswith(".UPL") for n in z.namelist())
        page = z.read("CHECK.html").decode()
    plugins = {"REMOTE.S1P": card["REMOTE.S1P"]} if wifi else {}
    if wifi:
        old = Core(variant="core24", listing=card["S1_PLUG.LST"], plugins=plugins)
        old.load()
        assert (old.word(STATE+20), old.word(STATE+24)) == (1, 1)
        assert "PLUG_INIT_FAIL" in old.log and "FLASH.S1P" in old.log

    c = Core(blob=card["FLASH.S1P"], listing=card["S1_PLUG.LST"], plugins=plugins)
    c.fs.update({CAM+n: b for n, b in card.items()})
    before = c.fs.copy()
    c.load()
    assert c.fs == before and c.word(STATE+24) == 0 and c.word(STATE+20) == 1+wifi
    if wifi:
        c.call("s1_ui_open_menu")
        if name == MODES[2]:
            # Core appends its two standard floating-menu options.
            assert c.labels() == ["联网并上传闪光记录", "上传状态", "外部 Wi-Fi 设置",
                                  "快速浮窗呼出开关", "浮窗呼出快捷键"]
        else:
            assert "联网并上传闪光记录" not in c.labels()
        c.button(2)  # Core remembers the selected tab on re-entry.
    c.record()
    c.photo(c.ms+150)
    if name == MODES[2]:
        c.main("停止并存卡")
        c.button(16)
        c.tick(c.ms+80)
        data = c.fs[CAM+c.toast()]
    else:
        c.record()
        data = c.export()
    assert data[:4] == b"SFT1" and zlib.crc32(data[:-4]) == int.from_bytes(data[-4:], "little")
    assert len(c.fs) == len(before)+1 and all(c.fs[k] == v for k, v in before.items())
    c.call("s1_deinit_run_all", 0)
    assert not c.handles
    print("PASS ARM", name, len(data), "bytes")

    raw = {k: base64.b64encode(v).decode() for k, v in card.items()}
    test = r"""
    const timer=setInterval(()=>{},10);
    (async()=>{
      const src=Object.entries(DATA).map(([n,b])=>[n,Uint8Array.from(atob(b),c=>c.charCodeAt(0))]);
      const files=src.map(([n,b])=>new File([b],n));
      async function check(fs,expected){
        await inspect(fs);
        if((el("status").className==="ok")!==expected)throw Error(el("status").textContent);
      }
      await check(files,true);
      await check([...files,files[0]],false);
      await check([...files,new File([""],"BACKUP.S1P")],false);
      for(const [i,[n,b]] of src.entries()){
        const rest=files.filter((_,j)=>j!==i);
        await check(rest,false);
        await check([...rest,new File([b.slice(1)],n)],false);
        b[b.length-1]^=1;
        await check([...rest,new File([b],n)],false);
      }
      await check(files,true);
      if(Boolean(el("setup"))!==DIRECT)throw Error("wrong setup profile");
      if(DIRECT){
        const input=el("code"), consent=el("consent"), save=el("save");
        if(el("setup").hidden||!save.disabled||consent.checked)throw Error("opt-in");
        input.value="demo_only";input.oninput();
        if(!save.disabled)throw Error("no consent");
        input.value='bad"';consent.checked=true;consent.onchange();
        if(!save.disabled)throw Error("unsafe credentials");
        input.value="demo_only";input.oninput();
        if(save.disabled)throw Error("disabled");
        let file, filename;
        URL.createObjectURL=(blob)=>{file=blob;return "blob:local";};
        HTMLAnchorElement.prototype.click=function(){filename=this.download;};
        save.click();
        if(filename!=="FLASH.UPL"||await file.text()!=="S1-FLASH-UPLOAD/1\nhttps://xn--29s59y3n6a.site/flash\ndemo_only\n")throw Error("config bytes");
        if(input.value||consent.checked||!save.disabled||document.body.innerText.includes("demo_only"))throw Error("secret retained");
        await check(files.slice(1),false);
        if(!el("setup").hidden||!save.disabled)throw Error("invalid card");
        await check(files,true);
      }
      document.body.dataset.verified="ok";
    })().catch(e=>document.body.dataset.error=e.message).finally(()=>clearInterval(timer));
    """.replace("DIRECT", json.dumps(name == MODES[2])).replace("DATA", json.dumps(raw))
    with tempfile.TemporaryDirectory(dir=OUT, ignore_cleanup_errors=True) as d:
        path = Path(d)/"test.html"
        path.write_text(page+"<script>"+test+"</script>", encoding="utf8")
        result = subprocess.run([browser(),"--headless","--disable-gpu","--no-first-run",
            "--disable-background-networking","--disable-extensions","--disable-sync",
            "--user-data-dir="+str(Path(d)/"profile"),"--virtual-time-budget=20000",
            "--dump-dom",path.as_uri()],capture_output=True,timeout=60,check=True)
        assert b'data-verified="ok"' in result.stdout, result.stdout[:1200]
    print("PASS Chrome", name, 4+3*len(card), "cases")


if __name__ == "__main__":
    sd, direct, target = map(Path, sys.argv[1:])
    for mode in MODES:
        check_archive(sd, direct, target, mode)
    with tempfile.TemporaryDirectory(dir=OUT) as tmp:
        mixed = Path(tmp)
        (mixed/"S1_DK.BIN").write_bytes((sd/"S1_DK.BIN").read_bytes())
        for a, b in [(sd, direct), (direct, sd)]:
            (mixed/"REMOTE.S1P").write_bytes((a/"REMOTE.S1P").read_bytes())
            (mixed/"S1_WEB.ELF").write_bytes((b/"S1_WEB.ELF").read_bytes())
            for mode in MODES[1:]:
                try:
                    profile(mixed, mixed, mode)
                except ValueError:
                    pass
                else:
                    raise AssertionError("mixed companion profile passed")
    print("PASS swapped pairs rejected")
