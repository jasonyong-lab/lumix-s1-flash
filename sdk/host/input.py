"""Bounded, immutable input for the offline snapshot bridge."""
import hashlib
import json
import math
import os
import stat
from types import MappingProxyType

# Python creates non-inheritable descriptors on Windows as well.
READ_FLAGS = os.O_RDONLY | (os.O_BINARY if os.name == "nt" else os.O_NONBLOCK | os.O_CLOEXEC)
MAX_INPUT = 16 << 20
MAX_SNAPSHOTS = 64
UNKNOWN = "UNKNOWN"
PROVENANCE_FLAGS = ("debugger_memory_writes", "guest_code_injected")


def read_bytes(path, limit=MAX_INPUT):
    flags = READ_FLAGS
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("input must be a bounded regular file")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("input exceeds byte limit")
    return data


def parse_json(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def invalid(_):
        raise ValueError("nonfinite JSON number")

    def finite(token):
        value = float(token)
        if not math.isfinite(value):
            return invalid(token)
        return value

    try:
        value = json.loads(data, object_pairs_hook=unique, parse_constant=invalid, parse_float=finite)
    except (RecursionError, UnicodeError) as error:
        raise ValueError("invalid JSON nesting or encoding") from error
    return value


def uint(value, upper=0xFFFFFFFF):
    return type(value) is int and 0 <= value <= upper


def check_provenance(value, expected_firmware):
    from collections.abc import Mapping

    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, Mapping):
            if any(flag in item and item[flag] is not False for flag in PROVENANCE_FLAGS):
                raise ValueError("input violates read-only provenance")
            if "firmware_sha256" in item and item["firmware_sha256"] != expected_firmware:
                raise ValueError("input firmware fingerprint mismatch")
            pending.extend(child for child in item.values() if isinstance(child, (Mapping, list)))
        elif isinstance(item, list):
            pending.extend(item)


def freeze(value, depth=0):
    if depth > 32:
        raise ValueError("input exceeds nesting limit")
    if isinstance(value, dict):
        return MappingProxyType({key: freeze(item, depth + 1) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(freeze(item, depth + 1) for item in value)
    return value


def load_snapshot(path, events_path, firmware):
    data = read_bytes(path)
    doc = parse_json(data)
    if not isinstance(doc, dict) or doc.get("machine") != "mc892":
        raise ValueError("expected a QEMU mc892 runtime_state.json")
    snapshots = doc.get("snapshots")
    if (not isinstance(snapshots, list) or not 1 <= len(snapshots) <= MAX_SNAPSHOTS
            or any(not isinstance(row, dict) for row in snapshots)):
        raise ValueError("invalid snapshot list")
    check_provenance(doc, firmware)
    provenance = "DECLARED_READ_ONLY" if all(doc.get(k) is False for k in PROVENANCE_FLAGS) else UNKNOWN
    if events_path is not None:
        with os.fdopen(os.open(events_path, READ_FLAGS), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("observer events must be a regular file")
            line = stream.readline(65537)
        if len(line) > 65536:
            raise ValueError("observer run header exceeds byte limit")
        run = parse_json(line)
        identity = ("run_id", "machine", "nand_sha256", "pid", "qemu_version", "vcpus", "accelerator")
        if (not isinstance(run, dict) or run.get("kind") != "run"
                or any(key not in doc or doc[key] != run.get(key) for key in identity)
                or not isinstance(run["run_id"], str) or not run["run_id"]
                or not isinstance(run["nand_sha256"], str) or len(run["nand_sha256"]) != 64
                or any(c not in "0123456789abcdef" for c in run["nand_sha256"])
                or any(run.get(key) is not False for key in PROVENANCE_FLAGS)):
            raise ValueError("observer run header disagrees with snapshot")
        check_provenance(run, firmware)
        provenance = "MATCHED_OBSERVER_RUN"
    return snapshots, {"sha256": hashlib.sha256(data).hexdigest(), "observer_provenance": provenance}
