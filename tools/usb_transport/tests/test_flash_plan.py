"""A capture plan must be rejected before it wastes a session, not after.

`flash_timeline.analyze_run` refuses a run it cannot read. That is too late:
by then the lamp has been packed away. These cases check the pre-shoot
inspection instead, so the failure lands while the tripod is still out.

Every fixture is synthetic metadata. Nothing here is camera data.
"""

import json
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import flash_plan as plan  # noqa: E402

EXAMPLE = Path(__file__).resolve().parents[3] / "examples/flash/abcd.json"


def run(run_id="r1", arm="B", pair_id="p1", frames=2, **meta_overrides):
    """A minimal well-formed capture run, overridable per test."""
    meta = {
        "profile": "single-m",
        "camera_build": "DC-S1 V2.40",
        "single_contact_state": {"A": "absent", "B": "single", "C": "multi",
                                 "D": "multi"}.get(arm, "single"),
        "send_mode": {"A": "off", "B": "one-shoot", "C": "one-shoot",
                      "D": "all-shoot"}.get(arm, "one-shoot"),
        "groups": [], "power": None, "focal_mm": 35, "af_mode": "MF",
        "shutter": "mechanical 1/160", "lut": False,
        "lens": "20-60", "aperture": 5.6, "iso": 100,
        "shutter_speed": "1/160", "drive_mode": "M", "image_format": "RAW",
        "card_id": "card01",
        "participant_id": "p01", "device_id": "body01", "batch_id": "day01",
    }
    meta.update(meta_overrides)
    return {
        "synthetic": False, "run_id": run_id, "condition_id": "mf-35",
        "pair_id": pair_id, "arm": arm, "time_unit": "ms", "clock": "scope",
        "meta": meta,
        "frames": [{"frame_id": i, "exposure_t": i * 10, "lights": {}}
                   for i in range(1, frames + 1)],
    }


class TestPlanAcceptsCleanPlans:
    def test_a_single_well_formed_run_passes(self):
        lone = run()
        lone["pair_id"] = None  # a lone baseline is not a contrast
        assert plan.check_plan([lone])["problems"] == []

    def test_a_two_arm_pair_on_matched_controls_passes(self):
        result = plan.check_plan([run("r1", "B"), run("r2", "A")])
        assert result["problems"] == []

    def test_the_shipped_example_is_a_usable_plan(self):
        data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        runs = data if isinstance(data, list) else [data]
        # The example is declared synthetic, so it must be rejected as a real
        # capture plan -- that is the guard working, not the example failing.
        result = plan.check_plan(runs)
        kinds = {item["kind"] for item in result["problems"]}
        assert kinds == {"synthetic_in_real_plan"}


class TestPlanBlocksWhatCannotBeAnalysed:
    def test_an_empty_plan_is_blocked(self):
        assert plan.check_plan([])["problems"][0]["kind"] == "empty_plan"

    def test_a_missing_run_id_is_blocked(self):
        broken = run()
        del broken["run_id"]
        kinds = {item["kind"] for item in plan.check_plan([broken])["problems"]}
        assert "missing_run_id" in kinds

    def test_a_duplicate_run_id_is_blocked(self):
        result = plan.check_plan([run("same", "A"), run("same", "B")])
        kinds = {item["kind"] for item in result["problems"]}
        assert "duplicate_run_id" in kinds

    def test_synthetic_data_may_not_join_a_real_plan(self):
        demo = run()
        demo["synthetic"] = True
        kinds = {item["kind"] for item in plan.check_plan([demo])["problems"]}
        assert "synthetic_in_real_plan" in kinds

    def test_a_run_without_the_synthetic_flag_is_blocked(self):
        broken = run()
        del broken["synthetic"]
        kinds = {item["kind"] for item in plan.check_plan([broken])["problems"]}
        assert "no_synthetic_flag" in kinds

    def test_a_missing_scope_key_blocks_strict_pairing(self):
        for key in plan.SCOPE_KEYS:
            broken = run()
            del broken["meta"][key]
            kinds = {item["kind"] for item in plan.check_plan([broken])["problems"]}
            assert "missing_scope" in kinds, key


