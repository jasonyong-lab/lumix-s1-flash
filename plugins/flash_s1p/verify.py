# SPDX-License-Identifier: GPL-2.0-only
"""Repeatable development checks, all offline. No firmware image required."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from build import COMMON, DEFAULT_SDK, HERE, OUT, ROOT, build, check_sdk, run
from make_viewer import make_viewer
from s1p import parse

sys.path.insert(0, str(HERE / "tests"))
from core import build_core
from upstream import build_upstream_plugins


def host_test(sdk):
    gcc = shutil.which("gcc")
    if not gcc:
        try_bin = ROOT / ".build-tools/msys2/msys64/mingw64/bin"
        if (try_bin / "gcc.exe").is_file():
            os.environ["PATH"] = str(try_bin) + os.pathsep + os.environ["PATH"]
            gcc = str(try_bin / "gcc.exe")
    if not gcc:
        raise OSError("GCC with POSIX threads not found")
    exe = OUT / ("engine.exe" if os.name == "nt" else "engine")
    run(gcc, *COMMON, "-O2", "-DS1_HOST_TEST", "-pthread", "-I" + str(HERE),
        "-I" + str(check_sdk(sdk)), HERE / "tests/engine.c", HERE / "flash.c", HERE / "luma.c",
        "-o", exe)
    print(run(exe))


def check_pack():
    blob = (OUT / "FLASH.S1P").read_bytes()
    img = parse(blob, flash=True)
    if img.data != (OUT / "FLASH.raw").read_bytes():
        raise ValueError("different loadable image")
    for offset in [*range(64),64,len(blob)//2,len(blob)-1]:
        bad = bytearray(blob)
        bad[offset] ^= 0x80
        try:
            parse(bytes(bad), flash=True)
        except ValueError:
            continue
        if not 20<=offset<24:
            raise ValueError("unrecognized corrupted slot field " + str(offset))
        # BSS is bounded by the loader but is outside the payload checksum.
    print("PASS slot 5, exact payload, invalid header/entry and payload cases")


def verify(sdk, web=False, compat=None):
    # Cross compiler may need an ASCII scratch directory on Windows.
    OUT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OUT, prefix="cc-") as tmp:
        old = {k: os.environ.get(k) for k in ("TEMP","TMP","TMPDIR")}
        try:
            for k in old:
                os.environ[k] = tmp
            report = build(sdk)
            check_pack()
            host_test(sdk)
            build_core(sdk)
            # Six-slot integration uses the five stock 2.5 plugins, built by
            # upstream's own packer from the read-only SDK into build/upstream.
            build_upstream_plugins(sdk)
            if compat:
                build_core(compat,"core24")
        finally:
            for k,v in old.items():
                if v is None:
                    os.environ.pop(k,None)
                else:
                    os.environ[k] = v
    commands = [
        [sys.executable, "-B", "tests/arm.py"],
        ["node", "--test", "--test-reporter=spec", "tests/viewer.test.js"],
    ]
    if compat:
        commands.insert(1,[sys.executable, "-B", "tests/compat.py"])
        commands.insert(3,["node", "--test", "--test-reporter=spec", "tests/compat.test.js"])
    if web:
        commands.append([sys.executable, "-B", "tests/web.py"])
    for cmd in commands:
        subprocess.run(cmd, cwd=HERE, check=True)
    make_viewer()
    return report


if __name__=="__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sdk", type=Path, default=DEFAULT_SDK)
    ap.add_argument("--web", action="store_true", help="also run isolated headless Chrome tests")
    ap.add_argument("--compat-sdk",type=Path,
                    help="optional earlier upstream Core 2.4 source tree for upgrade comparison")
    args=ap.parse_args()
    verify(args.sdk.resolve(),args.web,args.compat_sdk.resolve() if args.compat_sdk else None)
