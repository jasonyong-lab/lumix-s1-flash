"""Observe a stock MC892 NAND cold boot without modifying guest state."""

import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import select
import socket
import struct
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_QEMU = ROOT.parent / "build/mc892-qemu/obj/qemu-system-arm"
DEFAULT_NAND = ROOT.parent / "build/e2e-logs/nand.img"
NAND_SHA256 = "3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414"
MAILBOX = 0x80008000
MAILBOX_EMPTY = 0xFFFFFFFF
HANDOFF_TARGET = 0x80000000
RESOURCE_PC = 0x002969F6
RESOURCE_RETURN_PC = 0x00296B14
HANDOFF_PATH_PC = 0x00296B38
MAILBOX_PC = 0x00296BF8
MAILBOX_STORE_PC = 0x00296BFC
SGI_PC = 0x00297634
CPU3_BRANCH_PC = 0x000003D0
GICD_BASE = 0x70001000
GIC_SGIR_OFFSET = 0xF00
RTOS_CPUS = (0, 1, 2)
SGI2_CPU3_VALUE = 0x00080002
LINUX_START, LINUX_ROOT, LINUX_INIT = 0xC0499898, 0xC049A054, 0xC0008788
ROOT2_CALL, ROOT2_ENTRY = 0x296BB2, 0x296A50
ROOT2_READ, ROOT2_READ_RETURN = 0x296A70, 0x296A74
MOUNT_CALL, MOUNT_RETURN = 0xC00D6F5C, 0xC00D6F60
MODULE_INIT_CALL = 0xC006FBE8
MODULE_TEXT_LO, MODULE_TEXT_HI = 0xBF000000, 0xBFE00000
ICC_WRITE_SGIR = 0x930  # cpu_iccdrv .text: str r6, [ip]
LINUX_BANNER_VA, PRINTK_BUF_VA, PRINTK_LEN_VA = 0xC037C06D, 0xC04E4918, 0xC04E492C
LINUX_VERSION = "Linux version 3.18.18"
ROOT1_PRINTK = "VFS: Mounted root (squashfs filesystem) readonly on device 31:0."
ROOTFS = {
    "rootfs1": (0x80400000, 2950869, 0x42A00000, 0x806FFFFC),
    "rootfs2": (0x80700000, 9775976, 0x42E00000, 0x810FFFFC),
}
# SHA-256 of the pinned NAND payload prefixes, after removing physical spare bytes.
ROOTFS_DIGEST = {
    "rootfs1": "96169953029e1ddcac102144f93b4f9c5eecde18562ced640de733f3b50d27f2",
    "rootfs2": "a671195dd2e854f2ecefbd23987d0a2ab2f05a7f11962b3644c46ffc38d9f236",
}
ROOT2_ARGS = (0x42E00000, 0x80700000, 0xA00000)
ICC, ICSM = 0x80001000, 0x80002000
# Ring base, source CPU, destination CPU, ICSM pool.
ICC_LINKS = {
    "3_to_2": (ICC + 0x938, 3, 2, 1),
    "2_to_3": (ICC + 0x368, 2, 3, 0),
}
ICC_TOTAL, ICC_CAPACITY = 0x2E0, 0x2E0 - 8
NOTICE_SIZE, EVENT_SIZE = 20, 488
POOL_BASES = (0x80004000, 0x80005000)
SLOT_SIZE, SLOT_COUNT = 0x200, 8
TCB_BASE, TCB_INDEX, TCB_COUNT, TCB_SIZE = 0x02A48400, 0x02A5FBE4, 294, 324
BOOT_TASKS = (1, 59, 102, 103, 226, 240, 288, 291, 292)
TASK001_WAIT_RETURN = 0x005B082F
BOOT_EVENT_SLOTS = {99: 0x02A62DD0, 100: 0x02A62DD4}
BOOT_STATE_WORDS = (0x026C1B70, 0x026C1B74, 0x026C1B80)
CP15_NAMES = ("SCTLR", "TTBR0", "TTBR1", "TTBCR", "DACR")
# V2.40 Image: kallsyms _stext/__start_rodata/__end_rodata, and the
# data destination/BSS bounds in the __mmap_switched literal pool.
KERNEL_IMAGE_RANGES = {
    "text": (0xC0008240, 0xC037C000, "r-x"),
    "rodata": (0xC037C000, 0xC0476000, "r--"),
    "data": (0xC04BE000, 0xC04FA7C0, "rw-"),
    "bss": (0xC04FA7C0, 0xC051808C, "rw-"),
}
LPAE_PA_MASK = (1 << 40) - 1
LPAE_SPANS = {1: 1 << 30, 2: 1 << 21, 3: 1 << 12}
POSTBOOT = (
    (0x00F50000, 0x480000), (0x013D0000, 0x20000), (0x013F0000, 0x7E0000),
    (0x01BD0000, 0x20000), (0x01BF0000, 0xE0000),
)


def squashfs_readback(read, name):
    address, size, _, _ = ROOTFS[name]
    header = read(address, 96)
    used = struct.unpack_from("<Q", header, 40)[0] if header[:4] == b"hsqs" else None
    return {"address": address, "bytes_used": used, "bytes_compared": size if used == size else 0,
            "sha256": hashlib.sha256(read(address, size)).hexdigest() if used == size else None}


def _stock_root(name, report):
    address, size, _, _ = ROOTFS[name]
    return (report.get("address"), report.get("bytes_used"), report.get("bytes_compared"),
            report.get("sha256")) == (address, size, size, ROOTFS_DIGEST[name])


def _module_addresses(text, init):
    return (MODULE_TEXT_LO <= text <= MODULE_TEXT_HI - 0x1D5C and text % 4 == 0
            and MODULE_TEXT_LO <= init <= MODULE_TEXT_HI - 0x3C0 and init % 4 == 0)


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _u32(value):
    return int(value, 16) if isinstance(value, str) else int(value)


def _phase(events, name, kind):
    return next((event for event in events
                 if event.get("kind") == kind and event.get("phase") == name), None)


def _at(event, cpu, pc):
    return bool(event and event.get("cpu") == cpu
                and _u32(event.get("pc", 0)) == pc
                and event.get("stop_signal") == 5)


def _sgir_address(cpu):
    return GICD_BASE + (cpu << 15) + GIC_SGIR_OFFSET


def _after(events, previous, kind, phase, predicate):
    if previous is None:
        return None
    return next((event for event in events[events.index(previous) + 1:]
                 if event.get("kind") == kind and event.get("phase") == phase
                 and event.get("elapsed", -1) >= previous["elapsed"] and predicate(event)), None)


def _late_stages(events, handoff):
    start = _after(events, handoff, "stop", "linux_start", lambda e: _at(e, 3, LINUX_START))
    root = _after(events, start, "stop", "linux_root", lambda e: _at(e, 3, LINUX_ROOT))
    init = _after(events, root, "stop", "linux_init",
                  lambda e: _at(e, 3, LINUX_INIT) and e.get("linux_version") == LINUX_VERSION
                  and e.get("root_message") == ROOT1_PRINTK and _stock_root("rootfs1", e))
    call = _after(events, init, "stop", "root2_call",
                  lambda e: e.get("cpu") in (0, 1, 2) and _at(e, e["cpu"], ROOT2_CALL)
                  and e.get("sp", 0) > 16 and _root2_mismatch(e.get("before", {})))
    entry = _after(events, call, "step", "root2_call",
                   lambda e: e.get("cpu") == call["cpu"] and e.get("stop_signal") == 5
                   and e.get("pc_before") == ROOT2_CALL and e.get("pc_after") == ROOT2_ENTRY
                   and e.get("lr") == ROOT2_CALL + 5 and e.get("sp") == call["sp"])
    read = _after(events, entry, "stop", "root2_read",
                  lambda e: _at(e, entry["cpu"], ROOT2_READ)
                  and e.get("sp") == entry["sp"] - 16 and e.get("args") == list(ROOT2_ARGS))
    copied = _after(events, read, "stop", "root2_read_return",
                    lambda e: _at(e, read["cpu"], ROOT2_READ_RETURN)
                    and e.get("sp") == read["sp"] and e.get("return_value") == 0
                    and _stock_root("rootfs2", e))
    mounted = None
    for event in events[events.index(copied) + 1:] if copied else ():
        if (event.get("kind") == "stop" and event.get("phase") == "root2_mount"
                and event.get("elapsed", -1) >= copied["elapsed"]
                and _at(event, 3, MOUNT_CALL) and _is_root2_mount(event)):
            mounted = _after(events, event, "stop", "root2_mount_return",
                             lambda e: _at(e, 3, MOUNT_RETURN)
                             and e.get("sp") == event.get("sp") and e.get("sp", 0) > 0
                             and e.get("return_value") == 0)
            if mounted:
                break
    s3 = {"cpu3_linux_rootfs1": bool(init), "rtos_rootfs2_nand_read": bool(copied),
          "cpu3_rootfs2_mounted": bool(mounted)}

    module = _after(events, init, "stop", "icc_module",
                    lambda e: _at(e, 3, MODULE_INIT_CALL) and e.get("module") == "cpu_iccdrv"
                    and _module_addresses(e.get("text_base", 0), e.get("init_base", 0)))
    ready_write = _after(events, module, "step", "icc_linux_ready",
                         lambda e: e.get("cpu") == 3 and e.get("stop_signal") == 5
                         and e.get("pc_before") == module["init_base"] + 0x284
                         and e.get("pc_after") == e["pc_before"] + 4
                         and e.get("address") == ICC + 7 and e.get("before") in (0, 1)
                         and e.get("after") == 2)
    epochs = []
    if ready_write:
        epochs = [event for event in events[events.index(ready_write) + 1:]
                  if event.get("kind") == "sample" and event.get("phase") == "icc_ready"
                  and isinstance(event.get("sample_id"), int) and event["sample_id"] > 0
                  and event.get("elapsed", -1) >= ready_write["elapsed"] and _icc_ready(event)]
    best = set()
    for ready in epochs:
        transfers = set()
        start_index = events.index(ready) + 1
        end_index = next((i for i in range(start_index, len(events))
                          if events[i].get("kind") == "sample"
                          and events[i].get("phase") in ("icc_ready", "icc_not_ready")), len(events))
        interval = events[start_index:end_index]
        for index, event in enumerate(interval):
            if (event.get("kind") != "transfer" or event.get("phase") != "icc"
                    or event.get("elapsed", -1) < ready["elapsed"]):
                continue
            link = event.get("link")
            if (link not in ICC_LINKS or not _valid_transfer(event)
                    or event.get("ready_id") != ready["sample_id"]
                    or event["baseline_id"] < ready["sample_id"]):
                continue
            if any(_matching_driver(io, event, module["text_base"], ready["elapsed"], i < index)
                   for i, io in enumerate(interval)):
                transfers.add(link)
        if len(transfers) > len(best):
            best = transfers
    return s3, {"icc_icsm_and_both_sides_ready": bool(epochs),
                "icc_linux_to_rtos_sgi14": "3_to_2" in best,
                "icc_rtos_to_linux_sgi14": "2_to_3" in best}


def _root2_mismatch(report):
    address, size, _, _ = ROOTFS["rootfs2"]
    compared = report.get("bytes_compared")
    return (report.get("address") == address and
            (compared == 0 and "bytes_used" in report and report["bytes_used"] != size
             or compared == size and re.fullmatch(r"[0-9a-f]{64}", report.get("sha256") or "")
             and report["sha256"] != ROOTFS_DIGEST["rootfs2"]))


def _is_root2_mount(event):
    # MS_RDONLY with an ordinary new filesystem mount.
    flags = event.get("flags", 0)
    if flags & 0xFFFF0000 == 0xC0ED0000:
        flags &= 0xFFFF
    return (event.get("source") == "/dev/mtdblock1" and event.get("target") == "/mnt/rfs2"
            and event.get("filesystem") == "squashfs" and flags & 1
            and not flags & (32 | 4096 | 8192 | 16384 | 0x1E0000))


