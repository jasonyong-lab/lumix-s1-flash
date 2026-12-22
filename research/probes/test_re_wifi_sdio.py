"""Retail MC892 V2.40 Wi-Fi analysis tests using only in-memory images."""

import contextlib
from io import StringIO
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import unittest
from unittest.mock import Mock

import s1_linux_hw_contract as hw
import s1_rootfs_inspector as stock
import s1_wifi_sdio_re as wifi


class RetailContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.firmware = Path(os.environ.get("S1_FIRMWARE", stock.default_firmware()))
        cls.key_file = Path(os.environ.get("S1_KEY_FILE", hw.KEY_PATH))
        cls.parts = hw.read_parts(cls.firmware, cls.key_file)
        cls.report = wifi.summarize(cls.parts)
        cls.fs1 = stock.SquashFS(cls.parts["rootfs1"])
        cls.fs2 = stock.SquashFS(cls.parts["rootfs2"])

    def test_partition_and_kernel_extraction(self):
        self.assertEqual(self.report["evidence"], "OFFLINE_VERIFIED")
        self.assertEqual(set(self.report["verified_segments"]),
                         {"dtb", "zimage", "rootfs1", "rootfs2", "program", "postboot1", "postboot5"})
        self.assertEqual(self.report["kernel"]["linux"], "3.18.18")
        self.assertEqual(self.report["kernel"]["kallsyms"]["count"], 31120)

    def test_dtb_register_ranges_and_irq_numbering(self):
        self.assertEqual([(x["status"], x["reg"][0]["base"], x["reg"][0]["bytes"],
                           [y["intid"] for y in x["interrupts"]]) for x in self.report["sdio_nodes"]],
                         [("disabled", 0x7c300000, 0x2000, [87, 88]),
                          ("disabled", 0x7c302000, 0x2000, [89, 90]),
                          ("okay", 0x7c304000, 0x2000, [91, 92])])
        node = self.report["host"]["active_node"]
        self.assertEqual([irq["qemu_gpio_index"] for irq in node["interrupts"]], [59, 60])
        self.assertEqual({irq["sense"] for irq in node["interrupts"]}, {"level_high"})
        self.assertEqual(node["max_frequency"], 49500000)

    def test_reject_damaged_fdt(self):
        parts = dict(self.parts, dtb=b"BAD!" + self.parts["dtb"][4:])
        with self.assertRaisesRegex(stock.FormatError, "FDT header"):
            wifi.summarize(parts)

    def test_arm_module_identity_and_relocated_probe(self):
        modules = self.report["modules"]
        self.assertEqual(set(modules), set(wifi.MODULE_NAMES))
        self.assertEqual(modules["wlan_gen3"]["path"],
                         "/lib/modules/3.18.18/extra/wlan/gen3/wlan_gen3.ko")
        for module in modules.values():
            with self.subTest(path=module["path"]):
                elf = self.fs2.read_file(module["path"])
                self.assertEqual(elf[:4], b"\x7fELF")
                self.assertEqual(stock.upd.sha256(elf), module["sha256"])
        self.assertFalse(any(path.endswith("/wlan_mt6630.ko")
                             for fs in (self.fs1, self.fs2) for path in fs.entries))
        probe = self.report["mt6630"]["probe_calls"]
        self.assertEqual((probe["mtk_wcn_hif_sdio_client_reg"], probe["wlanAdapterStart"],
                          probe["register_netdev"]), (0x4d050, 0x33ad4, 0x33d94))

    def test_reject_damaged_arm_module(self):
        path = self.report["modules"]["pvc_sdio"]["path"]
        module = hw.ArmModule("pvc_sdio", self.fs2.read_file(path))
        offset = module.sections[".text"]["offset"] + 0x62c
        altered = bytearray(module.data)
        altered[offset] ^= 1
        changed = hw.ArmModule("pvc_sdio", bytes(altered))
        with self.assertRaisesRegex(stock.FormatError, "command_response_and_pio"):
            hw.sd_controller_contract({"sdio": self.report["sdio_nodes"]}, changed)

    def test_host_contract_cmd52_cmd53_and_dma(self):
        host = self.report["host"]
        self.assertEqual((host["active_channel"], host["request_region_bytes"], host["ioremap_bytes"]),
                         (0, 0x400, 0x1000))
        self.assertEqual([host["commands"][name]["opcode"] for name in ("cmd5", "cmd52", "cmd53")],
                         [5, 52, 53])
        self.assertEqual(host["commands"]["cmd52"]["read_after_write_bit"], 27)
        self.assertEqual(host["commands"]["cmd53"]["address_bits"], [25, 9])
        self.assertEqual(host["commands"]["cmd53"]["zero_byte_count"], 512)
        dma = host["dma"]
        self.assertEqual((dma["address_register"], dma["config_to_card"], dma["config_from_card"]),
                         (0x880, 0x31, 0x10031))
        self.assertEqual((dma["kick_register"], dma["completion_ok_register"],
                          dma["completion_error_register"]), (0x828, 0x840, 0x850))
        self.assertEqual((dma["write_done_mask"], dma["read_done_mask"]), (0x10000, 0x20000))
        self.assertEqual(host["request"]["status_ack"], "write_zero_to_clear")

    def test_clock_and_cis_expectations(self):
        host = self.report["host"]
        self.assertEqual(host["clock_power"]["gate_mask"], 0x100)
        self.assertEqual(host["clock_power"]["dt_dependency_properties"], [])
        self.assertEqual(host["clock_power"]["platform_power_gpio"]["evidence"], "UNKNOWN")
        self.assertFalse(host["card_detect"]["get_cd_callback"])
        self.assertEqual(host["cccr"]["block_size_le16_offset"], 0x10)
        cis = host["cis"]
        self.assertEqual([x[0] for x in cis["tuples"]], [0x15, 0x20, 0x21, 0x22])
        self.assertEqual((cis["manfid"]["vendor"], cis["manfid"]["device"]), (0x037a, 0x6630))
        self.assertEqual((cis["client_block_size_bytes"], cis["function_max_block_size_offset"]), (512, 12))
        self.assertEqual(cis["physical_cis"]["evidence"], "UNKNOWN")

    def test_mt6630_bootrom_firmware_and_mailbox(self):
        mt = self.report["mt6630"]
        self.assertEqual((mt["wlan"]["function"], mt["stp"]["function"]), (1, 2))
        self.assertEqual(mt["wlan"]["crc32"], 0x5ea36a18)
        self.assertEqual([(p["target"], p["bytes"], p["chunks"]) for p in mt["wlan"]["sections"]],
                         [(0x91400, 218112, 107), (0x209c000, 19264, 10)])
        self.assertEqual([x["fragments"] for x in mt["wmt_patch"]["files"].values()], [37, 64])
        self.assertEqual(mt["wlan"]["config_ack"]["seq_offset"], 5)
        self.assertEqual(mt["wlan"]["ready"]["mask"], 1 << 21)
        self.assertEqual({k: mt["registers"][k]["offset"] for k in
                          ("WCIR", "WHLPCR", "WHCR", "WHISR", "WHIER", "WRPLR", "WTDR1", "WRDR0", "WRDR1")},
                         dict(WCIR=0, WHLPCR=4, WHCR=12, WHISR=16, WHIER=20, WRPLR=144,
                              WTDR1=52, WRDR0=80, WRDR1=84))
        self.assertIsNone(mt["registers"]["WSDIOCSR"]["retail_access"])
        self.assertEqual(mt["registers"]["D2HRM1R"]["offset"], 0x7c)
        self.assertEqual(mt["post_ready"]["capability_query"]["command"], 0x80)

    def test_firmware_symlinks_and_runtime_nvram(self):
        files = self.report["mt6630"]["files"]
        self.assertEqual(files["wifi.cfg"]["bytes"], 0)
        self.assertEqual(files["WIFI_org"]["bytes"], 514)
        self.assertEqual(files["WIFI_RAM_CODE_MT6630"]["bytes"], 237424)
        self.assertEqual(files["WIFI"]["target"], "/tmp/mediatek/WIFI")
        self.assertEqual(files["WIFI"]["runtime_contents"], "NOT_RUN")
        self.assertEqual(self.report["ipc"]["linux"]["startup"]["mt6630_nvram_copy_anchor"], 0x412520b8)

    def test_rtos_original_request_and_copy_backed_callbacks(self):
        rtos = self.report["ipc"]["rtos"]
        self.assertEqual(rtos["entry"]["activation_message"], 0x100002d)
        self.assertEqual(rtos["entry"]["program_activation_api_va"], 0x37f984)
        self.assertEqual(rtos["entry"]["selection_command"], 0xa003)
        event = rtos["event"]
        self.assertEqual(tuple(event[k] for k in ("bytes", "command", "control", "subtype")),
                         (488, 0x39, 0, 0xa))
        self.assertEqual(tuple(event[k] for k in ("command_offset", "control_offset", "request_id_offset",
                                                  "result_offset", "subtype_offset")), (0, 4, 8, 12, 16))
        self.assertEqual(rtos["callbacks"]["thumb_pointers"],
                         dict(send=0x6b48cb, allocate=0x6b4905, copy=0x6b493f))
        self.assertTrue(any(x.get("target") == 0x299daa for x in rtos["transport_anchors"]))

    def test_reject_changed_rtos_veneer(self):
        parts = dict(self.parts)
        veneer = bytearray(parts["postboot1"])
        veneer[0xffb154 - 0xf50000] ^= 1
        parts["postboot1"] = bytes(veneer)
        with wifi.Disassembler() as decoder, self.assertRaisesRegex(stock.FormatError, "postboot1: b anchor"):
            wifi.rtos_ptpip(decoder, parts)

    def test_nwa_psm_subscription_and_fork_predicate(self):
        linux = self.report["ipc"]["linux"]
        icc1 = linux["icc1"]
        self.assertEqual((icc1["node"], icc1["icsm_node"], icc1["notification_bytes"], icc1["event_bytes"]),
                         ("/dev/icc1", "/dev/icsm", 20, 488))
        self.assertEqual(icc1["transfer"], dict(source_cpu=2, destination_cpu=3, frame_tag=0xc001, pool=0))
        self.assertEqual(icc1["notification_fields"], dict(pool_u16=0, physical_address_u32=4, length_u32=8))
        socket = linux["nwa_socket"]
        self.assertEqual((socket["filter_bytes"], socket["psm_filter_id"], socket["group_index"]), (21, 1, 0))
        self.assertIn(0, socket["psm_enabled_groups"])
        launch = linux["psm_launch"]
        self.assertEqual((launch["initial_pid"], launch["reply_control"], launch["child_fork_result"]), (-1, 1, 0))
        calls = {a["address"]: a.get("callee") for a in launch["anchors"]}
        self.assertEqual((calls[0x3b148], calls[0x3b1b8]), ("fork", "execl"))
        self.assertEqual(launch["path"], "/usr/pvc/bin/ptpip")
        self.assertIn("psm", linux["startup"]["daemons"])

    def test_reject_changed_psm_pid_gate(self):
        path = "/usr/pvc/bin/psm"
        psm = self.fs2.read_file(path)
        offset = stock._elf_offset(stock.elf_metadata(psm)["sections"], 0x3b078, 4)
        changed = bytearray(psm)
        struct.pack_into("<I", changed, offset, 0xe3530000)
        fake_root2 = Mock(wraps=self.fs2)
        fake_root2.entries = self.fs2.entries
        fake_root2.read_file.side_effect = lambda file: bytes(changed) if file == path else self.fs2.read_file(file)
        with wifi.Disassembler() as decoder, self.assertRaisesRegex(stock.FormatError, "0x3b078"):
            wifi.linux_ipc(decoder, self.fs1, fake_root2, self.report["ipc"]["rtos"], self.parts)

    def test_ipv4_is_independent_of_local_fork_predicate(self):
        ipv4 = self.report["ipc"]["linux"]["ipv4"]
        self.assertEqual(ipv4["selected_interfaces"], ["wlan0", "p2p0"])
        self.assertFalse(ipv4["network_script_present"])
        self.assertFalse(ipv4["required_by_local_fork_predicate"])
        self.assertEqual((ipv4["listener"]["address"], ipv4["listener"]["port"]), ("0.0.0.0", 15740))
        self.assertEqual(ipv4["association_and_address_assignment"], "NOT_RUN")

    def test_json_cli_schema_and_no_blob_values(self):
        cli = subprocess.run([sys.executable, "-B", str(Path(wifi.__file__)), "--json"],
                             capture_output=True, text=True, check=True, timeout=30)
        self.assertEqual(cli.stderr, "")
        report = json.loads(cli.stdout)
        self.assertEqual(report, json.loads(json.dumps(self.report)))
        self.assertEqual(set(report), {"schema_version", "model", "firmware", "evidence",
                                       "verified_segments", "kernel", "sdio_nodes", "modules",
                                       "host", "mt6630", "ipc", "acceptance"})
        self.assertEqual((report["schema_version"], report["model"], report["firmware"]), (1, "MC892", "2.40"))
        self.assertEqual(set(report["acceptance"].values()), {"NOT_RUN"})
        for digest in report["verified_segments"].values():
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
        for forbidden in (str(self.key_file), "raw_bytes", "private_key", "firmware_blob"):
            self.assertNotIn(forbidden, cli.stdout)

    def test_cli_error_omits_input_path(self):
        path = "/definitely-absent-private-input"
        stderr = StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as result:
            wifi.main(["--firmware", path, "--json"])
        self.assertEqual(result.exception.code, 1)
        self.assertNotIn(path, stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
