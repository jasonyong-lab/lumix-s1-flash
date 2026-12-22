import json
from pathlib import Path
import struct
import subprocess
import sys
import unittest

import inspect_container
import s1_mode_apu_re as re_mode
from s1_re_index import Disassembler, Image
from s1_updater_map import DEFAULT_KEY_FILE, MEMBER_SHA, default_firmware


ROOT = Path(__file__).resolve().parents[2]
STATUS = {"DISASM_VERIFIED", "OFFLINE_VERIFIED", "UNKNOWN", "NOT_RUN"}


def cli(*args):
    return subprocess.run([sys.executable, "-B", str(ROOT / "research/probes/s1_mode_apu_re.py"), *args], cwd=ROOT,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=60)


class Firmware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = re_mode.analyze()
        cls.sections = cls.report["sections"]

    def test_all_components_verified(self):
        identity = self.report["firmware"]
        self.assertEqual(identity["sha256"], MEMBER_SHA)
        self.assertEqual(identity["status"], "OFFLINE_VERIFIED")
        self.assertEqual(set(identity["segments_verified"]),
                         {*re_mode.HOSTS, "apu0_code_i", "apu0_data_i"})
        self.assertEqual(tuple(self.sections), ("mode", "tasks", "apu", "dispatch"))

    def test_mode_writer_census_including_other_bytes(self):
        mode = self.sections["mode"]
        self.assertEqual(mode["initial_copy"], {
            "source": 0xDD72C0, "destination": 0x026D21FC, "size": 4,
            "value": 0, "routine": 0x1300C4, "status": "DISASM_VERIFIED",
        })
        expected = {0x4BC1DE: 0, 0x4BC356: 1, 0x4BC6FA: 1, 0x4BC8B6: 0, 0x4BCBD4: 2,
                    0x4BCBE8: 2, 0x4BCC00: 2, 0x4BCD7C: 2, 0x4BCD7E: 3, 0x4BD23C: 1, 0x4BD246: 0}
        self.assertEqual({row["pc"]: row["offset"] for row in mode["byte_writers"]}, expected)
        self.assertEqual(set(mode["census"]["program"]["stores"]),
                         {(pc, 0x026D21FC + offset, 1) for pc, offset in expected.items()})
        self.assertEqual(mode["additional_candidates"], {})
        self.assertTrue(all(not mode["census"][name]["stores"] for name in re_mode.HOSTS[1:]))

    def test_mode_guard_paths_and_exit_states(self):
        mode = self.sections["mode"]
        self.assertEqual((mode["state_address"], mode["mode"], mode["required_low_byte"]), (0x028EFC98, 1017, 15))
        self.assertEqual((mode["entry_pc"], mode["accepted_pc"]), (0x4BC7DA, 0x4BC7E0))
        self.assertEqual([(row["bit"], row["mask"], row["writer"]) for row in mode["bits"]],
                         [(0, 1, 0x4BD246), (1, 2, 0x4BD246), (2, 4, 0x4BC1DE), (3, 8, 0x4BC1DE)])
        self.assertIn(0x4906BE, mode["bits"][0]["path"])
        self.assertIn(0x2BD432, mode["bits"][1]["path"])
        latch = mode["bit0_ui_latch"]
        self.assertEqual((latch["set_two_pcs"], latch["message"]), ([0x584102, 0x584DE8], 0x0F0000))
        self.assertEqual((latch["request_queue"], latch["request_type"], latch["handler_task"],
                          latch["ack_queue"], latch["ack_type"], latch["ack_pc"]), (255, 0x124, 240, 274, 0xF0, 0xF616D4))
        audio = mode["bit1_audio_ack"]
        self.assertEqual((audio["request_queue"], audio["handler_task"], audio["ack_queue"], audio["ack_publisher"]),
                         (115, 59, 274, 0x530114))
        self.assertEqual(audio["ack_arms"], [0x369E92, 0x369EB6, 0x33B85C])
        self.assertEqual({row["state"] for row in mode["exit_states"]},
                         {0x3FF, 0x416, 0x425, 0x42C, 0x436, 0x454})
        self.assertEqual(mode["commit"]["calls"], [0x4BBCF2, 0x490596])
        self.assertEqual(mode["other_entry"]["requires"], 0x0D)

    def test_task_guard_and_real_activation_descriptors(self):
        tasks = self.sections["tasks"]
        self.assertEqual((tasks["entry"], tasks["phase_address"], tasks["activation_branch"]),
                         (0x564C7C, 0x026D1C18, 0x564CC2))
        self.assertEqual(tasks["side_effects"]["activation"], 0xF67EBE)
        self.assertEqual([(row["task_id"], row["pc"], row["entry"]) for row in tasks["task_activations"]],
                         [(237, 0xF67EFE, 0xF689E2), (238, 0xF67F06, 0xF68840), (239, 0xF67F0E, 0xF6F286)])
        self.assertEqual({row["pc"] for row in tasks["callers"]}, {
            0x3F5892, 0x3F59A8, 0x3F5A3C, 0x3F6790, 0x564FF6, 0x565074, 0x56512C,
            0x5FAE50, 0x5FAF0E, 0x60BD40, 0x60BDFA,
        })
        self.assertEqual(len(tasks["kind5_upstream"]), 12)
        self.assertEqual(tasks["kind5_message"]["id"], 0x0F020058)
        self.assertEqual(tasks["kind5_message"]["pending_writer"], 0x3F84E0)
        self.assertEqual(tasks["kind1_path"]["arms"],
                         [[0x685CE2, 0x564F78, 0x564FF6], [0x685D0E, 0x565004, 0x565074]])
        self.assertEqual((tasks["replay"]["queue"], tasks["replay"]["consumer_task"], tasks["replay"]["message"]),
                         (274, 292, 0x124420))

    def test_apu_boot_publisher_and_all_17_ids(self):
        apu = self.sections["apu"]
        self.assertEqual((apu["boot_task"], apu["boot_entry"], apu["publish_entry"]), (59, 0x5B1976, 0x4C4E38))
        self.assertEqual(apu["direct_publish_edges"], {"BL": 117, "B.w": 4})
        self.assertEqual([row["id"] for row in apu["commands"]], [
            0x8F, 0x2D, 0xB4, 0xB5, 0x81, 0x82, 0x88, 0x85, 0x86, 0x87, 0xF1, 0x36, 0xAB, 0xA2, 0x22, 0xB2, 0xB3,
        ])
        self.assertEqual(apu["ring"]["arm_stores"], [0x4C4E6E, 0x4C4E7A, 0x4C4E84, 0x4C4E8E, 0x4C4EA2])
        self.assertEqual((apu["ring"]["base"], apu["ring"]["prod"], apu["ring"]["cons"]),
                         (0x7B005BB8, 0x7B005DB8, 0x7B005FC4))

    def test_apu_mailbox_writer_ownership_and_host_flag(self):
        apu = self.sections["apu"]
        self.assertEqual({row["address"]: (row["bytes"], row["apu_writers"]) for row in apu["mailboxes"]}, {
            0x7B000420: (4, [0x405F, 0x3EDA, 0x424F]), 0x7B000430: (4, [0x053F, 0x3EC8]),
            0x7B0090CA: (2, [0x3EF6]),
        })
        self.assertTrue(all(row["arm_writer"] == "UNKNOWN" for row in apu["mailboxes"]))
        stores = [record for row in apu["arm_store_census"].values() for record in row["stores"]]
        self.assertEqual(stores, [(0x4C67C6, 0x7B005BAC, 4)])
        flag = apu["host_flag"]
        self.assertEqual((flag["address"], flag["pc"], flag["irq_write_zero"], flag["irq_write_one"]),
                         (0x7B005BAC, 0x4C67C6, 0x299F94, 0x29A0F0))

    def test_real_apu_callback_both_predicates(self):
        wake = self.sections["apu"]["apu_wake"]
        self.assertEqual(wake["slot3"]["callback"], 0x0527)
        self.assertEqual(wake["slot3"]["irq_source"], "UNKNOWN")
        zero, one = wake["fixtures"]
        self.assertEqual((zero["after_callback"], zero["pc"], zero["timer_reads"]), (0, 0x3EB3, []))
        self.assertEqual(one["callback_writes_0218"], [{"pc": 0x053F, "value": 1}])
        self.assertEqual((one["after_callback"], one["after_main"], one["pc"], one["timer_reads"]),
                         (1, 0, 0x4213, [0x7F020024]))

    def test_apu_original_mmio_pointer_and_flag_only_control(self):
        apu = self.sections["apu"]
        wake = apu["apu_wake"]
        self.assertEqual({row["word"]: row["address"] for row in apu["audio_object_fields"]},
                         {0x028C: 0x7F085004, 0x0290: 0x7F042000, 0x0292: 0x7F081C04})
        self.assertEqual(wake["real_pointer_fixture"], {"pc": 0x0531, "address": 0x7F085004, "bytes": 4,
                                                       "value": 0x3000, "stop": "DATA_OOB", "status": "OFFLINE_VERIFIED"})
        self.assertEqual(wake["flag_only_fixture"], {"pc": 0x3EB3, "retired": 12, "prod": 17, "cons": 0,
                                                  "status": "OFFLINE_VERIFIED"})

    def test_apu_dispatch_paths_from_stock_code(self):
        dispatch = self.sections["dispatch"]
        self.assertEqual((dispatch["entry"], dispatch["consumer"]["entry"]), (0x3196, 0x12ED))
        self.assertEqual(dispatch["consumer"]["args_read_pcs"], [0x130F, 0x1316, 0x131E, 0x1322])
        self.assertEqual([(row["compare_pc"], row["id"], row["target"]) for row in dispatch["first_dispatch"]],
                         [(0x2F19, 0x00B1, 0x2F1F), (0x2F19, 0x00B1, 0x2F39)])
        self.assertEqual(dispatch["cached_command"]["command_words"], list(range(0x0562, 0x0566)))
        self.assertEqual(dispatch["bank"]["id_to_record_mapping"], "UNKNOWN")
        self.assertEqual(len(dispatch["fixtures"]), 18)
        self.assertEqual({(row["entry"], row["first_unknown"]) for row in dispatch["fixtures"]},
                         {(0x2F1F, 0x2F23), (0x2F39, 0x2F44)})
        self.assertEqual(dispatch["frame_layout"], {"base_register": "R7", "unit": "word", "id": -1,
                                                    "arg0": -4, "arg1": -3, "arg2": -2,
                                                    "status": "OFFLINE_VERIFIED"})
        self.assertTrue(all(row["cons_after"] == 0 and row["source_address"] == 0x7B000AC4
                            for row in dispatch["cached_fixtures"]))
        self.assertEqual((dispatch["wrap_fixture"]["source_address"], dispatch["wrap_fixture"]["cons_after"]),
                         (0x7B005DB0, 64))
        missing = {row["pc"]: row for row in dispatch["instruction_census"]["unknown_forms"]}
        self.assertEqual((missing[0x2F23]["head"], missing[0x2F23]["selector"]), ("CC26", "4107"))
        self.assertEqual((missing[0x2F44]["head"], missing[0x2F44]["selector"]), ("CC26", "8088"))
        self.assertEqual(set(row["status"] for row in missing.values()), {"UNKNOWN"})

    def test_runtime_and_remaining_unknowns_are_explicit(self):
        for section in self.sections.values():
            self.assertIn(section["status"], STATUS)
            self.assertEqual(section["runtime"], "NOT_RUN")
        self.assertEqual(self.sections["apu"]["history"]["cons"], 0)
        self.assertEqual(self.sections["apu"]["history"]["prod"], 17)
        self.assertEqual(self.sections["tasks"]["unresolved"]["status"], "UNKNOWN")