def _icc_ready(event):
    states, channels, pools = (event.get(key) for key in ("states", "channels", "pools"))
    return (event.get("icc_header") == event.get("icsm_header") == 0x10C0
            and event.get("icc_byte2") == event.get("icsm_byte2") == 0
            and event.get("icsm_size") == 0x28
            and isinstance(states, (list, tuple)) and len(states) == 4
            and all(type(s) is int and 0 <= s <= 255 for s in states)
            and states[2] == states[3] == 2
            and isinstance(channels, (list, tuple)) and len(channels) == 4
            and all(_uint(word) for word in channels) and channels[2] & channels[3] & 2 != 0
            and isinstance(pools, (list, tuple)) and len(pools) == 2
            and all(isinstance(pool, (list, tuple)) and len(pool) == 4
                    and tuple(pool[:3]) == (base, SLOT_SIZE, SLOT_COUNT) and _bitmap(pool[3])
                    for base, pool in zip(POOL_BASES, pools)))


def _uint(value):
    return type(value) is int and 0 <= value <= 0xFFFFFFFF


def _bitmap(value):
    return _uint(value) and value >> SLOT_COUNT == 0xFFFFFF


def _allocated(message, link):
    pool = ICC_LINKS[link][3]
    pa, bitmap = message.get("block_pa"), message.get("bitmap")
    if (message.get("pool") != pool or message.get("block_length") != SLOT_SIZE
            or not _uint(pa) or not _bitmap(bitmap)):
        return False
    slot, offset = divmod(pa - POOL_BASES[pool], SLOT_SIZE)
    return offset == 0 and 0 <= slot < SLOT_COUNT and bool(bitmap & (1 << slot))


def _valid_message(event, link):
    command = event.get("command")
    opposite_boot_commands = (0x500C, 0x5004) if link == "3_to_2" else (0x5003, 0x500D)
    return (event.get("length") == NOTICE_SIZE
            and _allocated(event, link) and event.get("body_bytes") == EVENT_SIZE
            and _uint(command) and command != 0 and command not in opposite_boot_commands
            and _uint(event.get("control"))
            and all(isinstance(event.get(key), str) and re.fullmatch(r"[0-9a-f]{64}", event[key])
                    for key in ("payload_sha256", "block_sha256")))


def _matching_driver(io, transfer, text, ready_time, before_completion):
    link = transfer["link"]
    write = link == "3_to_2"
    phase, pc = ("icc_write", text + 0x1900) if write else ("icc_read", text + 0x1A6C)
    observed = io.get("sample_id")
    if (io.get("kind") != "driver_io" or io.get("phase") != phase
            or io.get("cpu") != 3 or io.get("pc") != pc or io.get("stop_signal") != 5
            or io.get("ready_id") != transfer["ready_id"] or not _uint(observed)
            or io.get("elapsed", -1) < ready_time or not _valid_message(io, link)):
        return False
    if any(io[key] != transfer[key] for key in ("pool", "block_pa", "block_length", "payload_sha256",
                                               "command", "control", "block_sha256")):
        return False
    if write:
        return (before_completion and io["elapsed"] <= transfer["elapsed"]
                and observed == transfer["baseline_id"] and io.get("transport") == transfer["transport"])
    if io.get("capture_sample_id") != transfer["capture_sample_id"] or observed < transfer["end_sample_id"]:
        return False
    # The ring can be empty when read(2) returns even if EOIR is sampled later.
    if before_completion:
        return observed < transfer["completion_sample_id"] and io["elapsed"] <= transfer["elapsed"]
    return observed >= transfer["completion_sample_id"] and io["elapsed"] >= transfer["elapsed"]


def _sgi14_completion(src, dst):
    irq = (src << 10) | 14
    # Stock RTOS masks the source at 0x6d2cec before writing EOIR at 0x6c5094.
    # Preserve both raw values and require the source-tagged acknowledge first.
    return [["iar", dst, irq], ["eoi", dst, 14 if dst == 2 else irq]]


def _valid_transfer(event):
    link = event["link"]
    address, src, dst, _ = ICC_LINKS[link]
    before = event.get("before")
    if not (isinstance(before, (list, tuple)) and len(before) == 2
            and _uint(before[0]) and before[0] == before[1] < ICC_CAPACITY and before[0] % 4 == 0):
        return False
    end = (before[0] + 4 + NOTICE_SIZE) % ICC_CAPACITY
    ids = [event.get(key) for key in ("baseline_id", "capture_sample_id", "end_sample_id", "completion_sample_id")]
    return (event.get("address") == address and event.get("total_len") == ICC_TOTAL
            and event.get("capacity") == ICC_CAPACITY and event.get("transport") == ((dst << 14) | 1)
            and _valid_message(event, link)
            and event.get("published") == [before[0], end] and event.get("after") == [end, end]
            and all(_uint(i) for i in ids) and 0 < ids[0] < ids[1] < ids[2] <= ids[3]
            and event.get("doorbells") == [["sgir", src, _sgir_address(src), (1 << (16 + dst)) | 14],
                                           *_sgi14_completion(src, dst)])


def analyze_events(events):
    """Check that one run's staged, single-step evidence is internally consistent."""
    events = list(events)
    runs = [event for event in events if event.get("kind") == "run"]
    if len(runs) != 1:
        raise ValueError("evidence must contain exactly one run record")
    run = runs[0]
    run_id, pid = run.get("run_id"), run.get("pid")
    if not run_id or not isinstance(pid, int) or pid <= 0:
        raise ValueError("run record lacks a valid run_id or QEMU pid")
    if any(event.get("run_id") != run_id or event.get("pid") != pid for event in events):
        raise ValueError("evidence combines different QEMU pids or run ids")
    if (run.get("machine"), run.get("vcpus"), run.get("accelerator")) != ("mc892", 4, "tcg"):
        raise ValueError("evidence is not from the required mc892/TCG/4-vCPU run")
    if not re.search(r"\b8\.2\.2(?:\b|$)", run.get("qemu_version", "")):
        raise ValueError("evidence is not from QEMU 8.2.2")
    if (run.get("nand_sha256") != NAND_SHA256
            or run.get("debugger_memory_writes") is not False
            or run.get("guest_code_injected") is not False):
        raise ValueError("evidence does not prove the fixed NAND and debugger policy")

    resource = _phase(events, "resource_entry", "stop")
    returned = _phase(events, "resource_return", "stop")
    path = _phase(events, "handoff_path", "stop")
    entry = _phase(events, "mailbox_entry", "stop")
    store = _phase(events, "mailbox_store", "stop")
    store_step = _phase(events, "mailbox_store", "step")
    sender_cpu = resource.get("cpu") if resource else None
    valid_sender = sender_cpu in RTOS_CPUS
    read_ok = (valid_sender and _at(returned, sender_cpu, RESOURCE_RETURN_PC)
               and _u32(returned.get("return_value", -1)) == 0)
    path_ok = (valid_sender and _at(path, sender_cpu, HANDOFF_PATH_PC)
               and _at(entry, sender_cpu, MAILBOX_PC))
    s1 = bool(valid_sender and _at(resource, sender_cpu, RESOURCE_PC) and read_ok and path_ok
              and resource['elapsed'] <= returned['elapsed'] <= path['elapsed'] <= entry['elapsed'])
    written = bool(s1 and _at(store, sender_cpu, MAILBOX_STORE_PC)
              and _u32(store.get("str_address", 0)) == MAILBOX
              and _u32(store.get("str_value", 0)) == HANDOFF_TARGET
              and _u32(store.get("mailbox_before", 0)) == MAILBOX_EMPTY
              and store_step and store_step.get("cpu") == sender_cpu
              and store_step.get("stop_signal") == 5
              and _u32(store_step.get("pc_before", 0)) == MAILBOX_STORE_PC
              and _u32(store_step.get("pc_after", 0)) == MAILBOX_STORE_PC + 2
              and _u32(store_step.get("mailbox_before", 0)) == MAILBOX_EMPTY
              and _u32(store_step.get("mailbox_after", 0)) == HANDOFF_TARGET
              and entry['elapsed'] <= store['elapsed'] <= store_step['elapsed'])

    sgi = _phase(events, "sgi_store", "stop")
    sgi_step = _phase(events, "sgi_store", "step")
    branch = _phase(events, "cpu3_loader3_branch", "stop")
    branch_step = _phase(events, "cpu3_loader3_branch", "step")
    sgir_ok = bool(valid_sender and _at(sgi, sender_cpu, SGI_PC)
                   and _u32(sgi.get("sgi_value", 0)) == SGI2_CPU3_VALUE
                   and _u32(sgi.get("gicd_base", 0)) + GIC_SGIR_OFFSET == _sgir_address(sender_cpu)
                   and _u32(sgi.get("sgir_address", 0)) == _sgir_address(sender_cpu)
                   and sgi.get("target_mask") == 1 << 3 and sgi.get("sgi_id") == 2)
    sgi_executed = bool(sgir_ok and sgi_step and sgi_step.get("cpu") == sender_cpu
                        and sgi_step.get("stop_signal") == 5
                        and _u32(sgi_step.get("pc_before", 0)) == SGI_PC
                        and _u32(sgi_step.get("pc_after", 0)) == SGI_PC + 4)
    branched = bool(_at(branch, 3, CPU3_BRANCH_PC)
                    and _u32(branch.get("branch_target", 0)) == HANDOFF_TARGET
                    and branch_step and branch_step.get("cpu") == 3
                    and branch_step.get("stop_signal") == 5
                    and _u32(branch_step.get("pc_before", 0)) == CPU3_BRANCH_PC
                    and _u32(branch_step.get("pc_after", 0)) == HANDOFF_TARGET)
    s2 = bool(written and sgi_executed and branched
              and store_step.get("elapsed", 0) <= sgi.get("elapsed", 0)
              <= sgi_step.get("elapsed", 0) <= branch.get("elapsed", 0)
              <= branch_step.get("elapsed", 0))

    s3_evidence, s4_evidence = _late_stages(events, branch_step if s2 else None)
    s3 = all(s3_evidence.values())
    s4 = s3 and all(s4_evidence.values())
    return {
        "status": "QEMU_VERIFIED" if s4 else "NOT_VERIFIED",
        "S1": {"status": "QEMU_VERIFIED" if s1 else "NOT_VERIFIED",
               "cpu": sender_cpu if valid_sender else None,
               "evidence": {"rtos_resource_read_returned_success": read_ok,
                            "rtos_followed_handoff_path": path_ok}},
        "S2": {"status": "QEMU_VERIFIED" if s2 else "NOT_VERIFIED",
               "cpu": sgi.get("cpu") if sgi else None,
               "evidence": {"rtos_store_instruction_changed_mailbox": written,
                            "rtos_executed_gicd_sgir_store": sgi_executed,
                            "sgir_address_and_cpu3_sgi2_value": sgir_ok,
                            "cpu3_loader3_branch_reached_handoff_target": branched}},
        "S3": {"status": "QEMU_VERIFIED" if s3 else "NOT_VERIFIED", "evidence": s3_evidence},
        "S4": {"status": "QEMU_VERIFIED" if s4 else "NOT_VERIFIED", "evidence": s4_evidence},
        "provenance": {"pid": pid, "run_id": run_id, "nand_sha256": run["nand_sha256"],
                       "qemu_version": run.get("qemu_version"), "machine": run["machine"],
                       "vcpus": run["vcpus"], "accelerator": run["accelerator"]},
    }


