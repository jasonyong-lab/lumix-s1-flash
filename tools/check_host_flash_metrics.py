"""Validate the host-only synthetic flash metrics. No camera or firmware needed."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
BASE = "tools/usb_transport/tests/"
CASES = (
    "test_flash_timeline.py",
    "test_flash_timebase.py",
    "test_flash_frame_identity.py",
    "test_flash_gap_grid.py",
    "test_flash_examples.py::test_matched_example",
    "test_flash_examples.py::test_strict_matched_example",
    "test_flash_budget_counterexamples.py",
    "test_flash_policy_properties.py",
)


def main():
    if not (ROOT / BASE / "test_flash_timeline.py").is_file():
        sys.exit("Could not locate the host flash tests in this checkout.")
    env = os.environ.copy()
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    # Each invocation gets a private new base. pytest must never clean a shared path.
    with tempfile.TemporaryDirectory(prefix="lumix-host-only-") as tmp:
        return subprocess.run(
            [sys.executable, "-B", "-m", "pytest", "--noconftest",
             "-p", "no:cacheprovider", "--basetemp", str(Path(tmp) / "fixtures"),
             "-q", *(BASE + case for case in CASES)],
            cwd=ROOT, env=env, check=False,
        ).returncode


if __name__ == "__main__":
    sys.exit(main())
