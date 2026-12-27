# SPDX-License-Identifier: GPL-2.0-only
"""Build the five stock Lutista+ 2.5 plugins for the six-slot simulation.

The upstream SDK is read-only input. Its own build_blob() is pointed at this
plugin's ignored build/ directory so no SDK path is written.
"""
import importlib.util
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build import OUT, tool


PLUGINS = (
    # name, slot, declared ABI minor, upstream uses NEON for LUT only
    ("LUT", 0, 3, True),
    ("UNLOCK", 1, 3, False),
    ("TOOLS", 2, 3, False),
    ("REMOTE", 3, 5, False),
    ("BACKUP", 4, 1, False),
)


def build_upstream_plugins(sdk):
    script = sdk / "tools/build_lutista.py"
    if not script.is_file():
        raise ValueError(f"{script}: upstream SDK builder not found")
    dst = OUT / "upstream"
    work = dst / "work"
    work.mkdir(parents=True, exist_ok=True)
    spec = importlib.util.spec_from_file_location("flash_test_upstream_build", script)
    module = importlib.util.module_from_spec(spec)
    bytecode = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True  # never leave __pycache__ in the SDK tree
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = bytecode
    # Upstream intentionally writes only below its own root. Redirect all
    # generated headers, objects and blobs into this plugin's build output.
    module.BUILD_DIR = work
    module.SD_OUT = dst
    for attr, name in (("GCC", "gcc"), ("OBJCOPY", "objcopy"), ("OBJDUMP", "objdump"),
                       ("NM", "nm"), ("SIZE", "size")):
        setattr(module, attr, tool(name))
    module.build_linux_kstub()
    plugins = sdk / "firmware/plugins"
    # Hardened REMOTE builds pin the exact companion ELF at compile time.
    if 's1_web_pin.h' in (plugins / "remote_plugin.c").read_text(encoding="utf-8"):
        module.build_linux_web_elf(dst / "S1_WEB.ELF")
        if (hasattr(module, "build_flash_direct") and
                module._flash_collector_url() == module.FLASH_COLLECTOR):
            module.build_flash_direct(dst / "direct")
    paths = {}
    for name, slot, minor, neon in PLUGINS:
        out = dst / (name + ".S1P")
        module.build_blob(
            name=name, sources=[plugins / (name.lower() + "_plugin.c")],
            base_va=module.S1_PLUGIN_ARENA_VA + slot * module.S1_PLUGIN_SLOT_SIZE,
            max_size=module.S1_PLUGIN_SLOT_SIZE, entry_section=".text.plugin_init",
            entry_sym="plugin_init", hdr_magic=module.S1_PLUGIN_HDR_MAGIC,
            abi_minor=minor, out_file=out, allow_neon=neon)
        paths[name] = out
    (dst / "S1_PLUG.LST").write_bytes(b"".join(
        name.encode("ascii") + b".S1P\r\n" for name in paths))
    return paths


if __name__ == "__main__":
    import sys
    from build import DEFAULT_SDK
    paths = build_upstream_plugins(DEFAULT_SDK.resolve())
    print("built upstream simulation inputs:", ", ".join(sorted(paths)))