class RSP:
    """Small acknowledged GDB-remote client for the local QEMU stub."""

    def __init__(self, sock):
        self.sock = sock
        self.pending = bytearray()

    def _fill(self, length):
        while len(self.pending) < length:
            chunk = self.sock.recv(8192)
            if not chunk:
                raise EOFError("QEMU GDB socket closed")
            self.pending.extend(chunk)

    def send(self, command):
        raw = command.encode("ascii")
        self.sock.sendall(b"$" + raw + b"#" + f"{sum(raw) & 0xff:02x}".encode())
        self._fill(1)
        if self.pending.pop(0) != ord("+"):
            raise OSError(f"unexpected GDB acknowledgement for {command[:24]!r}")

    def recv(self):
        self._fill(1)
        if self.pending[0] != ord("$"):
            raise OSError("expected a GDB remote packet")
        while (end := self.pending.find(b"#", 1)) < 0:
            self._fill(len(self.pending) + 1)
        self._fill(end + 3)
        data = self.pending[1:end]
        checksum = self.pending[end + 1:end + 3]
        del self.pending[:end + 3]
        if int(checksum, 16) != sum(data) & 0xFF:
            raise OSError("GDB packet checksum mismatch")
        self.sock.sendall(b"+")
        return data.decode("ascii")

    def call(self, command):
        self.send(command)
        return self.recv()

    def ok(self, command):
        reply = self.call(command)
        if reply != "OK":
            raise OSError(f"GDB command {command!r} returned {reply!r}")

    def regs(self, thread):
        self.ok(f"Hg{thread}")
        raw = bytes.fromhex(self.call("g"))
        if len(raw) < 16 * 4:
            raise OSError("short ARM register packet")
        return list(struct.unpack_from("<16I", raw))

    def memory(self, address, length):
        raw = self.call(f"m{address:x},{length:x}")
        if raw.startswith("E"):
            raise OSError(f"GDB memory read failed at {address:#x}: {raw}")
        data = bytes.fromhex(raw)
        if len(data) != length:
            raise OSError(f"short GDB memory read at {address:#x}")
        return data

    @contextmanager
    def physical_mode(self):
        self.ok("Qqemu.PhyMemMode:1")
        try:
            yield
        finally:
            self.ok("Qqemu.PhyMemMode:0")

    def register_map(self):
        self.call("qSupported")
        registers = {}
        next_number = 0

        def read_xml(annex):
            offset, data = 0, bytearray()
            while True:
                reply = self.call(f"qXfer:features:read:{annex}:{offset:x},800")
                if not reply or reply[0] not in "ml":
                    raise OSError(f"target XML unavailable for {annex}")
                raw = iter(reply[1:].encode("ascii"))
                chunk = bytes(next(raw) ^ 0x20 if byte == 0x7D else byte for byte in raw)
                data.extend(chunk)
                offset += len(chunk)
                if reply[0] == "l":
                    break
                if not chunk or offset > 2**20:
                    raise OSError("invalid target XML length")
            # The QEMU 8.2.2 target annex uses xi:include without declaring xi.
            if annex == "target.xml" and b"xmlns:xi=" not in data:
                data = data.replace(b"<target>", b'<target xmlns:xi="http://www.w3.org/2001/XInclude">', 1)
            document = ET.fromstring(data)
            nonlocal next_number
            for child in document.iter():
                if child.tag == "{http://www.w3.org/2001/XInclude}include":
                    read_xml(child.attrib["href"])
                elif child.tag == "reg":
                    next_number = int(child.get("regnum", next_number))
                    name = child.attrib["name"]
                    registers.setdefault(name, []).append((next_number, int(child.attrib["bitsize"])))
                    next_number += 1

        read_xml("target.xml")
        return registers

    def cp15(self, register_map, cpu, bank):
        self.ok(f"Hg{cpu + 1:x}")
        result = {}
        for name in (*CP15_NAMES, "MAIR0", "MAIR1"):
            if name.startswith("MAIR") and not result["TTBCR"].get("value", 0) & (1 << 31):
                break
            suffix = "_S" if bank == "S" else ""
            aliases = (name, name + "_EL1") if name.startswith("TTBR") else (name,)
            choices = [choice for alias in aliases
                       for choice in register_map.get(alias + suffix, [])]
            if choices:
                width = max(bits for _, bits in choices)
                choices = [(number, bits) for number, bits in choices if bits == width]
            result[name] = {"status": "unavailable"}
            if bank is not None and len(choices) == 1:
                number, bits = choices[0]
                reply = self.call(f"p{number:x}")
                if len(reply) == bits // 4 and re.fullmatch(r"[0-9a-fA-F]+", reply):
                    result[name] = {"status": "read", "regnum": number,
                                    "value": int.from_bytes(bytes.fromhex(reply), "little")}
        return result


class QMP:
    """Use the monitor only to translate paused guest virtual addresses."""

    def __init__(self, stream):
        self.stream = stream
        if "QMP" not in json.loads(stream.readline()):
            raise OSError("missing QMP greeting")
        self.command("qmp_capabilities")

    def command(self, command, **arguments):
        self.stream.write((json.dumps({"execute": command, "arguments": arguments}) + "\n").encode())
        self.stream.flush()
        while True:
            reply = self.stream.readline()
            if not reply:
                raise EOFError("QMP socket closed")
            result = json.loads(reply)
            if "return" in result:
                return result["return"]
            if "error" in result:
                raise OSError(f"QMP command {command} failed")

    def translate(self, cpu, page):
        result = self.command("human-monitor-command", **{
            "command-line": f"gva2gpa {page:#x}", "cpu-index": cpu})
        match = re.fullmatch(r"gpa: (0x[0-9a-fA-F]+|0)\s*", result)
        if not match:
            raise OSError(f"unmapped CPU{cpu} VA {page:#x}")
        return int(match[1], 0)

    def cpu_mode(self, cpu):
        info = self.command("human-monitor-command", **{
            "command-line": "info registers", "cpu-index": cpu})
        match = re.search(r"^PSR=([0-9a-fA-F]{8}) .... [AT] (?:(S|NS) )?(\w+)32",
                          info, re.MULTILINE)
        if not match:
            return None, None
        # Monitor mode can see a different translation regime; leave it unclassified.
        return (None if match[3].lower() == "mon" else match[2] or "NS",
                int(match[1], 16) & 0x1F)


# Explicit RAM windows from mc892_board.c. Never send an RSP read to guest MMIO.
RAM = ((0x4000, 0x18000000), (0x70028000, 0x7002C000),
       (0x7B000000, 0x7B010000), (0x7B020000, 0x7B030000), (0x7B100000, 0x7B200000),
       (0x80000000, 0x98000000), (0x1F0000000, 0x1F8000000))


class GuestRAM:
    """Read RAM only, using a fresh translation cache for each guest pause."""

    def __init__(self, rsp, qmp):
        self.rsp, self.qmp = rsp, qmp
        self.pages = {}

    def physical(self, address, size):
        if size < 0 or not any(lo <= address <= address + size <= hi for lo, hi in RAM):
            raise OSError(f"read outside board RAM at {address:#x}")
        return b"".join(self.rsp.memory(address + pos, min(2048, size - pos))
                        for pos in range(0, size, 2048))

    def address(self, cpu, address):
        if not 0 <= address <= 0xFFFFFFFF:
            raise OSError("invalid AArch32 virtual address")
        page = address & ~0xFFF
        key = cpu, page
        if key not in self.pages:
            self.pages[key] = self.qmp.translate(cpu, page)
        return self.pages[key] + (address & 0xFFF)

    def virtual(self, cpu, address, size):
        data = bytearray()
        while size:
            count = min(size, 0x1000 - (address & 0xFFF))
            data.extend(self.physical(self.address(cpu, address), count))
            address += count
            size -= count
        return bytes(data)

    def is_string(self, cpu, address, expected):
        value = expected.encode("ascii") + b"\0"
        try:
            return self.virtual(cpu, address, len(value)) == value
        except OSError:
            return False


def _loader3_word(index):
    attributes = (0x15C06 if index < 0x161 else 0x2002
                  if 0x700 <= index < 0x800 else 0x11C02)
    return (index << 20) | attributes


def _section(word, va):
    if word & 3 == 0:
        return "fault", None, {}
    if word & 3 == 1:
        return "coarse", word & 0xFFFFFC00, {
            "pxn": (word >> 2) & 1, "ns": (word >> 3) & 1, "domain": (word >> 5) & 15}
    supersection = bool(word & (1 << 18))
    pa = ((word & 0xFF000000) | ((word & 0xF00000) << 12) | ((word & 0x1E0) << 31)
          | (va & 0xF00000)) if supersection else word & 0xFFF00000
    return "supersection" if supersection else "section", pa, {
        "ap": ((word >> 13) & 4) | ((word >> 10) & 3), "xn": (word >> 4) & 1,
        "pxn": word & 1, "domain": None if supersection else (word >> 5) & 15,
        "tex": (word >> 12) & 7, "c": (word >> 3) & 1, "b": (word >> 2) & 1,
        "s": (word >> 16) & 1, "ng": (word >> 17) & 1, "ns": (word >> 19) & 1,
    }


def short_l1_diff(data):
    if not 4 <= len(data) <= 16384 or len(data) % 4:
        raise ValueError("invalid short-descriptor L1 size")
    ranges = []
    for i, (word,) in enumerate(struct.iter_unpack("<I", data)):
        stock = _loader3_word(i)
        if word == stock:
            continue
        va = i << 20
        kind, pa, fields = _section(word, va)
        _, old_pa, old = _section(stock, va)
        changes = {key: [old.get(key), fields.get(key)] for key in old.keys() | fields.keys()
                   if old.get(key) != fields.get(key)}
        # Coarse entries point to L2 tables. Their base is not an output mapping.
        row = {"kind": kind, "attributes": changes, "mapping_changed": pa != old_pa or kind != "section"}
        if (ranges and ranges[-1]["va_end"] == va
                and all(ranges[-1][key] == value for key, value in row.items())
                and (pa is None or kind != "coarse" and ranges[-1]["pa_end"] == pa)):
            ranges[-1]["va_end"] += 1 << 20
            if pa is not None:
                ranges[-1]["pa_end"] += 1 << 20
        else:
            ranges.append({**row, "va_start": va, "va_end": va + (1 << 20), "pa_start": pa,
                           "pa_end": pa + (1 << 20) if kind in ("section", "supersection") else None})
    return {"entries": len(data) // 4, "sha256": hashlib.sha256(data).hexdigest(),
            "changed_entries": sum((r["va_end"] - r["va_start"]) >> 20 for r in ranges),
            "different_ranges": ranges}


def decode_mair(mair0, mair1):
    """Decode the Cortex-A7 MAIR encodings (Arm DDI 0464, tables 4-56/57)."""
    def cache_policy(nibble):
        if nibble == 4:
            return {"policy": "non_cacheable"}
        return {"policy": "write_back" if nibble & 4 else "write_through",
                "read_allocate": bool(nibble & 2), "write_allocate": bool(nibble & 1)}

    result = []
    for register in (mair0, mair1):
        for shift in range(0, 32, 8):
            value = None if register is None else (register >> shift) & 0xFF
            if value is None:
                attr = {"type": "unknown", "cacheable": None}
            elif value in (0, 4):
                attr = {"type": "device" if value else "strongly_ordered", "cacheable": False}
            elif not (value >> 4) or not (value & 15):
                attr = {"type": "unpredictable", "cacheable": None}
            else:
                attr = {"type": "normal", "cacheable": value != 0x44,
                        "inner": cache_policy(value & 15), "outer": cache_policy(value >> 4)}
            result.append({"encoding": value, **attr})
    return result


