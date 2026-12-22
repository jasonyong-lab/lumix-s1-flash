"""Synthetic evidence tests for conservative MC892 boot acceptance."""

import hashlib
import io
import json
import struct
import unittest
from contextlib import nullcontext

from qemu import observe_mc892_boot as observer


RUN_ID = "synthetic-run"
PID = 12345


def run_record(**changes):
    run = {"kind": "run", "run_id": RUN_ID, "pid": PID,
           "machine": "mc892", "vcpus": 4, "accelerator": "tcg",
           "nand_sha256": observer.NAND_SHA256,
           "debugger_memory_writes": False, "guest_code_injected": False,
           "qemu_version": "QEMU emulator version 8.2.2"}
    run.update(changes)
    return run


def stop(phase, cpu, pc, elapsed, **values):
    return {"kind": "stop", "phase": phase, "run_id": RUN_ID, "pid": PID,
            "elapsed": elapsed, "cpu": cpu, "stop_signal": 5, "pc": pc, **values}


def step(phase, cpu, pc_before, pc_after, elapsed, **values):
    return {"kind": "step", "phase": phase, "run_id": RUN_ID, "pid": PID,
            "elapsed": elapsed, "cpu": cpu, "stop_signal": 5,
            "pc_before": pc_before, "pc_after": pc_after, **values}


def complete_events(cpu=0):
    sgir = (0x70001F00, 0x70009F00, 0x70011F00, 0x70019F00)[cpu]
    return [
        run_record(),
        stop("resource_entry", cpu, observer.RESOURCE_PC, 1),
        stop("resource_return", cpu, observer.RESOURCE_RETURN_PC, 2,
             return_value="0x00000000"),
        stop("handoff_path", cpu, observer.HANDOFF_PATH_PC, 3),
        stop("mailbox_entry", cpu, observer.MAILBOX_PC, 4),
        stop("mailbox_store", cpu, observer.MAILBOX_STORE_PC, 5,
             str_address=observer.MAILBOX, str_value=observer.HANDOFF_TARGET,
             mailbox_before=observer.MAILBOX_EMPTY),
        step("mailbox_store", cpu, observer.MAILBOX_STORE_PC,
             observer.MAILBOX_STORE_PC + 2, 6,
             mailbox_before=observer.MAILBOX_EMPTY,
             mailbox_after=observer.HANDOFF_TARGET),
        stop("sgi_store", cpu, observer.SGI_PC, 7,
             gicd_base=sgir - 0xF00, sgir_address=sgir,
             sgi_value=observer.SGI2_CPU3_VALUE, target_mask=8, sgi_id=2),
        step("sgi_store", cpu, observer.SGI_PC, observer.SGI_PC + 4, 8),
        stop("cpu3_loader3_branch", 3, observer.CPU3_BRANCH_PC, 9,
             branch_target=observer.HANDOFF_TARGET),
        step("cpu3_loader3_branch", 3, observer.CPU3_BRANCH_PC,
             observer.HANDOFF_TARGET, 10),
    ]


def rootfs_report(name):
    address, size, _, _ = observer.ROOTFS[name]
    return {"address": address, "bytes_used": size, "bytes_compared": size,
            "sha256": observer.ROOTFS_DIGEST[name]}


def complete_s3_events():
    return complete_events() + [
        stop("linux_start", 3, observer.LINUX_START, 11),
        stop("linux_root", 3, observer.LINUX_ROOT, 12),
        stop("linux_init", 3, observer.LINUX_INIT, 13, linux_version=observer.LINUX_VERSION,
             root_message=observer.ROOT1_PRINTK, **rootfs_report("rootfs1")),
        stop("root2_call", 2, observer.ROOT2_CALL, 20, sp=0x40000,
             before={"address": 0x80700000, "bytes_used": None, "bytes_compared": 0, "sha256": None}),
        step("root2_call", 2, observer.ROOT2_CALL, observer.ROOT2_ENTRY, 21,
             lr=observer.ROOT2_CALL + 5, sp=0x40000),
        stop("root2_read", 2, observer.ROOT2_READ, 22, sp=0x3FFF0, args=list(observer.ROOT2_ARGS)),
        stop("root2_read_return", 2, observer.ROOT2_READ_RETURN, 23, sp=0x3FFF0, return_value=0,
             **rootfs_report("rootfs2")),
        stop("root2_mount", 3, observer.MOUNT_CALL, 24, sp=0xC300AB20, source="/dev/mtdblock1",
             target="/mnt/rfs2", filesystem="squashfs", flags=1),
        stop("root2_mount_return", 3, observer.MOUNT_RETURN, 25, sp=0xC300AB20, return_value=0),
    ]


def runtime_event(kind, phase, elapsed, **fields):
    return {"kind": kind, "phase": phase, "elapsed": elapsed, "run_id": RUN_ID, "pid": PID, **fields}


# Independent wire image. Exercise slot seven and two different wrap positions.
WIRE = {
    "3_to_2": (0x80001938, 0x2D4, 0x8001, 1, 0x80005E00, 0x5003),
    "2_to_3": (0x80001368, 0x2CC, 0xC001, 0, 0x80004000, 0x500C),
}
TEXT, INIT = 0xBF000000, 0xBF003000


class ICCWire:
    def __init__(self):
        self.ram = bytearray(0x5000)
        self.reads = []
        self.io_buffer = b""
        self.trace = io.BytesIO()
        self.events = []
        self.post = observer.PostHandoff(None, None, None, self.trace, self.emit)
        self.tracker = self.post.icc
        self.pack(0x80001000, "<HBB4B4I", 0x10C0, 0, 0xA5, 0, 1, 2, 2, 0, 0, 6, 2)
        self.pack(0x80002000, "<HBBI", 0x10C0, 0, 0xC3, 0x28)
        for pool in range(2):
            self.pack(0x80002008 + 16 * pool, "<4I", 0x80004000 + 0x1000 * pool,
                      0x200, 8, 0xFFFFFF00)
        for base, start, *_ in WIRE.values():
            self.pack(base, "<IHH", 0x2E0, start, start)

    def emit(self, kind, phase, **data):
        self.events.append(runtime_event(kind, phase, 16 + len(self.events) / 100, **data))

    def pack(self, pa, fmt, *args):
        struct.pack_into(fmt, self.ram, pa - 0x80001000, *args)

    def physical(self, address, count):
        self.reads.append((address, count))
        offset = address - 0x80001000
        if not 0 <= offset <= offset + count <= len(self.ram):
            raise AssertionError(f"unexpected physical read at {address:#x}")
        return bytes(self.ram[offset:offset + count])

    def virtual(self, cpu, va, count):
        offset = va - 0x40000
        if cpu != 3 or not 0 <= offset <= offset + count <= len(self.io_buffer):
            raise AssertionError("unexpected character-driver read")
        return self.io_buffer[offset:offset + count]

    def sample(self):
        self.tracker.sample(self)

    def append_trace(self, *lines):
        position = self.trace.tell()
        self.trace.seek(0, io.SEEK_END)
        self.trace.writelines((line + "\n").encode() for line in lines)
        self.trace.seek(position)

    def allocate(self, link, command=None):
        _, _, _, pool, pa, default = WIRE[link]
        slot = (pa - (0x80004000 + pool * 0x1000)) // 0x200
        self.pack(0x80002014 + pool * 16, "<I", 0xFFFFFF00 | 1 << slot)
        body = struct.pack("<II", default if command is None else command, 0x102) + bytes(range(240)) * 2
        self.pack(pa, "488s", body)
        return struct.pack("<HHIIII", pool, 0xACE1, pa, 512, 17, 23)

    def release(self, link):
        _, _, _, pool, pa, _ = WIRE[link]
        self.pack(0x80002014 + pool * 16, "<I", 0xFFFFFF00)
        self.pack(pa, "488s", b"")

    def driver(self, link, notice):
        regs = [0] * 16
        if link == "3_to_2":
            self.io_buffer = struct.pack("<HH", 0x8001, len(notice)) + notice
            regs[1], regs[2], regs[15] = 0x40000, len(self.io_buffer), TEXT + 0x1900
            self.post._driver_io(self, "icc_write", regs)
        else:
            self.io_buffer = notice
            regs[6], regs[0], regs[15] = 0x40000, len(notice), TEXT + 0x1A6C
            self.post._driver_io(self, "icc_read", regs)

    def publish(self, link, notice, route=None, length=None):
        base, _, expected, *_ = WIRE[link]
        start, = struct.unpack("<H", self.physical(base + 6, 2))
        raw = struct.pack("<HH", expected if route is None else route,
                          len(notice) if length is None else length) + notice
        for pos, byte in enumerate(raw):
            self.pack(base + 8 + (start + pos) % 0x2D8, "B", byte)
        self.pack(base + 6, "<H", (start + len(raw)) % 0x2D8)

    def store(self, link, *, cpu=None, pa=None, value=None, signal=5):
        src, address, normal = ((3, 0x70019F00, 0x4000E) if link == "3_to_2"
                                else (2, 0x70011F00, 0x8000E))

        def step():
            self.append_trace(f"9@1.2:gic_dist_write dist write at 0x00000f00 size 4: "
                              f"0x{normal if value is None else value:08x}")
            return signal

        self.tracker.sgir_step(self, src if cpu is None else cpu, address if pa is None else pa, step)

    def consume(self, link, *, interrupts=True):
        base = WIRE[link][0]
        start, = struct.unpack("<H", self.physical(base + 4, 2))
        self.pack(base + 4, "<H", (start + 24) % 0x2D8)
        if interrupts:
            dst, irq, eoi = (2, 0xC0E, 0xE) if link == "3_to_2" else (3, 0x80E, 0x80E)
            self.append_trace(f"9@1.3:gic_cpu_read cpu {dst} iface read at 0x0000000c: 0x{irq:08x}",
                              f"9@1.4:gic_cpu_write cpu {dst} iface write at 0x00000010 0x{eoi:08x}")
        self.sample()

    def exchange(self, link, command=None):
        notice = self.allocate(link, command)
        self.sample()
        if link == "3_to_2":
            self.driver(link, notice)
        self.publish(link, notice)
        self.sample()
        self.store(link)
        if link == "3_to_2":
            self.release(link)
        self.consume(link)
        if link == "2_to_3":
            self.driver(link, notice)
            self.release(link)


