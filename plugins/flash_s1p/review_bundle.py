# SPDX-License-Identifier: GPL-2.0-only
"""Assemble local, pinned 0.2.0 review profiles. Never writes a card or release."""
import hashlib
import json
from pathlib import Path
import sys
import zipfile

from build import OUT
from s1p import parse

PINS = {
    "S1_DK.BIN": "29f36712af02533a77b8881229a76bc8e1dea998f1c30a81ba54b953aef58045",
    "FLASH.S1P": "92b42159d18cfad4ad585882fc5d7065b24a3f5d7d6ba07b9b26d60734e287c6",
    "REMOTE.S1P": "92618749be9e707095d4e8d50a59eb1ff876212cc41a369a4893e9b1a1e38380",
    "S1_WEB.ELF": "f9c0d4edb9f8ec8b0b8ea0d593f362f22eac99e4028f147c992ff7cbf5a739a3",
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def profile(sd, wifi):
    names = list(PINS) if wifi else ["S1_DK.BIN", "FLASH.S1P"]
    data = {n: ((OUT if n == "FLASH.S1P" else sd) / n).read_bytes() for n in names}
    for name, blob in data.items():
        if sha(blob) != PINS[name]:
            raise ValueError(f"{name}: not the reviewed build")
    parse(data["FLASH.S1P"], flash=True)
    if data["S1_DK.BIN"][64:] != (OUT / "core/test.raw").read_bytes():
        raise ValueError("Core differs from ARM simulation")
    if wifi:
        remote = parse(data["REMOTE.S1P"])
        if (remote.slot != 3 or bytes.fromhex(PINS["S1_WEB.ELF"]) not in remote.data or
                data["REMOTE.S1P"] != (OUT / "upstream/REMOTE.S1P").read_bytes()):
            raise ValueError("REMOTE or its companion differs from simulation build")
    data["S1_PLUG.LST"] = (b"REMOTE.S1P\r\n" if wifi else b"") + b"FLASH.S1P\r\n"
    return data


def pack(sd, target, wifi):
    name = "02-WiFi" if wifi else "01-Offline"
    data = profile(sd, wifi)
    pins = {n: [len(b), sha(b)] for n, b in data.items()}
    html = Path(__file__).with_name("review_check.html").read_text(encoding="utf8")
    html = html.replace("@PROFILE@", name).replace("@PINS@", json.dumps(pins))
    note = """FLASH 0.2.0-beta 本地复核版 · 未经真机验收 · 只用于已有正常引导的初代 DC-S1 / MC892 V2.40
不含机内引导器、NAND 更新或救砖工具。严禁当机身固件刷入。先备份原卡，保留可用的原卡不动。
只用独立测试卡，不合并旧插件或旧配置。关机并等写卡结束。只复制 sd_card 内文件到卡根目录。
重新插入电脑，从电脑打开 CHECK.html，选择同一张卡根目录的全部运行文件复核。FLASH.html 仅供离线查看日志。
先测 01-Offline。先验证菜单、退出、普通单拍和快门透传，再短记录、停止、导出、关机后回读 FLxxxxxx.SFT。
异常时停止测试，等写卡完成再正常关机，恢复原卡。请保留原始日志，勿上传机身备份、密钥或照片。
"""
    if wifi:
        note += """仅在 01 通过后独立测试 02。REMOTE.S1P 与 S1_WEB.ELF 必须一起更新，完全关机重启，勿沿用休眠进程。
只在隔离的可信网络使用。相机 HTTP 页面无认证，采集地址留空，未部署公网服务。先核实 /flash 可打开。
"""
    files = {"sd_card/"+n: b for n, b in data.items()}
    files.update({"CHECK.html": html.encode(), "README.txt": note.encode(),
                  "FLASH.html": (OUT / "FLASH.html").read_bytes()})
    dest = target / ("FLASH-" + name + "-review1.zip")
    with zipfile.ZipFile(dest, "w") as z:
        for n, b in files.items():
            z.writestr(zipfile.ZipInfo(n), b, compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(dest) as z:
        if z.testzip() or z.namelist() != list(files) or any(z.read(n) != b for n, b in files.items()):
            raise ValueError("ZIP round trip failed")
    return dest


if __name__ == "__main__":
    sd, target = map(Path, sys.argv[1:])
    target.mkdir(exist_ok=True, parents=True)
    results = [pack(sd, target, wifi) for wifi in (False, True)]
    sums = "".join(f"{sha(p.read_bytes())}  {p.name}\n" for p in results)
    (target / "SHA256SUMS.txt").write_text(sums, encoding="ascii", newline="\n")
    print(sums)