def lpae_leaf(word, inherited, sctlr, bank):
    ap = (word >> 6) & 3
    # APTable[0] forbids user access, APTable[1] forbids writes at both levels.
    effective_ap = (ap & ~(inherited >> 2 & 1)) | (inherited >> 2 & 2)
    xn, pxn = bool(word & (1 << 54)), bool(word & (1 << 53))
    effective_xn, effective_pxn = xn or bool(inherited & 2), pxn or bool(inherited & 1)
    af = bool(word & (1 << 10))
    writable, user = effective_ap < 2, bool(effective_ap & 1)
    wxn, uwxn = bool(sctlr & (1 << 19)), bool(sctlr & (1 << 20))
    kernel_x = not (effective_xn or effective_pxn or wxn and writable or uwxn and user and writable)
    user_x = not (effective_xn or wxn and writable)
    ns = bool(word & (1 << 5))
    return {"ap": ap, "effective_ap": effective_ap, "xn": xn, "pxn": pxn,
            "effective_xn": effective_xn, "effective_pxn": effective_pxn, "af": af,
            "attr_index": (word >> 2) & 7, "sh": (word >> 8) & 3,
            "ng": bool(word & (1 << 11)), "ns": ns,
            "effective_ns": bank == "NS" or ns or bool(inherited & 16),
            "table_attrs": inherited,
            "pl1": ("r" + ("w" if writable else "-") + ("x" if kernel_x else "-")) if af else "---",
            "pl0": ("r" + ("w" if writable else "-") + ("x" if user_x else "-")) if af and user else "---"}


def walk_lpae(read, registers, bank):
    """Walk the two active AArch32 stage-1 VA ranges from a single pause."""
    def reg(name):
        return registers.get(name, {}).get("value")

    ttbcr, sctlr = reg("TTBCR"), reg("SCTLR")
    t0sz, t1sz = ttbcr & 7, (ttbcr >> 16) & 7
    ceiling = 1 << 32
    size0, size1 = ceiling >> t0sz, ceiling >> t1sz
    select1 = ceiling - size1 if t1sz else size0
    limit0 = min(size0, select1)
    mair = decode_mair(reg("MAIR0"), reg("MAIR1"))
    roots, mappings, cache, tables, issues = {}, [], {}, [], []
    counts = Counter()

    def read_table(base, count):
        key = base, count
        if key not in cache:
            try:
                data = read(base, count * 8)
                if len(data) != count * 8:
                    raise OSError("short LPAE table read")
            except OSError:
                cache[key] = None
            else:
                endian = ">" if sctlr & (1 << 25) else "<"
                cache[key] = (hashlib.sha256(data).hexdigest(), struct.unpack(f"{endian}{count}Q", data))
        return cache[key]

    def walk(name, level, base, words, va, active, inherited):
        span = LPAE_SPANS[level]
        for index, word in enumerate(words):
            start = va + index * span
            end = start + span
            if end <= active[0] or start >= active[1]:
                continue
            if not word & 1:  # Both 00 and 10 are architecturally invalid descriptors.
                counts[name, level, "fault"] += 1
                continue
            pa = word & LPAE_PA_MASK & ~0xFFF
            problem = None
            if level < 3 and word & 2:
                counts[name, level, "table"] += 1
                table = read_table(pa, 512)
                if table is not None:
                    digest, descriptors = table
                    tables.append({"ttbr": name, "level": level + 1, "base_pa": pa,
                                   "va_start": start, "sha256": digest})
                    walk(name, level + 1, pa, descriptors, start, active, inherited | (word >> 59))
                    continue
                problem = "unreadable_table"
            elif level == 3 and not word & 2:
                problem = "reserved_l3_type"
            elif pa & (span - 1):
                problem = "nonzero_block_sbz_bits"
            if problem:
                issues.append({"ttbr": name, "level": level, "descriptor_pa": base + 8 * index,
                               "word": word, "va_start": start, "va_end": end, "reason": problem})
                continue
            attrs = lpae_leaf(word, inherited, sctlr, bank)
            va_start, va_end = max(start, active[0]), min(end, active[1])
            pa += va_start - start
            length = va_end - va_start
            shape = {"ttbr": name, "level": level, "page_size": span,
                     "memory": mair[attrs["attr_index"]], **attrs}
            last = mappings[-1] if mappings else None
            if (last and last["va_end"] == va_start and last["pa_end"] == pa
                    and all(last[key] == value for key, value in shape.items())):
                last["va_end"] = va_end
                last["pa_end"] += length
                last["leaf_count"] += 1
            else:
                mappings.append({**shape, "va_start": va_start, "va_end": va_end,
                                 "pa_start": pa, "pa_end": pa + length, "leaf_count": 1})
            counts[name, level, "leaf"] += 1

    for name, tsz, arch_va, start, end, epd in (
            ("TTBR0", t0sz, 0, 0, limit0, 7),
            ("TTBR1", t1sz, ceiling - size1, select1, ceiling, 23)):
        # At exactly 30 input bits the full L2 can be indexed directly.
        level = 1 if tsz < 2 else 2
        entries = (ceiling >> tsz) // LPAE_SPANS[level]
        ttbr = reg(name)
        base = None if ttbr is None else (ttbr & LPAE_PA_MASK) & -(8 * entries)
        disabled = bool(ttbcr & (1 << epd))
        root = {"format": "lpae", "level": level, "entry_bytes": 8, "entries": entries,
                "base_pa": base, "va_start": start, "va_end": end, "tsz": tsz,
                "asid": None if ttbr is None else (ttbr >> 48) & 0xFF, "walk_disabled": disabled}
        roots[name] = root
        if start == end or disabled:
            root["status"] = "inactive" if start == end else "disabled"
        elif base is None or sctlr is None:
            root.update(status="unavailable", reason="CP15 register unavailable")
        elif (table := read_table(base, entries)) is None:
            root.update(status="unavailable", reason=f"{name} root is not readable as board RAM")
        else:
            digest, descriptors = table
            root.update(status="read", sha256=digest, descriptors=list(descriptors))
            tables.append({"ttbr": name, "level": level, "base_pa": base,
                           "va_start": arch_va, "sha256": digest})
            walk(name, level, base, descriptors, arch_va, (start, end), 0)

    return {"status": "partial" if issues or any(r["status"] == "unavailable" for r in roots.values())
            else "complete", "mair": mair, "roots": roots, "tables": tables,
            "unselected_va_gap": [limit0, select1] if limit0 < select1 else None,
            "issues": issues, "mappings": mappings,
            "counts": [{"ttbr": name, "level": level,
                        **{kind: counts[name, level, kind] for kind in ("leaf", "table", "fault")}}
                       for name in roots for level in LPAE_SPANS],
            "mapped_bytes": sum(r["va_end"] - r["va_start"] for r in mappings)}


def _clip_mappings(mappings, lo, hi, address):
    other = "pa" if address == "va" else "va"
    for row in mappings:
        start, end = max(lo, row[address + "_start"]), min(hi, row[address + "_end"])
        if start < end:
            translated = row[other + "_start"] + start - row[address + "_start"]
            yield {address + "_start": start, address + "_end": end,
                   other + "_start": translated, other + "_end": translated + end - start,
                   "pl1": row["pl1"], "pl0": row["pl0"], "attr_index": row["attr_index"],
                   "sh": row["sh"], "memory": row["memory"]}


def kernel_wx(mappings, complete):
    sections = {}
    for section, (lo, hi, expected) in KERNEL_IMAGE_RANGES.items():
        rows = list(_clip_mappings(mappings, lo, hi, "va"))
        counts = Counter()
        for row in rows:
            counts[row["pl1"]] += row["va_end"] - row["va_start"]
        covered = sum(counts.values())
        unexpected = [r for r in rows if r["pl1"] != expected or r["pl0"] != "---"]
        aliases = []
        for row in rows:
            for alias in _clip_mappings(mappings, row["pa_start"], row["pa_end"], "pa"):
                if alias["va_start"] == row["va_start"] + alias["pa_start"] - row["pa_start"]:
                    continue
                # Check conflicting W and X permissions across aliases and both PLs.
                modes = row["pl1"] + row["pl0"]
                alias_modes = alias["pl1"] + alias["pl0"]
                if "w" in modes and "x" in alias_modes or "x" in modes and "w" in alias_modes:
                    aliases.append(alias)
        sections[section] = {"va_start": lo, "va_end": hi, "expected_pl1": expected,
                             "mapped_bytes": covered, "pl1_bytes": dict(counts),
                             "unexpected_permissions": unexpected, "conflicting_pa_aliases": aliases,
                             "status": ("partial" if not complete or covered != hi - lo else
                                        "mismatch" if unexpected or aliases else "matches")}
    return {"sections": sections,
            "writable_executable_ranges": [{key: r[key] for key in
                                            ("va_start", "va_end", "pa_start", "pa_end", "pl1", "pl0")}
                                           for r in mappings if "rwx" in (r["pl1"], r["pl0"])]}


def loader3_overlap(mappings, mmu):
    """Compare shared physical windows with the stock RTOS identity sections."""
    live = {}
    for cpu in mmu:
        if cpu["cpu"] not in RTOS_CPUS:
            continue
        table = cpu["ttbr0_table"]
        dacr = cpu["cp15"]["DACR"].get("value")
        sctlr = cpu["cp15"]["SCTLR"].get("value")
        if (cpu["mmu_enabled"] and table.get("format") == "short" and table.get("entries") == 4096
                and table.get("changed_entries") == 0 and not table["ttbr0_walk_disabled"]):
            live[cpu["cpu"]] = {"dacr": dacr, "sctlr": sctlr}
    ranges = {}
    # The three loader3 RTOS tables all encode TEX/C/B=1/0/0 throughout this window.
    # In the classic (SCTLR.TRE=0) encoding it is shareable Normal non-cacheable.
    _, _, short = _section(_loader3_word(ICC >> 20), ICC)
    memory = {"type": "normal", "cacheable": False}
    for name, lo, hi in (("linux_shared_ddr", 0x80000000, 0x84000000),
                         ("ICC", ICC, ICC + 0x1000), ("ICSM", ICSM, POOL_BASES[0]),
                         ("ICSM_pool0", POOL_BASES[0], POOL_BASES[1]),
                         ("ICSM_pool1", POOL_BASES[1], POOL_BASES[1] + 0x1000),
                         ("rtos_dram_aperture", 0x84000000, 0x98000000),
                         ("linux_high_ddr", 0x1F0000000, 0x1F8000000)):
        rows = list(_clip_mappings(mappings, lo, hi, "pa"))
        for row in rows:
            if hi > 1 << 32:
                row["loader3"] = None
                continue
            diff = {"pl1": ["rwx", row["pl1"]], "pl0": ["rwx", row["pl0"]],
                    "type": [memory["type"], row["memory"]["type"]],
                    "cacheable": [memory["cacheable"], row["memory"]["cacheable"]]}
            row["loader3"] = {"va_start": row["pa_start"], "va_end": row["pa_end"],
                              "differences": {key: pair for key, pair in diff.items() if pair[0] != pair[1]}}
        unique_end, unique_bytes = lo, 0
        for row in sorted(rows, key=lambda row: row["pa_start"]):
            unique_bytes += max(0, row["pa_end"] - max(row["pa_start"], unique_end))
            unique_end = max(unique_end, row["pa_end"])
        ranges[name] = {"pa_start": lo, "pa_end": hi, "linux_mapped_pa_bytes": unique_bytes,
                        "loader3_overlap_bytes": unique_bytes if hi <= 1 << 32 else 0,
                        "linux_aliases": rows}
    confirmed = all(core in live and live[core]["dacr"] == 0xFFFFFFFF
                    and live[core]["sctlr"] is not None and not live[core]["sctlr"] & (1 << 28)
                    for core in RTOS_CPUS)
    return {"status": "live_match" if confirmed else "reference_only", "rtos_live_stock_cpus": live,
            "loader3_short": {**short, "memory": memory, "pl1": "rwx", "pl0": "rwx",
                              "dacr": 0xFFFFFFFF, "identity": True}, "windows": ranges}