def s4_events(records):
    events = complete_s3_events() + [
        stop("icc_module", 3, observer.MODULE_INIT_CALL, 14, module="cpu_iccdrv",
             text_base=TEXT, init_base=INIT),
        step("icc_linux_ready", 3, INIT + 0x284, INIT + 0x288, 15,
             address=observer.ICC + 7, before=1, after=2),
    ] + records
    return sorted(events, key=lambda event: event.get("elapsed", 0))


def complete_s4_events():
    wire = ICCWire()
    wire.sample()
    for link in WIRE:
        wire.exchange(link)
    return s4_events(wire.events)


class ObserverEvidence(unittest.TestCase):
    def test_complete_staged_chain_is_accepted(self):
        result = observer.analyze_events(complete_events())
        self.assertEqual(result["S1"]["status"], "QEMU_VERIFIED")
        self.assertEqual(result["S2"]["status"], "QEMU_VERIFIED")
        self.assertEqual(result["S3"]["status"], "NOT_VERIFIED")
        self.assertEqual(result["S4"]["status"], "NOT_VERIFIED")

    def test_cpu1_and_cpu2_handoff_chains_are_accepted(self):
        for cpu in (1, 2):
            with self.subTest(cpu=cpu):
                result = observer.analyze_events(complete_events(cpu))
                for stage in ("S1", "S2"):
                    self.assertEqual((result[stage]["status"], result[stage]["cpu"]),
                                     ("QEMU_VERIFIED", cpu))

    def test_cpu2_cannot_write_cpu0_sgir(self):
        for base in (0x70011000, 0x70001000):
            with self.subTest(gicd_base=base):
                events = complete_events(2)
                events[7].update(gicd_base=base, sgir_address=0x70001F00)
                result = observer.analyze_events(events)
                self.assertEqual(result["S1"]["status"], "QEMU_VERIFIED")
                self.assertEqual(result["S2"]["status"], "NOT_VERIFIED")
                self.assertFalse(result["S2"]["evidence"]["sgir_address_and_cpu3_sgi2_value"])

    def test_cpu3_cannot_be_the_sender(self):
        result = observer.analyze_events(complete_events(3))
        self.assertEqual(result["S1"]["status"], "NOT_VERIFIED")
        self.assertEqual(result["S2"]["status"], "NOT_VERIFIED")

    def test_sender_must_be_consistent_through_all_sender_events(self):
        for index in range(1, 9):
            with self.subTest(event=index):
                events = complete_events(2)
                events[index]["cpu"] = 1
                if index == 7:
                    events[index].update(gicd_base=0x70009000, sgir_address=0x70009F00)
                result = observer.analyze_events(events)
                self.assertEqual(result["S1"]["status"], "NOT_VERIFIED" if index < 5 else "QEMU_VERIFIED")
                self.assertEqual(result["S2"]["status"], "NOT_VERIFIED")

    def test_s1_does_not_require_an_s2_store(self):
        result = observer.analyze_events(complete_events()[:5])
        self.assertEqual(result['S1']['status'], 'QEMU_VERIFIED')
        self.assertEqual(result['S2']['status'], 'NOT_VERIFIED')

    def test_breaking_at_mailbox_entry_does_not_prove_store(self):
        evidence = complete_events()
        store = next(e for e in evidence if e.get("phase") == "mailbox_store"
                     and e["kind"] == "step")
        store["pc_before"] = observer.MAILBOX_PC
        result = observer.analyze_events(evidence)
        self.assertEqual(result["S1"]["status"], "QEMU_VERIFIED")
        self.assertEqual(result["S2"]["status"], "NOT_VERIFIED")

    def test_resource_return_must_be_success(self):
        evidence = complete_events()
        returned = next(e for e in evidence if e.get("phase") == "resource_return")
        returned["return_value"] = "0xffffffff"
        result = observer.analyze_events(evidence)
        self.assertEqual(result["S1"]["status"], "NOT_VERIFIED")

    def test_interrupted_checkpoint_is_not_a_breakpoint(self):
        evidence = complete_events()
        store = next(e for e in evidence if e.get("phase") == "mailbox_store"
                     and e["kind"] == "stop")
        store["stop_signal"] = 2
        result = observer.analyze_events(evidence)
        self.assertEqual(result["S2"]["status"], "NOT_VERIFIED")

    def test_store_requires_exact_mailbox_address_and_transition(self):
        for key, value in (("str_address", 0x80008004),
                           ("str_value", 0x1234),
                           ("mailbox_before", observer.HANDOFF_TARGET)):
            with self.subTest(key=key):
                evidence = complete_events()
                store = next(e for e in evidence if e.get("phase") == "mailbox_store"
                             and e["kind"] == "stop")
                store[key] = value
                result = observer.analyze_events(evidence)
                self.assertEqual(result["S2"]["status"], "NOT_VERIFIED")

    def test_cpu0_early_low_branch_is_not_cpu3_handoff(self):
        evidence = complete_events()
        branch = next(e for e in evidence if e.get("phase") == "cpu3_loader3_branch"
                      and e["kind"] == "stop")
        branch["cpu"] = 0
        result = observer.analyze_events(evidence)
        self.assertEqual(result["S1"]["status"], "QEMU_VERIFIED")
        self.assertEqual(result["S2"]["status"], "NOT_VERIFIED")

    def test_sgi_requires_real_store_location_value_and_target(self):
        for changes in ({"sgi_value": "0x00040002", "target_mask": 4},
                        {"sgir_address": "0x70001e00"},
                        {"target_mask": 3}, {"sgi_id": 3}):
            with self.subTest(changes=changes):
                evidence = complete_events()
                sgi = next(e for e in evidence if e.get("phase") == "sgi_store"
                           and e["kind"] == "stop")
                sgi.update(changes)
                result = observer.analyze_events(evidence)
                self.assertEqual(result["S1"]["status"], "QEMU_VERIFIED")
                self.assertEqual(result["S2"]["status"], "NOT_VERIFIED")

    def test_cpu3_must_execute_loader3_branch_to_recorded_target(self):
        evidence = complete_events()
        branch_step = next(e for e in evidence if e.get("phase") == "cpu3_loader3_branch"
                           and e["kind"] == "step")
        branch_step["pc_after"] = 0x80001000
        result = observer.analyze_events(evidence)
        self.assertEqual(result["S2"]["status"], "NOT_VERIFIED")

    def test_fixed_nand_and_run_identity_are_required(self):
        evidence = complete_events()
        evidence[0]["nand_sha256"] = None
        with self.assertRaisesRegex(ValueError, "fixed NAND"):
            observer.analyze_events(evidence)

        evidence = complete_events()
        evidence.append({**evidence[-1], "pid": PID + 1})
        with self.assertRaisesRegex(ValueError, "different QEMU pids"):
            observer.analyze_events(evidence)


