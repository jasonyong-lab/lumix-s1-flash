# SPDX-License-Identifier: GPL-2.0-only
"""MC892 UI rehearsal. ARM fixtures initialise menus on a virtual card. QEMU
runs the Core layout and FLASH value callbacks. Only drawing primitives are
recorded in place of the unavailable physical GPU and FDL font services."""
from pathlib import Path
import html
import struct
import sys
import unittest
import zipfile

from arm import Core, OUT, CAM, STATE, CORE, BASE, SLOT, UC_HOOK_CODE
from build import ARM_FLAGS, HERE, tool, run
from core import syms, build_core
from review_bundle import sha

sys.path.insert(0, str(HERE.parents[1]))
from qemu.test_flash_trace_board import BoardHarness, qemu_board

DEST = OUT/"qemu-ui"
DRAW = 0x01200000
RECORD = 0x01240000


def renderer(sdk):
    core = sdk/"firmware/core"
    src = (core/"s1_ui_render.c").read_text(encoding="utf8")
    # Replace only the platform boundary in a local test compilation, never the SDK.
    def body(code, signature, replacement):
        first = code.index("{",code.index(signature))
        last = code.index("\n}",first)
        return code[:first+1]+"\n"+replacement+code[last:]
    src = body(src,"static int fdl_is_sc(","    return chinese;")
    src = body(src,"static void draw_rect(", """
    Cmd *c = next();
    c->kind = mode; c->x=x; c->y=y; c->w=w; c->h=h; c->color=rgba;
    """)
    src = body(src,"static void draw_text_ex(", """
    Cmd *c = next();
    c->kind = 3 + centered; c->x=x; c->y=y_pos; c->w=sz; c->color=rgba;
    char tmp[128];
    const char *s = resolve_bilingual(utf8,tmp,128);
    unsigned i=0;
    while (s[i] && i<127) {c->text[i]=s[i]; ++i;}
    c->text[i]=0;
    """)
    for line in ("FW_VG_SETFV(VG_CLEAR_COLOR, 4, clr);","FW_VG_CLEAR(0, surf_h - clr_h, vp_w, clr_h);"):
        assert line in src
        src=src.replace(line,"")
    code = """
#include <stdint.h>
typedef struct { int kind,x,y,w,h; unsigned color; char text[128]; } Cmd;
static unsigned count, chinese;
static Cmd *next(void) {
    Cmd *start=(Cmd *)0x01240000u;
    return start+(count<127?count++:127);
}
""" + src + """
unsigned capture(unsigned zh, unsigned toast, unsigned w, unsigned h) {
    count=0;
    chinese=zh;
    render_menu_panel(h,w,h,s1_ui_get_state());
    if(toast)render_toast(h,w,h);
    return count;
}
"""
    source=DEST/"capture.c"
    source.write_text(code,encoding="utf8")
    elf=DEST/"capture.elf"
    run(tool("gcc"),*ARM_FLAGS,"-Wno-unused-function","-Wno-unused-variable",
        "-Wno-unused-parameter","-I"+str(core),"-I"+str(core.parent/"abi"),
        "-nostdlib","-Wl,--gc-sections","-Wl,-e,capture","-Wl,-Ttext="+hex(DRAW),
        "-Wl,--just-symbols="+str(OUT/"core252/test.elf"),source,"-o",elf)
    run(tool("objcopy"),"-O","binary",elf,DEST/"capture.raw")
    return syms(elf)["capture"]