def sample_mmu(memory, cpu, registers, bank):
    result = {"cpu": cpu, "bank": bank, "cp15": registers, "loader3_l1_pa": 0x120000 + cpu * 0x4000}
    ttbr = registers["TTBR0"].get("value")
    ttbcr = registers["TTBCR"].get("value")
    sctlr = registers["SCTLR"].get("value")
    result["mmu_enabled"] = None if sctlr is None else bool(sctlr & 1)
    if ttbcr is not None and ttbcr & (1 << 31):
        walk = walk_lpae(memory.physical, registers, bank)
        result["lpae"] = walk
        result["ttbr0_table"] = {**walk["roots"]["TTBR0"], "ttbcr_n_or_t0sz": ttbcr & 7,
                                 "ttbr0_walk_disabled": bool(ttbcr & (1 << 7)),
                                 "loader3_diff": "unavailable_different_descriptor_format"}
        result["ttbr1_table"] = walk["roots"]["TTBR1"]
        return result
    if ttbr is None or ttbcr is None:
        result["ttbr0_table"] = {"status": "unavailable", "reason": "CP15 register unavailable"}
        return result
    n = ttbcr & 7
    entries = 4096 >> n
    base = (ttbr & 0xFFFFFFFF) & -(4 * entries)
    table = {"format": "short", "level": 1, "base_pa": base, "entry_bytes": 4,
             "ttbcr_n_or_t0sz": n, "entries": entries, "ttbr0_walk_disabled": bool(ttbcr & (1 << 4))}
    try:
        data = memory.physical(base, entries * 4)
        table["status"] = "read"
        table.update(short_l1_diff(data))
    except OSError:
        table.update(status="unavailable", reason="TTBR0 range not readable as board RAM")
    result["ttbr0_table"] = table
    return result


def parse_tcbs(data, index, read_stack, running):
    if len(data) != TCB_COUNT * TCB_SIZE or len(index) != TCB_COUNT * 4:
        raise ValueError("truncated TCB or index array")
    tasks = []
    for slot, (pointer,) in enumerate(struct.iter_unpack("<I", index)):
        address = TCB_BASE + slot * TCB_SIZE
        offset = slot * TCB_SIZE
        words = struct.unpack_from("<81I", data, offset)
        task_id = slot + 1
        live = words[0] == 0x54485244 and words[48] == task_id and pointer == address
        row = {"id": task_id, "address": address, "index_pointer": pointer, "record_id": words[48],
               "thread_signature": words[0] == 0x54485244, "live": live}
        tasks.append(row)
        if not live:
            continue
        low, top, size = words[3:6]
        row.update(name=data[offset + 196:offset + 208].split(b"\0", 1)[0].decode("ascii", "replace"),
                   stack_bottom=low, stack_top_inclusive=top, stack_bytes=size, saved_sp=words[2],
                   priority=words[11], threadx_state=words[12], entry=words[54],
                   state=words[59], wait_reason=words[64])
        cpu, live_sp = running.get(address, (None, None))
        row.update(running_cpu=cpu, live_sp=live_sp, live_sp_used_bytes=None,
                   saved_sp_used_bytes=None, fill_high_water_bytes=None)
        if not (0 < low <= top < 0xFFFFFFFF and top - low + 1 == size <= 0x20000):
            row["stack_status"] = "invalid_bounds"
            continue
        end = top + 1
        if low <= words[2] <= end:
            row["saved_sp_used_bytes"] = end - words[2]
        if live_sp is not None and low <= live_sp <= end:
            row["live_sp_used_bytes"] = end - live_sp
        try:
            stack = read_stack(cpu if cpu is not None else 0, low, size)
        except OSError:
            row["stack_status"] = "unavailable"
            continue
        if len(stack) != size:
            row["stack_status"] = "unavailable"
            continue
        used = len(stack.lstrip(b"\xEF"))
        # A measurable watermark needs surviving fill at the low end. All-changed
        # bytes could also be an overwritten guard, so report that case separately.
        row["stack_status"] = "fill_prefix_observed" if used < size else "no_fill_prefix"
        if used < size:
            row["fill_high_water_bytes"] = used
    live_tasks = [task for task in tasks if task["live"]]
    return {"status": "read", "slots": TCB_COUNT, "live": len(live_tasks),
            "active_vendor_non_dormant": sum(task["state"] not in (0, 16) for task in live_tasks),
            "threadx_ready": sum(task["threadx_state"] == 0 for task in live_tasks),
            "current_on_core": sum(task["running_cpu"] is not None for task in live_tasks),
            "state_counts": dict(Counter(task["state"] for task in live_tasks)),
            "wait_reason_counts": dict(Counter(task["wait_reason"] for task in live_tasks)),
            "tasks": tasks}


def parse_load(header, base, size):
    if len(header) != 28 or header[:4] != b"LOAD":
        return None
    zero_start, zero_end, dest, dest_end, source, source_end = struct.unpack_from("<6I", header, 4)
    if (not base + 28 <= source <= source_end <= base + size
            or not 0x04790000 <= dest <= dest_end == zero_start <= zero_end <= 0x056301AC
            or source_end - source != dest_end - dest
            or any(word % 4 for word in (zero_start, zero_end, dest, source, source_end))):
        return None
    return {"copy_source": [source, source_end], "copy_destination": [dest, dest_end],
            "zero_range": [zero_start, zero_end], "copy_bytes": source_end - source}


def sample_postboot(memory):
    reports = {}
    for number, (base, size) in enumerate(POSTBOOT, 1):
        row = {"header_va": base, "status": "unavailable"}
        reports[f"postboot{number}"] = row
        try:
            plan = parse_load(memory.virtual(0, base, 28), base, size)
            if plan is None:
                row["status"] = "no_valid_load_header"
                continue
            row.update(plan)
            if not plan["copy_bytes"]:
                row["status"] = "empty_load_stub"
                continue
            length = plan["copy_bytes"]
            source = memory.virtual(0, plan["copy_source"][0], length)
            dest = memory.virtual(0, plan["copy_destination"][0], length)
            row.update(source_sha256=hashlib.sha256(source).hexdigest(),
                       destination_sha256=hashlib.sha256(dest).hexdigest(),
                       status="copy_matched" if source == dest and any(source) else "copy_not_matched")
            lo, hi = plan["zero_range"]
            row["zero_range_all_zero"] = not any(memory.virtual(0, lo, hi - lo))
        except OSError:
            # Preserve a valid header or completed copy comparison if a later RAM read failed.
            row["partial_read"] = True
    return reports


def sample_boot_causality(memory, tcbs, cpu_pcs):
    fields = ("name", "address", "state", "threadx_state", "wait_reason", "priority",
              "saved_sp", "running_cpu")
    key_tasks = {f"{task_id:03d}": {"status": "unavailable"} for task_id in BOOT_TASKS}
    wait_stack = {"status": "unavailable", "thumb_return_address": TASK001_WAIT_RETURN,
                  "contains_marker": None}
    for task in tcbs.get("tasks", []):
        if task["id"] not in BOOT_TASKS or not task["live"]:
            continue
        key_tasks[f'{task["id"]:03d}'] = {"status": "read", **{field: task[field] for field in fields}}
        if task["id"] != 1:
            continue
        start, size = task["saved_sp"], task["saved_sp_used_bytes"]
        if size is None or size < 4 or start % 4:
            continue
        size -= size % 4
        wait_stack.update(window_start=start, window_bytes=size)
        try:
            stack = memory.virtual(0, start, size)
        except OSError:
            continue
        offsets = [offset for offset, (word,) in enumerate(struct.iter_unpack("<I", stack))
                   if word == TASK001_WAIT_RETURN]
        wait_stack.update(status="read", contains_marker=bool(offsets),
                          match_addresses=[start + 4 * offset for offset in offsets])

    events = {}
    for event, slot in BOOT_EVENT_SLOTS.items():
        row = {"slot_address": slot, "status": "unavailable", "bitmap": None}
        events[str(event)] = row
        try:
            pointer, = struct.unpack("<I", memory.virtual(0, slot, 4))
            row["object_pointer"] = pointer
            if not pointer or pointer % 4 or pointer > 0xFFFFFFF4:
                row["status"] = "invalid_object_pointer"
                continue
            row["bitmap_address"] = pointer + 8
            row["bitmap"], = struct.unpack("<I", memory.virtual(0, pointer + 8, 4))
            row["status"] = "read"
        except OSError:
            pass

    state_words = {}
    for address in BOOT_STATE_WORDS:
        row = {"status": "unavailable", "value": None}
        state_words[f"0x{address:08x}"] = row
        try:
            row["value"], = struct.unpack("<I", memory.virtual(0, address, 4))
            row["status"] = "read"
        except OSError:
            pass
    return {"cpu_pcs": cpu_pcs, "key_tasks": key_tasks, "task001_saved_stack": wait_stack,
            "event_flags": events, "state_words": state_words}


def collect_runtime_state(rsp, memory):
    try:
        register_map = rsp.register_map()
    except (OSError, ET.ParseError, ValueError):
        register_map = {}
    mmu, running, cpu_pcs = [], {}, []
    for cpu in range(4):
        bank, mode = memory.qmp.cpu_mode(cpu)
        registers = rsp.cp15(register_map, cpu, bank)
        mmu.append(sample_mmu(memory, cpu, registers, bank))
        try:
            regs = rsp.regs(f"{cpu + 1:x}")
        except OSError:
            regs = None
        cpu_pcs.append(regs[15] if regs is not None else None)
        if cpu in RTOS_CPUS:
            try:
                current, = struct.unpack("<I", memory.virtual(cpu, 0x20040 + cpu * 4, 4))
                sp = regs[13] if regs is not None and mode in (0x10, 0x13, 0x1F) else None
                if current:
                    running[current] = cpu, sp
            except OSError:
                pass
    try:
        records = memory.virtual(0, TCB_BASE, TCB_COUNT * TCB_SIZE)
        index = memory.virtual(0, TCB_INDEX, TCB_COUNT * 4)
        tcbs = parse_tcbs(records, index, memory.virtual, running)
    except OSError:
        tcbs = {"status": "unavailable", "slots": TCB_COUNT}
    linux = mmu[3]
    if linux["mmu_enabled"] and (lpae := linux.get("lpae")) is not None:
        mappings = lpae["mappings"]
        lpae["kernel_wx"] = kernel_wx(mappings, lpae["status"] == "complete")
        lpae["loader3_pa_diff"] = loader3_overlap(mappings, mmu)
        lpae["device_type_ranges"] = [r for r in mappings if r["memory"]["type"] in
                                      ("device", "strongly_ordered")]
        lpae["mmio_candidates"] = [r for r in mappings if not any(
            lo <= r["pa_start"] and r["pa_end"] <= hi for lo, hi in RAM)]
        checks = {}
        probes = {name: lo for name, (lo, _, _) in KERNEL_IMAGE_RANGES.items()}
        probes["pc"] = cpu_pcs[3]
        for name in lpae["roots"]:
            probes[name] = next((r["va_start"] for r in mappings if r["ttbr"] == name), None)
        for label, va in probes.items():
            if va is None:
                continue
            expected = next((r["pa_start"] + va - r["va_start"] for r in mappings
                             if r["va_start"] <= va < r["va_end"]), None)
            try:
                pa = memory.address(3, va)
            except OSError:
                pa = None
            checks[label] = {"va": va, "walk_pa": expected, "qmp_pa": pa,
                             "status": "unavailable" if pa is None else
                             "matches" if pa == expected else "mismatch"}
        lpae["translation_spot_checks"] = checks
    return {"mmu": mmu, "threadx": tcbs, "postboot": sample_postboot(memory),
            "boot_causality": sample_boot_causality(memory, tcbs, cpu_pcs)}


def linux_printk(memory):
    pointer, = struct.unpack("<I", memory.virtual(3, PRINTK_BUF_VA, 4))
    length, = struct.unpack("<I", memory.virtual(3, PRINTK_LEN_VA, 4))
    if pointer < 0xC0000000 or not (0x1000 <= length <= 0x40000) or length & (length - 1):
        raise OSError("printk buffer pointer or size outside the expected range")
    return memory.virtual(3, pointer, length)