class LateBootEvidence(unittest.TestCase):
    def test_s3_complete_same_process(self):
        result = observer.analyze_events(complete_s3_events())
        self.assertTrue(all(result["S3"]["evidence"].values()))
        self.assertEqual(result["S3"]["status"], "QEMU_VERIFIED")
        self.assertEqual(result["S4"]["status"], "NOT_VERIFIED")

    def test_s3_requires_both_roots_and_stock_read(self):
        for phase in ("root2_call", "root2_read", "root2_read_return", "root2_mount", "root2_mount_return"):
            with self.subTest(phase=phase):
                events = [e for e in complete_s3_events() if e.get("phase") != phase]
                self.assertEqual(observer.analyze_events(events)["S3"]["status"], "NOT_VERIFIED")

    def test_preloaded_root2_does_not_count_even_with_mount(self):
        events = complete_s3_events()
        call = next(e for e in events if e.get("phase") == "root2_call" and e["kind"] == "stop")
        call["before"] = rootfs_report("rootfs2")
        result = observer.analyze_events(events)["S3"]
        self.assertEqual(result["status"], "NOT_VERIFIED")
        self.assertFalse(result["evidence"]["rtos_rootfs2_nand_read"])

    def test_wrong_mount_result_or_order_is_rejected(self):
        for changes in ({"sp": 0xC300AB00}, {"stop_signal": 2}, {"return_value": 0xFFFFFFFF},
                        {"elapsed": 22}, {"cpu": 2}):
            with self.subTest(changes=changes):
                events = complete_s3_events()
                events[-1].update(changes)
                self.assertEqual(observer.analyze_events(events)["S3"]["status"], "NOT_VERIFIED")
        events = complete_s3_events()
        events[-2]["flags"] = 1 | 32
        self.assertEqual(observer.analyze_events(events)["S3"]["status"], "NOT_VERIFIED")

    def test_cache_stamp_never_enters_squashfs_digest(self):
        for name, (base, used, _, stamp) in observer.ROOTFS.items():
            with self.subTest(name=name):
                region = bytearray(stamp - base + 4)
                region[:4] = b"hsqs"
                struct.pack_into("<Q", region, 40, used)
                reads = []

                def read(address, size):
                    reads.append((address, size))
                    return region[address - base:address - base + size]

                original = observer.squashfs_readback(read, name)
                self.assertEqual(reads, [(base, 96), (base, used)])
                struct.pack_into("<I", region, stamp - base, 0x1234)
                self.assertEqual(observer.squashfs_readback(read, name), original)
                self.assertNotEqual(hashlib.sha256(region).hexdigest(), original["sha256"])
                region[used - 1] = 1
                self.assertNotEqual(observer.squashfs_readback(read, name), original)
                struct.pack_into("<Q", region, 40, stamp - base + 4)
                self.assertIsNone(observer.squashfs_readback(read, name)["sha256"])
        events = complete_s3_events()
        next(e for e in events if e.get("phase") == "root2_read_return")["bytes_compared"] = 0xA00000
        self.assertEqual(observer.analyze_events(events)["S3"]["status"], "NOT_VERIFIED")

    def test_s4_real_bidirectional_transport(self):
        result = observer.analyze_events(complete_s4_events())
        self.assertEqual(result["status"], "QEMU_VERIFIED")
        self.assertEqual(result["S4"]["status"], "QEMU_VERIFIED")
        self.assertTrue(all(result["S4"]["evidence"].values()))

    def test_s4_initialization_or_single_direction_is_not_enough(self):
        for allowed in (set(), {"3_to_2"}, {"2_to_3"}):
            with self.subTest(allowed=allowed):
                events = [event for event in complete_s4_events()
                          if event["kind"] != "transfer" or event["link"] in allowed]
                result = observer.analyze_events(events)["S4"]
                self.assertTrue(result["evidence"]["icc_icsm_and_both_sides_ready"])
                self.assertEqual(result["status"], "NOT_VERIFIED")

    def test_s4_requires_matching_character_driver_and_doorbells(self):
        for changes in ({"doorbells": [["sgir", 0x4000E], ["iar", 2, 14]]},
                        {"after": [4, 8]}, {"command": 0}, {"ready_id": 33},
                        {"payload_sha256": "f" * 64}):
            with self.subTest(changes=changes):
                events = complete_s4_events()
                tx = next(e for e in events if e.get("link") == "3_to_2")
                tx.update(changes)
                self.assertEqual(observer.analyze_events(events)["S4"]["status"], "NOT_VERIFIED")
        for changes in ({"pc": 0}, {"stop_signal": 2}, {"cpu": 0}, {"sample_id": 2}):
            with self.subTest(changes=changes):
                events = complete_s4_events()
                next(e for e in events if e.get("phase") == "icc_read").update(changes)
                self.assertEqual(observer.analyze_events(events)["S4"]["status"], "NOT_VERIFIED")

    def test_s4_requires_both_headers_ready_write_and_s3(self):
        for phase, fields in (("icc_ready", {"icsm_header": 0}), ("icc_ready", {"states": [0, 0, 0, 2]}),
                              ("icc_linux_ready", {"before": 2}), ("root2_mount_return", {"return_value": 1})):
            with self.subTest(phase=phase, fields=fields):
                events = complete_s4_events()
                next(e for e in events if e.get("phase") == phase).update(fields)
                self.assertEqual(observer.analyze_events(events)["S4"]["status"], "NOT_VERIFIED")

    def test_ring_wrap_and_guest_iar_attribution(self):
        wire = ICCWire()
        wire.sample()
        wire.exchange("3_to_2", command=0x500D)
        self.assertEqual([e["kind"] for e in wire.events], ["sample", "driver_io", "transfer"])
        tx = wire.events[-1]
        self.assertEqual((tx["before"], tx["published"], tx["after"]),
                         ([0x2D4, 0x2D4], [0x2D4, 20], [20, 20]))
        notice = struct.pack("<HHIIII", 1, 0xACE1, 0x80005E00, 512, 17, 23)
        self.assertEqual(tx["payload_sha256"], hashlib.sha256(notice).hexdigest())
        self.assertEqual(tx["doorbells"], [["sgir", 3, 0x70019F00, 0x4000E],
                                           ["iar", 2, 0xC0E], ["eoi", 2, 0xE]])


