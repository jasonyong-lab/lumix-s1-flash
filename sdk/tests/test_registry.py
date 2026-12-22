import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from zipfile import ZipFile

from sdk.host.manifest import load_manifest, plugin_source
from sdk.registry.verify import (DATA, MEMBER_SHA256, REGISTRIES, ROOT, SDK_TABLES, check_firmware,
                                 load_pinned, sdk_table, verify)

REAL_FIRMWARE = Path("/home/user/github-project/lumix/s1/lumix-s1/firmware/S1___V24.zip")
SYNTAX = """
#include <stddef.h>
#include "mc892_sdk.h"

_Static_assert(sizeof(struct mc892_task_config_le32) == 24, "six LE32 fields");
_Static_assert(offsetof(struct mc892_task_config_le32, stack_base) == 20, "guest stack base");
_Static_assert(offsetof(struct mc892_plugin_descriptor, init) == 16, "descriptor prefix");
_Static_assert(sizeof(struct mc892_plugin_descriptor) == 16 + 4 * sizeof(void *), "descriptor bytes");
_Static_assert(MC892_PLUGIN_ABI_MAJOR == 1 && MC892_PLUGIN_ABI_MINOR == 0, "ABI version");
_Static_assert(MC892_TICK_VA == 0x026E9E58u && MC892_TCB_BASE == 0x02A48400u, "observer layout");
_Static_assert(MC892_TCB_COUNT == 294 && MC892_TCB_STRIDE == 324, "observer task layout");
_Static_assert(MC892_LANGUAGE_COUNT == 29 && MC892_LANGUAGE_MAX_ID == 12357, "language bounds");
_Static_assert(MC892_LUT_RGB_UPPER_CLAMP == 4032, "LUT clamp");
_Static_assert(sizeof(mc892_abi_v24) / sizeof(mc892_abi_v24[0]) == 83, "native ABI entries");
_Static_assert(sizeof(mc892_ptp_v24) / sizeof(mc892_ptp_v24[0]) == 8, "PTP references");

int32_t replay_tick(void *state, const struct mc892_snapshot *snapshot) {
    (void)state;
    if (!snapshot || !snapshot->tasks || snapshot->task_count == 0) return -1;
    return (int32_t)snapshot->tasks[0].id;
}
"""


class RegistryTests(unittest.TestCase):
    def test_both_registries_and_c_tables(self):
        result = verify()
        self.assertEqual(result["member_sha256"], MEMBER_SHA256)
        self.assertEqual(result["registries"], REGISTRIES)
        self.assertEqual((result["symbols"], result["graphics"], result["partitions"],
                          result["rtos_components"]), (83, 43, 53, 12))

    def test_required_addresses_and_abi_status(self):
        symbols = {s["name"]: s for s in sdk_table("abi_v24.json")["symbols"]}
        expected = {
            "cre_tsk": 0x21F5B0, "sta_tsk": 0x299C80, "act_tsk": 0x54F34A, "dly_tsk": 0x4CBAB4,
            "tslp_tsk": 0x5D12B0, "wup_tsk": 0x537D8C, "byte_pool_alloc": 0x32FDDA,
            "byte_pool_free": 0x32FDF8, "byte_pool_init": 0x68E3E8, "domain3_alloc": 0x3B51CC,
            "domain3_free": 0x3B51E4, "vgDrawPathDataDMP": 0x42CDA8, "fdl_context_submit": 0xF6988E,
            "fdl_text_submit": 0xF7F34E, "language_string_pointer": 0x1032B40, "language_code_unit": 0x1032B0E,
            "fs_open": 0x48EEA4, "fs_close": 0x48EF3C, "fs_read": 0x48EF84, "fs_write": 0x48F000,
            "fs_seek": 0x48F086, "fs_mkdir": 0x48F334, "AUDIO_PlaySound": 0x2C849E,
            "AVIO_ReadLUTFile": 0x56C58E, "AVIO_ViewAssistSet": 0x56C8D8,
            "dcache_clean_invalidate_range": 0x26CC50, "domain_2_to_3": 0x387472,
            "domain_3_to_2": 0x38747A, "domain_1_to_3": 0x38749A, "domain_3_to_1": 0x387492,
        }
        for name, addr in expected.items():
            with self.subTest(name=name):
                self.assertEqual((symbols[name]["va"], symbols[name]["thumb_pointer"]), (addr, addr | 1))
        self.assertEqual(symbols["eglQueryFrameDMP"]["signature"], "UNKNOWN")
        self.assertIn("f32 scale", symbols["vgDrawPathDataDMP"]["signature"])

    def test_ptp_9804_is_default_and_absent_from_advertised_codes(self):
        ptp = sdk_table("ptp_v24.json")
        d = ptp["default_9804"]
        self.assertEqual(d["opcode"] - d["compare_base"], 0x100)
        self.assertEqual(d["compared_deltas"], [0xFE, 0xFF, 0x101])
        self.assertEqual((d["case_offset"], d["response"]), (0x76D9A, 0x2005))
        self.assertEqual({row["opcode"] for row in ptp["operations"]},
                         {0x9102, 0x9103, 0x9104, 0x9801, 0x9802, 0x9803, 0x9805})

    def test_registry_tampering_fails_before_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "registry"
            path.mkdir()
            for name in REGISTRIES:
                source = ROOT / "registry" / name
                (path / name).write_bytes(source.read_bytes() + (b" " if name == "mc892_v24.json" else b""))
            with self.assertRaisesRegex(ValueError, "fingerprint mismatch"):
                verify(Path(tmp))

    def test_pinned_sdk_tables(self):
        for name, digest in SDK_TABLES.items():
            with self.subTest(name=name):
                self.assertIsInstance(load_pinned(DATA / name, digest), dict)
                with self.assertRaisesRegex(ValueError, "fingerprint mismatch"):
                    load_pinned(DATA / name, "0" * 64)

    def test_plugin_source_digests(self):
        for name, row in load_manifest().items():
            with self.subTest(name=name):
                self.assertTrue(plugin_source(name, row))
                with self.assertRaisesRegex(ValueError, "fingerprint mismatch"):
                    plugin_source(name, dict(row, source_sha256="0" * 64))

    def test_firmware_bytes_when_supplied(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Valid MC892 coordinates, deliberately short member.
            data = bytearray(64)
            data[12:17] = b"MC892"
            data[28:30] = b"\x40\x02"
            member = Path(tmp) / "wrong.bin"
            member.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "firmware fingerprint"):
                check_firmware(member)
            archive = Path(tmp) / "wrong.zip"
            with ZipFile(archive, "w") as output:
                output.writestr("S1___V24.bin", data)
            with self.assertRaisesRegex(ValueError, "firmware archive member"):
                check_firmware(archive)
        if REAL_FIRMWARE.is_file():
            check_firmware(REAL_FIRMWARE)

    def assert_syntax(self, compiler, *flags):
        result = subprocess.run(
            [compiler, *flags, "-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic",
             "-ffreestanding", "-fsyntax-only", "-x", "c", "-I", str(ROOT / "sdk/include"), "-"],
            input=SYNTAX, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_host_gcc(self):
        self.assert_syntax("gcc")

    def test_arm_thumb_gcc(self):
        self.assert_syntax("arm-none-eabi-gcc", "-mcpu=cortex-a7", "-mthumb", "-mfloat-abi=soft")