class Offline(unittest.TestCase):
    def test_mask_order_and_exact_equality(self):
        update = re_mode.apply_mode_write
        state = update(0xABCD0000, 0, "store", 0x0C)
        self.assertFalse(re_mode.mode_gate_ready(state))
        state = update(state, 0, "or", 0x02)
        self.assertFalse(re_mode.mode_gate_ready(state))
        state = update(state, 0, "or", 0x01)
        self.assertTrue(re_mode.mode_gate_ready(state))
        self.assertEqual(state, 0xABCD000F)
        self.assertTrue(re_mode.mode_gate_ready(update(state, 1, "store", 0xFF)))
        self.assertFalse(re_mode.mode_gate_ready(update(state, 0, "or", 0x10)))
        self.assertFalse(re_mode.mode_gate_ready(update(state, 0, "store", 0xFF)))
        self.assertEqual(update(0xABCD0003, 0, "store", 0x0C), 0xABCD000C)

    def test_ring_geometry_and_unsigned_wrap(self):
        self.assertEqual(re_mode.ring_slot(0), 0x7B005BB8)
        self.assertEqual(re_mode.ring_slot(63), 0x7B005DB0)
        self.assertEqual(re_mode.ring_slot(64), re_mode.ring_slot(0))
        self.assertEqual(re_mode.ring_slot(0xFFFFFFFF), re_mode.ring_slot(63))
        self.assertTrue(re_mode.ring_full(63, 64))
        self.assertTrue(re_mode.ring_full(0xFFFFFFFF, 0))
        self.assertFalse(re_mode.ring_full(64, 64))
        self.assertFalse(re_mode.ring_full(62, 0))
        self.assertEqual(re_mode.RING_RECORD.unpack(re_mode.RING_RECORD.pack(0x8F, 1, 0xF123, 0)),
                         (0x8F, 1, 0xF123, 0))

    def test_fixed_base_census_follows_register_copy(self):
        # ldr r0,[pc,#4] ; mov r2,r0 ; strb r1,[r2,#1] ; bx lr ; literal
        data = struct.pack("<4HI", 0x4801, 0x4602, 0x7051, 0x4770, re_mode.GATE)
        with Disassembler() as dis:
            image = Image("program", 0x1000, data, "")
            arm = re_mode.ArmAudit(dis, {"program": image})
            report = re_mode.store_census(arm, [(re_mode.GATE, re_mode.GATE + 4)])
        self.assertEqual(report["program"]["stores"], [(0x1004, re_mode.GATE + 1, 1)])

    def test_cli_json_section_and_secret_filter(self):
        result = cli("--section", "dispatch", "--json", "--firmware", str(default_firmware()))
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stderr, b"")
        report = json.loads(result.stdout)
        self.assertEqual(list(report["sections"]), ["dispatch"])
        self.assertEqual(report["sections"]["dispatch"]["status"], "DISASM_VERIFIED")
        key = inspect_container.read_key(DEFAULT_KEY_FILE)
        self.assertFalse(key in result.stdout or key.hex().encode() in result.stdout.lower(),
                         "secret bytes or hex appeared in JSON")
        self.assertFalse(str(DEFAULT_KEY_FILE).encode() in result.stdout, "local key path appeared in JSON")

    def test_cli_text_section_and_sanitized_failure(self):
        result = cli("--section", "tasks")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn(b"[tasks] DISASM_VERIFIED", result.stdout)
        self.assertIn(b"uiTSK239", result.stdout)
        self.assertNotIn(b"[apu]", result.stdout)
        failure = cli("--section", "dispatch", "--key-file", "/dev/null", "--json")
        self.assertNotEqual(failure.returncode, 0)
        self.assertEqual(failure.stdout, b"")
        self.assertNotIn(b"/dev/null", failure.stderr)
        self.assertNotIn(b"Traceback", failure.stderr)


if __name__ == "__main__":
    unittest.main()
