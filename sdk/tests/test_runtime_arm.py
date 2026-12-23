"""Verify the runtime ABI and execute both plugins in a NAND-free Cortex-A7 VM."""

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from qemu.observe_mc892_boot import GuestRAM, QMP, RSP, _connect
from sdk.runtime import build_plugin as builder
from sdk.runtime import qemu_loader as loader
from sdk.runtime.demo import DEFAULT_QEMU, command_line
from sdk.runtime.short_mmu import ShortMMU

ROOT = Path(__file__).resolve().parents[2]
VIDEO = json.loads((ROOT / "sdk/registry/video_v24.json").read_text())
HUD = "live_hud_overlay"
LUT = "live_lut_probe"
IDENTITY = {"SCTLR": 0x800001, "TTBR0": 0x120000, "TTBR1": 0,
            "TTBCR": 0, "DACR": 1}


class PluginFixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix="mc892-arm-test-")
        cls.addClassCleanup(cls.directory.cleanup)
        cls.work = Path(cls.directory.name)
        cls.metadata = {name: builder.build(builder.HERE / "plugins" / f"{name}.c", cls.work)
                        for name in (HUD, LUT)}

    def image(self, name):
        return builder.read_image(self.work / f"{name}.mc892p")[0]


class RuntimeFormatTests(PluginFixtures):
    def test_both_build_as_deterministic_thumb_pic(self):
        with tempfile.TemporaryDirectory(prefix="mc892-rebuild-") as tmp:
            for name, caps in ((HUD, builder.CAP_HUD), (LUT, builder.CAP_LUT | builder.CAP_VIDEO)):
                with self.subTest(plugin=name):
                    source = builder.HERE / "plugins" / f"{name}.c"
                    self.assertEqual(builder.build(source, tmp), self.metadata[name])
                    image, head = builder.read_image(self.work / f"{name}.mc892p")
                    self.assertEqual(head.caps, caps)
                    self.assertEqual(head.entry_offset, builder.HEADER.size | 1)
                    self.assertEqual(head.image_size, len(image))
                    for artifact in self.metadata[name]["files"].values():
                        path = self.work / artifact["name"]
                        self.assertEqual(path.read_bytes(), (Path(tmp) / path.name).read_bytes())
                        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), artifact["sha256"])
                    elf = (self.work / f"{name}.elf").read_bytes()
                    self.assertEqual(struct.unpack_from("<HH", elf, 16), (2, 40))
                    self.assertEqual(struct.unpack_from("<I", elf, 24)[0], 1)

    def test_header_rejects_invalid_abi_thumb_lengths_and_caps(self):
        image = self.image(HUD)
        for label, offset, fmt, value in (
                ("magic", 0, "B", 0), ("ABI", 8, "H", 2), ("header size", 10, "H", 44),
                ("firmware", 12, "B", 0), ("length", 24, "I", len(image) + 16),
                ("Arm entry", 28, "I", builder.HEADER.size), ("entry in header", 28, "I", 5),
                ("entry past image", 28, "I", len(image) | 1), ("BSS", 32, "I", builder.MAX_BSS + 16),
                ("BSS alignment", 32, "I", 1), ("caps", 36, "I", 4), ("result", 40, "I", 0),
                ("result size", 44, "I", 4)):
            with self.subTest(label=label):
                altered = bytearray(image)
                struct.pack_into("<" + fmt, altered, offset, value)
                with self.assertRaises(ValueError):
                    builder.validate_image(altered)
        for malformed in (image[:20], image[:-1], image + bytes(builder.MAX_IMAGE)):
            with self.assertRaises(ValueError):
                builder.validate_image(malformed)

    def test_link_rejects_undefined_and_absolute_relocations(self):
        base = ('#include "mc892_rt_plugin.h"\nMC892_RT_PLUGIN(MC892_CAP_LUT);\n'
                'uint32_t mc892_plugin_entry(const struct mc892_rt_context *c, struct mc892_rt_result *r) '
                '{ (void)c; (void)r; return VALUE; }\n')
        cases = {"undefined": ("extern uint32_t unresolved(void);", "unresolved()", "undefined reference"),
                 "absolute": ("static uint32_t object; static uint32_t *volatile ptr = &object;",
                              "*ptr", "base-dependent bytes"),
                 "bss_limit": ("static volatile uint32_t huge[4097];", "huge[4096]", "BSS exceeds limit")}
        for name, (definitions, expression, warning) in cases.items():
            with self.subTest(name=name):
                source = self.work / f"{name}.c"
                source.write_text(definitions.replace("uint32_t", "unsigned int") + "\n" +
                                  base.replace("VALUE", expression))
                with self.assertRaisesRegex(ValueError, warning):
                    builder.build(source, self.work)

    def test_c_wrappers_use_the_registered_v240_thumb_bindings(self):
        sdk = (ROOT / "sdk/include/mc892_sdk.h").read_text()
        rows = re.findall(r'\{"([^\"]+)"[^\n]*?UINT32_C\((0x[0-9A-F]+)\), UINT32_C\((0x[0-9A-F]+)\)', sdk)
        header = (builder.HERE / "mc892_rt_plugin.h").read_text()
        indexes = [int(i) for i in re.findall(r"mc892_abi_v24\[(\d+)\]\.thumb_pointer", header)]
        self.assertEqual([rows[i][0] for i in indexes], ["AVIO_ReadLUTFile", "eglSwapBuffers"])
        for index in indexes:
            _, address, thumb = rows[index]
            self.assertEqual(int(address, 16) | 1, int(thumb, 16))