def icc_state(memory):
    header = memory.physical(ICC, 24)
    pools = memory.physical(ICSM, 0x28)
    return {"icc_header": struct.unpack_from("<H", header)[0], "icc_byte2": header[2],
            "states": list(header[4:8]), "channels": list(struct.unpack_from("<4I", header, 8)),
            "icsm_header": struct.unpack_from("<H", pools)[0], "icsm_byte2": pools[2],
            "icsm_size": struct.unpack_from("<I", pools, 4)[0],
            "pools": [list(struct.unpack_from("<4I", pools, off)) for off in (8, 0x18)]}


def icc_ring(memory, base):
    if base not in (ICC_LINKS["3_to_2"][0], ICC_LINKS["2_to_3"][0]):
        return None
    total, read, write = struct.unpack("<IHH", memory.physical(base, 8))
    if (total == ICC_TOTAL and read < ICC_CAPACITY and write < ICC_CAPACITY
            and read % 4 == write % 4 == 0):
        return read, write


def icc_frame(memory, base, offset):
    size = 4 + NOTICE_SIZE
    first = min(size, ICC_CAPACITY - offset)
    data = memory.physical(base + 8 + offset, first)
    if first < size:
        data += memory.physical(base + 8, size - first)
    route, length = struct.unpack_from("<HH", data)
    return route, length, data[4:]


def icc_message(memory, state, link, notice):
    pool = ICC_LINKS[link][3]
    if len(notice) != NOTICE_SIZE:
        return None
    pool_id, pa, size = struct.unpack_from("<H2xII", notice)
    message = {"length": len(notice), "pool": pool_id, "block_pa": pa,
               "block_length": size, "bitmap": state["pools"][pool][3]}
    if not _allocated(message, link):
        return None
    # The notice carries the allocation size (512). Both applications copy 488 bytes.
    body = memory.physical(pa, EVENT_SIZE)
    if len(body) != EVENT_SIZE:
        return None
    command, control = struct.unpack_from("<II", body)
    message.update(command=command, control=control, body_bytes=len(body),
                   payload_sha256=hashlib.sha256(notice).hexdigest(),
                   block_sha256=hashlib.sha256(body).hexdigest())
    return message if _valid_message(message, link) else None


def gic_trace_events(lines):
    for line in lines:
        dist = re.search(rb"gic_dist_write dist write at 0x00000f00 size 4: 0x([0-9a-f]{8})$", line)
        if dist and int(dist[1], 16) & 15 == 14:
            # The native distributor trace has no CPU or physical window.
            yield ["dist", int(dist[1], 16)]
        ack = re.search(rb"gic_cpu_read cpu ([23]) iface read at 0x0000000c: 0x([0-9a-f]{8})$", line)
        if ack and int(ack[2], 16) & 0x3FF == 14:
            yield ["iar", int(ack[1]), int(ack[2], 16)]
        eoi = re.search(rb"gic_cpu_write cpu ([23]) iface write at 0x00000010 0x([0-9a-f]{8})$", line)
        if eoi and int(eoi[2], 16) & 0x3FF == 14:
            yield ["eoi", int(eoi[1]), int(eoi[2], 16)]


class ICCSamples:
    def __init__(self, trace, emit):
        self.trace, self.emit = trace, emit
        self.sample_id = 0
        self.ready_id = None
        self.state = {}
        self.offsets = {}
        self.empty = {}
        self.pending = {}
        self.rx_blocks = {}  # Live pool-0 PA -> publication observed before the Linux read.

    def _bells(self, records):
        for link, (_, src, dst, _) in ICC_LINKS.items():
            event = self.pending.get(link)
            expected = _sgi14_completion(src, dst)
            for bell in records:
                if bell[0] == "dist":
                    # Another SGI14 to this destination can coalesce with the first.
                    if bell[1] & (1 << (16 + dst)) or bell[1] >> 24:
                        self.pending.pop(link, None)
                        self.empty.pop(link, None)
                        break
                elif bell[1] == dst:
                    if event is None:
                        self.empty.pop(link, None)
                        break
                    count = len(event["doorbells"]) - 1
                    if count >= len(expected) or bell != expected[count]:
                        del self.pending[link]
                        break
                    event["doorbells"].append(bell)

    def sample(self, memory):
        self.sample_id += 1
        self._bells(list(gic_trace_events(self.trace.readlines())))
        self.state = icc_state(memory)
        if not _icc_ready(self.state):
            if self.ready_id is not None:
                self.emit("sample", "icc_not_ready", sample_id=self.sample_id)
            self.ready_id = None
            self.empty.clear()
            self.pending.clear()
            self.offsets.clear()
            self.rx_blocks.clear()
            return
        if self.ready_id is None:
            self.ready_id = self.sample_id
            self.emit("sample", "icc_ready", sample_id=self.sample_id, **self.state)
        for pa in list(self.rx_blocks):
            slot = (pa - POOL_BASES[0]) // SLOT_SIZE
            if not self.state["pools"][0][3] & (1 << slot):
                del self.rx_blocks[pa]
        for link, (base, _, _, _) in ICC_LINKS.items():
            offsets = icc_ring(memory, base)
            self.offsets[link] = offsets
            event = self.pending.get(link)
            if event:
                end = event["published"][1]
                if offsets == (end, end):
                    event.setdefault("end_sample_id", self.sample_id)
                    event["after"] = list(offsets)
                    if len(event["doorbells"]) == 3:
                        event["completion_sample_id"] = self.sample_id
                        if _valid_transfer(event):
                            self.emit("transfer", "icc", **event)
                        del self.pending[link]
                elif offsets != tuple(event["published"]) or "after" in event:
                    del self.pending[link]
            if offsets is not None and offsets[0] == offsets[1]:
                if self.empty.get(link, (None,))[0] != offsets[0]:
                    self.empty[link] = (offsets[0], self.sample_id)
            elif link in self.empty:
                start = self.empty[link][0]
                if offsets != (start, (start + 4 + NOTICE_SIZE) % ICC_CAPACITY):
                    del self.empty[link]

    def begin_write(self):
        link = "3_to_2"
        offsets = self.offsets.get(link)
        if offsets is None or offsets[0] != offsets[1]:
            return False
        self.empty[link] = (offsets[0], self.sample_id)
        return True

    def _published(self, memory, link):
        if link not in self.empty:
            return None
        start, baseline_id = self.empty.pop(link)
        base = ICC_LINKS[link][0]
        end = (start + 4 + NOTICE_SIZE) % ICC_CAPACITY
        if self.offsets.get(link) != (start, end):
            return None
        route, length, notice = icc_frame(memory, base, start)
        if route != ((ICC_LINKS[link][2] << 14) | 1) or length != NOTICE_SIZE:
            return None
        message = icc_message(memory, self.state, link, notice)
        if message:
            return {"link": link, "address": base, "transport": route,
                    "total_len": ICC_TOTAL, "capacity": ICC_CAPACITY,
                    "before": [start, start], "published": [start, end], "baseline_id": baseline_id,
                    "capture_sample_id": self.sample_id, "ready_id": self.ready_id, **message}

    def sgir_step(self, memory, cpu, pa, step):
        # ARM TCG stops before a watched store. All CPUs remain paused for the block read.
        link = {2: "2_to_3", 3: "3_to_2"}.get(cpu)
        event = None
        if link and self.ready_id is not None and pa == _sgir_address(cpu):
            try:
                event = self._published(memory, link)
            except OSError as error:
                self.emit("unavailable", "icc_published", cpu=cpu, reason=str(error))
        signal = step()
        records = list(gic_trace_events(self.trace.readlines()))
        self._bells(records)
        if event:
            dst = ICC_LINKS[link][2]
            value = (1 << (16 + dst)) | 14
            if signal == 5 and records == [["dist", value]]:
                event["doorbells"] = [["sgir", cpu, pa, value]]
                self.pending[link] = event
                if link == "2_to_3":
                    self.rx_blocks[event["block_pa"]] = event["capture_sample_id"]
        return signal


