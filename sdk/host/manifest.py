"""Manifest validation for the four shipped replay plugins."""
from pathlib import Path

from sdk.registry.verify import MEMBER_SHA256, REGISTRIES, ROOT, load_pinned, require, sha
from sdk.host.input import read_bytes

PLUGIN_CAPS = {"hud": 1, "lut": 2, "ptp": 4, "video": 8}
ABI = {"size": {"ilp32": 32, "lp64": 48}, "major": 1, "minor": 0}
PATH = Path(__file__).with_name("manifest.json")
MANIFEST_SHA256 = "a77e237aedccee77499d8cb42f3259bdacfc5915b268bee828c4bc577344b3f8"


def validate(doc):
    require(isinstance(doc, dict) and doc.keys() == {"schema", "target", "abi", "plugins"}
            and type(doc["schema"]) is int and doc["schema"] == 1, "invalid plugin manifest")
    require(doc["target"] == {"member_sha256": MEMBER_SHA256, "registry_sha256": REGISTRIES},
            "plugin target fingerprint mismatch")
    abi = doc["abi"]
    require(abi == ABI and all(type(abi[n]) is int for n in ("major", "minor"))
            and all(type(value) is int for value in abi["size"].values()), "invalid plugin ABI")
    plugins = doc["plugins"]
    require(isinstance(plugins, dict) and plugins.keys() == PLUGIN_CAPS.keys(), "invalid plugin IDs")
    for name, entry in plugins.items():
        require(isinstance(entry, dict) and entry.keys() ==
                {"caps", "source_sha256", "debugger_memory_writes", "guest_code_injected"}
                and type(entry["caps"]) is int and entry["caps"] == PLUGIN_CAPS[name]
                and entry["debugger_memory_writes"] is False and entry["guest_code_injected"] is False,
                "invalid plugin capabilities")
        digest = entry["source_sha256"]
        require(isinstance(digest, str) and len(digest) == 64
                and all(c in "0123456789abcdef" for c in digest), "invalid plugin digest")
    return plugins


def plugin_source(name, entry):
    require(name in PLUGIN_CAPS, "unknown plugin")
    source = read_bytes(ROOT / "sdk" / "plugins" / name / "plugin.py", 128 << 10)
    require(sha(source) == entry["source_sha256"], "plugin source fingerprint mismatch")
    return source


def load_manifest():
    return validate(load_pinned(PATH, MANIFEST_SHA256))
