# SPDX-License-Identifier: GPL-2.0-only
"""Compare the add-on to the official distribution and run all six plugins
on a locally built Core from the v2.5.2 tag. No retail RTOS or card I/O."""
from pathlib import Path
import sys
import json
import zipfile
from unicorn import UC_HOOK_CODE
from arm import CAM, STATE, Core, OUT
from core import build_core
from review_bundle import PINS, ADDON, ORIGINAL_LIST, sha, pack_addon

assemble = sys.argv[-1] == "--assemble"
sdk, stock, target = map(Path, sys.argv[1:-1] if assemble else sys.argv[1:])
assert sha(stock.read_bytes()) == "df79981877e6b88cb312531fd02c95ab1ea1e064224c19cc0df9046a0043339f"
if assemble:
    pack_addon(target,(OUT/"FLASH.S1P").read_bytes())
with zipfile.ZipFile(stock) as z, zipfile.ZipFile(target / ADDON) as a:
    root=Path(__file__).resolve().parents[3]
    plan=json.loads((root/"FLASH-USB.json").read_text(encoding="utf8"))
    guide=(root/"AGENTS.md").read_text(encoding="utf8")
    assert plan["url"].endswith("/"+plan["release"]+"/"+ADDON) and plan["url"] in guide
    assert plan["auto_upload"] is False and plan["write_order"]==["FLASH.S1P","S1_PLUG.LST"]
    assert plan["unchanged_sha256"] == {n:sha(z.read(n)) for n in z.namelist()
                                        if n.endswith((".S1P",".BIN",".ELF"))}
    assert plan["original_list_sha256"] == sha(ORIGINAL_LIST)
    assert plan["installed_sha256"] == {"FLASH.S1P":PINS["FLASH.S1P"],
                                        "S1_PLUG.LST":sha(a.read("S1_PLUG.LST"))}
    for pin in [*plan["unchanged_sha256"].values(),*plan["installed_sha256"].values(),
                plan["archive_sha256"],plan["previous_plugin_sha256"],plan["beta6_plugin_sha256"],plan["original_list_sha256"]]:
        assert pin in guide
    if not assemble:  # Release bytes are pinned to the release toolchain.
        assert sha((target/ADDON).read_bytes())==plan["archive_sha256"]
        assert sha(a.read("FLASH.S1P"))==plan["installed_sha256"]["FLASH.S1P"]
    assert a.namelist() == ["FLASH.S1P", "S1_PLUG.LST"]
    assert z.read("S1_PLUG.LST") == ORIGINAL_LIST
    listing = a.read("S1_PLUG.LST")
    assert listing == ORIGINAL_LIST + b"FLASH.S1P\r\n"
    plugins = {n:z.read(n) for n in z.namelist() if n.endswith(".S1P")}
    flash = a.read("FLASH.S1P")
    assert flash == (OUT/"FLASH.S1P").read_bytes()
build_core(sdk.resolve(), "core252")


def boot(settings):
    c = Core(blob=flash, listing=listing, plugins=plugins, variant="core252")
    c.fs[CAM+"S1_BAK.BIN"] = b""  # Existing backup. No hardware export.
    c.fs.update(settings)
    # Stock UNLOCK periodic checks. Normal video mode, AVCHD, no drive handle.
    for addr, value in [(0x4ad4be,0), (0x4ab0ce,0), (0x48f662,1)]:
        c.u.mem_map(addr & ~4095,4096)
        c.u.hook_add(UC_HOOK_CODE,c.intercept,lambda *_,v=value:v,addr,addr)
    c.load()
    assert (c.word(STATE+20), c.word(STATE+24)) == (6,0), c.log
    assert c.string(c.call("s1_ui_get_tab_title",5)) == "FLASH"
    c.tick(c.ms+80)
    return c


def toggle(c):
    c.call("s1_ui_open_menu")
    c.button(*[2]*5)
    c.main("自动闪光采集并存卡")
    c.button(16)
    c.tick(c.ms+80)
    # Reinsert the whole virtual card. Saving this preference must not
    # depend on preserving only the two shared Core settings files.
    assert CAM+"FLAUTO.CFG" in c.fs
    assert not any(op[0]=="open" and op[3] and "S1_UD_" in op[1] for op in c.operations)
    return c.fs.copy()


c = boot({})
assert not c.word(c.s["s_active_count"])
c = boot(toggle(c))
assert c.word(c.s["s_active_count"]) == 1
c.photo(c.ms+90)
c.tick(c.ms+80)
c.tick(c.ms+5100)
assert sum(n.endswith(".SFT") for n in c.fs) == 1
assert not c.handles
c = boot(toggle(c))
assert not c.word(c.s["s_active_count"])
print("PASS stock v2.5.2 ZIP + add-on, 6 tabs, ON/reboot/save/OFF/reboot")