class PostHandoff:
    """Checkpoints armed only after the verified CPU3 handoff."""

    def __init__(self, rsp, sock, qmp, trace, emit):
        self.rsp, self.sock, self.qmp = rsp, sock, qmp
        self.emit = emit
        self.breakpoints = {}
        self.remaining_hits = Counter()
        self.root2_context = None
        self.mount_sp = None
        self.icc = ICCSamples(trace, emit)
        self.icc_text = None
        self.icc_active = False
        self.rtos_sgir_watch = False

    def arm(self, pc, phase, attempts=1):
        self.rsp.ok(f"Z1,{pc:x},4")
        self.breakpoints[pc] = phase
        self.remaining_hits[pc] = attempts

    def _resume_breakpoint(self, pc, phase, thread):
        remaining = self.remaining_hits[pc] - 1
        if remaining:
            packet = _step_thread(self.rsp, self.sock, thread, exclusive=self.rtos_sgir_watch)
            if _stop_signal(packet) == 5:
                self.arm(pc, phase, remaining)

    def _log_stop(self, phase, cpu, regs, **values):
        self.emit("stop", phase, cpu=cpu, pc=regs[15], sp=regs[13], stop_signal=5, **values)

    def _step(self, thread, *, exclusive=False):
        packet = _step_thread(self.rsp, self.sock, thread,
                              exclusive=exclusive or self.rtos_sgir_watch)
        return _stop_signal(packet), self.rsp.regs(f"{thread:x}")

    def _arm_module(self, memory, regs):
        if not memory.is_string(3, regs[6] + 12, "cpu_iccdrv"):
            return False
        text, = struct.unpack("<I", memory.virtual(3, regs[6] + 0xC8, 4))
        init = regs[0]
        # Validate stock relocated .text and .init.text at the observed module's pointers.
        if (not _module_addresses(text, init)
                or memory.virtual(3, text + 0x1900, 8) != bytes.fromhex("37402de90140a0e1")
                or memory.virtual(3, text + 0x1A6C, 8) != bytes.fromhex("004050e2050000aa")
                or memory.virtual(3, text + ICC_WRITE_SGIR, 4) != bytes.fromhex("00608ce5")
                or memory.virtual(3, init + 0x284, 4) != bytes.fromhex("0430cee5")):
            return False
        self.icc_text = text
        self._log_stop("icc_module", 3, regs, module="cpu_iccdrv", text_base=text, init_base=init)
        self.arm(init + 0x284, "icc_linux_ready")
        return True

    def _icc_ready_step(self, memory, regs, thread):
        target = memory.address(3, regs[14] + 4)
        if target != ICC + 7 or regs[3] != 2:
            return
        before = memory.physical(ICC + 7, 1)[0]
        signal, after = self._step(thread)
        value = memory.physical(ICC + 7, 1)[0]
        self.emit("step", "icc_linux_ready", cpu=3, stop_signal=signal,
                  pc_before=regs[15], pc_after=after[15], address=target, before=before, after=value)
        if signal == 5 and before in (0, 1) and value == 2 and after[15] == regs[15] + 4:
            for name in ("gic_dist_write", "gic_cpu_read", "gic_cpu_write"):
                self.qmp.command("trace-event-set-state", name=name, enable=True)
            self.icc_active = True
            self.arm(self.icc_text + 0x1900, "icc_write", attempts=256)
            self.arm(self.icc_text + 0x1A6C, "icc_read", attempts=256)
            self.arm(self.icc_text + ICC_WRITE_SGIR, "icc_sgir", attempts=256)

    def _driver_io(self, memory, phase, regs):
        if self.icc.ready_id is None:
            return
        link = "3_to_2" if phase == "icc_write" else "2_to_3"
        fields = {}
        if phase == "icc_write":
            pointer, count = regs[1:3]
            if count != 4 + NOTICE_SIZE:
                return
            transport, length = struct.unpack("<HH", memory.virtual(3, pointer, 4))
            if (transport, length) != (0x8001, NOTICE_SIZE):
                return
            fields["transport"] = transport
            pointer += 4
        else:
            pointer, length = regs[6], regs[0]
            if length != NOTICE_SIZE:
                return
        message = icc_message(memory, self.icc.state, link, memory.virtual(3, pointer, length))
        if not message:
            return
        if phase == "icc_write":
            if not self.icc.begin_write():
                return
        else:
            capture = self.icc.rx_blocks.pop(message["block_pa"], None)
            if capture is None:
                return
            fields["capture_sample_id"] = capture
        self.emit("driver_io", phase, cpu=3, pc=regs[15], stop_signal=5,
                  sample_id=self.icc.sample_id, ready_id=self.icc.ready_id, **fields, **message)

    def _observe_sgir(self, memory, cpu, thread, va):
        # Linux uses the live ioremap address in ip at the verified STR.
        try:
            pa = memory.address(cpu, va)
        except OSError:
            pa = None
        return self.icc.sgir_step(memory, cpu, pa, lambda: self._step(thread, exclusive=True)[0])

    def checkpoint(self, thread, regs, signal, packet=""):
        pc, cpu = regs[15], thread - 1
        match = re.search(r";watch:([0-9a-fA-F]+);", packet) if signal == 5 else None
        watch = int(match[1], 16) if match else None
        phase = self.breakpoints.pop(pc, None) if signal == 5 and watch is None else None
        if phase is not None:
            self.rsp.ok(f"z1,{pc:x},4")
        with self.rsp.physical_mode():
            memory = GuestRAM(self.rsp, self.qmp)
            if self.icc_active:
                self.icc.sample(memory)
                if self.icc.ready_id is not None and not self.rtos_sgir_watch:
                    self.rsp.ok(f"Z2,{_sgir_address(2):x},4")
                    self.rtos_sgir_watch = True
            if self.rtos_sgir_watch and watch == _sgir_address(2):
                self.rsp.ok(f"z2,{watch:x},4")
                try:
                    self._observe_sgir(memory, cpu, thread, watch)
                finally:
                    self.rsp.ok(f"Z2,{watch:x},4")
                return
            if phase == "icc_sgir" and cpu == 3:
                signal = self._observe_sgir(memory, cpu, thread, regs[12])
                remaining = self.remaining_hits[pc] - 1
                if signal == 5 and remaining:
                    self.arm(pc, phase, remaining)
                return
            try:
                retry = self._handle(memory, phase, cpu, thread, regs)
            except OSError as error:
                self.emit("unavailable", phase or "post_handoff", cpu=cpu, pc=pc, reason=str(error))
                retry = phase in ("icc_module", "icc_write", "icc_read", "root2_mount")
        if retry:
            self._resume_breakpoint(pc, phase, thread)

    def _handle(self, memory, phase, cpu, thread, regs):
        if phase is None:
            return False
        sp = regs[13]
        if cpu != 3 and phase not in ("root2_call", "root2_read", "root2_read_return"):
            return True
        if phase == "linux_start":
            self._log_stop(phase, cpu, regs)
            self.arm(LINUX_ROOT, "linux_root")
        elif phase == "linux_root":
            self._log_stop(phase, cpu, regs)
            self.arm(LINUX_INIT, "linux_init")
        elif phase == "linux_init":
            log = linux_printk(memory)
            banner_prefix = (LINUX_VERSION + " ").encode()
            banner = memory.virtual(3, LINUX_BANNER_VA, len(banner_prefix))
            version = LINUX_VERSION if banner == banner_prefix else None
            message = ROOT1_PRINTK if ROOT1_PRINTK.encode() in log else None
            rootfs = squashfs_readback(memory.physical, "rootfs1")
            self._log_stop(phase, cpu, regs, linux_version=version, root_message=message, **rootfs)
            if version and message and _stock_root("rootfs1", rootfs):
                self.arm(ROOT2_CALL, "root2_call", attempts=8)
                self.arm(MODULE_INIT_CALL, "icc_module", attempts=128)
        elif phase == "root2_call":
            if cpu not in (0, 1, 2):
                return True
            before = squashfs_readback(memory.physical, "rootfs2")
            self._log_stop(phase, cpu, regs, before=before)
            signal, after = self._step(thread)
            self.emit("step", phase, cpu=cpu, stop_signal=signal, pc_before=ROOT2_CALL,
                      pc_after=after[15], lr=after[14], sp=after[13])
            if (signal, after[15], after[14], after[13]) == (5, ROOT2_ENTRY, ROOT2_CALL + 5, sp):
                self.root2_context = (cpu, sp - 16)
                self.arm(ROOT2_READ, "root2_read", attempts=8)
        elif phase == "root2_read":
            if (cpu, sp) != self.root2_context or tuple(regs[:3]) != ROOT2_ARGS:
                return True
            self._log_stop(phase, cpu, regs, args=regs[:3])
            self.arm(ROOT2_READ_RETURN, "root2_read_return", attempts=8)
        elif phase == "root2_read_return":
            if (cpu, sp) != self.root2_context:
                return True
            rootfs = squashfs_readback(memory.physical, "rootfs2")
            self._log_stop(phase, cpu, regs, return_value=regs[0], **rootfs)
            if regs[0] == 0 and _stock_root("rootfs2", rootfs):
                self.arm(MOUNT_CALL, "root2_mount", attempts=128)
        elif phase == "root2_mount":
            paths = ("/dev/mtdblock1", "/mnt/rfs2", "squashfs")
            if not all(memory.is_string(3, ptr, path) for ptr, path in zip(regs[:3], paths)):
                return True
            fields = dict(zip(("source", "target", "filesystem"), paths), flags=regs[3], sp=sp)
            if not _is_root2_mount(fields):
                return True
            fields.pop("sp")
            self._log_stop(phase, cpu, regs, **fields)
            self.mount_sp = sp
            self.arm(MOUNT_RETURN, "root2_mount_return", attempts=128)
        elif phase == "root2_mount_return":
            if sp != self.mount_sp:
                return True
            self._log_stop(phase, cpu, regs, return_value=regs[0])
            if regs[0] != 0:
                self.arm(MOUNT_CALL, "root2_mount", attempts=128)
        elif phase == "icc_module":
            return not self._arm_module(memory, regs)
        elif phase == "icc_linux_ready":
            self._icc_ready_step(memory, regs, thread)
            if self.icc_active:
                self.icc.sample(memory)
        elif phase in ("icc_write", "icc_read"):
            self._driver_io(memory, phase, regs)
            return True
        return False


def _thread_number(stop_packet):
    match = re.search(r"thread:(?:p[0-9a-fA-F]+\.)?([0-9a-fA-F]+)", stop_packet)
    if not match:
        raise OSError(f"GDB stop packet has no thread id: {stop_packet!r}")
    return int(match.group(1), 16)


