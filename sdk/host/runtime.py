"""MC892 V2.40 SDK command line and sequential replay scheduler."""
import argparse
from pathlib import Path
import subprocess
import sys
from zipfile import BadZipFile

from sdk.host.input import MAX_INPUT, check_provenance, load_snapshot, parse_json, read_bytes
from sdk.host.manifest import PLUGIN_CAPS, load_manifest, plugin_source
from sdk.host.worker import MAX_REPORT, MAX_REQUEST, pack
from sdk.registry.verify import MEMBER_SHA256, ROOT, check_firmware, sdk_table, verify

WORKER = Path(__file__).with_name("worker.py").resolve()
WORKER_TIMEOUT = 15


def run_plugin(name, entry, source, snapshots):
    try:
        plugin_source(name, entry)
    except (OSError, ValueError):
        return {"status": "FAILED", "stage": "manifest", "error": "SOURCE_FINGERPRINT"}
    try:
        request = pack(dict(plugin=name, source=source, snapshots=snapshots))
        if len(request) > MAX_REQUEST:
            raise ValueError("worker request too large")
        proc = subprocess.run([sys.executable, "-I", "-B", str(WORKER)], input=request,
                              capture_output=True, cwd=ROOT, env={"LANG": "C.UTF-8"},
                              timeout=WORKER_TIMEOUT)
        if proc.returncode != 0 or not 0 < len(proc.stdout) <= MAX_REPORT:
            raise ValueError("invalid worker status or output length")
        report = parse_json(proc.stdout)
        if (not isinstance(report, dict) or report.get("status") not in ("OK", "FAILED")
                or (report["status"] == "OK" and
                    (not isinstance(report.get("reports"), list) or len(report["reports"]) != len(snapshots)))):
            raise ValueError("invalid response envelope")
        return report
    except subprocess.TimeoutExpired:
        return {"status": "FAILED", "stage": "worker", "error": "TIMEOUT"}
    except (OSError, ValueError, TypeError, RecursionError):
        return {"status": "FAILED", "stage": "worker", "error": "PROTOCOL"}


def load_input(name, path, events):
    if name == "hud":
        snapshots, metadata = load_snapshot(path, events, MEMBER_SHA256)
        return None, snapshots, metadata
    if name == "video":
        return sdk_table("video_v24.json"), [None], {}
    data = read_bytes(path, 4 << 20 if name == "ptp" else MAX_INPUT)
    if name == "ptp":
        source = data.hex()
    elif path.suffix.lower() == ".vlt":
        source = data.decode("utf-8-sig")
    else:
        source = parse_json(data)
        check_provenance(source, MEMBER_SHA256)
    return source, [None], {}


def run(inputs, *, firmware=None, observer_events=None):
    if inputs.keys() - PLUGIN_CAPS.keys() or (observer_events is not None and "hud" not in inputs):
        raise ValueError("unexpected plugin inputs")
    manifest = load_manifest()
    evidence = verify()
    if firmware is not None:
        check_firmware(firmware)
    evidence["member_check"] = "VERIFIED_BYTES" if firmware is not None else "REGISTRY_PINNED"
    output = {"target": "MC892 V2.40", "firmware": evidence, "debugger_memory_writes": False,
              "guest_code_injected": False, "plugins": {}}

    for name in PLUGIN_CAPS:
        if name not in inputs:
            continue
        try:
            source, snapshots, metadata = load_input(name, inputs[name], observer_events)
        except (OSError, ValueError, TypeError, RecursionError):
            result = {"status": "FAILED", "stage": "input", "error": "INVALID_INPUT"}
        else:
            result = run_plugin(name, manifest[name], source, snapshots)
            if metadata:
                result["input"] = metadata
        output["plugins"][name] = result
    return output


def ascii_hud(result):
    def bitmap(value):
        return f"0x{value:x}" if type(value) is int else value

    if result["status"] != "OK":
        return f"MC892 HUD [{result['status']}] {result['stage']} {result['error']}"
    panels = []
    for frame, sample in enumerate(result["reports"], 1):
        clock, count = sample["tick"], sample["counts"]
        lines = [f"MC892 HUD [{frame}] tick@0x{clock['address']:08x}={clock['value']} delta={clock['delta']}",
                 f"TCB slots={sample['slots']} live={count['live']} "
                 f"non_dormant={count['active_vendor_non_dormant']} ready={count['threadx_ready']} "
                 f"running={count['current_on_core']} invalid_index={sample['invalid_tcb_indices']}"]
        for task, row in sample["key_tasks"].items():
            if row["status"] == "OBSERVED":
                lines.append(f"{task} state={row['state']} tx={row['threadx_state']} cpu={row['running_cpu']} "
                             f"stack={row['stack_bytes']} fill_high_water={row['fill_high_water_bytes']}")
            else:
                lines.append(f"{task} {row['status']}")
        lines.append("events " + " ".join(f"{k}={bitmap(v)}" for k, v in sample["event_flags"].items()))
        panels.append("\n".join(lines))
    return "\n\n".join(panels)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, help="QEMU observer runtime_state.json")
    parser.add_argument("--observer-events", type=Path, help="matching observer events.jsonl")
    parser.add_argument("--lut", type=Path, help="integer VLT or RGB grid JSON")
    parser.add_argument("--ptp", type=Path, help="binary capture of concatenated USB PTP containers")
    parser.add_argument("--video", action="store_true", help="replay the bundled video table readout")
    parser.add_argument("--firmware", type=Path, help="optionally verify original .bin or .zip bytes")
    parser.add_argument("--verify-only", action="store_true", help="verify registry and manifest identity")
    parser.add_argument("--format", choices=("json", "ascii"), default="json")
    args = parser.parse_args(argv)
    inputs = {name: path for name, path in (("hud", args.snapshot), ("lut", args.lut), ("ptp", args.ptp))
              if path is not None}
    if args.video:
        inputs["video"] = None
    if args.verify_only == bool(inputs):
        parser.error("select one or more replay inputs or --verify-only")
    if args.format == "ascii" and inputs.keys() != {"hud"}:
        parser.error("ASCII format requires a standalone HUD replay")
    if args.observer_events and "hud" not in inputs:
        parser.error("--observer-events requires --snapshot")
    try:
        output = run(inputs, firmware=args.firmware, observer_events=args.observer_events)
        if args.verify_only:
            for name, entry in load_manifest().items():
                plugin_source(name, entry)
    except (ValueError, OSError, BadZipFile, KeyError, IndexError):
        print("MC892 SDK: registry, manifest or firmware verification failed", file=sys.stderr)
        return 2
    if args.format == "ascii":
        print(ascii_hud(output["plugins"]["hud"]))
    else:
        sys.stdout.buffer.write(pack(output) + b"\n")
    return int(any(result["status"] != "OK" for result in output["plugins"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
