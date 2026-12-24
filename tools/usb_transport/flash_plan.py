"""Check a capture plan before anyone stands at the camera.

Everything here is decidable from the plan alone, so a session that could
never produce a usable strict pairing is rejected while the tripod is still in
the bag. The analyser already refuses bad runs; this refuses bad *plans*, which
is the difference between losing a file and losing an evening.

No camera, no firmware, no device access. Nothing here proves anything about
real flash timing.
"""

import argparse
from collections import Counter, defaultdict
import json
import sys
from pathlib import Path


ARM_MODES = ("A", "B", "C", "D")
# A strict pairing needs both arms under one participant/device/batch and one
# condition; without these keys the run cannot be grouped at all.
SCOPE_KEYS = ("participant_id", "device_id", "batch_id")
CONTROL_KEYS = ("camera_build", "lens", "focal_mm", "aperture", "iso",
                "shutter_speed", "af_mode", "shutter", "drive_mode",
                "image_format", "card_id", "lut")

# What each arm has to declare for the comparison to mean what it says.
ARM_REQUIREMENTS = {
    "A": {"single_contact_state": "absent", "send_mode": "off"},
    "B": {"single_contact_state": "single", "send_mode": "one-shoot"},
    "C": {"single_contact_state": "multi", "send_mode": "one-shoot"},
    "D": {"single_contact_state": "multi", "send_mode": "all-shoot"},
}


def _get(run, path):
    """Read `a.b` out of a run, returning None when any level is missing."""
    node = run
    for key in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def check_plan(runs):
    """Return the blocking problems and the warnings for a capture plan.

    `problems` mean the plan cannot answer the question it is being shot for.
    `warnings` mean a number will be reported but read weaker than it looks.
    """
    problems, warnings = [], []
    if not isinstance(runs, list) or not runs:
        return {"problems": [{"kind": "empty_plan"}], "warnings": []}

    seen_ids = Counter()
    frame_ids = {}
    for index, run in enumerate(runs):
        where = f"run[{index}]"
        if not isinstance(run, dict):
            problems.append({"kind": "not_an_object", "where": where})
            continue
        run_id = run.get("run_id")
        if not isinstance(run_id, str) or not run_id.strip():
            problems.append({"kind": "missing_run_id", "where": where})
            continue
        seen_ids[run_id] += 1
        where = f"run {run_id!r}"

        if run.get("synthetic") is True:
            problems.append({"kind": "synthetic_in_real_plan", "where": where,
                             "detail": "mark synthetic data as such and keep it out of captures/"})
        if run.get("synthetic") is not True and run.get("synthetic") is not False:
            problems.append({"kind": "no_synthetic_flag", "where": where})

        arm = run.get("arm")
        meta = run.get("meta") if isinstance(run.get("meta"), dict) else {}
        if arm not in ARM_MODES:
            problems.append({"kind": "bad_arm", "where": where, "value": arm})
        else:
            for key, want in ARM_REQUIREMENTS[arm].items():
                got = meta.get(key)
                if got != want:
                    problems.append({
                        "kind": "arm_setting_mismatch", "where": where,
                        "arm": arm, "key": key, "expected": want, "got": got,
                    })

        for key in SCOPE_KEYS:
            # Scope lives in meta in the shipped example and in the analyser's
            # STRICT_SCOPE_KEYS, not at the top level of a run.
            if not meta.get(key):
                problems.append({"kind": "missing_scope", "where": where, "key": key})
        for key in CONTROL_KEYS:
            if meta.get(key) is None:
                warnings.append({"kind": "control_unset", "where": where, "key": key})

        if run.get("pair_id") and not run.get("condition_id"):
            problems.append({"kind": "pair_without_condition", "where": where})

        ids = [f.get("frame_id") for f in run.get("frames") or [] if isinstance(f, dict)]
        if ids:
            if len(set(ids)) != len(ids):
                problems.append({"kind": "duplicate_frame_id", "where": where})
            if sorted(ids) != list(range(1, len(ids) + 1)):
                warnings.append({"kind": "frame_ids_not_contiguous", "where": where,
                                 "detail": "sorts as 1..n only if nothing was dropped"})
        frame_ids[run_id] = ids

        # A burst with one frame cannot yield a gap, and one press cannot show a
        # rate. Both are legitimate to shoot, neither is a comparison.
        if ids and len(ids) < 2:
            warnings.append({"kind": "single_frame_run", "where": where})
        anchors = run.get("clock_anchors")
        if anchors is not None and run.get("clock") is None:
            problems.append({"kind": "anchors_without_clock", "where": where})

    for run_id, count in seen_ids.items():
        if count > 1:
            problems.append({"kind": "duplicate_run_id", "run_id": run_id, "count": count})

    problems.extend(_pairing_problems(runs))
    return {"problems": problems, "warnings": warnings}


def _pairing_problems(runs):
    """One bad plan is asymmetric arms or a pair that was shot twice."""
    problems = []
    blocks = defaultdict(list)
    for run in runs:
        if not isinstance(run, dict) or not run.get("pair_id"):
            continue
        meta = run.get("meta") if isinstance(run.get("meta"), dict) else {}
        key = (meta.get("participant_id"), meta.get("device_id"),
               meta.get("batch_id"), run.get("pair_id"))
        blocks[key].append(run)

    for key, group in blocks.items():
        arms = [run.get("arm") for run in group if run.get("arm") in ARM_MODES]
        counts = Counter(arms)
        for arm, count in counts.items():
            if count > 1:
                problems.append({"kind": "arm_repeated_in_pair", "pair_id": key[-1],
                                 "arm": arm, "count": count,
                                 "detail": "swap the order and reshoot, do not file two runs"})
        if len(counts) == 1:
            problems.append({"kind": "pair_has_one_arm", "pair_id": key[-1],
                             "arm": next(iter(counts)),
                             "detail": "a contrast needs two arms; drop pair_id "
                                       "if this run is a lone baseline"})
        # Controls must match inside a pair, or the difference is not the arm.
        for name in CONTROL_KEYS:
            values = {_get(run, f"meta.{name}") for run in group}
            if len(values) > 1:
                problems.append({"kind": "control_differs_in_pair", "pair_id": key[-1],
                                 "key": name, "values": sorted(map(str, values))})
    return problems


def summarize(result):
    """One line per kind, for a terminal that should stay short."""
    lines = []
    by_kind = Counter(item["kind"] for item in result["problems"])
    for kind, count in sorted(by_kind.items()):
        lines.append(f"BLOCK {kind} x{count}")
    by_warn = Counter(item["kind"] for item in result["warnings"])
    for kind, count in sorted(by_warn.items()):
        lines.append(f"warn  {kind} x{count}")
    if not lines:
        lines.append("plan OK")
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Check a flash capture plan before shooting it.")
    parser.add_argument("files", type=Path, nargs="+",
                        help="plan JSON: one run object or a list of them")
    parser.add_argument("--json", action="store_true",
                        help="print the full report instead of the summary")
    args = parser.parse_args(argv)
    runs = []
    for path in args.files:
        data = json.loads(path.read_text(encoding="utf-8"))
        runs.extend(data if isinstance(data, list) else [data])
    result = check_plan(runs)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False))
    else:
        for line in summarize(result):
            print(line)
    return 1 if result["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