class TestPlanBlocksPlansThatWouldMislabelAnArm:
    def test_arm_a_must_say_absent_and_off(self):
        wrong = run("r1", "B")
        wrong["arm"] = "A"  # keeps B's single-contact settings
        kinds = {item["kind"] for item in plan.check_plan([wrong])["problems"]}
        assert "arm_setting_mismatch" in kinds

    def test_every_arm_rejects_its_neighbours_settings(self):
        for arm, required in plan.ARM_REQUIREMENTS.items():
            for key, value in required.items():
                wrong = run(f"r-{arm}", arm, **{key: "not-" + value})
                kinds = {item["kind"] for item in plan.check_plan([wrong])["problems"]}
                assert "arm_setting_mismatch" in kinds, (arm, key)

    def test_an_unknown_arm_is_blocked(self):
        kinds = {item["kind"] for item in plan.check_plan([run(arm="E")])["problems"]}
        assert "bad_arm" in kinds


class TestPlanBlocksUnsoundPairs:
    def test_one_arm_alone_is_not_a_contrast(self):
        result = plan.check_plan([run("r1", "B")])
        kinds = {item["kind"] for item in result["problems"]}
        assert "pair_has_one_arm" in kinds

    def test_shooting_the_same_arm_twice_in_one_pair_is_blocked(self):
        result = plan.check_plan([run("r1", "B"), run("r2", "B")])
        kinds = {item["kind"] for item in result["problems"]}
        assert "arm_repeated_in_pair" in kinds

    def test_a_control_that_drifts_inside_a_pair_is_blocked(self):
        left = run("r1", "A")
        right = run("r2", "B", aperture=8)
        result = plan.check_plan([left, right])
        blocks = [item for item in result["problems"]
                  if item["kind"] == "control_differs_in_pair"]
        assert any(item["key"] == "aperture" for item in blocks)

    def test_a_pair_without_a_condition_is_blocked(self):
        loose = run("r1", "B")
        del loose["condition_id"]
        kinds = {item["kind"] for item in plan.check_plan([loose])["problems"]}
        assert "pair_without_condition" in kinds

    def test_anchors_without_a_named_clock_are_blocked(self):
        confused = run("r1", "A")
        confused["clock"] = None
        confused["clock_anchors"] = [{"from": "cam", "to": "scope", "from_t": 0, "to_t": 0}]
        kinds = {item["kind"] for item in plan.check_plan([confused])["problems"]}
        assert "anchors_without_clock" in kinds


class TestPlanWarnsWithoutBlocking:
    def test_an_unset_control_is_a_warning_not_a_block(self):
        weak = run("r1", "A", lut=None)
        weak["pair_id"] = None
        result = plan.check_plan([weak])
        assert result["problems"] == []
        kinds = {item["kind"] for item in result["warnings"]}
        assert "control_unset" in kinds

    def test_a_single_frame_run_cannot_show_a_gap(self):
        result = plan.check_plan([run("r1", "A", frames=1)])
        kinds = {item["kind"] for item in result["warnings"]}
        assert "single_frame_run" in kinds

    def test_non_contiguous_frame_ids_are_flagged(self):
        gapped = run("r1", "A")
        gapped["frames"][1]["frame_id"] = 5
        kinds = {item["kind"] for item in plan.check_plan([gapped])["warnings"]}
        assert "frame_ids_not_contiguous" in kinds


class TestSummaryStaysShort:
    def test_a_clean_plan_says_so_in_one_line(self):
        lone = run()
        lone["pair_id"] = None
        assert plan.summarize(plan.check_plan([lone])) == ["plan OK"]

    def test_each_kind_is_counted_once(self):
        runs = [run("r1", "B"), run("r2", "B"), run("r3", "B")]
        lines = plan.summarize(plan.check_plan(runs))
        assert all(line.startswith(("BLOCK ", "warn  ")) for line in lines)
        assert len(lines) == len(set(lines))