class ICCProtocol(unittest.TestCase):
    def test_ready_requires_le16_byte2_cpu2_cpu3_and_both_icc1_bits(self):
        for pa, fmt, value in ((0x80001000, "<H", 0xC010), (0x80002000, "<H", 0x10C1),
                               (0x80001002, "B", 1), (0x80002002, "B", 1),
                               (0x80001006, "B", 1), (0x80001007, "B", 1),
                               (0x80001010, "<I", 4), (0x80001014, "<I", 1)):
            with self.subTest(pa=pa):
                wire = ICCWire()
                wire.pack(0x80001004, "<4B", 2, 2, 2, 2)
                wire.pack(pa, fmt, value)
                wire.sample()
                self.assertIsNone(wire.tracker.ready_id)
        wire = ICCWire()
        wire.sample()  # Different nonzero, unwritten padding bytes at +3 are legal.
        self.assertEqual(wire.events[0]["channels"], [0, 0, 6, 2])

    def test_both_pool_descriptors_and_metadata_length_are_checked(self):
        for offset, value in ((4, 0x20), (8, 0x80005000), (12, 488), (16, 7), (20, 1),
                              (24, 0x80004000), (28, 0x100), (32, 9), (36, 0xFFFF0000)):
            with self.subTest(offset=offset):
                wire = ICCWire()
                wire.pack(0x80002000 + offset, "<I", value)
                wire.sample()
                self.assertFalse(wire.events)

    def test_ring_requires_exact_size_and_both_aligned_in_range_cursors(self):
        wire = ICCWire()
        wire.pack(0x80001648, "<IHH", 0x2E0, 0, 0)
        self.assertIsNone(observer.icc_ring(wire, 0x80001648))
        self.assertFalse(wire.reads)
        for header in ((0x2DC, 0, 0), (0x2E4, 0, 0), (0x2E0, 1, 0),
                       (0x2E0, 0, 2), (0x2E0, 0x2D8, 0), (0x2E0, 0, 0x2D8)):
            with self.subTest(header=header):
                wire = ICCWire()
                wire.pack(0x80001938, "<IHH", *header)
                wire.sample()
                self.assertNotIn("3_to_2", wire.tracker.empty)

    def test_ring_rejects_wrong_route_inline_commands_and_notice_lengths(self):
        for link, route, length in (("3_to_2", 0x8002, 20), ("3_to_2", 0xC001, 20),
                                    ("2_to_3", 0xC002, 20), ("2_to_3", 0x8001, 20),
                                    ("3_to_2", 0x8001, 16), ("3_to_2", 0x8001, 21),
                                    ("2_to_3", 0xC001, 488)):
            with self.subTest(link=link, route=route, length=length):
                wire = ICCWire()
                notice = wire.allocate(link)
                wire.sample()
                wire.publish(link, notice, route, length)
                wire.sample()
                wire.store(link)
                self.assertFalse(wire.tracker.pending)
                self.assertNotIn((WIRE[link][4], 488), wire.reads)
        inline = struct.pack("<II", 0x5003, 0x102)
        for size in (8, 20, 488):
            wire = ICCWire()
            wire.sample()
            wire.publish("3_to_2", inline.ljust(size, b"\0"))
            wire.sample()
            wire.store("3_to_2")
            self.assertFalse(wire.tracker.pending)

    def test_notice_rejected_before_any_invalid_or_free_block_read(self):
        for pool, pa, length, bitmap in (
                (0, 0x80005E00, 512, 0xFFFFFF80), (1, 0x80004E00, 512, 0xFFFFFFFF),
                (1, 0x80006000, 512, 0xFFFFFFFF), (1, 0x7000200C, 512, 0xFFFFFFFF),
                (1, 0x80005E04, 512, 0xFFFFFF80), (1, 0x80005FFF, 512, 0xFFFFFF80),
                (1, 0x80005E00, 488, 0xFFFFFF80), (1, 0x80005E00, 511, 0xFFFFFF80),
                (1, 0x80005E00, 513, 0xFFFFFF80), (1, 0x80005E00, 512, 0xFFFFFF01)):
            with self.subTest(pool=pool, pa=pa, length=length, bitmap=bitmap):
                wire = ICCWire()
                wire.pack(0x80002024, "<I", bitmap)
                wire.sample()
                notice = struct.pack("<H2xII8x", pool, pa, length)
                wire.driver("3_to_2", notice)
                wire.publish("3_to_2", notice)
                wire.sample()
                wire.store("3_to_2")
                self.assertFalse(wire.tracker.pending)
                self.assertFalse(any(e["kind"] == "driver_io" for e in wire.events))
                self.assertFalse(any(count == 488 for _, count in wire.reads))

    def test_all_eight_slots_use_their_own_bitmap_bit_in_each_pool(self):
        for link, (_, _, _, pool, _, command) in WIRE.items():
            for slot in range(8):
                with self.subTest(link=link, slot=slot):
                    wire = ICCWire()
                    pa = 0x80004000 + pool * 0x1000 + slot * 0x200
                    wire.pack(0x80002014 + 16 * pool, "<I", 0xFFFFFF00 | 1 << slot)
                    wire.pack(pa, "<II", command, 0xDEADBEEF)
                    wire.sample()
                    notice = struct.pack("<HHIIII", pool, 123, pa, 512, 45, 67)
                    msg = observer.icc_message(wire, wire.tracker.state, link, notice)
                    self.assertEqual((msg["pool"], msg["block_pa"], msg["control"]), (pool, pa, 0xDEADBEEF))
                    self.assertEqual(wire.reads[-1], (pa, 488))

    def test_block_digest_covers_last_byte_and_survives_release(self):
        wire = ICCWire()
        notice = wire.allocate("3_to_2")
        wire.pack(0x80005E00 + 487, "B", 0xF1)
        digest = hashlib.sha256(wire.physical(0x80005E00, 488)).hexdigest()
        wire.reads.clear()
        wire.sample()
        wire.driver("3_to_2", notice)
        wire.publish("3_to_2", notice)
        wire.sample()
        wire.store("3_to_2")
        wire.release("3_to_2")
        wire.consume("3_to_2")
        self.assertEqual(wire.reads.count((0x80005E00, 488)), 2)
        event = wire.events[-1]
        self.assertEqual((event["kind"], event["command"], event["control"], event["block_sha256"]),
                         ("transfer", 0x5003, 0x102, digest))

    def test_free_at_publish_cannot_be_repaired_by_reallocation_at_consumption(self):
        wire = ICCWire()
        notice = wire.allocate("2_to_3")
        wire.sample()
        wire.publish("2_to_3", notice)
        wire.pack(0x80002014, "<I", 0xFFFFFF00)  # Leave plausible stale bytes at the PA.
        wire.sample()
        wire.store("2_to_3")
        wire.allocate("2_to_3")
        wire.consume("2_to_3")
        self.assertNotIn((0x80004000, 488), wire.reads)
        self.assertFalse(any(e["kind"] == "transfer" for e in wire.events))

    def test_later_linux_read_cannot_reuse_a_freed_receive_slot(self):
        wire = ICCWire()
        wire.sample()
        wire.exchange("3_to_2")
        notice = wire.allocate("2_to_3")
        wire.sample()
        wire.publish("2_to_3", notice)
        wire.sample()
        wire.store("2_to_3")
        wire.consume("2_to_3")
        wire.release("2_to_3")
        wire.sample()
        self.assertEqual(wire.allocate("2_to_3"), notice)
        wire.sample()
        wire.driver("2_to_3", notice)
        self.assertFalse(any(e["phase"] == "icc_read" for e in wire.events))
        self.assertEqual(observer.analyze_events(s4_events(wire.events))["S4"]["status"], "NOT_VERIFIED")

    def test_driver_and_published_notice_must_match_including_opaque_bytes_and_body(self):
        for mismatch in ("notice", "last_byte", "control"):
            with self.subTest(mismatch=mismatch):
                wire = ICCWire()
                notice = wire.allocate("3_to_2")
                wire.sample()
                wire.driver("3_to_2", notice)
                if mismatch == "notice":
                    notice = notice[:-1] + b"\xff"
                else:
                    wire.pack(0x80005E00 + (487 if mismatch == "last_byte" else 4), "B", 7)
                wire.publish("3_to_2", notice)
                wire.sample()
                wire.store("3_to_2")
                wire.consume("3_to_2")
                wire.exchange("2_to_3")
                self.assertEqual(observer.analyze_events(s4_events(wire.events))["S4"]["status"],
                                 "NOT_VERIFIED")

    def test_s4_requires_published_and_consumed_offsets_and_sample_order(self):
        for changes in ({"address": 0x80001648}, {"total_len": 0x2D8}, {"capacity": 0x2D4},
                        {"before": [0, 4]}, {"published": [20, 20]}, {"published": [0x2D4, 0x2D4]},
                        {"after": [0x2D4, 20]}, {"after": [24, 24]}, {"capture_sample_id": 2},
                        {"end_sample_id": 3}, {"published": None}):
            with self.subTest(changes=changes):
                events = complete_s4_events()
                next(e for e in events if e.get("link") == "3_to_2").update(changes)
                self.assertEqual(observer.analyze_events(events)["S4"]["status"], "NOT_VERIFIED")

    def test_missing_or_freed_488_byte_body_is_rejected_at_either_endpoint(self):
        for kind in ("driver_io", "transfer"):
            for changes in ({"body_bytes": 8}, {"block_sha256": None}, {"command": 0},
                            {"control": None}, {"bitmap": 0xFFFFFF00}, {"block_length": 489}):
                with self.subTest(kind=kind, changes=changes):
                    events = complete_s4_events()
                    next(e for e in events if e["kind"] == kind).update(changes)
                    self.assertEqual(observer.analyze_events(events)["S4"]["status"], "NOT_VERIFIED")

    def test_unwitnessed_publish_or_cursor_jump_cannot_use_ring_residue(self):
        for bad_read, bad_write in ((20, 20), (0x2D4, 0x2D4), (0x2D4, 24), (20, 0x2D4)):
            with self.subTest(bad_read=bad_read, bad_write=bad_write):
                wire = ICCWire()
                notice = wire.allocate("3_to_2")
                wire.sample()
                wire.publish("3_to_2", notice)
                wire.pack(0x8000193C, "<HH", bad_read, bad_write)
                wire.sample()
                wire.store("3_to_2")
                wire.consume("3_to_2")
                self.assertFalse(any(e["kind"] == "transfer" for e in wire.events))

    def test_watch_requires_real_src_window_and_executed_target_sgi14(self):
        for link, kwargs in (("3_to_2", {"pa": 0x70011F00}), ("2_to_3", {"pa": 0x70019F00}),
                             ("3_to_2", {"cpu": 2}), ("2_to_3", {"cpu": 0}),
                             ("3_to_2", {"value": 0x8000E}), ("2_to_3", {"value": 0x4000E}),
                             ("3_to_2", {"value": 0x40002}), ("3_to_2", {"signal": 2})):
            with self.subTest(link=link, **kwargs):
                wire = ICCWire()
                notice = wire.allocate(link)
                wire.sample()
                wire.publish(link, notice)
                wire.sample()
                wire.store(link, **kwargs)
                wire.consume(link)
                self.assertFalse(any(e["kind"] == "transfer" for e in wire.events))

    def test_native_distributor_offset_without_a_watched_store_is_rejected(self):
        wire = ICCWire()
        notice = wire.allocate("3_to_2")
        wire.sample()
        wire.publish("3_to_2", notice)
        wire.sample()
        wire.append_trace("gic_dist_write dist write at 0x00000f00 size 4: 0x0004000e")
        wire.consume("3_to_2")
        self.assertFalse(any(e["kind"] == "transfer" for e in wire.events))

    def test_guest_iar_and_eoi_must_match_source_destination_and_order(self):
        iar = "gic_cpu_read cpu 2 iface read at 0x0000000c: 0x00000c0e"
        eoi = "gic_cpu_write cpu 2 iface write at 0x00000010 0x0000000e"
        dist = "gic_dist_write dist write at 0x00000f00 size 4: 0x0004000e"
        for lines in ((), (iar,), (eoi,), (eoi, iar), (iar, iar, eoi), (iar, eoi, eoi),
                      (iar.replace("cpu 2", "cpu 3"), eoi), (iar, eoi.replace("000e", "0c0e")),
                      (iar.replace("c0e", "80e"), eoi), (iar, eoi.replace("10 ", "14 ")),
                      (dist, iar, eoi), (iar, dist, eoi)):
            with self.subTest(lines=lines):
                wire = ICCWire()
                notice = wire.allocate("3_to_2")
                wire.sample()
                wire.publish("3_to_2", notice)
                wire.sample()
                wire.store("3_to_2")
                wire.append_trace(*lines)
                wire.consume("3_to_2", interrupts=False)
                self.assertFalse(any(e["kind"] == "transfer" for e in wire.events))

    def test_consumed_ring_can_wait_for_guest_eoi(self):
        wire = ICCWire()
        notice = wire.allocate("3_to_2")
        wire.sample()
        wire.publish("3_to_2", notice)
        wire.sample()
        wire.store("3_to_2")
        wire.append_trace("gic_cpu_read cpu 2 iface read at 0x0000000c: 0x00000c0e")
        wire.consume("3_to_2", interrupts=False)
        self.assertFalse(any(e["kind"] == "transfer" for e in wire.events))
        wire.append_trace("gic_cpu_write cpu 2 iface write at 0x00000010 0x0000000e")
        wire.sample()
        self.assertEqual(wire.events[-1]["kind"], "transfer")

    def test_linux_read_before_final_eoi_sample_binds_to_the_same_publication(self):
        wire = ICCWire()
        wire.sample()
        wire.exchange("3_to_2")
        notice = wire.allocate("2_to_3")
        wire.sample()
        wire.publish("2_to_3", notice)
        wire.sample()
        wire.store("2_to_3")
        wire.append_trace("gic_cpu_read cpu 3 iface read at 0x0000000c: 0x0000080e")
        wire.consume("2_to_3", interrupts=False)
        wire.driver("2_to_3", notice)
        wire.release("2_to_3")
        wire.append_trace("gic_cpu_write cpu 3 iface write at 0x00000010 0x0000080e")
        wire.sample()
        self.assertEqual(observer.analyze_events(s4_events(wire.events))["S4"]["status"], "QEMU_VERIFIED")
        next(e for e in wire.events if e.get("phase") == "icc_read")["capture_sample_id"] -= 1
        self.assertEqual(observer.analyze_events(s4_events(wire.events))["S4"]["status"], "NOT_VERIFIED")

    def test_reopened_channel_cannot_join_two_directions(self):
        wire = ICCWire()
        wire.sample()
        wire.exchange("3_to_2")
        wire.pack(0x80001014, "<I", 0)
        wire.sample()
        wire.pack(0x80001014, "<I", 2)
        wire.exchange("2_to_3")
        events = s4_events(wire.events)
        self.assertEqual(sum(e["kind"] == "transfer" for e in events), 2)
        self.assertEqual(observer.analyze_events(events)["S4"]["status"], "NOT_VERIFIED")
        # Reusing the older ready_id after its interval closed is also rejected.
        for event in events:
            if "ready_id" in event:
                event["ready_id"] = 1
        self.assertEqual(observer.analyze_events(events)["S4"]["status"], "NOT_VERIFIED")

    def test_other_boot_commands_use_full_shared_body_and_json_round_trip(self):
        for tx, rx in ((0x500D, 0x5004), (0x5003, 0x500E)):
            with self.subTest(tx=tx, rx=rx):
                wire = ICCWire()
                wire.sample()
                wire.exchange("3_to_2", tx)
                wire.exchange("2_to_3", rx)
                events = json.loads(json.dumps(s4_events(wire.events)))
                self.assertEqual(observer.analyze_events(events)["S4"]["status"], "QEMU_VERIFIED")

    def test_short_body_and_wrong_direction_boot_command_never_publish(self):
        class ShortBlock(ICCWire):
            def physical(self, address, count):
                data = super().physical(address, count)
                return data[:8] if count == 488 else data

        for wire, command in ((ShortBlock(), 0x5003), (ICCWire(), 0x500C), (ICCWire(), 0)):
            with self.subTest(command=command):
                wire.exchange("3_to_2", command)
                self.assertFalse(any(e["kind"] in ("driver_io", "transfer") for e in wire.events))

    def test_ambiguous_sgi_between_baseline_and_publication_is_rejected(self):
        wire = ICCWire()
        notice = wire.allocate("3_to_2")
        wire.sample()
        wire.driver("3_to_2", notice)
        wire.publish("3_to_2", notice)
        wire.append_trace("gic_dist_write dist write at 0x00000f00 size 4: 0x0004000e")
        wire.sample()
        wire.store("3_to_2")
        wire.consume("3_to_2")
        self.assertFalse(any(e["kind"] == "transfer" for e in wire.events))

    def test_malformed_driver_length_and_route_cannot_bind_valid_ring_frame(self):
        for route, count, size in ((0x8002, 24, 20), (0x8001, 24, 16), (0x8001, 20, 20)):
            with self.subTest(route=route, count=count, size=size):
                wire = ICCWire()
                notice = wire.allocate("3_to_2")
                wire.sample()
                wire.io_buffer = struct.pack("<HH", route, size) + notice
                regs = [0] * 16
                regs[1:3] = 0x40000, count
                wire.post._driver_io(wire, "icc_write", regs)
                self.assertFalse(any(e["kind"] == "driver_io" for e in wire.events))

    def test_frame_at_every_aligned_cursor_including_exact_end(self):
        wire = ICCWire()
        for link, (base, _, route, *_) in WIRE.items():
            notice = wire.allocate(link)
            for start in range(0, 0x2D8, 4):
                with self.subTest(link=link, start=start):
                    wire.pack(base + 4, "<HH", start, start)
                    wire.publish(link, notice)
                    self.assertEqual(observer.icc_ring(wire, base), (start, (start + 24) % 0x2D8))
                    self.assertEqual(observer.icc_frame(wire, base, start), (route, 20, notice))

    def test_simultaneous_directions_can_complete_in_reverse_order(self):
        wire = ICCWire()
        tx, rx = (wire.allocate(link) for link in WIRE)
        wire.sample()
        wire.driver("3_to_2", tx)
        wire.publish("3_to_2", tx)
        wire.publish("2_to_3", rx)
        wire.sample()
        wire.store("3_to_2")
        wire.store("2_to_3")
        wire.consume("2_to_3")
        wire.driver("2_to_3", rx)
        wire.release("3_to_2")
        wire.consume("3_to_2")
        self.assertEqual(observer.analyze_events(s4_events(wire.events))["S4"]["status"], "QEMU_VERIFIED")

    def test_legacy_inline_evidence_fails_closed_and_preserves_s3(self):
        events = complete_s4_events()
        for event in events:
            if event.get("phase") == "icc_ready":
                for key in ("icc_byte2", "icsm_byte2", "icsm_size", "channels", "pools"):
                    del event[key]
            if event["kind"] == "transfer":
                event.update(length=8, transport=event["transport"] + 1)
                for key in ("body_bytes", "capture_sample_id", "published", "bitmap"):
                    del event[key]
        result = observer.analyze_events(events)
        self.assertEqual((result["S3"]["status"], result["S4"]["status"]),
                         ("QEMU_VERIFIED", "NOT_VERIFIED"))


