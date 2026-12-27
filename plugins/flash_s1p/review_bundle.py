# SPDX-License-Identifier: GPL-2.0-only
"""Assemble three pinned review profiles. Never writes a card or a release."""
import hashlib
import json
from pathlib import Path
import sys
import zipfile

from build import OUT
from s1p import parse

MODES = ("01-Offline", "02-WiFi", "03-Direct")
ADDON = "FLASH-LutistaPlus-2.5.2.zip"
ORIGINAL_LIST = (b"# Lutista+ Plugin List (DC-S1 V2.40)\r\nLUT.S1P\r\nUNLOCK.S1P\r\n"
                 b"TOOLS.S1P\r\nREMOTE.S1P\r\nBACKUP.S1P\r\n")
COLLECTOR = "https://xn--29s59y3n6a.site/flash"
SDK_REV = "781571ecd0fdc99e905a7120b216e7cd4536f03c"
PINS = {
    "S1_DK.BIN": "29f36712af02533a77b8881229a76bc8e1dea998f1c30a81ba54b953aef58045",
    "FLASH.S1P": "e97cf99d14878f5712c73727db7ad59860d3bbf5a14762a7f6e7b4ed7fccb628",
    "REMOTE.S1P": "9bc379dfc206c0b2a508aef1f5906807ad405b2323abdd8ff23a909306e9ba28",
    "S1_WEB.ELF": "324c8dc22ca4e684e6fd63ccdb41962ba4599b4ab262ad1ed08a467d665018c3",
}
DIRECT_PINS = {
    **PINS,
    "REMOTE.S1P": "eedb23d0a5265fddbeb0a46e45029cb4e946a1f18c56efc40cda856c30608535",
    "S1_WEB.ELF": "60c9528b247a1b39e2acfb5f1f3dcb599e810ff265dc2e8f98f8569525919009",
}
SETUP = f"""
<section id="setup" hidden>
<h2>首次设置闪光直传</h2>
<p>目标为 <code id="base">{COLLECTOR}</code>（杨宇轩.site）。配置文件只在本机生成。请输入项目提供的专用只写上传码，切勿填写相机或 Wi-Fi 密码。</p>
<label>上传码<input id="code" type="password" autocomplete="off" spellcheck="false" autocapitalize="off" placeholder="仅限专用上传码"></label>
<p>打开机内 REMOTE 的“联网并上传闪光记录”后，将发送这张卡根目录里已有及新保存的合格 FLASH 记录，含按键和 JPEG 时间、设置、测试标签及可选亮度统计，供项目组下载分析。启用自动采集时也可能包含未闪光的拍摄事件。照片和视频不会上传。不想分享的记录请先移出测试卡。</p>
<label><input type="checkbox" id="consent"> 我同意按上述范围自动上传，并了解 FLASH.UPL 明文保存上传码。</label>
<button id="save" disabled>保存 FLASH.UPL 到测试卡</button>
<strong id="notice" aria-live="polite"></strong>
<p>拍摄结束后请在机内关闭上传。完全关机后可移除 FLASH.UPL 撤销这张卡的设置。不要分享配置文件或整卡镜像。如有泄露，请项目管理员撤销上传码。</p>
</section>
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def profile(sd, direct, mode):
    if mode not in MODES:
        raise ValueError(mode)
    wireless = mode != MODES[0]
    pins = DIRECT_PINS if mode == MODES[2] else PINS
    data = {"S1_DK.BIN": (sd/"S1_DK.BIN").read_bytes(), "FLASH.S1P": (OUT/"FLASH.S1P").read_bytes()}
    if wireless:
        src = direct if mode == MODES[2] else sd
        checked = OUT/"upstream"/("direct" if mode == MODES[2] else "")
        for n in ("REMOTE.S1P", "S1_WEB.ELF"):
            data[n] = (src/n).read_bytes()
            if data[n] != (checked/n).read_bytes():
                raise ValueError(f"{mode} {n} differs from simulation build")
        remote = parse(data["REMOTE.S1P"])
        if remote.slot != 3 or bytes.fromhex(pins["S1_WEB.ELF"]) not in remote.data:
            raise ValueError("wrong slot or unpaired companion")
    for n, blob in data.items():
        if sha(blob) != pins[n]:
            raise ValueError(f"{n}: not the reviewed build")
    parse(data["FLASH.S1P"], flash=True)
    if data["S1_DK.BIN"][64:] != (OUT / "core/test.raw").read_bytes():
        raise ValueError("Core differs from ARM simulation")
    data["S1_PLUG.LST"] = (b"REMOTE.S1P\r\n" if wireless else b"") + b"FLASH.S1P\r\n"
    return data


def archive_name(mode):
    return f"FLASH-{mode}-review7.zip"


def pack(target, name, data):
    pins = {n: [len(b), sha(b)] for n, b in data.items()}
    html = Path(__file__).with_name("review_check.html").read_text(encoding="utf8")
    html = html.replace("@PROFILE@", name).replace("@PINS@", json.dumps(pins))
    html = html.replace("@SETUP@", SETUP if name == MODES[2] else "")
    note = f"""FLASH 0.2.0-beta.7 · {name} · 未经真机验收
