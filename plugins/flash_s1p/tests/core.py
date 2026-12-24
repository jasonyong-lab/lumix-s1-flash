# SPDX-License-Identifier: GPL-2.0-only
"""Compile the upstream Core unmodified, as a simulation fixture only."""
from functools import cache
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build import ARM_FLAGS, DEFAULT_SDK, HERE, OUT, check_sdk, run, tool


def build_core(sdk, variant="core"):
    abi = check_sdk(sdk)
    core = sdk / "firmware/core"
    dst = OUT / variant
    dst.mkdir(exist_ok=True, parents=True)
    objects = []
    gcc = tool("gcc")
    for name in ("core_main", "hook", "kv", "key", "ui_mgr", "ui_render",
                 "fs", "heap", "style", "photo", "sched"):
        obj = dst / (name + ".o")
        src = core / ("s1_" + name + ".c")
        run(gcc, *ARM_FLAGS, "-I" + str(abi), "-I" + str(core),
            "-c", src, "-o", obj)
        objects.append(obj)
    elf = dst / "test.elf"
    run(gcc, *ARM_FLAGS, "-nostdlib", "-Wl,--gc-sections", "-T", HERE / "tests/core.ld",
        *objects, "-o", elf)
    run(tool("objcopy"), "-O", "binary", elf, dst / "test.raw")


@cache
def syms(elf):
    return {name: int(address, 16) for address, _, name in
            (line.split() for line in run(tool("nm"), "-n", elf).splitlines())}


if __name__ == "__main__":
    build_core(DEFAULT_SDK.resolve())