class ICCWatchpoints(unittest.TestCase):
    def test_linux_store_uses_live_lpae_alias_and_isolates_one_vcpu(self):
        for translated in (0x70019000, 0x70011000, 0x70002000):
            with self.subTest(translated=translated):
                wire = ICCWire()
                commands = []
                regs = [0] * 16

                class RSP:
                    pending = b"$"
                    physical_mode = staticmethod(nullcontext)
                    memory = staticmethod(wire.physical)
                    ok = staticmethod(commands.append)
                    recv = staticmethod(lambda: "T05thread:4;")
                    regs = staticmethod(lambda thread: [0] * 16)

                    @staticmethod
                    def send(command):
                        commands.append(command)
                        wire.append_trace("gic_dist_write dist write at 0x00000f00 size 4: 0x0004000e")

                class Monitor:
                    @staticmethod
                    def translate(cpu, page):
                        self.assertEqual((cpu, page), (3, 0xF0022000))
                        return translated

                wire.post.rsp, wire.post.qmp = RSP(), Monitor()
                wire.post.icc_active = True
                wire.post.rtos_sgir_watch = True
                pc = TEXT + 0x930
                wire.post.arm(pc, "icc_sgir", attempts=2)
                commands.clear()
                regs[12], regs[15] = 0xF0022F00, pc
                notice = wire.allocate("3_to_2")
                wire.sample()
                wire.driver("3_to_2", notice)
                wire.publish("3_to_2", notice)
                wire.post.checkpoint(4, regs, 5, "T05thread:4;")
                wire.consume("3_to_2")
                self.assertEqual(commands, [f"z1,{pc:x},4", "vCont;s:4", "Hc-1", f"Z1,{pc:x},4"])
                self.assertEqual(any(e["kind"] == "transfer" for e in wire.events), translated == 0x70019000)

    def test_rtos_watch_steps_only_cpu2_before_the_ring_is_consumed(self):
        wire = ICCWire()
        commands = []

        class RSP:
            pending = b"$"
            physical_mode = staticmethod(nullcontext)
            memory = staticmethod(wire.physical)
            ok = staticmethod(commands.append)
            recv = staticmethod(lambda: "T05thread:3;")
            regs = staticmethod(lambda thread: [0] * 16)

            @staticmethod
            def send(command):
                commands.append(command)
                wire.append_trace("gic_dist_write dist write at 0x00000f00 size 4: 0x0008000e")

        class Monitor:
            @staticmethod
            def translate(cpu, page):
                self.assertEqual((cpu, page), (2, 0x70011000))
                return page

        wire.post.rsp, wire.post.qmp = RSP(), Monitor()
        wire.post.icc_active = True
        wire.post.checkpoint(3, [0] * 16, 2)
        notice = wire.allocate("2_to_3")
        wire.publish("2_to_3", notice)
        wire.post.checkpoint(3, [0] * 16, 5, "T05thread:3;watch:70011f00;")
        wire.consume("2_to_3")
        self.assertEqual(commands, ["Z2,70011f00,4", "z2,70011f00,4", "vCont;s:3",
                                    "Hc-1", "Z2,70011f00,4"])
        self.assertEqual(wire.events[-1]["doorbells"], [["sgir", 2, 0x70011f00, 0x8000e],
                                                       ["iar", 3, 0x80e], ["eoi", 3, 0x80e]])