仅供已有正常引导的初代 DC-S1 / MC892 V2.40。严禁当机身固件刷入。请保留原卡，使用独立空白测试卡。
完全关机，等写卡结束。只复制 sd_card 里的文件到卡根目录，请勿混搭旧版本、其他插件或配置。
重新插入电脑，从电脑打开 CHECK.html，选中卡根目录的全部运行文件复核。FLASH.html 供离线查看。
首次先用 01-Offline 验证菜单、正常单拍、快门透传及导出。通过后再选一个联网包独立测试。
升级后首次需重新开启。开关独立保存在 FLAUTO.CFG，关闭未保存时按 SET 重试，重启仍可能恢复。
在 FLASH 打开“自动闪光采集并存卡”，正常拍照即可，无需手动开始或停止。松开快门后约 5 秒没有新事件，会自动存卡并继续等待下一组。
首次默认关闭。机身按 SET 开关后等“正在保存设置”消失，同卡重启保留选择。开启时会记录所有符合条件的 JPEG 主图事件，无法判断闪光灯是否实际触发。只在测试期间开启，建议使用普通 JPEG。每组最多 512 条事件，超量会标记溢出，写卡期间可能漏记。成功不弹窗，等 FLASH 中 “本次自动存卡”组数增加且写卡灯熄灭再关机。看到“等待存卡”或“存卡中”时请勿关机。关闭采集会尝试保存最后一组，写卡失败会暂停采集并保留内存记录，请关机前关闭自动采集并重试导出。“设置未保存”表示设置未存妥，重启请复核开关。
手动模式也可先停录回看，再手动导出。日志为卡根目录的 FLxxxxxx.SFT。
出现异常请停止测试，等写卡完成再正常关机，恢复原卡。请勿共享机身备份、整卡、密钥或照片。
"""
    if name == MODES[1]:
        note += f"""网页备选版 · {COLLECTOR}
只用可信隔离网络，相机 HTTP 页面无认证。卡上不能有 FLASH.UPL。打开 http://相机IP:8080/flash，
核对预填目标，输入专用只写上传码，勾选 SFT 并同意上传。适合手选文件和补充灯具信息。
"""
    if name == MODES[2]:
        note += f"""相机直传实验版 · {COLLECTOR}
首次在本地 CHECK.html 验卡并同意后生成 FLASH.UPL，放在同一测试卡根目录。文件含明文上传码，请妥善保管。
开机，在 REMOTE 的“外部 Wi-Fi 设置”填路由器或手机热点信息。按原作者要求开启相机蓝牙，确认日期时间正确。
每次打开 REMOTE → 联网并上传闪光记录，服务器 HTTPS 检查通过后才发送。空闲每 12 至 48 秒检查新文件。无需手机网页。本包不启动网页服务或相机热点。
自动发送所有符合要求的已有及新增 SFT，最多 256 条。只读卡，保留原件。OK 是本次已获匹配回执数，SKIP 是跳过数。
重连会重新核验旧记录，后端按 SHA-256 去重。错误时核对上传码、外网、相机时间或证书，关闭再打开以重试。
关闭该开关即停止后续上传，已发出的请求可能已经入库。完全关机后从卡上删除 FLASH.UPL 可撤销配置。
需真机验证外网、DNS、相机自带 curl 和 TLS 1.2。不能直传时可另用 02 网页版或离线导出，切勿关闭证书校验。
"""
    files = {"sd_card/"+n: b for n, b in data.items()}
    files.update({"CHECK.html": html.encode(), "README.txt": note.encode(),
                  "FLASH.html": (OUT / "FLASH.html").read_bytes()})
    files["COPYING"] = (Path(__file__).resolve().parents[2]/"LICENSES/GPL-2.0.txt").read_bytes()
    files["SOURCE.txt"] = (f"""GPL-2.0-only FLASH and GPL-2.0-or-later Lutista+ components
FLASH https://github.com/jasonyong-lab/lumix-s1-flash/tree/v0.2.0-beta.7/plugins/flash_s1p
Core / REMOTE / Web https://github.com/jasonyong-lab/s1-mod-lutista-plus/tree/{SDK_REV}
Build instructions in plugins/flash_s1p/DEVELOPMENT.md
""").encode()
    dest = target / archive_name(name)
    with zipfile.ZipFile(dest, "x") as z:
        for n, b in files.items():
            z.writestr(zipfile.ZipInfo(n), b, compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(dest) as z:
        if z.testzip() or z.namelist() != list(files) or any(z.read(n) != b for n, b in files.items()):
            raise ValueError("ZIP round trip failed")
    return dest


def pack_addon(target, flash):
    # Only for existing, unmodified v2.5.2 installations. Never distribute
    # an old Core or replace stock REMOTE when adding local capture.
    addon = target / ADDON
    with zipfile.ZipFile(addon, "x") as z:
        for name, payload in (("FLASH.S1P", flash),
                              ("S1_PLUG.LST", ORIGINAL_LIST + b"FLASH.S1P\r\n")):
            z.writestr(zipfile.ZipInfo(name), payload, compress_type=zipfile.ZIP_DEFLATED)
    return addon


if __name__ == "__main__":
    sd, direct, target = map(Path, sys.argv[1:])
    target.mkdir(exist_ok=True, parents=True)
    if any(target.iterdir()):
        raise ValueError("Use a new empty directory for the review profiles")
    checked = {m: profile(sd, direct, m) for m in MODES}
    results = [pack(target, m, data) for m, data in checked.items()]
    results.append(pack_addon(target, checked[MODES[0]]["FLASH.S1P"]))
    sums = "".join(f"{sha(p.read_bytes())}  {p.name}\n" for p in results)
    (target / "SHA256SUMS.txt").write_text(sums, encoding="ascii", newline="\n")
    print(sums)
