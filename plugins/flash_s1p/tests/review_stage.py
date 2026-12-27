# SPDX-License-Identifier: GPL-2.0-only
"""Run the fork staging helper as isolated Thumb code with simulated I/O."""
from pathlib import Path
import sys
import tempfile
import zipfile

from arm import Core, CAM, WORK, OUT
from build import ARM_FLAGS, run, tool

fw = Path(sys.argv[1]).resolve() / "firmware"
headers = OUT / "upstream/work"
with zipfile.ZipFile(sys.argv[2]) as z:
    elf = z.read("sd_card/S1_WEB.ELF")
    if elf == (OUT / "upstream/direct/S1_WEB.ELF").read_bytes():
        headers = headers / "direct"
with tempfile.TemporaryDirectory(dir=OUT) as tmp:
    d = Path(tmp)
    src = d / "stage.c"
    src.write_text("""
#include "s1_sdk_abi.h"
#include "s1_web_pin.h"
#include "s1_linux_bridge_abi.h"
#include "remote_stage.h"
int test_entry(const S1SdkApi *api, uint32_t *h, uint8_t *io, uint8_t *dst) {
    return stage_web(api,h,io,2048,1,dst);
}
""", encoding="ascii")
    run(tool("gcc"), *ARM_FLAGS, "-I"+str(fw/"abi"), "-I"+str(fw/"plugins"),
        "-I"+str(headers), "-nostdlib", "-Wl,-Ttext=0x03010000,-e,test_entry",
        src, "-o", d/"stage.elf", cwd=d)
    run(tool("objcopy"), "-O", "binary", d/"stage.elf", d/"stage.bin", cwd=d)
    code = (d/"stage.bin").read_bytes()
c = Core()
c.load()
addr, handle, io, dst = WORK+0x10000, WORK+0x3000, WORK+0x4000, 0xa1100000
c.u.mem_write(addr, code)
for case, data in [("paired",elf), ("truncated",elf[:-1]), ("oversize",elf+b"x"),
                   ("bit-flip",elf[:-1]+bytes([elf[-1]^1])), ("empty",b"")]:
    c.fs[CAM+"S1_WEB.ELF"] = data
    c.handles[handle] = (CAM+"S1_WEB.ELF", 0, 0)
    c.u.mem_write(dst-1, b"!"*(len(elf)+2))
    rc = c.call(addr,c.s["g_sdk_api"],handle,io,dst)
    assert rc == (0 if case=="paired" else 0xfffffffc), (case,rc)
    assert c.bytes(dst-1,1)==c.bytes(dst+len(elf),1)==b"!" and not c.handles
    if len(data)!=len(elf):
        assert c.bytes(dst,len(elf))==b"!"*len(elf)
    else:
        assert c.bytes(dst,len(elf))==data
    print("PASS",case,"rc",rc if not rc else rc-2**32)
