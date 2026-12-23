"""Pure offline scoring of CDU gaps against the S5 59.94 Hz VD grid.

The 16.683 ms grid is a hypothesis borrowed from Luminol's S5 mechanism
comparison. It is not a DC-S1 measurement and cannot establish shutter latency,
exposure spacing or a body rate limit. This module only answers whether supplied
gaps are exact multiples, within a declared tolerance, or off that hypothesis.
"""
import math

VD_MS = 1000.0 / 59.94
GRID_TOLERANCE_MS = 1.0
EXACT_EPSILON_MS = 0.01


def _positive(name, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite positive number")
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite positive number")
    return value


def score(gaps_ms, vd_ms=VD_MS, tolerance_ms=GRID_TOLERANCE_MS,
          exact_ms=EXACT_EPSILON_MS):
    """Score gaps against integer multiples of one VD interval."""
    vd = _positive("vd_ms", vd_ms)
    tolerance = _positive("tolerance_ms", tolerance_ms)
    exact = _positive("exact_ms", exact_ms)
    if exact > tolerance:
        raise ValueError("exact_ms must not exceed tolerance_ms")
    if tolerance >= vd / 2.0:
        raise ValueError("tolerance_ms must be less than half vd_ms")
    entries = []
    for index, gap in enumerate(gaps_ms):
        value = _positive(f"gaps_ms[{index}]", gap)
        multiple = int(math.floor(value / vd + 0.5))
        residual = value - multiple * vd
        if abs(residual) <= exact:
            status = "on_grid"
        elif abs(residual) <= tolerance:
            status = "near_grid"
        else:
            status = "off_grid"
        entries.append({
            "gap_ms": value,
            "nearest_multiple": multiple,
            "target_ms": multiple * vd,
            "residual_ms": residual,
            "aligned": status != "off_grid",
            "status": status,
        })
    aligned = [entry["aligned"] for entry in entries]
    if not entries:
        classification = "no_gaps"
        all_aligned = None
        max_residual = None
    else:
        all_aligned = all(aligned)
        max_residual = max(abs(entry["residual_ms"]) for entry in entries)
        if len(entries) == 1:
            classification = "insufficient_gaps"
        elif all_aligned and max_residual <= exact:
            classification = "on_grid"
        elif all_aligned:
            classification = "near_grid"
        elif any(aligned):
            classification = "mixed"
        else:
            classification = "off_grid"
    return {
        "hypothesis": "s5_59.94hz_vd",
        "scope": "hypothesis_only_not_s1_measurement",
        "n": len(entries),
        "vd_ms": vd,
        "tolerance_ms": tolerance,
        "exact_ms": exact,
        "gaps_ms": [entry["gap_ms"] for entry in entries],
        "per_gap": entries,
        "nearest_multiples": [entry["nearest_multiple"] for entry in entries],
        "residuals_ms": [entry["residual_ms"] for entry in entries],
        "max_abs_residual_ms": max_residual,
        "all_aligned": all_aligned,
        "classification": classification,
    }