def _connect(path, process, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("QEMU exited before its GDB socket became ready")
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(5)
        try:
            client.connect(str(path))
            return client
        except (FileNotFoundError, ConnectionRefusedError):
            client.close()
            time.sleep(0.04)
    raise TimeoutError("timed out waiting for QEMU's GDB socket")


def _event(log, **event):
    log.write(json.dumps(event, sort_keys=True) + "\n")
    log.flush()


def _wait_stop(rsp, sock, seconds):
    if rsp.pending or select.select([sock], [], [], seconds)[0]:
        return rsp.recv()
    sock.sendall(b"\x03")
    if not select.select([sock], [], [], 5)[0]:
        raise TimeoutError("QEMU did not stop after GDB interrupt")
    return rsp.recv()


def _stop_signal(packet):
    match = re.match(r"[TS]([0-9a-fA-F]{2})", packet)
    return int(match.group(1), 16) if match else None


def _step_thread(rsp, sock, thread, *, exclusive=False):
    if exclusive:
        # QEMU's legacy 's' starts the VM. vCont leaves every unlisted CPU paused.
        rsp.send(f"vCont;s:{thread:x}")
    else:
        rsp.ok(f"Hc{thread:x}")
        rsp.send("s")
    packet = _wait_stop(rsp, sock, 5)
    if _thread_number(packet) != thread:
        raise RuntimeError("single-step stopped on a different QEMU thread")
    rsp.ok("Hc-1")
    return packet


def _prepare_output(path):
    path = path.expanduser().resolve()
    try:
        path.relative_to(ROOT)
    except ValueError:
        pass
    else:
        raise ValueError("evidence output must be outside the repository")
    path.mkdir(mode=0o700, parents=True, exist_ok=False)
    return path


def observe_post_handoff(rsp, sock, qmp, trace, log, events, t0, deadline, snapshots):
    run = events[0]
    identity = {"pid": run["pid"], "run_id": run["run_id"]}

    def emit(kind, phase, **fields):
        event = dict(kind=kind, phase=phase, elapsed=round(time.monotonic() - t0, 6),
                     **identity, **fields)
        _event(log, **event)
        events.append(event)

    post = PostHandoff(rsp, sock, qmp, trace, emit)
    post.arm(LINUX_START, "linux_start")
    if snapshots is not None:
        snapshots.append(runtime_snapshot(rsp, qmp, "cpu3_handoff", t0))
    while time.monotonic() < deadline:
        rsp.send("c")
        wait = max(0, deadline - time.monotonic())
        packet = _wait_stop(rsp, sock, min(wait, 0.10) if post.icc_active else wait)
        thread = _thread_number(packet)
        regs = rsp.regs(f"{thread:x}")
        signal = _stop_signal(packet)
        post.checkpoint(thread, regs, signal, packet)
        if analyze_events(events)["S4"]["status"] == "QEMU_VERIFIED":
            break
    if snapshots is not None:
        snapshots.append(runtime_snapshot(rsp, qmp, "post_handoff_final", t0))


def runtime_snapshot(rsp, qmp, phase, t0):
    elapsed = round(time.monotonic() - t0, 6)
    try:
        with rsp.physical_mode():
            state = collect_runtime_state(rsp, GuestRAM(rsp, qmp))
    except (OSError, EOFError) as error:
        state = {"status": "unavailable", "reason": str(error)}
    return {"phase": phase, "elapsed": elapsed, **state}


def observe(qemu, nand, output, seconds, collect_runtime=False):
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("seconds must be finite and positive")
    qemu, nand = qemu.expanduser().resolve(), nand.expanduser().resolve()
    if not qemu.is_file() or not os.access(qemu, os.X_OK):
        raise FileNotFoundError(f"QEMU executable not found or not executable: {qemu}")
    if not nand.is_file():
        raise FileNotFoundError(f"NAND image not found: {nand}")
    nand_before = sha256_file(nand)
    if nand_before != NAND_SHA256:
        raise ValueError(f"NAND SHA-256 mismatch: {nand_before}")
    version_run = subprocess.run([str(qemu), "--version"], check=True, capture_output=True,
                                 text=True, timeout=5)
    version = version_run.stdout.splitlines()[0].strip()
    if not re.search(r"\b8\.2\.2(?:\b|$)", version):
        raise ValueError(f"expected QEMU 8.2.2, got {version!r}")
    work = _prepare_output(output)
    run_id = str(uuid.uuid4())
    qemu_log = work / "qemu.stderr"
    event_path = work / "events.jsonl"
    native_trace = work / "native-trace.log"
    argv = [str(qemu), "-M", "mc892", "-smp", "4", "-accel", "tcg,thread=single", "-S",
            "-bios", str(nand), "-nodefaults", "-display", "none", "-monitor", "none",
            "-qmp", "unix:qmp.sock,server=on,wait=off",
            "-gdb", "unix:gdb.sock,server=on,wait=off", "-d", "exec,nochain",
            "-dfilter", "0x2969f6+0x6a,0x3c0+0x34,0x80000000+4",
            "-D", str(native_trace)]
    proc, sock = None, None
    snapshots = [] if collect_runtime else None
    started = time.monotonic()
    try:
        with qemu_log.open("xb") as err, event_path.open("x", encoding="utf-8", buffering=1) as log:
            proc = subprocess.Popen(argv, cwd=work, stdin=subprocess.DEVNULL, stdout=err, stderr=err)
            _event(log, kind="run", run_id=run_id, pid=proc.pid, qemu=str(qemu), qemu_version=version,
                   argv=argv, machine="mc892", vcpus=4, accelerator="tcg",
                   nand=str(nand), nand_sha256=nand_before, debugger_memory_writes=False,
                   guest_code_injected=False,
                   started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            sock = _connect(work / "gdb.sock", proc)
            rsp = RSP(sock)
            rsp.call("?")
            rsp.ok("Hc-1")
            rsp.ok(f"Z1,{RESOURCE_PC:x},4")
            t0 = time.monotonic()
            deadline = t0 + seconds
            phase = "resource_entry"
            sender_cpu = None

            def stop_event(name, packet, thread, regs, now, **values):
                _event(log, kind="stop", phase=name, run_id=run_id, pid=proc.pid,
                       elapsed=round(now - t0, 6), cpu=thread - 1, thread=thread,
                       stop_signal=_stop_signal(packet), pc=f"0x{regs[15]:08x}",
                       lr=f"0x{regs[14]:08x}",
                       regs=[f"0x{x:08x}" for x in regs], packet=packet, **values)

            while time.monotonic() < deadline and proc.poll() is None:
                rsp.send("c")
                packet = _wait_stop(rsp, sock, max(0, deadline - time.monotonic()))
                now = time.monotonic()
                thread = _thread_number(packet)
                cpu = thread - 1
                regs = rsp.regs(f"{thread:x}")
                pc = regs[15]
                signal = _stop_signal(packet)
                if signal != 5:
                    _event(log, kind="interrupt", phase=phase, run_id=run_id, pid=proc.pid,
                           elapsed=round(now - t0, 6), cpu=cpu, thread=thread,
                           stop_signal=signal, pc=f"0x{pc:08x}", packet=packet)
                    continue

                if phase == "resource_entry":
                    stop_event(phase, packet, thread, regs, now)
                    rsp.ok(f"z1,{RESOURCE_PC:x},4")
                    if cpu in RTOS_CPUS and pc == RESOURCE_PC:
                        sender_cpu = cpu
                        rsp.ok(f"Z1,{RESOURCE_RETURN_PC:x},4")
                        phase = "resource_return"
                    else:
                        phase = "done"
                elif phase == "resource_return":
                    stop_event(phase, packet, thread, regs, now, return_value=f"0x{regs[0]:08x}")
                    rsp.ok(f"z1,{RESOURCE_RETURN_PC:x},4")
                    if cpu == sender_cpu and pc == RESOURCE_RETURN_PC and regs[0] == 0:
                        rsp.ok(f"Z1,{HANDOFF_PATH_PC:x},4")
                        phase = "handoff_path"
                    else:
                        phase = "done"
                elif phase == "handoff_path":
                    stop_event(phase, packet, thread, regs, now)
                    rsp.ok(f"z1,{HANDOFF_PATH_PC:x},4")
                    if cpu == sender_cpu and pc == HANDOFF_PATH_PC:
                        rsp.ok(f"Z1,{MAILBOX_PC:x},4")
                        phase = "mailbox_entry"
                    else:
                        phase = "done"
                elif phase == "mailbox_entry":
                    stop_event(phase, packet, thread, regs, now)
                    rsp.ok(f"z1,{MAILBOX_PC:x},4")
                    if cpu == sender_cpu and pc == MAILBOX_PC:
                        rsp.ok(f"Z1,{MAILBOX_STORE_PC:x},4")
                        phase = "mailbox_store"
                    else:
                        phase = "done"
                elif phase == "mailbox_store":
                    before = int.from_bytes(rsp.memory(MAILBOX, 4), "little")
                    stop_event(phase, packet, thread, regs, now,
                               str_address=f"0x{regs[1]:08x}",
                               str_value=f"0x{regs[0]:08x}",
                               mailbox_before=f"0x{before:08x}")
                    rsp.ok(f"z1,{MAILBOX_STORE_PC:x},4")
                    if cpu != sender_cpu or pc != MAILBOX_STORE_PC or regs[1] != MAILBOX:
                        phase = "done"
                        continue
                    step_packet = _step_thread(rsp, sock, thread)
                    step_thread = _thread_number(step_packet)
                    after_regs = rsp.regs(f"{step_thread:x}")
                    after = int.from_bytes(rsp.memory(MAILBOX, 4), "little")
                    step_signal = _stop_signal(step_packet)
                    _event(log, kind="step", phase="mailbox_store", run_id=run_id, pid=proc.pid,
                           elapsed=round(time.monotonic() - t0, 6), cpu=step_thread - 1,
                           stop_signal=step_signal, pc_before=f"0x{pc:08x}",
                           pc_after=f"0x{after_regs[15]:08x}",
                           mailbox_before=f"0x{before:08x}", mailbox_after=f"0x{after:08x}",
                           regs_after=[f"0x{x:08x}" for x in after_regs], packet=step_packet)
                    if (step_signal == 5 and step_thread == thread and after == HANDOFF_TARGET
                            and after_regs[15] == MAILBOX_STORE_PC + 2):
                        rsp.ok(f"Z1,{SGI_PC:x},4")
                        phase = "sgi_store"
                    else:
                        phase = "done"
                elif phase == "sgi_store":
                    gicd_base = regs[3]
                    sgir_address = gicd_base + GIC_SGIR_OFFSET
                    sgi_value = regs[0]
                    stop_event(phase, packet, thread, regs, now,
                               gicd_base=f"0x{gicd_base:08x}",
                               sgir_address=f"0x{sgir_address:08x}",
                               sgi_value=f"0x{sgi_value:08x}",
                               target_mask=(sgi_value >> 16) & 0xff,
                               sgi_id=sgi_value & 0xf)
                    # This site can be hot; inspect one post-handoff candidate, then remove it.
                    rsp.ok(f"z1,{SGI_PC:x},4")
                    if (cpu != sender_cpu or pc != SGI_PC or sgir_address != _sgir_address(sender_cpu)
                            or sgi_value != SGI2_CPU3_VALUE):
                        phase = "done"
                        continue
                    step_packet = _step_thread(rsp, sock, thread)
                    step_thread = _thread_number(step_packet)
                    after_regs = rsp.regs(f"{step_thread:x}")
                    step_signal = _stop_signal(step_packet)
                    _event(log, kind="step", phase="sgi_store", run_id=run_id, pid=proc.pid,
                           elapsed=round(time.monotonic() - t0, 6), cpu=step_thread - 1,
                           stop_signal=step_signal, pc_before=f"0x{pc:08x}",
                           pc_after=f"0x{after_regs[15]:08x}",
                           regs_after=[f"0x{x:08x}" for x in after_regs], packet=step_packet)
                    if (step_signal == 5 and step_thread == thread
                            and after_regs[15] == SGI_PC + 4):
                        rsp.ok(f"Z1,{CPU3_BRANCH_PC:x},4")
                        rsp.ok("Hc4")
                        phase = "cpu3_loader3_branch"
                    else:
                        phase = "done"
                elif phase == "cpu3_loader3_branch":
                    stop_event(phase, packet, thread, regs, now,
                               branch_target=f"0x{regs[2]:08x}")
                    rsp.ok(f"z1,{CPU3_BRANCH_PC:x},4")
                    if cpu != 3 or pc != CPU3_BRANCH_PC or regs[2] != HANDOFF_TARGET:
                        phase = "done"
                        continue
                    step_packet = _step_thread(rsp, sock, thread)
                    step_thread = _thread_number(step_packet)
                    after_regs = rsp.regs(f"{step_thread:x}")
                    _event(log, kind="step", phase="cpu3_loader3_branch", run_id=run_id,
                           pid=proc.pid, elapsed=round(time.monotonic() - t0, 6),
                           cpu=step_thread - 1, stop_signal=_stop_signal(step_packet),
                           pc_before=f"0x{pc:08x}", pc_after=f"0x{after_regs[15]:08x}",
                           regs_after=[f"0x{x:08x}" for x in after_regs], packet=step_packet)
                    phase = "done"
                    if _stop_signal(step_packet) == 5 and after_regs[15] == HANDOFF_TARGET:
                        early = [json.loads(line) for line in event_path.read_text(encoding="utf-8").splitlines()]
                        if analyze_events(early)["S2"]["status"] == "QEMU_VERIFIED":
                            try:
                                with (_connect(work / "qmp.sock", proc) as monitor,
                                      monitor.makefile("rwb") as io, native_trace.open("rb") as trace):
                                    observe_post_handoff(rsp, sock, QMP(io), trace, log, early,
                                                         t0, deadline, snapshots)
                            except (OSError, EOFError, RuntimeError) as error:
                                _event(log, kind="unavailable", phase="post_handoff", run_id=run_id,
                                       pid=proc.pid, elapsed=round(time.monotonic() - t0, 6),
                                       reason=str(error))
                                if snapshots == []:
                                    snapshots.append({"phase": "cpu3_handoff", "status": "unavailable",
                                                      "reason": str(error)})
                            break

            if snapshots == [] and proc.poll() is None:
                try:
                    with _connect(work / "qmp.sock", proc) as monitor, monitor.makefile("rwb") as io:
                        snapshots.append(runtime_snapshot(rsp, QMP(io), "before_verified_handoff", t0))
                except (OSError, EOFError, RuntimeError) as error:
                    snapshots.append({"phase": "before_verified_handoff", "status": "unavailable",
                                      "reason": str(error)})

    finally:
        if sock is not None:
            sock.close()
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    nand_after = sha256_file(nand)
    if nand_after != nand_before:
        raise RuntimeError("NAND image changed during observation")
    events = [json.loads(line) for line in event_path.read_text(encoding="utf-8").splitlines()]
    result = analyze_events(events)
    result["duration_seconds"] = round(time.monotonic() - started, 3)
    result["input_nand_sha256_after"] = nand_after
    result["native_trace"] = {"path": str(native_trace),
                              "sha256": sha256_file(native_trace) if native_trace.is_file() else None,
                              "nonempty": native_trace.is_file() and native_trace.stat().st_size > 0}
    if snapshots is not None:
        path = work / "runtime_state.json"
        path.write_text(json.dumps({**result["provenance"], "snapshots": snapshots},
                                   indent=2, sort_keys=True) + "\n", encoding="utf-8")
        result["runtime_state"] = {"path": str(path), "snapshots": len(snapshots)}
    (work / "summary.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n",
                                       encoding="utf-8")
    return result, work


def main():
    global NAND_SHA256
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, default=DEFAULT_QEMU)
    parser.add_argument("--nand", type=Path, default=DEFAULT_NAND)
    parser.add_argument("--out", type=Path, help="new evidence directory outside the repository")
    parser.add_argument("--seconds", type=float, default=10, help="observation window after GDB attach")
    parser.add_argument("--collect-runtime-state", action="store_true",
                        help="sample paused CPUs, page tables, ThreadX, LOAD ranges and boot causality")
    parser.add_argument("--nand-sha", default=NAND_SHA256,
                        help="expected digest of the input NAND; override only for variant fixtures")
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error("--seconds must be finite and positive")
    if not re.fullmatch(r"[0-9a-f]{64}", args.nand_sha.lower()):
        parser.error("--nand-sha must be a 64-digit hexadecimal digest")
    NAND_SHA256 = args.nand_sha.lower()
    output = args.out or ROOT.parent / "build/e2e-logs" / f"mc892-observer-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
    try:
        result, work = observe(args.qemu, args.nand, output, args.seconds, args.collect_runtime_state)
    except subprocess.TimeoutExpired as error:
        parser.exit(124, f"QEMU preflight timed out: {error}\n")
    except (OSError, ValueError, RuntimeError, TimeoutError, EOFError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps({"evidence_dir": str(work), **result}, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
