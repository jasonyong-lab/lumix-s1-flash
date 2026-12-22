"""Verify the retail MMIO and firmware contracts with the mandatory V2.40 sample."""

import base64
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import unittest
import zlib

import s1_linux_hw_contract as hw
import s1_rootfs_inspector as stock
from qemu import observe_mc892_boot as observer


ROOT = Path(__file__).resolve().parents[2]
FIRMWARE = Path(os.environ.get("S1_FIRMWARE", stock.default_firmware()))
KEY = Path(os.environ.get("S1_KEY_FILE", hw.KEY_PATH))
FILES = ("research/probes/s1_linux_hw_contract.py", "research/probes/test_re_linux_hw_contract.py", "docs/re-mc892-linux-lpae-dwc3.md",
         "docs/re-mc892-boot-observer.md", "qemu/observe_mc892_boot.py", "qemu/test_boot_observer.py")


def private_hits(blobs):
    # The assertion below receives only the count of matching blobs.
    key = stock.upd.read_key(KEY)
    lower = key.hex().encode("ascii")
    exact = [key, base64.b64encode(key), base64.urlsafe_b64encode(key), KEY.read_bytes()]
    for spelling in (lower, lower.upper()):
        exact.extend(spelling.decode().encode(codec) for codec in ("utf-16le", "utf-16be"))
    return sum(any(value in data for value in exact) or
               any(value in data.lower() for value in (lower, lower[:8], lower[-8:])) for data in blobs)


class RetailHardwareContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parts = hw.read_parts(FIRMWARE, KEY)
        cls.report = hw.summarize(cls.parts)
        cls.root2 = stock.SquashFS(cls.parts["rootfs2"])

    def test_kernel_symbol_boundaries_and_gic_translation(self):
        kernel = self.report["kernel"]
        self.assertEqual(kernel["linux"], "3.18.18")
        self.assertEqual(kernel["image_ranges"], {name: values[:2] for name, values in
                                                  observer.KERNEL_IMAGE_RANGES.items()})
        self.assertEqual(kernel["gic"]["spi_offset"], 32)
        board = self.report["board"]
        self.assertEqual(board["dwc3"]["interrupts"], [dict(dt_cells=(0, 119, 4), intid=151,
                                                          qemu_gpio_index=119, sense="level_high")])
        self.assertEqual(board["glue"]["reg"], [dict(base=0x02680000, bytes=0x10000)])
        self.assertEqual(board["glue"]["interrupts"][0]["intid"], 425)
        self.assertEqual(board["dwc3"]["present_dependency_properties"], [])
        self.assertEqual(board["glue"]["present_dependency_properties"], [])

    def test_fdt_interrupt_is_read_from_the_child_and_range_checked(self):
        tree = self.parts["dtb"]
        specifier = struct.pack(">3I", 0, 119, 4)
        self.assertEqual(tree.count(specifier), 1)
        board = hw.board_resources(tree.replace(specifier, struct.pack(">3I", 0, 120, 4)),
                                   self.report["kernel"]["gic"])
        self.assertEqual(board["dwc3"]["interrupts"][0]["intid"], 152)
        with self.assertRaisesRegex(stock.FormatError, "SPI specifier"):
            hw.board_resources(tree.replace(specifier, struct.pack(">3I", 0, 988, 4)),
                               self.report["kernel"]["gic"])
        with self.assertRaisesRegex(stock.FormatError, "FDT header"):
            hw.fdt_nodes(tree[:40])

    def test_dwc3_mmio_reset_and_event_ring(self):
        usb = self.report["dwc3"]
        self.assertEqual(usb["mmio"]["core_ioremap"], (0x7C20C100, 0x7C270000))
        self.assertEqual(usb["mmio"]["xhci_resource"], (0x7C200000, 0x7C208000))
        self.assertEqual(usb["mmio"]["offsets"], dict(GSNPSID=0xC120, GCTL=0xC110, GUSB3PIPECTL0=0xC2C0,
            GUSB2PHYCFG0=0xC200, DCFG=0xC700, DCTL=0xC704, DEVTEN=0xC708, DSTS=0xC70C, DALEPENA=0xC720))
        self.assertEqual(usb["glue"]["requested_interrupts"], [])
        reset, event = usb["reset"], usb["event_ring"]
        self.assertEqual((reset["device_soft_reset"], reset["device_reset_timeout_ms"]), (1 << 30, 500))
        self.assertEqual((reset["core_soft_reset"], reset["phy_soft_reset"], reset["device_halted"]),
                         (0x800, 1 << 31, 1 << 22))
        self.assertEqual([event[k] for k in ("GEVNTADRLO", "GEVNTADRHI", "GEVNTSIZ", "GEVNTCOUNT")],
                         [0xC400, 0xC404, 0xC408, 0xC40C])
        self.assertEqual((event["ring_bytes"], event["stride"], event["count_mask"], event["ack_bytes"],
                          event["irq_mask"], event["device_enable"]), (256, 16, 0xFFFC, 4, 1 << 31, 0x1E1F))

    def test_trb_registers_and_configfs_functionfs_link(self):
        usb = self.report["dwc3"]
        ep = usb["endpoint"]
        self.assertEqual([ep[k] for k in ("DEPCMDPAR2", "DEPCMDPAR1", "DEPCMDPAR0", "DEPCMD")],
                         [0xC800, 0xC804, 0xC808, 0xC80C])
        self.assertEqual((ep["cmdact"], ep["error_mask"], ep["setup_bytes"]), (0x400, 0x8000, 8))
        self.assertEqual((ep["dma"]["trb_bytes"], ep["dma"]["epn_trb_pool_bytes"]), (16, 512))
        self.assertEqual(set(ep["commands"].values()), {1, 2, 4, 5, 6, 7, 8, 9})
        self.assertEqual(usb["gadget"]["ffs_functions"]["ffs_ep0_write"], 0x3168)
        self.assertEqual(usb["gadget"]["configfs_attach"], 0x4B4C)

    def test_dwc3_contract_rejects_a_changed_poll_mask(self):
        path = self.report["modules"]["dwc3"]["path"]
        blob = self.root2.read_file(path)
        module = hw.ArmModule("dwc3", blob)
        changed = bytearray(blob)
        off = module.sections[".text"]["offset"] + 0x24B8
        struct.pack_into("<I", changed, off, 0xE3160B02)
        glue_path = self.report["modules"]["dwc3-pvc03v"]["path"]
        with self.assertRaisesRegex(stock.FormatError, "endpoint_doorbell"):
            hw.dwc3_contract(self.report["board"], {"dwc3": hw.ArmModule("dwc3", changed),
                              "dwc3-pvc03v": hw.ArmModule("dwc3-pvc03v", self.root2.read_file(glue_path))})

    def test_icc2_mode_payload_and_configfs_gate(self):
        usbd = self.report["dwc3"]["usbd"]
        self.assertEqual(usbd["icc2"]["frame_bytes"], 120)
        self.assertEqual(usbd["icc2"]["command_4_copy"], {"offset": 16, "bytes": 100})
        ptp, mnt = usbd["modes"]
        self.assertEqual((ptp["rtos_mode"], ptp["vid"], ptp["pid"], ptp["alternate_selector_pid"],
                          ptp["linux_function_index"], ptp["mount_path"]), (3, 0x04DA, 0x2382, 0x2374, 3, "/tmp/ptp"))
        self.assertEqual((mnt["rtos_mode"], mnt["vid"], mnt["pid"], mnt["linux_function_index"], mnt["mount_path"]),
                         (4, 0x04DA, 0x2370, 2, "/tmp/mnt"))
        self.assertEqual(usbd["configuration"]["ready_state"], "configured")
        self.assertEqual((usbd["configuration"]["worker_thread"], usbd["configuration"]["gadget_setup"]),
                         (0x1B4AC, 0x1B034))
        self.assertEqual(usbd["configuration"]["configfs_bind"], "/sys/kernel/config/usb_gadget/g1/UDC")
        self.assertEqual(usbd["rtos_gate"]["event_flag"], 1)
        tx = usbd["icc2"]["rtos_config_send"]
        self.assertEqual((tx["conversion_callback_va"], tx["start_callback_va"], tx["postboot1_veneer_va"],
                          tx["program_entry_va"], tx["write_wrapper_va"], tx["command_tag"]),
                         (0x1C51E64, 0x1C51F72, 0xFFB1B4, 0x267EC6, 0x272E9A, 0xC002))
        self.assertEqual((tx["command"], tx["frame_bytes"], tx["payload_offset"], tx["payload_bytes"]),
                         (4, 120, 16, 100))

    def test_icc2_mode_transport_rejects_a_rewired_veneer(self):
        post1 = bytearray(self.parts["postboot1"])
        post1[0xAB1B6] ^= 2
        tx = self.report["dwc3"]["usbd"]["icc2"]["rtos_config_send"]
        with self.assertRaisesRegex(stock.FormatError, "transport veneer bypasses program"):
            hw.rtos_mode_transport(self.parts["program"], post1, self.parts["postboot5"],
                                   tx["mode_start_call_offsets"])

    def test_pvc_sdio_native_channel_and_dma(self):
        sdio = self.report["sdio"]
        self.assertEqual(sdio["active_channel"], 0)
        active = sdio["active_node"]
        self.assertEqual(active["reg"], [dict(base=0x7C304000, bytes=0x2000)])
        self.assertEqual(active["max_frequency"], 49_500_000)
        self.assertEqual([i["intid"] for i in active["interrupts"]], [91, 92])
        self.assertEqual((sdio["request_region_bytes"], sdio["ioremap_bytes"]), (0x400, 0x1000))
        dma = sdio["dma"]
        self.assertEqual((dma["address_register"], dma["config_register"], dma["kick_register"],
                          dma["completion_ok_register"], dma["completion_error_register"]),
                         (0x880, 0x820, 0x828, 0x840, 0x850))
        self.assertEqual((dma["config_to_card"], dma["config_from_card"], dma["write_done_mask"],
                          dma["read_done_mask"], dma["pio_fifo_offset"]), (0x31, 0x10031, 0x10000, 0x20000, 0xC0))

    def test_mt6630_two_firmware_protocols(self):
        mt = self.report["sdio"]["mt6630"]
        self.assertEqual((mt["sdio_id"], mt["stp"]["function"], mt["wlan"]["function"]),
                         ({"vendor": 0x037A, "device": 0x6630}, 2, 1))
        patch = mt["wmt_patch"]
        self.assertEqual((patch["header_bytes"], patch["fragment_bytes"]), (28, 1000))
        self.assertEqual(patch["fragment_ack"], "0201010000")
        wlan = mt["wlan"]
        self.assertEqual(wlan["crc32"], 0x5EA36A18)
        self.assertEqual([(r["offset"], r["target"], r["bytes"], r["chunks"], r["last_chunk"])
                          for r in wlan["sections"]], [(0x30, 0x91400, 218112, 107, 1024),
                                                      (0x35430, 0x209C000, 19264, 10, 832)])
        self.assertEqual((wlan["config"]["command"], wlan["config_ack"]["event_id"], wlan["start"]["command"],
                          wlan["ready"]["mask"]), (1, 1, 2, 0x200000))
        self.assertEqual((wlan["tx_port"], wlan["config_ack"]["rx_port"]), (0x34, 0x50))

    def test_wlan_payload_rejects_bad_crc_and_overlapping_sections(self):
        wlan = self.report["sdio"]["mt6630"]["wlan"]
        blob = self.root2.read_file(wlan["file"])
        with self.assertRaisesRegex(stock.FormatError, "signature/CRC"):
            hw.wifi_sections(blob[:-1], wlan["magic"], wlan["chunk_bytes"])
        changed = bytearray(blob)
        struct.pack_into("<I", changed, 32, 0x30)
        struct.pack_into("<I", changed, 4, zlib.crc32(changed[8:]))
        with self.assertRaisesRegex(stock.FormatError, "section extent"):
            hw.wifi_sections(changed, wlan["magic"], wlan["chunk_bytes"])

    def test_cli_deliverables_and_diff_do_not_publish_key(self):
        command = [sys.executable, "-B", str(ROOT / FILES[0]), "--firmware", str(FIRMWARE)]
        proc = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=30)
        error = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=30,
                               env={**os.environ, "S1_KEY_FILE": "/dev/null/not-a-key-file"})
        diff = subprocess.run(["git", "diff", "--no-ext-diff", "HEAD", "--", *FILES], cwd=ROOT,
                              capture_output=True, check=True, timeout=10)
        self.assertEqual(private_hits([proc.stdout, proc.stderr, error.stdout, error.stderr, diff.stdout,
                                       *((ROOT / path).read_bytes() for path in FILES)]), 0)
        self.assertEqual((proc.returncode, error.returncode, len(proc.stderr), len(error.stdout)), (0, 1, 0, 0))
        output = json.loads(proc.stdout)
        self.assertEqual(output["status"], "DISASM_VERIFIED")
        self.assertEqual((output["native_gadget"], output["native_sdio"], output["physical_camera"]), ("NOT_RUN",) * 3)


if __name__ == "__main__":
    unittest.main()