class LoaderSafetyTests(unittest.TestCase):
    def test_nand_digest_and_replacement_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fixture.img"
            path.write_bytes(b"mock NAND\0")
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                loader.NandGuard(path)
            expected = hashlib.sha256(path.read_bytes()).hexdigest()
            with patch.object(loader, "NAND_SHA256", expected):
                proof = loader.NandGuard(path)
                self.assertEqual(proof.before, proof.verify())
                replacement = path.with_suffix(".replacement")
                replacement.write_bytes(path.read_bytes())
                replacement.replace(path)
                with self.assertRaisesRegex(ValueError, "identity changed"):
                    proof.verify()

    def test_physical_write_checks_the_whole_span_before_any_packet(self):
        rsp = Mock()
        low = loader.SCRATCH
        high = low + loader.SCRATCH_BYTES
        for va, raw in ((low - 1, b"a"), (high - 1, b"ab"), (low, b"")):
            with self.assertRaises(ValueError):
                loader.physical_write(rsp, va, raw, low, high)
        rsp.ok.assert_not_called()

    def test_walk_checks_l1_sections_and_l2_permissions(self):
        address = loader.SCRATCH
        l1 = 0x120000 + (address >> 20) * 4
        l2 = 0x170000 + ((address >> 12) & 255) * 4
        words = {l1: (address & ~0xFFFFF) | 0x11C02}

        def read(physical, size):
            self.assertEqual(size, 4)
            return struct.pack("<I", words[physical])

        mmu = ShortMMU(IDENTITY, read)
        identity = lambda value: value
        section, = mmu.require_ram(address, 0x2000, identity, write=True, execute=True)
        self.assertEqual(section["checked"], [address, address + 0x2000])
        self.assertIsNone(section["l2"])
        words.update({l1: 0x170001, l2: address | 0x72, l2 + 4: address + 0x1000 | 0x73})
        page, = mmu.require_ram(address, 0x1000, identity, write=True, execute=True)
        self.assertEqual((page["l1_pa"], page["l2_pa"], page["size"]), (l1, l2, 4096))
        with self.assertRaisesRegex(ValueError, "execute-never"):
            mmu.require_ram(address, 0x1001, identity, write=True, execute=True)
        words[l1] |= 4  # coarse table PXN
        with self.assertRaisesRegex(ValueError, "execute-never"):
            mmu.require_ram(address, 4, identity, write=True, execute=True)
        words[l1] &= ~4
        with self.assertRaisesRegex(ValueError, "QMP translation disagrees"):
            mmu.require_ram(address, 4, lambda va: va + 4)
        with self.assertRaisesRegex(ValueError, "outside low MC892 DRAM"):
            mmu.require_ram(address, loader.SCRATCH_BYTES + 1, identity)

    def test_telemetry_ring_wrap_and_commit_validation(self):
        raw = bytearray(loader.RESULT_SIZE)
        count = 39
        struct.pack_into("<4I", raw, 0, loader.RESULT_STRUCT, loader.RESULT_SIZE, 0, count)
        for sequence in range(count):
            struct.pack_into("<6I", raw, 16 + (sequence % 32) * 24, sequence, 0x100, 0, 1, 2, 3)
        result = loader.decode_result(raw, 0)
        self.assertEqual(result["overwritten"], 7)
        self.assertEqual([r["sequence"] for r in result["records"]], list(range(7, 39)))
        with self.assertRaisesRegex(ValueError, "return code mismatch"):
            loader.decode_result(raw, 1)
        struct.pack_into("<I", raw, 16, 0xFFFFFFFF)
        with self.assertRaisesRegex(ValueError, "ring sequence"):
            loader.decode_result(raw, 0)


