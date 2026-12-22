"""Replaceable tick-source port for deterministic S1FT timebase scenarios.

The real S1 counter is read over USB. This module offers pure, host-only sources
that return a tick value for a queryable host time, so a frozen, drifting,
wrapping or alternate-frequency counter can be injected into
``flash_trace.calibrate`` without touching any device.

A source that calibrates stably only proves the host maths is self-consistent.
It is never evidence about the real S1 tick rate, DVFS or shutter timing, and a
failed calibration must degrade to raw ticks rather than a fabricated frequency.
"""

MASK = 0xFFFFFFFF


class FixedRate:
    """A counter advancing at a constant nominal frequency (Hz)."""

    def __init__(self, hz, start=0):
        if not hz > 0:
            raise ValueError("hz must be positive")
        self.hz = float(hz)
        self.start = int(start)

    def at(self, host_seconds):
        if host_seconds < 0:
            raise ValueError("host time must be non-negative")
        return (self.start + int(round(host_seconds * self.hz))) & MASK


class Frozen:
    """A stalled counter: every read returns the same value."""

    def __init__(self, value=7):
        self.value = int(value) & MASK

    def at(self, host_seconds):
        if host_seconds < 0:
            raise ValueError("host time must be non-negative")
        return self.value


class Drift:
    """A counter whose instantaneous rate changes with host time.

    ``rate(host) = hz_initial * (1 + drift_per_second * host)`` and ``at`` returns
    the exact integral of that rate. A drift larger than the calibration tolerance
    makes each inter-sample rate differ from the mean, so the fit is unstable.
    """

    def __init__(self, hz_initial, drift_per_second, start=0):
        if not hz_initial > 0:
            raise ValueError("hz_initial must be positive")
        self.hz_initial = float(hz_initial)
        self.drift = float(drift_per_second)
        self.start = int(start)

    def at(self, host_seconds):
        if host_seconds < 0:
            raise ValueError("host time must be non-negative")
        t = float(host_seconds)
        return (self.start + int(round(self.hz_initial * (t + 0.5 * self.drift * t * t)))) & MASK


def sampler(source, clock):
    """Return a zero-arg callable for ``calibrate``: a tick consistent with clock."""
    return lambda: source.at(clock())
