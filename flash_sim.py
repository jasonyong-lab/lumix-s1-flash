"""Simulate single-pulse, direct manual flash on a DC-S1 (metres, ISO 100 GN)."""

import argparse
from fractions import Fraction
import json
import math


def fraction(text):
    try:
        return Fraction(text)
    except (ValueError, ZeroDivisionError) as error:
        raise argparse.ArgumentTypeError("expected a number or a fraction with a nonzero denominator") from error


def simulate(mode, shutter, seconds, gn, aperture, iso, power, distance, since, recycle, gn_at_320=None):
    limit = 320 if mode in ("M", "S") else 250
    reasons = []
    if shutter == "electronic":
        reasons.append("electronic_shutter")
    if seconds < Fraction(1, limit):
        reasons.append("above_normal_sync")
    if since < recycle:
        reasons.append("recycling")
    reduced = seconds == Fraction(1, 320) and limit == 320 and shutter != "electronic"
    result = {
        "status": "SIMULATED", "model": "DC-S1", "mode": mode, "shutter": shutter,
        "inputs": dict(seconds=str(seconds), gn_iso100_m=gn, aperture=aperture, iso=iso,
                       power=str(power), distance_m=distance, since_s=since, recycle_s=recycle,
                       gn_at_320_iso100_m=gn_at_320),
        "normal_sync_limit_s": f"1/{limit}", "fires": not reasons, "reasons": reasons,
        "reduced_gn_at_320": reduced, "effective_gn_m": None,
        "nominal_distance_m": None, "flash_exposure_ev": None,
    }
    if reasons or (reduced and gn_at_320 is None):
        return result
    effective = (gn_at_320 if reduced else gn) * math.sqrt(iso / 100 * power)
    reach = effective / aperture
    result.update(effective_gn_m=round(effective, 4), nominal_distance_m=round(reach, 4),
                  flash_exposure_ev=round(2 * math.log2(reach / distance), 3))
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--mode", choices=["P", "A", "S", "M"], default="M")
    p.add_argument("--shutter", choices=["mechanical", "efc", "electronic"], default="mechanical")
    p.add_argument("--seconds", type=fraction, default=Fraction(1, 200), help="e.g. 1/200")
    p.add_argument("--gn", type=float, default=32, help="full-power ISO 100 guide number, metres")
    p.add_argument("--gn-at-320", type=float, help="measured full-power ISO 100 GN at 1/320")
    p.add_argument("--aperture", type=float, default=4)
    p.add_argument("--iso", type=float, default=100)
    p.add_argument("--power", type=fraction, default=Fraction(1, 4))
    p.add_argument("--distance", type=float, default=4, help="subject distance, metres")
    p.add_argument("--since", type=float, default=3, help="seconds since the previous flash")
    p.add_argument("--recycle", type=float, default=2, help="assumed recycle seconds at this power")
    a = p.parse_args()
    positive = [a.gn, a.aperture, a.iso, a.distance]
    if a.gn_at_320 is not None:
        positive.append(a.gn_at_320)
    if not all(math.isfinite(x) and x > 0 for x in positive) or a.seconds <= 0 or not 0 < a.power <= 1:
        p.error("GN, aperture, ISO, distance and exposure time must be positive; power must be in (0, 1]")
    if not all(math.isfinite(x) and x >= 0 for x in [a.since, a.recycle]):
        p.error("recycle and elapsed time must be finite and nonnegative")
    print(json.dumps(simulate(**vars(a)), indent=2))


if __name__ == "__main__":
    main()
