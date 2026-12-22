"""Validate machine-readable fields in the simulation telemetry report."""

import argparse
import json
from pathlib import Path
import re


REPORT_PATH = Path(__file__).resolve().parents[2] / "docs/sim-pipeline-telemetry.md"
GATE_PATH = Path("/tmp/sim_diag/gate-telemetry.json")
REQUIRED_KEYS = (
    "IMAGE_LOAD_BASE", "LUT_GRID_SIZE", "LUT_PIXEL_FMT", "LUT_AXIS_ORDER",
    "LUT_BUFFER_ADDR", "WRITER_HOTSPOT_PC", "READER_HOTSPOT_PC", "CACHE_SYNC_SITE",
    "PROTOCOL_TABLE_OFFSET", "BUFFER_SHARING_MODE",
)
ADDRESS_KEYS = frozenset({
    "IMAGE_LOAD_BASE", "LUT_BUFFER_ADDR", "WRITER_HOTSPOT_PC", "READER_HOTSPOT_PC",
    "CACHE_SYNC_SITE", "PROTOCOL_TABLE_OFFSET",
})
CORE_KEYS = (
    "LUT_GRID_SIZE", "LUT_BUFFER_ADDR", "WRITER_HOTSPOT_PC", "CACHE_SYNC_SITE",
    "PROTOCOL_TABLE_OFFSET", "BUFFER_SHARING_MODE",
)
SHARING_MODES = {"SHARED_PIPELINE", "RELOAD_VERIFIED", "UNRESOLVED"}
FIELD = re.compile(r"\s*-\s+`([^`]+)`:\s+`([^`]*)`\s*")
HEX_ADDRESS = re.compile(r"0x[0-9a-fA-F]+")


def verify_report(markdown: str) -> dict:
    fields = {}
    errors = {}
    for line in markdown.splitlines():
        match = FIELD.fullmatch(line)
        if match:
            key, value = match.groups()
            if key in fields and key in REQUIRED_KEYS:
                errors[key] = "duplicate field"
            fields.setdefault(key, value)

    missing = [key for key in REQUIRED_KEYS if key not in fields]
    unresolved = [key for key in CORE_KEYS if fields.get(key) == "UNRESOLVED"]
    for key in REQUIRED_KEYS:
        if key not in fields or key in errors:
            continue
        value = fields[key]
        if not value.strip():
            errors[key] = "empty value"
        elif key in ADDRESS_KEYS and value != "UNRESOLVED" and not HEX_ADDRESS.fullmatch(value):
            errors[key] = "expected UNRESOLVED or a 0x hexadecimal address"
        elif key == "BUFFER_SHARING_MODE" and value not in SHARING_MODES:
            errors[key] = "expected UNRESOLVED, SHARED_PIPELINE or RELOAD_VERIFIED"

    if missing or errors:
        status = "BLOCKED"
    elif unresolved:
        status = "PARTIAL"
    else:
        status = "PASS"
    return {
        "status": status, "fields": fields, "missing_keys": missing,
        "invalid_fields": errors, "unresolved_core_keys": unresolved,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=REPORT_PATH)
    args = parser.parse_args(argv)
    try:
        report = verify_report(args.report.read_text(encoding="utf-8"))
    except (OSError, UnicodeError) as exc:
        report = verify_report("")
        report["read_error"] = str(exc)
    report["report_path"] = str(args.report)
    GATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    GATE_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return {"PASS": 0, "PARTIAL": 1, "BLOCKED": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
