"""Offline fixtures with input shapes independent of the real QEMU capture."""
import itertools
import struct

from sdk.host.input import freeze


def snapshots(*values):
    running = {1: (4, 3, None), 59: (2, 0, 0), 102: (2, 0, None), 103: (2, 0, None),
               226: (4, 3, None), 288: (16, 3, None), 291: (16, 3, None)}
    frames = []
    for i, value in enumerate(values):
        rows = []
        for tid in range(1, 295):
            address = 0x02A48400 + 324 * (tid - 1)
            row = dict(id=tid, address=address, index_pointer=address if tid in running else 0,
                       record_id=tid if tid in running else 0, live=tid in running, thread_signature=tid in running)
            if tid in running:
                state, tx_state, cpu = running[tid]
                row.update(state=state, threadx_state=tx_state, running_cpu=cpu, priority=10, wait_reason=0,
                           stack_bottom=0x3000000, stack_top_inclusive=0x30003FF, stack_bytes=1024,
                           saved_sp=0x3000380, live_sp=None, fill_high_water_bytes=320,
                           stack_status="fill_prefix_observed")
            rows.append(row)
        frames.append({"elapsed": i + 1, "phase": "synthetic", "tick": {
            "address": 0x026E9E58, "status": "read", "value": value},
            "threadx": {"status": "read", "slots": 294, "tasks": rows,
                        "live": 900, "active_vendor_non_dormant": 900, "threadx_ready": 900},
            "boot_causality": {"event_flags": {
                "99": dict(status="read", slot_address=0x02A62DD0, object_pointer=0x3002000,
                           bitmap_address=0x3002008, bitmap=1),
                "100": dict(status="read", slot_address=0x02A62DD4, object_pointer=0x3003000,
                            bitmap_address=0x3003008, bitmap=7)},
                "task001_saved_stack": {"status": "read", "thumb_return_address": 0x005B082F,
                                        "contains_marker": True, "match_addresses": [0x3000384],
                                        "window_start": 0x3000380, "window_bytes": 128}}})
    return {"machine": "mc892", "snapshots": frames, "debugger_memory_writes": False,
            "guest_code_injected": False}


def exercise(plugin, source, frames):
    from sdk.host.worker import execute

    result = execute(plugin, freeze(source), freeze(frames))
    if result["status"] != "OK":
        raise AssertionError(result)
    return result["reports"]


def grid(size, curve):
    return [curve(x, y, z) for z, y, x in itertools.product(range(size), repeat=3)]


def frame(kind, code, txid, data=b""):
    return struct.pack("<IHHI", 12 + len(data), kind, code, txid) + data


def transaction(opcode, txid=10, params=(), data=None, response=0x2001, response_params=()):
    command = frame(1, opcode, txid, struct.pack("<" + "I" * len(params), *params))
    result = frame(3, response, txid, struct.pack("<" + "I" * len(response_params), *response_params))
    return command + (frame(2, opcode, txid, data) if data is not None else b"") + result
