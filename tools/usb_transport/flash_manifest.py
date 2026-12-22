"""Build artifact manifest for the Stage-2 flash-trace recorder.

A build directory's manifest binds the exact .bin/.elf/.syms bytes together.
Tests compare the artifacts they actually loaded against this manifest, and
device reads refuse a local image whose manifest no longer matches.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

NAMES = ("bin", "elf", "syms")
MANIFEST = "stage2_v2.manifest.json"


def sha256_file(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_build(directory=None):
    if directory is None:
        directory = os.environ.get("S1_FLASH_TRACE_BUILD")
    if directory is None:
        directory = (Path(__file__).resolve().parents[2] /
                     "sdk/runtime/mnt_lut_v2/build")
    return Path(directory).resolve()


def build_manifest(directory=None):
    d = resolve_build(directory)
    files = {}
    missing = []
    for name in NAMES:
        p = d / f"stage2_v2.{name}"
        if not p.is_file():
            missing.append(str(p))
            continue
        files[name] = {"path": str(p), "size": p.stat().st_size,
                       "sha256": sha256_file(p)}
    if missing:
        raise FileNotFoundError("missing build artifacts: " + ", ".join(missing))
    return {"build_dir": str(d), "files": files}


def write_manifest(directory=None):
    m = build_manifest(directory)
    out = Path(m["build_dir"]) / MANIFEST
    out.write_text(json.dumps(m, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return m


def verify_manifest(directory=None):
    m = build_manifest(directory)
    path = Path(m["build_dir"]) / MANIFEST
    if not path.is_file():
        raise FileNotFoundError(f"build manifest missing: {path}")
    try:
        expected = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"unreadable build manifest {path}: {exc}") from exc
    if expected.get("build_dir") != m["build_dir"]:
        raise ValueError(f"build manifest directory mismatch: {expected.get('build_dir')} != {m['build_dir']}")
    exp_files = expected.get("files")
    if not isinstance(exp_files, dict):
        raise ValueError("build manifest has no files table")
    for name in NAMES:
        got, exp = m["files"][name], exp_files.get(name, {})
        if exp.get("sha256") != got["sha256"] or exp.get("size") != got["size"]:
            raise ValueError(
                f"build artifact mismatch for stage2_v2.{name} in {m['build_dir']}: "
                f"manifest={exp.get('sha256')} size={exp.get('size')} "
                f"actual={got['sha256']} size={got['size']}")
    return m


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--build", type=Path, help="build output directory")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--write", action="store_true", help="write manifest for --build")
    g.add_argument("--verify", action="store_true", help="verify artifacts against manifest")
    args = p.parse_args(argv)
    m = write_manifest(args.build) if args.write else verify_manifest(args.build)
    print(json.dumps(m, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