class RuntimeSnapshot(unittest.TestCase):
    def test_short_l1_interval_permission_and_mapping_differences(self):
        words = [observer._loader3_word(i) for i in range(4096)]
        data = struct.pack("<4096I", *words)
        self.assertEqual(observer.short_l1_diff(data)["changed_entries"], 0)
        words[12] ^= 1 << 4
        words[13] ^= 1 << 4
        words[14] ^= 1 << 20
        words[15] = 0x03670001
        diff = observer.short_l1_diff(struct.pack("<4096I", *words))
        self.assertEqual((diff["entries"], diff["changed_entries"]), (4096, 4))
        perm, mapping, coarse = diff["different_ranges"]
        self.assertEqual((perm["va_start"], perm["va_end"]), (12 << 20, 14 << 20))
        self.assertEqual(perm["attributes"], {"xn": [0, 1]})
        self.assertFalse(perm["mapping_changed"])
        self.assertEqual(mapping["pa_start"], 15 << 20)
        self.assertEqual(coarse["kind"], "coarse")
        with self.assertRaisesRegex(ValueError, "invalid short-descriptor"):
            observer.short_l1_diff(b"\0" * 4097)

    def test_mmu_actual_table_base_and_unavailable_formats(self):
        reads = []

        class Memory:
            @staticmethod
            def physical(address, size):
                reads.append((address, size))
                return bytes(size)

        def cp15(ttbr, ttbcr):
            return {key: {"value": value} for key, value in
                    zip(observer.CP15_NAMES, (1, ttbr, 0, ttbcr, 0xFFFFFFFF))}

        mmu = observer.sample_mmu(Memory(), 2, cp15(0x0400805B, 0), "S")
        self.assertEqual(reads[-1], (0x04008000, 16384))
        self.assertEqual(mmu["loader3_l1_pa"], 0x128000)
        mmu = observer.sample_mmu(Memory(), 3, cp15(0x04237413, 1), "S")
        self.assertEqual(reads[-1], (0x04236000, 8192))
        self.assertEqual(mmu["ttbr0_table"]["entries"], 2048)
        reads.clear()
        mmu = observer.sample_mmu(Memory(), 3, cp15(0x1F0123420, 0x80000002), "NS")
        self.assertEqual(reads, [(0x1F0123000, 4096), (0, 32)])
        self.assertEqual((mmu["ttbr0_table"]["level"], mmu["ttbr1_table"]["level"]), (2, 1))
        self.assertEqual(mmu["ttbr0_table"]["loader3_diff"], "unavailable_different_descriptor_format")
        regs = cp15(0, 0)
        regs["TTBR0"] = {"status": "unavailable"}
        self.assertEqual(observer.sample_mmu(Memory(), 0, regs, "S")["ttbr0_table"]["status"],
                         "unavailable")

    def test_cp15_selects_banked_mair_and_extended_ttbrs(self):
        regs = {name + "_S": [(i, 32)] for i, name in enumerate(
            (*observer.CP15_NAMES, "MAIR0", "MAIR1"))}
        regs["TTBR0_EL1_S"] = [(7, 64)]
        rsp = observer.RSP(None)
        rsp.ok = lambda cmd: self.assertEqual(cmd, "Hg4")
        values = {0: 1, 2: 0, 3: 0x80020000, 4: 0xFFFFFFFF, 5: 0xEEAA4400, 6: 0xFF000004,
                  7: 0xE70001F0001000}
        rsp.call = lambda cmd: values[int(cmd[1:], 16)].to_bytes(8 if cmd == "p7" else 4, "little").hex()
        result = rsp.cp15(regs, 3, "S")
        self.assertEqual(result["TTBR0"]["value"], values[7])
        self.assertEqual((result["MAIR0"]["value"], result["MAIR1"]["value"]), (values[5], values[6]))
        values[3] = 0
        self.assertEqual(set(rsp.cp15(regs, 3, "S")), set(observer.CP15_NAMES))

    def test_mair_armv7_types_and_cache_policy(self):
        attrs = observer.decode_mair(0xEEAA4400, 0xFF084404)
        self.assertEqual([a["type"] for a in attrs], ["strongly_ordered", "normal", "normal", "normal",
                         "device", "normal", "unpredictable", "normal"])
        self.assertEqual(attrs[1]["outer"], {"policy": "non_cacheable"})
        self.assertEqual(attrs[2]["inner"], dict(policy="write_through", read_allocate=True,
                                                 write_allocate=False))
        self.assertEqual(attrs[3]["outer"], dict(policy="write_back", read_allocate=True,
                                                 write_allocate=False))
        self.assertTrue(attrs[7]["inner"]["write_allocate"])
        self.assertIsNone(observer.decode_mair(0x40, None)[0]["cacheable"])
        self.assertEqual(observer.decode_mair(0, None)[4]["type"], "unknown")

    @staticmethod
    def _lpae_regs(t0=0x10000, t1=0x14000, ttbcr=0x80020000, sctlr=1):
        return {name: {"value": value} for name, value in
                dict(TTBR0=t0, TTBR1=t1, TTBCR=ttbcr, SCTLR=sctlr,
                     MAIR0=0xEEAA4400, MAIR1=0xFF000004).items()}

    @staticmethod
    def _tables(*tables, endian="<"):
        memory = {}
        for base, count, entries in tables:
            words = [0] * count
            for index, word in entries.items():
                words[index] = word
            memory[base] = struct.pack(f"{endian}{count}Q", *words)

        def read(base, count):
            if base not in memory:
                raise OSError("outside fixture RAM")
            return memory[base][:count]

        return read

    def test_lpae_traverses_ttbr0_l1_and_ttbr1_l2_with_high_pa(self):
        af, user, ap_ro, xn = 1 << 10, 1 << 6, 1 << 7, 1 << 54
        device = 4 << 2
        read = self._tables(
            (0x10000, 4, {0: 0x80000000 | af | device | 1, 1: 0x11000 | 3,
                           3: 0x1C000 | 3}),  # Slot 3 is readable but never active for TTBR0.
            (0x11000, 512, {2: 0x8210000000 | af | (7 << 2) | user | 1}),
            (0x14000, 512, {1: 0x18000 | 3 | (0b11101 << 59)}),
            (0x18000, 512, {0: 0x1F0000000 | af | user | (7 << 2) | 3,
                            1: 0x1F0001000 | af | user | (7 << 2) | 3,
                            2: 0x1F0002000 | af | ap_ro | xn | (7 << 2) | 3}))
        walk = observer.walk_lpae(read, self._lpae_regs(t0=(0xFE << 48) | 0x10003), "S")
        self.assertEqual((walk["status"], walk["issues"]), ("complete", []))
        self.assertEqual(walk["roots"]["TTBR0"]["asid"], 0xFE)
        self.assertEqual(walk["roots"]["TTBR0"]["descriptors"][3], 0x1C003)
        l1, l2, l3, last = walk["mappings"]
        self.assertEqual((l1["va_start"], l1["pa_start"], l1["page_size"]), (0, 0x80000000, 1 << 30))
        self.assertEqual(l1["memory"]["type"], "device")
        self.assertEqual((l2["va_start"], l2["pa_start"], l2["page_size"]),
                         (0x40400000, 0x8210000000, 1 << 21))
        self.assertEqual((l3["va_start"], l3["va_end"], l3["pa_start"], l3["leaf_count"]),
                         (0xC0200000, 0xC0202000, 0x1F0000000, 2))
        self.assertEqual((l3["ap"], l3["effective_ap"], l3["pl1"], l3["pl0"]), (1, 2, "r--", "---"))
        self.assertEqual((l3["effective_pxn"], l3["effective_xn"], l3["effective_ns"]), (True, False, True))
        self.assertTrue(last["effective_xn"])
        self.assertEqual(walk["counts"][-1]["leaf"], 3)

    def test_lpae_va_gap_epd_and_big_endian_partial_roots(self):
        read = self._tables((0x10000, 256, {0: 0x1F0000000 | 0x401}), endian=">")
        # Low 512 MiB via L2, high 1 GiB disabled via EPD1.
        regs = self._lpae_regs(ttbcr=0x80820003, sctlr=(1 << 25) | 1)
        walk = observer.walk_lpae(read, regs, "NS")
        self.assertEqual(walk["unselected_va_gap"], [0x20000000, 0xC0000000])
        self.assertEqual(walk["roots"]["TTBR1"]["status"], "disabled")
        self.assertEqual(walk["mappings"][0]["pa_start"], 0x1F0000000)
        regs["TTBCR"]["value"] ^= 1 << 23
        walk = observer.walk_lpae(read, regs, "NS")
        self.assertEqual(walk["status"], "partial")
        self.assertEqual(walk["roots"]["TTBR1"]["status"], "unavailable")
        self.assertEqual(len(walk["mappings"]), 1)

    def test_lpae_reserved_and_dangling_entries_do_not_create_mappings(self):
        read = self._tables((0x10000, 4, {0: 0x11003, 1: 0xB000000003, 2: 0x40001401}),
                            (0x11000, 512, {0: 0x12003}),
                            (0x12000, 512, {0: 0x1001, 1: 0x2002, 2: 0x3023}),
                            (0x14000, 512, {}))
        walk = observer.walk_lpae(read, self._lpae_regs(), "S")
        self.assertEqual(walk["status"], "partial")
        self.assertEqual([i["reason"] for i in walk["issues"]],
                         ["reserved_l3_type", "unreadable_table", "nonzero_block_sbz_bits"])
        self.assertEqual([i["descriptor_pa"] for i in walk["issues"]], [0x12000, 0x10008, 0x10010])
        self.assertEqual(len(walk["mappings"]), 1)
        self.assertFalse(walk["mappings"][0]["af"])
        self.assertEqual(walk["mappings"][0]["pl1"], "---")

    def test_lpae_sctlr_execute_restrictions_preserve_data_permissions(self):
        word = 0x400 | 0x40
        for ctrl, priv, user in ((1, "rwx", "rwx"), (1 << 19, "rw-", "rw-"),
                                 (1 << 20, "rw-", "rwx")):
            row = observer.lpae_leaf(word, 0, ctrl, "NS")
            self.assertEqual((row["pl1"], row["pl0"], row["effective_ns"]), (priv, user, True))

    def test_kernel_wx_uses_permissions_and_checks_physical_aliases(self):
        memory = observer.decode_mair(0xEEAA4400, 0xFF000004)[7]
        rows = []
        for start, end, permission in observer.KERNEL_IMAGE_RANGES.values():
            rows.append(dict(va_start=start, va_end=end, pa_start=start - 0x3E000000,
                             pa_end=end - 0x3E000000, pl1=permission, pl0="---",
                             attr_index=7, sh=3, memory=memory))
        self.assertTrue(all(v["status"] == "matches" for v in observer.kernel_wx(rows, True)["sections"].values()))
        pa = rows[0]["pa_start"]
        rows.append(dict(va_start=0x20000, va_end=0x20020, pa_start=pa, pa_end=pa+32,
                         pl1="rw-", pl0="rw-", attr_index=7, sh=3, memory=memory))
        audit = observer.kernel_wx(rows, True)
        self.assertEqual(audit["sections"]["text"]["status"], "mismatch")
        self.assertEqual(audit["sections"]["text"]["conflicting_pa_aliases"][0]["va_start"], 0x20000)
        self.assertEqual(audit["writable_executable_ranges"], [])

    def test_loader3_diff_clips_by_physical_alias_and_counts_pa_once(self):
        icc = observer.ICC
        normal = observer.decode_mair(0xff, 4)
        rows = []
        for va, pa, length, attr in ((0xC0300000, icc, 0x2000, 4), (0x5000, icc, 0x1000, 0),
                                     (0x1000, 0x1F0000000, 0x1000, 0)):
            rows.append(dict(va_start=va, va_end=va+length, pa_start=pa, pa_end=pa+length,
                             memory=normal[attr], attr_index=attr, sh=3, pl1="rw-", pl0="---"))
        mmu = [dict(cpu=core, mmu_enabled=True, cp15=dict(DACR=dict(value=0xFFFFFFFF), SCTLR=dict(value=1)),
                    ttbr0_table=dict(format="short", entries=4096, changed_entries=0, ttbr0_walk_disabled=False))
               for core in observer.RTOS_CPUS]
        diff = observer.loader3_overlap(rows, mmu)
        self.assertEqual(diff["status"], "live_match")
        window = diff["windows"]["ICC"]
        self.assertEqual((window["loader3_overlap_bytes"], len(window["linux_aliases"])), (0x1000, 2))
        device, cached = window["linux_aliases"]
        self.assertEqual(device["loader3"]["differences"],
                         {"pl1": ["rwx", "rw-"], "pl0": ["rwx", "---"], "type": ["normal", "device"]})
        self.assertEqual(cached["loader3"]["differences"]["cacheable"], [False, True])
        self.assertEqual(diff["windows"]["ICSM"]["linux_aliases"][0]["va_start"], 0xC0301000)
        self.assertIsNone(diff["windows"]["linux_high_ddr"]["linux_aliases"][0]["loader3"])
        self.assertEqual(observer.loader3_overlap(rows, mmu[:-1])["status"], "reference_only")

    def test_tcb_identity_stack_depth_and_watermark(self):
        data = bytearray(observer.TCB_COUNT * observer.TCB_SIZE)
        index = bytearray(observer.TCB_COUNT * 4)
        for slot in range(3):
            base = slot * observer.TCB_SIZE
            fields = {0: 0x54485244, 8: 0x1038, 12: 0x1000, 16: 0x103F, 20: 64, 44: 5,
                      48: 0, 192: slot + 1, 216: 0x9001, 236: 2, 256: 1}
            for offset, value in fields.items():
                struct.pack_into("<I", data, base + offset, value)
            data[base + 196:base + 204] = b"uiTSK001"
            struct.pack_into("<I", index, slot * 4, observer.TCB_BASE + base)
        struct.pack_into("<I", index, 4, observer.TCB_BASE)  # stale pointer
        struct.pack_into("<I", data, observer.TCB_SIZE * 2 + 8, 0x1048)  # out of bounds SP
        struct.pack_into("<I", data, observer.TCB_SIZE * 2 + 20, 32)  # inconsistent bounds
        current = {observer.TCB_BASE: (2, 0x1030)}
        result = observer.parse_tcbs(data, index, lambda cpu, addr, size: b"\xEF" * 40 + b"z" * 24, current)
        self.assertEqual((result["slots"], result["live"], result["threadx_ready"]), (294, 2, 2))
        good, stale, malformed = result["tasks"][:3]
        self.assertEqual((good["name"], good["entry"], good["priority"], good["wait_reason"]),
                         ("uiTSK001", 0x9001, 5, 1))
        self.assertEqual((good["saved_sp_used_bytes"], good["live_sp_used_bytes"], good["fill_high_water_bytes"]),
                         (8, 16, 24))
        self.assertFalse(stale["live"])
        self.assertEqual(malformed["stack_status"], "invalid_bounds")
        exhausted = observer.parse_tcbs(data, index, lambda cpu, addr, size: bytes(size), {})["tasks"][0]
        self.assertEqual(exhausted["stack_status"], "no_fill_prefix")
        self.assertIsNone(exhausted["fill_high_water_bytes"])
        with self.assertRaisesRegex(ValueError, "truncated TCB"):
            observer.parse_tcbs(data[:-1], index, None, {})

    def test_load_header_ranges_and_empty_stub(self):
        base, size = observer.POSTBOOT[0]
        words = (0x0481618C, 0x0499658C, 0x04790000, 0x0481618C, 0x012919E4, 0x01317B70)
        header = struct.pack("<4s6I", b"LOAD", *words)
        self.assertEqual(observer.parse_load(header, base, size)["copy_bytes"], 0x8618C)
        self.assertIsNone(observer.parse_load(header[:-4] + bytes(4), base, size))
        base, size = observer.POSTBOOT[1]
        empty = struct.pack("<4s6I", b"LOAD", *([0x049E0000] * 4), base + 28, base + 28)
        self.assertEqual(observer.parse_load(empty, base, size)["copy_bytes"], 0)

    def test_boot_causality_reports_marker_tasks_and_event_words(self):
        words = {0x9000: 0, 0x9004: 0x005B082F, 0x9008: 0x005B082E,
                 0x02A62DD0: 0xA000, 0x02A62DD4: 0xB000,
                 0xA008: 1, 0xB008: 0x12,
                 0x026C1B70: 1, 0x026C1B74: 0, 0x026C1B80: 4}

        class Memory:
            @staticmethod
            def virtual(cpu, address, size):
                return b"".join(struct.pack("<I", words[offset])
                                for offset in range(address, address + size, 4))

        task = dict(id=1, live=True, name="uiTSK001", address=observer.TCB_BASE,
                    state=4, threadx_state=3, wait_reason=1, priority=1, saved_sp=0x9000,
                    saved_sp_used_bytes=12, running_cpu=None)
        report = observer.sample_boot_causality(Memory(), {"tasks": [task]}, [0x4C4754, 0, 0, 0x3A0])
        self.assertEqual(report["cpu_pcs"][0], 0x4C4754)
        self.assertEqual(set(report["key_tasks"]), {"001", "059", "102", "103", "226", "240", "288", "291", "292"})
        self.assertEqual(report["key_tasks"]["001"]["wait_reason"], 1)
        self.assertEqual(report["key_tasks"]["059"]["status"], "unavailable")
        self.assertTrue(report["task001_saved_stack"]["contains_marker"])
        self.assertEqual(report["task001_saved_stack"]["match_addresses"], [0x9004])
        self.assertEqual(report["event_flags"]["99"]["bitmap"], 1)
        self.assertEqual(report["event_flags"]["100"]["bitmap"], 0x12)
        self.assertEqual(report["state_words"]["0x026c1b80"]["value"], 4)
        words[0x9004] = 0x005B082E
        report = observer.sample_boot_causality(Memory(), {"tasks": [task]}, [])
        self.assertIs(report["task001_saved_stack"]["contains_marker"], False)

    def test_boot_causality_event_pointer_cannot_read_gicc_iar(self):
        class RSP:
            @staticmethod
            def memory(address, size):
                if address == 0x02A62DD0:
                    return struct.pack("<I", 0x70002004)
                if address == 0x02A62DD4:
                    return bytes(size)
                raise AssertionError(f"unexpected RAM read at {address:#x}")

        class Monitor:
            @staticmethod
            def translate(cpu, page):
                if page == 0x026C1000:
                    raise OSError("unmapped page")
                return page

        memory = observer.GuestRAM(RSP(), Monitor())
        report = observer.sample_boot_causality(memory, {}, [])
        self.assertEqual(report["event_flags"]["99"]["status"], "unavailable")
        self.assertIsNone(report["event_flags"]["99"]["bitmap"])
        self.assertEqual(report["event_flags"]["100"]["status"], "invalid_object_pointer")
        self.assertEqual(report["state_words"]["0x026c1b80"]["status"], "unavailable")
        self.assertIsNone(report["task001_saved_stack"]["contains_marker"])

    def test_guest_ram_guard_rejects_iar_and_translated_device(self):
        class Monitor:
            @staticmethod
            def translate(cpu, page):
                return 0x70002000

        memory = observer.GuestRAM(None, Monitor())
        with self.assertRaisesRegex(OSError, "outside board RAM"):
            memory.physical(0x7000200C, 4)
        with self.assertRaisesRegex(OSError, "outside board RAM"):
            memory.virtual(0, 0x100C, 4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
