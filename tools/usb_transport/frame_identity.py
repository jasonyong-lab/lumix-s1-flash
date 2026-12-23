"""Frame identity chain for S1FT traces: capture -> JPEG callback -> release.

Every frame is bound to exactly one full press. A press without a matching JPEG
callback stays unmeasured instead of inheriting a callback count, a neighbouring
press or a preview thumbnail. Callbacks never create frames, duplicate callbacks
are retries of the same buffer, and a release only closes the window; it is not
evidence that the JPEG pipeline finished. All ticks are software markers.
"""

FULL = 0x800
MEASURE_SITES = ("A", "B", "C")
MEASURABLE_STATUS = ("off", "baked", "duplicate")


def _matches(event, size):
    if event.get("kind") != "cdu":
        return False
    if event.get("site") not in MEASURE_SITES:
        return False
    if event.get("status") not in MEASURABLE_STATUS:
        return False
    if size is None:
        return False
    return (event.get("width"), event.get("height")) == tuple(size)


def _presses_and_releases(events):
    presses, releases = [], []
    for event in events:
        if event.get("kind") != "key":
            continue
        if event.get("down", 0) & FULL:
            presses.append(event)
        if event.get("up", 0) & FULL:
            releases.append(event)
    return presses, releases


def trace_frames(events, size=None, *, invalid_reasons=()):
    """Return one identity row per capture ticket, never one per callback."""
    presses, releases = _presses_and_releases(events)
    ordered = sorted(events, key=lambda e: e.get("t", 0))
    frames = []
    for index, press in enumerate(presses):
        start = press["t"]
        end = presses[index + 1]["t"] if index + 1 < len(presses) else None
        in_window = [e for e in ordered if e.get("t", 0) >= start
                     and (end is None or e.get("t", 0) < end)]
        window_releases = [e for e in in_window if e.get("up", 0) & FULL
                           and e.get("kind") == "key"]
        callbacks = [e for e in in_window if _matches(e, size)]
        timed = [e for e in callbacks if e.get("status") != "duplicate"]
        jpeg = timed[0] if timed else None
        release = window_releases[-1] if window_releases else None
        missing = []
        if jpeg is None:
            missing.append("no_jpeg")
        if release is None:
            missing.append("no_release")
        if len(timed) > 1:
            missing.append("extra_callbacks")
        # A callback in a later window could be queued by an earlier press.
        # Preserve raw markers for inspection, suppress unsupported timings.
        reasons = list(invalid_reasons)
        if index and jpeg and "multiple_presses_tail_ambiguous" not in reasons:
            reasons.append("multiple_presses_tail_ambiguous")
        measured = jpeg is not None and not reasons
        frames.append(dict(
            frame_id=index + 1,
            capture_tick=start,
            jpeg_tick=jpeg["t"] if jpeg else None,
            release_tick=release["t"] if release else None,
            latency_ticks=(jpeg["t"] - start) if measured else None,
            site=jpeg["site"] if jpeg else None,
            status=jpeg["status"] if jpeg else None,
            measured=measured, invalid_reasons=reasons,
            missing=missing,
            retries=len(callbacks) - len(timed),
            extra_ticks=[e["t"] for e in timed[1:]],
        ))
    first = presses[0]["t"] if presses else None
    unattributed = 0
    if first is None:
        unattributed = sum(1 for e in ordered if e.get("kind") == "cdu")
    else:
        unattributed = sum(1 for e in ordered if e.get("kind") == "cdu"
                           and e.get("t", 0) < first)
    measured = sum(1 for frame in frames if frame["measured"])
    return dict(presses=len(presses), frames=len(frames), measured=measured,
                unmeasured=len(frames) - measured,
                complete=sum(1 for frame in frames if frame["measured"]
                             and not frame["missing"]),
                unattributed_callbacks=unattributed,
                releases=len(releases), frames_detail=frames)