class LCD(BoardHarness,unittest.TestCase):
    def start(self,addr):
        self.qemu=qemu_board()
        if not self.qemu:
            raise RuntimeError("Set MC892_BOARD_QEMU to the mc892 QEMU binary")
        self.image=b"\0"*4
        self.syms={"g_flash_trace":0x250000,"capture":addr}
        self.start_board()
        self.rsp.write(DRAW,(DEST/"capture.raw").read_bytes())
        self.last={}

    def snapshot(self,c):
        for base,size in [(CORE,0x40000),(BASE-5*SLOT,6*SLOT),(0x026d6000,0x1000),(0x026e9000,0x1000)]:
            for pos in range(base,base+size,1024):
                chunk=c.bytes(pos,1024)
                if self.last.get(pos,bytes(1024))!=chunk:
                    self.rsp.write(pos,chunk)
                    self.last[pos]=chunk

    def frame(self,name,toast=False,zh=True,w=1024,h=682):
        count=self.call("capture",int(zh),int(toast),w,h)
        assert 10<count<127,count
        raw=self.rsp.read(RECORD,count*152)
        lines=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" style="background:#080a0e">']
        labels=[]
        for kind,x,y,a,b,color,data in struct.iter_unpack("<5iI128s",raw):
            col=f"#{color:08x}"
            if kind in (1,2):
                ink=f'fill="{col}"' if kind==2 else f'stroke="{col}" fill="none"'
                lines.append(f'<rect x="{x}" y="{y}" width="{a}" height="{b}" {ink}/>')
            else:
                assert kind in (3,4)
                s=data.split(b"\0")[0].decode()
                labels.append(s)
                center=kind==4
                align="middle" if center else "start"
                cy=y if center else y+a//2
                lines.append(f'<text x="{x}" y="{cy}" text-anchor="{align}" dominant-baseline="central" font-size="{a}" font-family="Microsoft YaHei, sans-serif" fill="{col}">{html.escape(s)}</text>')
        lines.append("</svg>")
        (DEST/(name+".svg")).write_text("\n".join(lines),encoding="utf8")
        print(name,count," | ".join(labels[8:20]))
        return labels


def main(sdk,stock):
    DEST.mkdir(exist_ok=True)
    assert sha(stock.read_bytes())=="df79981877e6b88cb312531fd02c95ab1ea1e064224c19cc0df9046a0043339f"
    build_core(sdk,"core252")
    addr=renderer(sdk)
    with zipfile.ZipFile(stock) as z:
        c=Core(variant="core252",listing=z.read("S1_PLUG.LST")+b"FLASH.S1P\r\n",
               plugins={n:z.read(n) for n in z.namelist() if n.endswith(".S1P")})
    c.fs[CAM+"S1_BAK.BIN"]=b""
    for hardware,value in [(0x4ad4be,0),(0x4ab0ce,0),(0x48f662,1)]:
        c.u.mem_map(hardware & ~4095,4096)
        c.u.hook_add(UC_HOOK_CODE,c.intercept,lambda *_,v=value:v,hardware,hardware)
    c.load()
    assert (c.word(STATE+20),c.word(STATE+24))==(6,0)
    c.call("s1_ui_open_menu")
    c.button(*[2]*5,8)
    assert c.labels()[0]=="自动闪光采集并存卡"
    lcd=LCD()
    try:
        lcd.start(addr)
        lcd.snapshot(c)
        first=lcd.frame("off")
        assert all(s in first for s in ("按 SET 开启","FLASH","REMOTE","BACKUP","手动记录","拍摄工具"))
        assert "Press SET to start" in lcd.frame("english",zh=False)
        c.button(16)
        c.tick(c.ms+80)
        lcd.snapshot(c)
        assert "正常拍照即可" in lcd.frame("enabled",True)
        c.photo(c.ms+100)
        c.tick(c.ms+80)
        lcd.snapshot(c)
        assert "等待存卡" in lcd.frame("waiting")
        c.tick(c.ms+5100)
        lcd.snapshot(c)
        saved=lcd.frame("saved",True)
        assert "1 组" in saved and not any(".SFT" in s for s in saved)
        assert "1 组" in lcd.frame("evf",w=1600,h=1200)
        c.photo(c.ms+100)
        c.tick(c.ms+80)
        c.write_file=lambda *_:0
        c.tick(c.ms+5100)
        lcd.snapshot(c)
        assert "已暂停，关闭后手动导出" in lcd.frame("error",True)
    finally:
        lcd.doCleanups()


if __name__=="__main__":
    main(*(Path(p).resolve() for p in sys.argv[1:]))
