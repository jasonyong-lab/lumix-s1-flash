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
    "REMOTE.S1P": "ea82e62df45258200ff656d5afe31a8c42b5964385d981b156ca58b90cd103d9",
    "S1_WEB.ELF": "817fd05dcb75b47d607f4e46de4591720829dbfd42bdf0ce6cab2365ab1e18ef",
}


# A separately verified private build. Do not put a collector URL or token here.
PRESET_PINS = {
    **PINS,
    "REMOTE.S1P": "9150306ebed11e21bd07f321892ee4f78778371b66b96c353822bfadc74e2de0",
    "S1_WEB.ELF": "ae5be6f58355cc0de0b3749592765c7378ba5a19b4b3bf33883189ef9d95f835",
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def profile(sd, wifi):
    names = list(PINS) if wifi else ["S1_DK.BIN", "FLASH.S1P"]
    data = {n: ((OUT if n == "FLASH.S1P" else sd) / n).read_bytes() for n in names}
    pins = PRESET_PINS if wifi and sha(data["S1_WEB.ELF"]) == PRESET_PINS["S1_WEB.ELF"] else PINS
    for name, blob in data.items():
        if sha(blob) != pins[name]:
            raise ValueError(f"{name}: not the reviewed build")
    parse(data["FLASH.S1P"], flash=True)
    if data["S1_DK.BIN"][64:] != (OUT / "core/test.raw").read_bytes():
        raise ValueError("Core differs from ARM simulation")
    if wifi:
        remote = parse(data["REMOTE.S1P"])
        if (remote.slot != 3 or bytes.fromhex(pins["S1_WEB.ELF"]) not in remote.data or
                data["REMOTE.S1P"] != (OUT / "upstream/REMOTE.S1P").read_bytes()):
            raise ValueError("REMOTE or its companion differs from simulation build")
    data["S1_PLUG.LST"] = (b"REMOTE.S1P\r\n" if wifi else b"") + b"FLASH.S1P\r\n"
    return data


def archive_name(data, wifi):
    if not wifi:
        return "FLASH-01-Offline-review2.zip"
    preset = sha(data["S1_WEB.ELF"]) == PRESET_PINS["S1_WEB.ELF"]
    return "FLASH-02-WiFi-review2" + ("-configured" if preset else "") + ".zip"


def pack(sd, target, wifi):
    name = "02-WiFi" if wifi else "01-Offline"
    data = profile(sd, wifi)
    preset = wifi and sha(data["S1_WEB.ELF"]) == PRESET_PINS["S1_WEB.ELF"]
    if preset:
        name += "-configured"
    pins = {n: [len(b), sha(b)] for n, b in data.items()}
    html = Path(__file__).with_name("review_check.html").read_text(encoding="utf8")
    html = html.replace("@PROFILE@", name).replace("@PINS@", json.dumps(pins))
    note = """FLASH 0.2.0-beta review2 复核版 · 未经真机验收 · 只用于已有正常引导的初代 DC-S1 / MC892 V2.40
不含机内引导器、NAND 更新或救砖工具。严禁当机身固件刷入。先备份原卡，保留可用的原卡不动。
只用独立测试卡，不合并旧插件或旧配置。关机并等写卡结束。只复制 sd_card 内文件到卡根目录。
重新插入电脑，从电脑打开 CHECK.html，选择同一张卡根目录的全部运行文件复核。FLASH.html 仅供离线查看日志。
先测 01-Offline。先验证菜单、退出、普通单拍和快门透传，再短记录、停止、导出、关机后回读 FLxxxxxx.SFT。
异常时停止测试，等写卡完成再正常关机，恢复原卡。请保留原始日志，勿上传机身备份、密钥或照片。
"""
    if wifi:
        note += """仅在 01 通过后独立测试 02。REMOTE.S1P 与 S1_WEB.ELF 必须一起更新，完全关机重启，勿沿用休眠进程。
只在隔离的可信网络使用。相机 HTTP 页面无认证。核实 /flash 页面和完整目标路径，只输入专用的只写上传码。
同意后选择并上传 SFT，收到匹配的回执再结束。保留卡上原件。
"""
        note += ("已预填采集地址，供项目组私下测试，请勿公开转发。\n" if preset
                 else "通用版未预填采集地址，请向项目负责人索取。\n")
    files = {"sd_card/"+n: b for n, b in data.items()}
    files.update({"CHECK.html": html.encode(), "README.txt": note.encode(),
                  "FLASH.html": (OUT / "FLASH.html").read_bytes()})
    files["COPYING"] = (Path(__file__).resolve().parents[2]/"LICENSES/GPL-2.0.txt").read_bytes()
    files["SOURCE.txt"] = ("""GPL-2.0-only FLASH and GPL-2.0-or-later Lutista+ components
FLASH: https://github.com/jasonyong-lab/lumix-s1-flash/tree/main/plugins/flash_s1p
Core / REMOTE / Web: https://github.com/jasonyong-lab/s1-mod-lutista-plus/tree/208fdb910991957e2a40af1f6d15b1bf2f467606
Build instructions: plugins/flash_s1p/DEVELOPMENT.md
""").encode()
    dest = target / archive_name(data, wifi)
    with zipfile.ZipFile(dest, "x") as z:
        for n, b in files.items():
            z.writestr(zipfile.ZipInfo(n), b, compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(dest) as z:
        if z.testzip() or z.namelist() != list(files) or any(z.read(n) != b for n, b in files.items()):
            raise ValueError("ZIP round trip failed")
    return dest


if __name__ == "__main__":
    sd, target = map(Path, sys.argv[1:])
    target.mkdir(exist_ok=True, parents=True)
    if any(target.iterdir()):
        raise ValueError("Use a new empty directory for the review profiles")
    profile(sd, True)  # reject a mismatched pair before writing either archive
    results = [pack(sd, target, wifi) for wifi in (False, True)]
    sums = "".join(f"{sha(p.read_bytes())}  {p.name}\n" for p in results)
    (target / "SHA256SUMS.txt").write_text(sums, encoding="ascii", newline="\n")
    print(sums)