# Test-only bootstrap. CPU0 initializes a private identity table and then stays
# at a hardware breakpoint; the other three cores remain stopped throughout.
MMU_ASM = """
    .syntax unified
    .cpu cortex-a7
    .arm
    .text
    mov r0, #0x120000
    mcr p15, 0, r0, c2, c0, 0
    mov r0, #0
    mcr p15, 0, r0, c2, c0, 2
    mvn r0, #0
    mcr p15, 0, r0, c3, c0, 0
    mrc p15, 0, r0, c1, c0, 0
    orr r0, r0, #0x800000
    orr r0, r0, #1
    mcr p15, 0, r0, c1, c0, 0
    isb
    b .
"""


class IsolatedCortexA7Tests(PluginFixtures):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        qemu = Path(os.environ.get("MC892_RUNTIME_QEMU", DEFAULT_QEMU)).resolve(strict=True)
        command = command_line(qemu, paused=True)
        qmp_address, gdb_address = cls.work / "qmp.sock", cls.work / "gdb.sock"
        if os.name == "nt":
            import socket
            # Only the synthetic VM uses loopback. Keep retail runs on Unix.
            with socket.socket() as monitor, socket.socket() as debugger:
                monitor.bind(("127.0.0.1", 0))
                debugger.bind(("127.0.0.1", 0))
                qmp_address = f"tcp:127.0.0.1:{monitor.getsockname()[1]}"
                gdb_address = f"tcp:127.0.0.1:{debugger.getsockname()[1]}"
                command[command.index("-qmp") + 1] = qmp_address + ",server=on,wait=off"
                command[command.index("-gdb") + 1] = gdb_address + ",server=on,wait=off"
        log = (cls.work / "qemu.log").open("wb")
        cls.addClassCleanup(log.close)
        proc = subprocess.Popen(command, cwd=cls.work, stdin=subprocess.DEVNULL, stdout=log, stderr=log)

        def reap():
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)

        cls.addClassCleanup(reap)
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        peer = stack.enter_context(_connect(qmp_address, proc))
        cls.qmp = QMP(stack.enter_context(peer.makefile("rwb")))
        cls.rsp = RSP(stack.enter_context(_connect(gdb_address, proc)))
        cls.rsp.call("?")
        cls.rsp.register_map()
        cls.enable_fixture_mmu()

    @classmethod
    def write_words(cls, address, *words):
        loader.physical_write(cls.rsp, address, struct.pack(f"<{len(words)}I", *words), 0x4000, 0x18000000)

    @classmethod
    def enable_fixture_mmu(cls):
        subprocess.run(["arm-none-eabi-gcc", "-c", "-x", "assembler", "-o", "setup.o", "-"],
                       input=MMU_ASM, text=True, cwd=cls.work, check=True, timeout=10)
        subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", "-j", ".text", "setup.o", "setup.bin"],
                       cwd=cls.work, check=True, timeout=10)
        code = (cls.work / "setup.bin").read_bytes()
        address = 0x40000
        end = address + len(code) - 4
        with cls.rsp.physical_mode():
            cls.write_words(0x120000, *((i << 20) | 0x11C02 for i in range(384)))
            loader.physical_write(cls.rsp, address, code, 0x4000, 0x18000000)
        cls.rsp.ok("Hg1")
        registers = list(loader.CORE.unpack(bytes.fromhex(cls.rsp.call("g"))))
        registers[13:17] = [0x50000, 0x51000, address, 0x600001D3]
        cls.rsp.ok("G" + loader.CORE.pack(*registers).hex())
        cls.rsp.ok(f"Z1,{end:x},4")
        stop = cls.rsp.call("vCont;c:1")
        cls.rsp.ok(f"z1,{end:x},4")
        if not stop.startswith("T05") or cls.rsp.regs(1)[15] != end:
            raise RuntimeError("fixture Cortex-A7 MMU bootstrap did not reach its breakpoint")

    def test_hud_reads_live_fixture_draws_and_restores_stride_padded_pixels(self):
        with self.rsp.physical_mode():
            self.write_words(loader.TICK, 0x1234ABCD)
            self.write_words(0x028EFC98, 1017)
            self.write_words(0x026D21FC, 15)
            for task_id, tx_state, vendor, indexed in ((1, 0, 1, True), (42, 1, 0, True),
                                                       (294, 0, 16, True), (10, 0, 0, False)):
                va = loader.TASKS + (task_id - 1) * 324
                self.write_words(va, 0x54485244)
                self.write_words(va + 12 * 4, tx_state)
                self.write_words(va + 48 * 4, task_id)
                self.write_words(va + 59 * 4, vendor)
                if indexed:
                    self.write_words(loader.TASK_INDEX + (task_id - 1) * 4, va)
            padding = loader.FRAME + 16 * loader.STRIDE + 4 * loader.WIDTH
            self.write_words(padding, 0xCAFECAFE)
            self.write_words(loader.FRAME + 16 * loader.STRIDE + 16 * 4, 0xFF654321)
        cpu = loader.CpuWindow(self.rsp, self.qmp)
        report = loader.run_paused(cpu, self.image(HUD), self.work, capture=True, check_display=False)
        tasks, mode, overlay = report["entry"]["records"]
        self.assertEqual((tasks["tick"], tasks["live"], tasks["ready"], tasks["non_dormant"]),
                         (0x1234ABCD, 3, 2, 1))
        self.assertEqual((mode["state"], mode["flags"], mode["slot_count"]), (1017, 15, 294))
        self.assertEqual((overlay["active"], overlay["pixels"]), (1, 16880))
        self.assertEqual(report["frame"]["changed_pixels"], overlay["pixels"])
        self.assertEqual(report["frame"]["before_sha256"], report["frame"]["restored_sha256"])
        self.assertEqual(report["toggle"]["records"][-1]["active"], 0)
        self.assertEqual(report["restore"]["core_registers_restored"], [0, 1, 2, 3])
        self.assertEqual(report["entry"]["data_aborts"], 0)
        self.assertEqual(report["entry"]["return_pc"], loader.RETURN)
        self.assertTrue(report["entry"]["entry_cpsr"] & 32)
        data = (self.work / "after.png").read_bytes()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack_from(">II", data, 16), (loader.WIDTH, loader.HEIGHT))
        with self.rsp.physical_mode():
            self.assertEqual(self.rsp.memory(padding, 4), struct.pack("<I", 0xCAFECAFE))

    def test_lut_checks_all_live_fixture_rows_and_preserves_cpu_and_ram(self):
        base, dispatch = 0x130000, 0x4A47CC
        slots = (0x07001000, 0x07002000, 0x07003000, 0x07004000)
        with self.rsp.physical_mode():
            self.write_words(0x026CE0FC, *slots)
            loader.physical_write(self.rsp, 0x0056C58E, b"\x2d\xe9\xf0\x4f", 0x4000, 0x18000000)
            for row in VIDEO["all_i_qids"]:
                qid, fmt = row["qid"], row["format"]
                ui = 0x026B0000 + base + row["ui"]["offset"] - 0xDB50C4
                self.write_words(base + dispatch + 4 * qid, row["case_offset"] - dispatch)
                self.write_words(ui, qid, 0, 0, 0, 0, 400)
                self.write_words(base + fmt["offset"], fmt["id"], 0, 0, 0, 1, 2, 400000000,
                                 1, 0, 0, 0, *fmt["encoder_selectors"])
            for row in VIDEO["encoder_rows"]:
                self.write_words(base + row["profile"]["offset"], 0, 0, 0, 0, 2, 0, 400000000)
        cpu = loader.CpuWindow(self.rsp, self.qmp)
        report = loader.run_paused(cpu, self.image(LUT), self.work)
        parser, slot_table, _, *rows, totals = report["entry"]["records"]
        self.assertEqual((parser["thumb_pointer"], parser["matches"]), (0x0056C58F, 1))
        self.assertEqual(tuple(slot_table[f"slot{i}"] for i in range(4)), slots)
        expected = [(row["qid"], row["format"]["id"], 400000000, 31) for row in VIDEO["all_i_qids"]]
        self.assertEqual([(r["qid"], r["format_id"], r["bitrate_bps"], r["checks"]) for r in rows], expected)
        self.assertEqual((totals["matched"], totals["total"]), (18, 18))
        self.assertEqual(report["restore"]["scratch_sha256_after"], report["mmu"]["scratch_sha256_before"])
        self.assertTrue(report["restore"]["cpu0_fault_registers_unchanged"])
        self.assertEqual(cpu.core(0), cpu.before[0])

    def test_nonzero_scratch_is_rejected_before_execution(self):
        with self.rsp.physical_mode():
            self.write_words(loader.SCRATCH + 0x10000, 1)
        try:
            cpu = loader.CpuWindow(self.rsp, self.qmp)
            with self.assertRaisesRegex(ValueError, "candidate scratch is in use"):
                loader.run_paused(cpu, self.image(LUT), self.work)
            self.assertEqual(cpu.core(0), cpu.before[0])
        finally:
            with self.rsp.physical_mode():
                self.write_words(loader.SCRATCH + 0x10000, 0)

    def test_plugin_data_abort_keeps_vm_paused_and_restores_visible_registers(self):
        source = self.work / "abort.c"
        source.write_text(
            '#include "mc892_rt_plugin.h"\nMC892_RT_PLUGIN(MC892_CAP_LUT);\n'
            'uint32_t mc892_plugin_entry(const struct mc892_rt_context *c, struct mc892_rt_result *r)\n'
            '{ (void)c; (void)r; return mc892_rt_read_word(0x18000000u); }\n')
        builder.build(source, self.work)
        cpu = loader.CpuWindow(self.rsp, self.qmp)
        with self.assertRaisesRegex(RuntimeError, "data_abort vector"):
            loader.run_paused(cpu, self.image("abort"), self.work)
        self.assertTrue(cpu.unsafe)
        self.assertFalse(self.qmp.command("query-status")["running"])
        self.assertEqual(cpu.core(0), cpu.before[0])
        with self.rsp.physical_mode():
            ram = GuestRAM(self.rsp, self.qmp)
            self.assertEqual(ram.physical(loader.SCRATCH, loader.SCRATCH_BYTES), bytes(loader.SCRATCH_BYTES))


if __name__ == "__main__":
    unittest.main()
