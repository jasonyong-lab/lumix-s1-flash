# Host-only flash-metrics checks

From the repository root, with Python 3.12 and pytest installed, run:

```text
python -B tools/check_host_flash_metrics.py
```

This runs a fixed, offline set of synthetic timeline, timebase, frame-identity,
gap-grid, paired-example, decision-property and budget-counterexample tests.
It uses a fresh temporary directory per run, avoids writing bytecode or a
pytest cache in the checkout, and returns pytest's status. No camera, firmware,
simulator, network service or device connection is needed.

On the clean published base `2e2b4b5`, the same entry point passed all 96 selected tests.
An earlier local development checkout with additional cases passed 108; the two counts
are not additive. These are synthetic host checks, not a full repository pass or
evidence about actual camera timing.
