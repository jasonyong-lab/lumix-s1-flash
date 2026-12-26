# SPDX-License-Identifier: GPL-2.0-only
"""Verify, package, and rebuild the release from its own shipped source.

This only writes local files. It never opens a camera, a card, or the network.
"""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from build import DEFAULT_SDK, HERE, OUT, tool
from verify import verify

VERSION = "0.2.0-beta"
PACKAGE = f"FLASH.S1P-{VERSION}"
ZIP_NAME = PACKAGE + ".zip"
DIST = HERE / "dist"

SOURCE_FILES = (
    "review_bundle.py", "review_check.html",
    "build.py", "release.py", "verify.py", "make_viewer.py", "s1p.py",
    "flash.c", "flash.h", "plugin.c", "plugin.h", "menu.c", "export.c",
    "luma.c", "observe.c", "runtime.c", "plugin.ld",
)

NOTICE = """FLASH.S1P {version} — DC-S1 离机闪光数据记录插件

本发行包新增的插件源码、离线查看器、测试与构建脚本：
    GPL-2.0-only，完整许可见 COPYING。

随包提供的 SDK 头文件来自 qh7574/s1-mod-lutista-plus 的本地 fork
（main 447233bfe2fcf6dc70c77f3115c5e119a62c3bf6），
位于 references/lutista-plus-fork/，适用 GPL-2.0-or-later，
原许可见 references/lutista-plus-fork/LICENSE。上游项目及其作者
不为本插件、真机适用性或运行结果作担保。

机内引导来自 qh7574/lumix-s1-devkit，卡端 Core 与 SDK 来自
qh7574/s1-mod-lutista-plus。本发行包不包含引导器、Core、
原厂固件、机身备份或密钥，与 Panasonic 及闪光灯厂商无官方隶属关系。

本包只通过离线测试。尚未在真机验收，未证明能缩短曝光延迟、
提高实际连拍帧率或减少漏闪。请先读 README.md 与 QUICKSTART.txt。
"""


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def repo_file(*parts):
    for parent in HERE.parents:
        candidate = parent.joinpath(*parts)
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(str(Path(*parts)))


def copy_sources(stage):
    source = stage / "source"
    source.mkdir(parents=True)
    for name in SOURCE_FILES:
        shutil.copy2(HERE / name, source / name)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache")
    for name in ("viewer", "tests"):
        shutil.copytree(HERE / name, source / name, ignore=ignore)
    return source


def write_zip(stage, destination):
    files = sorted(path for path in stage.rglob("*") if path.is_file())
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in files:
            name = path.relative_to(stage.parent).as_posix()
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, path.read_bytes(), compresslevel=9)


def rebuild_from_zip(archive_path, expected):
    with zipfile.ZipFile(archive_path) as archive:
        bad = archive.testzip()
        if bad is not None:
            raise ValueError(f"corrupt zip member: {bad}")
        with tempfile.TemporaryDirectory(dir=OUT, prefix="rebuild-") as tmp:
            archive.extractall(tmp)
            stage = Path(tmp) / PACKAGE
            source = stage / "source"
            scratch = Path(tmp) / "scratch"
            scratch.mkdir()
            env = os.environ.copy()
            # Inside the archive there is no checkout .build-tools. Put the
            # already located cross compiler on PATH for the shipped build.
            env["PATH"] = str(Path(tool("gcc")).parent) + os.pathsep + env.get("PATH", "")
            for key in ("TEMP", "TMP", "TMPDIR"):
                env[key] = str(scratch)
            proc = subprocess.run(
                [sys.executable, "-B", "build.py"], cwd=source, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                encoding="utf-8", errors="replace",
            )
            if proc.returncode:
                raise RuntimeError(f"shipped source rebuild failed:\n{proc.stdout}\n{proc.stderr}")
            rebuilt = (source / "build" / "FLASH.S1P").read_bytes()
            if rebuilt != expected:
                raise ValueError("shipped source rebuilt to a different FLASH.S1P")
            if (stage / "FLASH.html").read_bytes() != (OUT / "FLASH.html").read_bytes():
                raise ValueError("packaged viewer differs from the generated offline viewer")
            print(f"PASS clean rebuild from zip: {len(rebuilt)} B, identical bytes")


def make_release(sdk, compat, destination=DIST):
    destination = destination.resolve()
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError(f"Refusing to replace existing assets in {destination}. Use --output with a fresh directory.")
    verify(sdk, web=True, compat=compat)
    blob = (OUT / "FLASH.S1P").read_bytes()
    html = (OUT / "FLASH.html").read_text(encoding="utf-8")
    if hashlib.sha256(blob).hexdigest() not in html:
        raise ValueError("viewer does not embed the current FLASH.S1P digest")
    # Do not recursively delete an existing release (including the Wi-Fi
    # and collector bundles). Recheck after verification in case of a race.
    destination.mkdir(parents=True, exist_ok=True)
    if any(destination.iterdir()):
        raise ValueError(f"Output directory is no longer empty: {destination}")
    stage = destination / PACKAGE
    stage.mkdir()
    shutil.copy2(OUT / "FLASH.S1P", stage / "FLASH.S1P")
    shutil.copy2(OUT / "FLASH.html", stage / "FLASH.html")
    for name in ("README.md", "DATA.md", "QUICKSTART.txt", "DEVELOPMENT.md"):
        shutil.copy2(HERE / name, stage / name)
    shutil.copy2(repo_file("LICENSES", "GPL-2.0.txt"), stage / "COPYING")
    (stage / "NOTICE.txt").write_text(NOTICE.format(version=VERSION), encoding="utf-8", newline="\n")
    copy_sources(stage)
    upstream = sdk.resolve()
    # Keep the bundled SDK at the path build.py discovers by default.  The
    # archive rebuild below has no checkout around it: a differently named
    # references/ directory makes a verified release fail at the last step.
    bundled_sdk = stage / "references" / "lutista-plus-fork"
    shutil.copytree(upstream / "firmware" / "abi", bundled_sdk / "firmware" / "abi")
    shutil.copy2(upstream / "LICENSE", bundled_sdk / "LICENSE")
    archive_path = destination / ZIP_NAME
    write_zip(stage, archive_path)
    rebuild_from_zip(archive_path, blob)
    shutil.copy2(OUT / "FLASH.S1P", destination / "FLASH.S1P")
    shutil.copy2(OUT / "FLASH.html", destination / "FLASH.html")
    sums = "\n".join(f"{sha256(destination / name)}  {name}" for name in
                     ("FLASH.S1P", "FLASH.html", ZIP_NAME)) + "\n"
    (destination / "SHA256SUMS.txt").write_text(sums, encoding="ascii", newline="\n")
    print(sums, end="")
    print(f"PASS release assets in {destination}")
    return destination


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sdk", type=Path, default=DEFAULT_SDK, help="Lutista+ Core 2.5 source tree")
    ap.add_argument("--compat-sdk", type=Path, help="optional earlier Core 2.4 source tree")
    ap.add_argument("--output", type=Path, default=DIST, help="empty or new release directory")
    args = ap.parse_args()
    try:
        make_release(args.sdk.resolve(), args.compat_sdk.resolve() if args.compat_sdk else None, args.output)
    except (OSError, ValueError, RuntimeError) as exc:
        sys.exit(str(exc))
