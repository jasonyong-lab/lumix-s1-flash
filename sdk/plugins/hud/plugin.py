"""Summarize the observer's sampled TCBs without dereferencing guest VAs."""
from collections.abc import Mapping

from sdk.host.input import UNKNOWN, uint

TICK_VA = 0x026E9E58
TCB_BASE, STRIDE, SLOTS = 0x02A48400, 324, 294
KEY_TASKS = (1, 59, 102, 103, 226, 288, 291)
EVENT_SLOTS = {99: 0x02A62DD0, 100: 0x02A62DD4}


def obj(value):
    return value if isinstance(value, Mapping) else {}


def number(value, upper=0xFFFFFFFF):
    return value if uint(value, upper) else UNKNOWN


def init(_):
    return {"tick": None, "elapsed": None, "report": None}


def tick_state(state, snapshot):
    clock = obj(snapshot.get("tick"))
    value = clock.get("value")
    if clock.get("address") != TICK_VA or clock.get("status") != "read" or not uint(value):
        state.update(tick=None, elapsed=None)
        return {"address": TICK_VA, "value": UNKNOWN, "delta": UNKNOWN, "wrapped": UNKNOWN}
    last, elapsed = state["tick"], state["elapsed"]
    now = snapshot.get("elapsed")
    now = now if type(now) in (int, float) and now >= 0 else None
    diff = (value - last) & 0xFFFFFFFF if last is not None else None
    if (diff is None or diff >= 0x80000000
            or (now is not None and elapsed is not None and now < elapsed)):
        diff = None
    state.update(tick=value, elapsed=now)
    return {"address": TICK_VA, "value": value, "delta": diff if diff is not None else UNKNOWN,
            "wrapped": value < last if diff is not None else UNKNOWN}


def stack_info(row):
    low, top, size = (row.get(k) for k in ("stack_bottom", "stack_top_inclusive", "stack_bytes"))
    result = dict(stack_bytes=UNKNOWN, saved_sp_used_bytes=UNKNOWN, live_sp_used_bytes=UNKNOWN,
                  fill_high_water_bytes=UNKNOWN)
    if not (uint(low) and uint(top, 0xFFFFFFFE) and uint(size, 0x20000)
            and 0 < low <= top and size == top - low + 1):
        return result
    result["stack_bytes"] = size
    for name in ("saved_sp", "live_sp"):
        pointer = row.get(name)
        if uint(pointer) and low <= pointer <= top + 1:
            result[name + "_used_bytes"] = top + 1 - pointer
    high = row.get("fill_high_water_bytes")
    used = [v for k, v in result.items() if k.endswith("sp_used_bytes") and v != UNKNOWN]
    if row.get("stack_status") == "fill_prefix_observed" and uint(high, size - 1) and high >= max(used, default=0):
        result["fill_high_water_bytes"] = high
    return result


def tasks(threadx):
    entries = threadx.get("tasks")
    totals = {k: UNKNOWN for k in ("live", "active_vendor_non_dormant", "threadx_ready", "current_on_core")}
    if (threadx.get("status") != "read" or threadx.get("slots") != SLOTS
            or not isinstance(entries, tuple) or len(entries) > SLOTS):
        return totals, {}, UNKNOWN

    seen, live, conflicts = set(), {}, set()
    bad_indices = 0
    for raw in entries:
        row = obj(raw)
        tid = row.get("id")
        if not uint(tid, SLOTS) or tid == 0:
            bad_indices += 1
            continue
        if tid in seen:
            conflicts.add(tid)
            live.pop(tid, None)
            bad_indices += 1
            continue
        seen.add(tid)
        address = TCB_BASE + (tid - 1) * STRIDE
        valid = all(uint(row.get(k)) and row[k] == expected for k, expected in (
            ("address", address), ("index_pointer", address), ("record_id", tid)))
        if row.get("live") is True and row.get("thread_signature") is True and valid:
            live[tid] = row
        elif row.get("live") is not False or (row.get("thread_signature") is True and not valid):
            bad_indices += 1
    if len(seen) == SLOTS and not conflicts:
        totals["live"] = len(live)
        if all(uint(row.get("state")) for row in live.values()):
            totals["active_vendor_non_dormant"] = sum(row["state"] not in (0, 16) for row in live.values())
        if all(uint(row.get("threadx_state")) for row in live.values()):
            totals["threadx_ready"] = sum(row["threadx_state"] == 0 for row in live.values())
        if all("running_cpu" in row and (row["running_cpu"] is None or uint(row["running_cpu"], 2))
               for row in live.values()):
            totals["current_on_core"] = sum(row["running_cpu"] is not None for row in live.values())
    return totals, live, bad_indices


def event_bitmap(row, slot):
    pointer = row.get("object_pointer")
    if (row.get("status") == "read" and row.get("slot_address") == slot and uint(pointer, 0xFFFFFFF4)
            and pointer and pointer % 4 == 0 and row.get("bitmap_address") == pointer + 8):
        return number(row.get("bitmap"))
    return UNKNOWN


def tick(state, snapshot):
    counts, live, invalid = tasks(obj(snapshot.get("threadx")))
    boot = obj(snapshot.get("boot_causality"))
    records = {}
    for task_id in KEY_TASKS:
        row = live.get(task_id)
        report = {"status": UNKNOWN}
        if row is not None:
            report.update(status="OBSERVED", **{k: number(row.get(k)) for k in
                          ("address", "priority", "state", "threadx_state", "wait_reason", "saved_sp")})
            cpu = row.get("running_cpu", UNKNOWN)
            report["running_cpu"] = None if cpu is None else number(cpu, 2)
            report.update(stack_info(row))
        records[f"{task_id:03d}"] = report
    events = obj(boot.get("event_flags"))
    marker = obj(boot.get("task001_saved_stack"))
    contains = marker.get("contains_marker")
    start, length, matches = (marker.get(k) for k in ("window_start", "window_bytes", "match_addresses"))
    task1 = records["001"]
    used = task1.get("saved_sp_used_bytes")
    marker_observed = (
        marker.get("status") == "read" and marker.get("thumb_return_address") == 0x005B082F
        and type(contains) is bool and uint(start) and start % 4 == 0 and start == task1.get("saved_sp")
        and uint(used) and uint(length, used) and length == used - used % 4 and length >= 4
        and isinstance(matches, tuple) and bool(matches) == contains
        and all(uint(a) and a % 4 == 0 and start <= a < start + length for a in matches)
    )
    state["report"] = {"tick": tick_state(state, snapshot), "slots": SLOTS, "counts": counts,
                       "invalid_tcb_indices": invalid, "key_tasks": records,
                       "event_flags": {str(i): event_bitmap(obj(events.get(str(i))), slot)
                                       for i, slot in EVENT_SLOTS.items()},
                       "task001_wait_marker": contains if marker_observed else UNKNOWN}


def render(state):
    return state["report"]


def deinit(state):
    state.clear()
