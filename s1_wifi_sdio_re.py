"""Recover the stock MC892 V2.40 SDIO and PTP/IP launch contracts in memory."""

import argparse
import json
import os
from pathlib import Path
import struct
from zipfile import BadZipFile

import inspect_container as upd
import s1_linux_hw_contract as hw
from s1_re_index import Disassembler
import s1_rootfs_inspector as stock


MODULE_NAMES = ("pvc_sdio", "mtk_hif_sdio", "mtk_stp_sdio", "mtk_stp_wmt",
                "mtk_wmt_wifi", "wlan_gen3")
WIFI_FILES = (hw.WIFI_IMAGE, *hw.WMT_PATCHES, "WMT.cfg", "WIFI_org", "wifi.cfg")
SCHEMA_VERSION = 1
DISASM = "DISASM_VERIFIED"
OFFLINE = "OFFLINE_VERIFIED"
UNKNOWN = "UNKNOWN"
NOT_RUN = "NOT_RUN"
KERNEL_BASE = 0xC0008000
EXEC_PATH = "/usr/pvc/bin/ptpip"
NWA_SOCKET = "/tmp/unix_sockstream_nwa"


class Code:
    """Keep Capstone offsets, linked VAs and ET_REL section offsets distinct."""

    def __init__(self, decoder, image, name, *, base=0, thumb=False, sections=None, plt=None):
        self.decoder = decoder
        self.image = image
        self.name = name
        self.base = base
        self.thumb = thumb
        self.sections = sections
        self.plt = plt or {}

    @classmethod
    def elf(cls, decoder, image, name):
        metadata = stock.elf_metadata(image)
        hw.require((metadata["machine"], metadata["type"]) in ((40, 2), (40, 3)),
                   f"{name}: expected ARM userspace ELF")
        return cls(decoder, image, name, sections=metadata["sections"],
                   plt=stock._arm_plt(image, metadata))

    def offset(self, va, size=1):
        if self.sections is not None:
            return stock._elf_offset(self.sections, va, size)
        offset = va - self.base
        stock.region(self.image, offset, size)
        return offset

    def instruction(self, at):
        offset = self.offset(at, 2 if self.thumb else 4)
        rows = self.decoder.rows(self.image, offset, offset + 4, self.thumb, count=1)
        hw.require(len(rows) == 1, f"{self.name}: decode at {at:#x}")
        _, size, mnemonic, operands = rows[0]
        result = dict(source=self.name, address=at, size=size, mnemonic=mnemonic, operands=operands)
        # Capstone gets a buffer offset as PC. Rebase only its branch operand.
        if mnemonic.startswith(("b", "cb")) and not mnemonic.startswith(("bic", "bfi", "bfc", "bkpt")):
            before, marker, immediate = operands.rpartition("#")
            if marker:
                target = (int(immediate, 0) + at - offset) & 0xffffffff
                result.update(target=target, operands=f"{before}#{target:#x}")
                if target in self.plt:
                    result["callee"] = self.plt[target]
        return result

    def checks(self, *expected):
        """Verify pinned instructions and targets, then return the decoded anchors."""
        rows = []
        for at, mnemonic, argument in expected:
            row = self.instruction(at)
            actual = row.get("target") if isinstance(argument, int) else row["operands"]
            if row.get("callee") == argument:
                actual = argument
            hw.require(row["mnemonic"] == mnemonic and actual == argument,
                       f"{self.name}: {mnemonic} anchor at {at:#x}")
            rows.append(row)
        return rows

    def string(self, va):
        return stock._cstring(self.image, self.offset(va))

    def word(self, va):
        return stock._u32(self.image, self.offset(va, 4))

    def literal(self, at, register):
        offset = stock._thumb_literal(self.image, self.offset(at, 2), register)
        return stock._u32(self.image, offset)


def modules_from(fs):
    paths, modules = {}, {}
    for name in MODULE_NAMES:
        matches = [path for path, inode in fs.entries.items()
                   if path.endswith("/" + name + ".ko") and inode.kind == "file"]
        hw.require(len(matches) == 1, f"rootfs2: expected one {name}.ko")
        paths[name] = matches[0]
        modules[name] = hw.ArmModule(name, fs.read_file(matches[0]))
    return paths, modules


def module_code(decoder, module, section=".text"):
    return Code(decoder, module.blob(section), module.name + ":" + section)


def host_extra(decoder, parts, board, host):
    """Pin the host-side packing and the card-side discovery implemented by MMC core."""
    image, _ = stock._unpack_zimage(parts["zimage"])
    kernel = Code(decoder, image, "zImage:Image", base=KERNEL_BASE)
    symbols = dict((name, va) for va, _, name in stock.recover_kallsyms(image)[1])
    for name, address in (("mmc_send_io_op_cond", 0xC01F7384),
                          ("mmc_io_rw_direct_host", 0xC01F7268),
                          ("mmc_io_rw_extended", 0xC01F746C),
                          ("sdio_read_cis", 0xC01F7D00),
                          ("cistpl_manfid", 0xC01F7B58),
                          ("cistpl_funce_func", 0xC01F8068)):
        hw.require(symbols.get(name) == address, f"kernel symbol {name}")

    cmd5 = kernel.checks((0xC01F73B8, "mov", "r3, #5"),
                         (0xC01F73F8, "cmp", "r3, #0"),
                         (0xC01F73FC, "blt", 0xC01F7414),
                         (0xC01F7400, "mov", "r0, #0xa"),
                         (0xC01F7408, "subs", "r5, r5, #1"))
    cmd52 = kernel.checks((0xC01F726C, "mov", "r4, #0x34"),
                          (0xC01F72D4, "movne", "r3, #0x80000000"),
                          (0xC01F72E0, "orr", "sb, r2, sb, lsl #9"),
                          (0xC01F72E4, "orr", "r7, sb, r7, lsl #28"),
                          (0xC01F7308, "orr", "r8, r7, r8, lsl #27"))
    cmd53 = kernel.checks((0xC01F750C, "mov", "r2, #0x35"),
                          (0xC01F751C, "movne", "r1, #0x80000000"),
                          (0xC01F7524, "orr", "sb, sl, sb, lsl #28"),
                          (0xC01F7538, "movne", "r2, #0x4000000"),
                          (0xC01F754C, "orrne", "r2, r6, #0x8000000"),
                          (0xC01F7554, "cmp", "fp, #0x200"))
    text = module_code(decoder, host)
    controller = text.checks((0x5D8, "subs", "lr, r3, #5"),
                             (0x5DC, "sub", "ip, r3, #0x34"),
                             (0x618, "orrne", "r6, r6, #0x700"),
                             (0x628, "orrne", "r6, r6, #0x400"),
                             (0x62C, "orreq", "r6, r6, #0x4400"),
                             (0x648, "orreq", "r6, r6, #0x800"),
                             (0x64C, "orrne", "r6, r6, #0x1800"))
    pin_scope = ("clocks", "clock-names", "resets", "reset-gpios", "power-gpios",
                 "cd-gpios", "vmmc-supply", "vqmmc-supply", "pinctrl-0", "non-removable")
    props = hw.fdt_nodes(parts["dtb"])[board["active_node"]["node"]]
    provider_symbols = sorted({name for _, name in host.relocations.values()
                               if name.startswith(("clk_", "gpio", "gpiod", "pinctrl", "regulator", "reset_control"))})
    hw.require(not provider_symbols and not set(props).intersection(pin_scope),
               "retail SDIO external dependency bindings changed")
    hw.require(host.relocations.get((".rodata", 0x18)) == (2, "pvcsd_get_ro") and
               (".rodata", 0x1C) not in host.relocations and host.word(0x1C, ".rodata") == 0,
               "retail SDIO get_ro/get_cd slots changed")

    # The two parser tables contain code, minimum payload size, and handler.
    common_table = kernel.word(0xC01F7CFC)
    funce_rows = list(struct.iter_unpack("<BB2xI",
                                        stock.region(image, kernel.offset(common_table, 24), 24)))
    cis_rows = list(struct.iter_unpack("<BB2xI",
                                      stock.region(image, kernel.offset(common_table + 24, 32), 32)))
    hw.require([r[:2] for r in funce_rows] == [(0, 4), (1, 0), (4, 8)] and
               [r[:2] for r in cis_rows] == [(0x15, 3), (0x20, 4), (0x21, 2), (0x22, 0)] and
               cis_rows[1][2] == symbols["cistpl_manfid"] and
               funce_rows[1][2] == symbols["cistpl_funce_func"], "SDIO CIS parser tables changed")
    cis_access = kernel.checks((0xC01F7D24, "add", "r3, r6, #9"),
                              (0xC01F7D44, "add", "r3, r3, ip, lsl #8"),
                              (0xC01F7D48, "bl", symbols["mmc_io_rw_direct"]),
                              (0xC01F7D60, "cmp", "r6, #3"),
                              (0xC01F7D8C, "cmp", "r3, #0xff"),
                              (0xC01F8080, "movne", "r1, #0x2a"),
                              (0xC01F8084, "moveq", "r1, #0x1c"),
                              (0xC01F8090, "ldrb", "r1, [r2, #0xd]"),
                              (0xC01F8098, "ldrb", "r3, [r2, #0xc]"),
                              (0xC01F8148, "bne", 0xC01F8170))
    cccr = kernel.checks((0xC01F836C, "mov", "r3, #2"),
                         (0xC01F8390, "orr", "r3, r3, r1, lsl r0"),
                         (0xC01F83A0, "mov", "r3, #2"),
                         (0xC01F83E0, "mov", "r3, #3"),
                         (0xC01F82A0, "add", "r3, r3, #0x10"),
                         (0xC01F82CC, "add", "r3, r3, #0x11"))
    enumeration = kernel.checks(
        (0xC01F0570, "bl", symbols["sdio_reset"]), (0xC01F0578, "bl", symbols["mmc_go_idle"]),
        (0xC01F0584, "bl", symbols["mmc_send_if_cond"]), (0xC01F058C, "bl", symbols["mmc_attach_sdio"]),
        (0xC01F700C, "bl", symbols["mmc_send_io_op_cond"]), (0xC01F7050, "bl", symbols["mmc_sdio_init_card"]),
        (0xC01F6584, "bl", symbols["mmc_send_relative_addr"]), (0xC01F65FC, "bl", symbols["mmc_select_card"]),
        (0xC01F6894, "bl", symbols["sdio_read_common_cis"]), (0xC01F70FC, "bl", symbols["sdio_read_func_cis"]),
        (0xC01F71C4, "bl", symbols["sdio_add_func"]))
    host.check("sdio_irq_thread", calls=((0xDBC, "wake_up_process"),))
    return dict(commands=dict(
                    cmd5=dict(opcode=5, response="R4", ready_bit=31, anchors=cmd5),
                    cmd52=dict(opcode=52, response="R5", write_bit=31, function_bits=[30, 28],
                               read_after_write_bit=27, address_bits=[25, 9], data_bits=[7, 0],
                               anchors=cmd52),
                    cmd53=dict(opcode=53, response="R5", write_bit=31, function_bits=[30, 28],
                               block_mode_bit=27, increment_address_bit=26, address_bits=[25, 9],
                               count_bits=[8, 0], zero_byte_count=512, anchors=cmd53),
                    host_encoding_anchors=controller),
                clock_power=dict(evidence=DISASM, input_hz=board["active_node"]["max_frequency"],
                                 gate_mask=0x100, clock_register=0x90, busy_mask=0x4000,
                                 power_up_clears=[0x70, 0x78, 0xd8, 0xe0],
                                 dt_dependency_properties=[], platform_power_gpio=dict(evidence=UNKNOWN),
                                 anchors=text.checks((0xE74, "cmp", "r3, #1"),
                                                     (0xE84, "str", "r3, [r4, #0x70]"),
                                                     (0xE9C, "str", "r3, [r4, #0xe0]"),
                                                     (0xF04, "str", "r1, [r4, #0x90]"))),
                card_detect=dict(evidence=DISASM, get_cd_callback=False, cccr_probe="CMD5 then CMD52",
                                 write_protect_register=0x70, write_protect_active_low_bit=7,
                                 anchors=text.checks((0xE4C, "ldr", "r0, [r3, #0x70]"),
                                                     (0xE58, "ubfx", "r0, r0, #7, #1"))),
                cccr=dict(io_enable=2, io_ready=3, function_mask_rule="1 << function",
                          fbr_stride=0x100, block_size_le16_offset=0x10, anchors=cccr),
                enumeration=enumeration,
                cis=dict(evidence=DISASM, pointer_bytes=3, pointer_f0_register=0x09,
                         pointer_fn_stride=0x100, end=0xff, tuples=cis_rows, funce_types=funce_rows,
                         manfid=dict(vendor=0x037a, device=0x6630, le16_offsets=[0, 2],
                                     function_falls_back_to_common_when_vendor_zero=True),
                         function_max_block_size_offset=12, client_block_size_bytes=512,
                         enable_timeout_offset=28, enable_timeout_unit_ms=10,
                         physical_cis=dict(evidence=UNKNOWN), anchors=cis_access))


def retail_files(one, two):
    result = {}
    for filename in WIFI_FILES:
        path = "/lib/firmware/" + filename
        link = one.entries[path]
        hw.require(link.kind == "symlink" and link.target == "/mnt/rfs2" + path,
                   f"rootfs1: firmware link for {filename}")
        content = two.read_file(path)
        result[filename] = dict(evidence=OFFLINE, rootfs1_link=path, target=link.target,
                                rootfs2_path=path, bytes=len(content), sha256=upd.sha256(content))
    wifi = one.entries["/lib/firmware/WIFI"]
    hw.require(wifi.kind == "symlink" and wifi.target == "/tmp/mediatek/WIFI" and
               wifi.target not in one.entries and wifi.target not in two.entries,
               "unexpected retail WIFI NVRAM link")
    result["WIFI"] = dict(evidence=OFFLINE, rootfs1_link="/lib/firmware/WIFI", target=wifi.target,
                          runtime_template="WIFI_org", runtime_contents=NOT_RUN)
    return result


def wlan_extra(decoder, modules):
    wlan = modules["wlan_gen3"]
    code = module_code(decoder, wlan)

    def reg(name, at, callee, operand_at, offset, *, mnemonic="mov", **fields):
        wlan.check(name, calls=((at, callee),))
        return dict(evidence=DISASM, offset=offset, **fields, call=at,
                    anchors=code.checks((operand_at, mnemonic, f"r1, #{offset:#x}" if offset >= 10
                                         else f"r1, #{offset}")))

    probe_calls = ((0x341C8, "glRegisterBus"), (0x4D050, "mtk_wcn_hif_sdio_client_reg"),
                   (0x3330C, "glBusInit"), (0x336F0, "glBusSetIrq"),
                   (0x33AB8, "kalFirmwareImageMapping"), (0x33AD4, "wlanAdapterStart"),
                   (0x33D94, "register_netdev"), (0x33E6C, "register_set_p2p_mode_handler"),
                   (0x3376C, "kalReadToFile"), (0x382C8, "request_firmware"),
                   (0x468D8, "filp_open"))
    wlan.check("wlan_probe_and_files", calls=probe_calls)
    for offset, target in ((0x34228, "wlanProbe"), (0x4D08C, ".data"),
                           (0x33F7C, ".rodata.str1.1"), (0x469F0, ".rodata.str1.1")):
        hw.require(wlan.relocations.get((".text", offset)) == (2, target), "WLAN probe literal")
    for index, target in ((0x239C, ".data"), (0x23A4, "mtk_sdio_probe"),
                          (0x23A8, "mtk_sdio_remove"), (0x23AC, "mtk_sdio_interrupt")):
        hw.require(wlan.relocations.get((".data", index)) == (2, target), "WLAN client operation")
    strings = wlan.blob(".rodata.str1.1")
    config, nvram = (stock._cstring(strings, wlan.word(at)) for at in (0x33F7C, 0x469F0))
    hw.require((config, nvram) == ("wifi.cfg", "/lib/firmware/WIFI"), "WLAN configuration names")

    mt = {
        "WCIR": reg("chip_ready", 0x787C, "kalDevRegRead", 0x7878, 0, ready_mask=0x200000),
        "WHLPCR": reg("driver_own_read", 0x2735C, "kalDevRegRead", 0x27354, 4,
                      driver_own_mask=0x100, fw_own_request=0x100, driver_own_request=0x200,
                      interrupt_disable_cmd52=2, interrupt_enable_cmd52=1),
        "WSDIOCSR": dict(evidence=UNKNOWN, reference_offset=8, retail_access=None),
        "WHCR": reg("clear_mode_read", 0x81E0, "kalDevRegRead", 0x81D4, 0x0c,
                    interrupt_clear_control_mask=2, mailbox_clear_control_mask=4),
        "WHISR": reg("irq_status_read", 0x18B98, "kalDevPortRead", 0x18B88, 0x10,
                     initial_read_bytes=4, enhanced_read_bytes=112),
        "WHIER": reg("irq_mask_setup", 0x19234, "kalDevRegWrite", 0x19228, 0x14,
                     initial_value=0xffffff47),
        "WTDR1": reg("init_tx", 0x20368, "kalDevPortWrite", 0x20354, 0x34),
        "WRDR0": reg("rx_fifo_0", 0x269A0, "kalDevPortRead", 0x26990, 0x50, mnemonic="moveq"),
        "WRDR1": reg("rx_fifo_1", 0x269A0, "kalDevPortRead", 0x2698C, 0x54, mnemonic="movne"),
        "WRPLR": reg("rx_lengths", 0x26804, "kalDevRegRead", 0x267F8, 0x90,
                     rx0_bits=[15, 0], rx1_bits=[31, 16]),
        "H2DSM0R": reg("host_to_device_mailbox_0", 0x19350, "kalDevRegWrite", 0x19344, 0x70),
        "H2DSM1R": reg("host_to_device_mailbox_1", 0x193FC, "kalDevRegWrite", 0x193F0, 0x74),
        "D2HRM0R": reg("device_to_host_mailbox_0", 0x19504, "kalDevRegRead", 0x194F8, 0x78),
        "D2HRM1R": reg("device_to_host_mailbox_1", 0x195B8, "kalDevRegRead", 0x195AC, 0x7c),
    }
    wlan.check("ownership_and_irq_calls", calls=((0x2755C, "kalDevRegWrite"),
               (0x26EA0, "kalDevRegWrite"), (0x18594, "kalDevWriteWithSdioCmd52"),
               (0x18838, "kalDevWriteWithSdioCmd52"), (0x828C, "kalDevRegWrite"),
               (0x8498, "kalDevRegWrite"), (0x79D8, "kalDevPortRead")))
    handoff = code.checks((0x273CC, "tst", "r3, #0x100"),
                          (0x27558, "mov", "r2, #0x200"),
                          (0x26E9C, "mov", "r2, #0x100"),
                          (0x18590, "mov", "r2, #2"),
                          (0x18834, "mov", "r2, #1"),
                          (0x19230, "mvn", "r2, #0xb8"),
                          (0x8288, "bic", "r2, r2, #2"),
                          (0x8494, "bic", "r2, r2, #4"),
                          (0x18B90, "mov", "r2, #0x70"),
                          (0x79D0, "mov", "r2, #4"),
                          (0x26874, "uxtheq", "r5, r5"),
                          (0x26878, "lsrne", "r5, r5, #0x10"))
    wlan.check("post_ready_firmware_calls", calls=((0x7F2C, "wlanQueryNicCapability"),
               (0x7F34, "wlanUpdateBasicConfig"), (0x4778, "wlanSendCommand"),
               (0x47A0, "nicRxWaitResponse"), (0x8168, "wlanLoadManufactureData"),
               (0x3239C, "p2pNetRegister")))
    capability = code.checks((0x4704, "mov", "r6, #0x7c"), (0x4714, "mvn", "r3, #0x7f"),
                             (0x473C, "mov", "r3, #0x8000"), (0x4754, "mvn", "r3, #0x5f"),
                             (0x4794, "mov", "r1, r7"), (0x47B0, "cmp", "r3, #0xe000"),
                             (0x47BC, "cmp", "r3, r7"))
    wmt = modules["mtk_stp_wmt"]
    platform = module_code(decoder, wmt)
    wmt.check("platform_stubs", calls=((0x10B1C, "printk"), (0x10B44, "printk"), (0x10B64, "printk")))
    return dict(evidence=DISASM, probe_calls=dict((symbol, address) for address, symbol in probe_calls),
                client_probe_offset=wlan.symbols["mtk_sdio_probe"][1], data_entry=0x239c,
                registers=mt, ownership_irq_anchors=handoff,
                post_ready=dict(capability_query=dict(tx_bytes=124, queue=0x8000, command=0x80,
                                                     packet_type=0xa0, rx_port_index=1,
                                                     rx_buffer_bytes=124, rx_packet_type=0xe000,
                                                     rx_packet_type_u16_offset=2, rx_event_id=1,
                                                     rx_event_offset=4, anchors=capability),
                                basic_config_call=0x7F34, manufacture_data_call=0x8168,
                                p2p_register_call=0x3239C, runtime=NOT_RUN),
                config=dict(filename=config, max_read_bytes=2048, nvram_path=nvram,
                            anchors=code.checks((0x33768, "mov", "r2, #0x800"),
                                                (0x469AC, "mov", "r2, #2"))),
                physical_reset_line=dict(evidence=UNKNOWN),
                wmt_platform_stubs=platform.checks((0x10B20, "mov", "r0, #0"),
                                                   (0x10B48, "mov", "r0, #0"),
                                                   (0x10B68, "mov", "r0, #0")))


def rtos_ptpip(decoder, parts):
    program_base = hw.PROGRAM_BASE
    bases = []
    for index, name in ((0, "postboot1"), (4, "postboot5")):
        _, destination, base, size = struct.unpack_from("<4I", parts["program"],
                                                       hw.POSTBOOT_TABLE + 16 * index)
        hw.require(size == len(parts[name]) and destination == base, f"{name}: scatter row")
        bases.append(base)
    veneer_base, post5_base = bases
    post = Code(decoder, parts["postboot5"], "postboot5", base=post5_base, thumb=True)
    veneer = Code(decoder, parts["postboot1"], "postboot1", base=veneer_base, thumb=True)
    prog = Code(decoder, parts["program"], "program", base=program_base, thumb=True)
    producer = prog.checks(
        (0x52B73C, "bl", 0x37F984), (0x37F990, "bl", 0xFFAFB4),
        (0x37F994, "cbz", 0x37F9D8), (0x37F996, "bl", 0xFFAFAC),
        (0x37F99C, "beq", 0x37F9DC), (0x37F99E, "cbz", 0x37F9E0),
        (0x37F9A2, "cbz", 0x37F9E0), (0x37F9AA, "strd", "r2, r0, [r1, #0x38]"),
        (0x37F9B4, "subs", "r1, #0x5f"), (0x37F9B6, "str", "r1, [r0]"),
        (0x37F9BC, "str", "r1, [r0, #4]"), (0x37F9C8, "bl", 0xFFAFD0),
        (0x37D93E, "bl", 0xFFAFCC))
    producer += veneer.checks((0xFFAFB4, "b", 0x1C07D6E), (0xFFAFAC, "b", 0x1C07CF6),
                              (0xFFAFD0, "b", 0x1C0AB24), (0xFFAFCC, "b", 0x1C0AA2A))
    producer += post.checks((0x1C07D70, "ldr", "r0, [r0, #0xc]"),
                            (0x1C07CFA, "ldr", "r1, [r0]"),
                            (0x1C07D00, "subs", "r0, #0xb0"),
                            (0x1C0AB3E, "ldr", "r0, [r0]"),
                            (0x1C0AB40, "bl", 0x14D3A44),
                            (0x1C0AA5A, "strd", "r0, r5, [r1]"))
    activation = post.checks(
        (0x1C07154, "bne", 0x1C071D0), (0x1C0715E, "add", "r0, r6, r8"),
        (0x1C071DC, "add", "pc, r3"), (0x1C07448, "b", 0x1C07466),
        (0x1C0745E, "bl", 0x1C0EDDA),
        (0x1C07468, "bl", 0x1C0E8DC),
        (0x1C0E928, "movw", "r2, #0x7530"), (0x1C0E930, "bl", 0x1C1E086),
        (0x1C0E936, "bne", 0x1C0E9CE), (0x1C0E956, "ldrb", "r3, [r3, #9]"),
        (0x1C0E958, "cmp", "r3, #1"), (0x1C0E95A, "beq", 0x1C0E998),
        (0x1C0E966, "cmp", "r0, #1"), (0x1C0E968, "beq", 0x1C0E99C),
        (0x1C0E97A, "bl", 0x1C38B42), (0x1C38B46, "movw", "r5, #0xa003"),
        (0x1C0E988, "cbz", 0x1C0E9A6), (0x1C0E9AC, "bl", 0x1C0E74A),
        (0x1C0E762, "cmp", "r8, #0"), (0x1C0E766, "beq", 0x1C0E776),
        (0x1C0E776, "bl", 0x1C3C4AA), (0x1C0E77E, "bl", 0x1C3CBC6))
    idle = post.literal(0x1C0714A, 7)
    table = 0x1C071E0
    activate_message = prog.literal(0x37F9B0, 1) - 0x5f
    callback_message = 0x100002F
    hw.require(idle == 0x10000B0 and activate_message == 0x100002D and
               prog.literal(0x37D93C, 0) == 0x1C07093 and
               post.word(table + 4 * (activate_message - 0x1000001))
               == 0x1C07446 - table and post.word(table + 4 * (callback_message - 0x1000001))
               == 0x1C0745C - table, "Netmw activation dispatch table")
    hw.require(post.string(0x1C0EBA0).startswith("Netmw_activate_printer step=") and
               post.string(0x1C0EB2C).startswith("netmw_activate_ptp() step="),
               "postboot5 activation identity")
    build = post.checks(
        (0x1C3CBCC, "movs", "r1, #0x70"), (0x1C3CBD8, "movs", "r0, #0xa"),
        (0x1C3CBDC, "movs", "r1, #0x39"), (0x1C3CBDE, "str", "r0, [sp]"),
        (0x1C3CBE2, "bl", 0x1C3E750), (0x1C3E752, "movs", "r3, #0"),
        (0x1C3E756, "bl", 0x1C3E712), (0x1C3E732, "adds", "r0, r0, #1"),
        (0x1C3E740, "ldr", "r3, [r4]"), (0x1C3E742, "movs", "r2, #0"),
        (0x1C3E748, "bl", 0x1C3E680), (0x1C3E6B8, "str", "sl, [r4, #0x10]"),
        (0x1C3E6BC, "strd", "r7, fp, [r4, #8]"),
        (0x1C3CBEC, "cbz", 0x1C3CC00), (0x1C3CBF0, "movs", "r2, #0x70"),
        (0x1C3CBF4, "bl", 0x1C3664E), (0x1C36652, "movs", "r1, #0"),
        (0x1C36654, "b", 0x1C36620), (0x1C36640, "ldrd", "r0, r1, [r4, #0xc]"),
        (0x1C36644, "ldr", "r2, [r4, #8]"), (0x1C36648, "bl", 0x1C365C8),
        (0x1C365EE, "stm", "r3!, {r4, r5, r6, r7}"), (0x1C365FC, "add", "r0, sp, #0x18"),
        (0x1C36604, "add", "r0, sp, #8"), (0x1C36606, "bl", 0xFFB154))
    hw.require(post.literal(0x1C3CBDA, 2) == 0x1C3CB9F, "postboot5 PTP start callback")
    build += post.checks((0x1C3CC0C, "bl", 0x1C36566), (0x1C3CC2C, "ldr", "r0, [r0, #0x2c]"),
                         (0x1C3CBAE, "ldr", "r0, [r2, #0xc]"),
                         (0x1C3CBB0, "str", "r0, [r4, #0x2c]"))
    queue = veneer.checks((0xFFB154, "b", 0x299DAA))
    queue += prog.checks(
        (0x299DAE, "bl", 0x296190), (0x2961A0, "movw", "r1, #0x1e8"),
        (0x2961A4, "bl", 0x296D96), (0x296DC6, "bl", 0x296D02),
        (0x296DD4, "bl", 0x296D0A), (0x296E3A, "bl", 0x296F38),
        (0x21AB66, "bl", 0x296F40), (0x21AB76, "bl", 0x21ABDC),
        (0x21ABE8, "bl", 0x296CF4), (0x296CFA, "ldr", "r4, [r4, #0xc]"),
        (0x296D00, "bx", "ip"), (0x6B4912, "movs", "r1, #0"),
        (0x6B48DE, "strh", "r0, [sp]"), (0x6B48E6, "strd", "r4, r5, [sp, #4]"),
        (0x6B48EC, "movw", "r0, #0xc001"), (0x6B48F0, "bl", 0x278654))
    queue_global = prog.literal(0x296E32, 0)
    hw.require(queue_global == prog.literal(0x21AB54, 0), "RTOS send queue mismatch")
    copy_src, copy_dest, copy_len, copy_handler = struct.unpack_from("<4I", parts["program"], 0xFC)
    hw.require(copy_handler == program_base + 0xc4, "program scatter-copy handler")

    def copied_word(va):
        hw.require(copy_dest <= va <= copy_dest + copy_len - 4, "ICC1 provider outside scatter copy")
        return prog.word(copy_src + va - copy_dest)

    provider = prog.literal(0x296CF6, 4)
    hw.require(provider == prog.literal(0x296D0A, 3) == prog.literal(0x296D02, 1), "ICC1 ops provider")
    ops = copied_word(provider)
    pointer_targets = dict(send=copied_word(ops + 0xc), allocate=copied_word(ops + 0x10),
                           copy=copied_word(ops + 0x14))
    hw.require(pointer_targets == dict(send=0x6B48CB, allocate=0x6B4905, copy=0x6B493F),
               "ICC1 transport callback table")
    return dict(evidence=DISASM, entry=dict(printer_activation_va=0x1C0E8DC,
                ptp_activation_va=0x1C0E74A, dispatcher_va=0x1C07092, idle_state=idle,
                program_activation_api_va=0x37F984, app_wrapper_va=0x52B73A,
                activation_message=activate_message, callback_message=callback_message,
                menu_or_remote_producer=dict(evidence=UNKNOWN),
                first_step=0, wait_argument=30000, selection_command=0xA003,
                selection_result_required=0),
                event=dict(bytes=488, endian="little", command=0x39, control=0, subtype=0x0a,
                           command_offset=0, control_offset=4, request_id_offset=8,
                           request_id="incrementing RTOS request ID",
                           result_offset=12, result=0, subtype_offset=16,
                           constructor_payload_bytes=112, trailing_bytes=dict(evidence=UNKNOWN)),
                callbacks=dict(provider=provider, table=ops, thumb_pointers=pointer_targets,
                               response_callback_va=0x1C3CB9E), queue_storage=queue_global,
                producer_anchors=producer, activation_anchors=activation, builder_anchors=build,
                transport_anchors=queue)


def linux_ipc(decoder, one, two, rtos, parts):
    root = "/usr/pvc/bin/"
    nwa = Code.elf(decoder, one.read_file(root + "nwa"), "rootfs1:nwa")
    psm = Code.elf(decoder, two.read_file(root + "psm"), "rootfs2:psm")
    lib = Code.elf(decoder, one.read_file("/usr/pvc/lib/libpvc.so"), "rootfs1:libpvc")
    net = Code.elf(decoder, two.read_file(root + "net"), "rootfs2:net")
    util = Code.elf(decoder, one.read_file("/usr/pvc/lib/libnetutil.so"), "rootfs1:libnetutil")
    ipc = stock.ipc_protocol_catalog(parts["program"], parts["postboot5"], one, two)
    icc1 = ipc["icc1"]
    event_bytes = icc1["event_bytes"]
    group_size = 21
    filter_id = 1
    group = rtos["event"]["command"] >> 12
    stock_filter = stock.region(lib.image, lib.offset(0x411F10D4 + filter_id * group_size, group_size),
                                group_size)
    hw.require(group < group_size and stock_filter[group] == 1 and
               lib.word(0x412012F0) == 0x411F10D4, "PSM ICC1 receive filter")

    transport = nwa.checks(
        (0x123E0, "movw", "r0, #0xc001"), (0x123E4, "bl", "CPU_Icc_Open"),
        (0x123F4, "bl", "CPU_Icsm_Open"),
        (0x12484, "mov", "r2, #0x14"), (0x12488, "bl", "CPU_Icc_Read"),
        (0x12494, "ldrh", "r1, [sp, #4]"), (0x12498, "ldr", "r2, [sp, #0xc]"),
        (0x1249C, "ldr", "r3, [sp, #8]"), (0x12620, "bl", "CPU_Icsm_MemoryMap"),
        (0x11574, "mov", "r2, #0x1e8"), (0x1157C, "bl", "memcpy"),
        (0x11588, "bl", 0x1213C), (0x1159C, "bl", 0x1210C),
        (0x12148, "ldr", "r3, [r3, #0x1c]"), (0x12118, "ldr", "r3, [r3, #0x14]"),
        (0x12770, "bl", "CPU_Icsm_MemoryUnmap"), (0x12590, "bl", "CPU_Icsm_FreeBlock"),
        (0x1161C, "ldr", "r3, [sp, #0x138]"), (0x11628, "mov", "r2, #0x1e8"),
        (0x1162C, "add", "r0, r0, r3, lsr #12"), (0x11634, "ldrb", "r0, [r0, #0x10]"),
        (0x1163C, "beq", 0x11650), (0x11644, "bl", "send"),
        (0x12008, "bl", "PVC_NetEvt_recvFilter"))
    hw.require((nwa.word(0x2324C), nwa.word(0x23244)) == (0x126F8, 0x12550),
               "nwa unmap and free operation table")
    transport += lib.checks((0x411F0FA8, "mov", "r2, #0x15"), (0x411F0FAC, "bl", "read"),
                            (0x411F0FE8, "mov", "r2, #0x15"), (0x411F1008, "bl", "write"))
    psm_socket = psm.string(psm.word(0x87380))
    hw.require(psm_socket == NWA_SOCKET and NWA_SOCKET.encode() + b"\0" in nwa.image and
               psm.word(0x87388) == 0x520D8 and psm.word(0x87398) == 0x51FB0,
               "socket endpoint and callbacks")
    receive = psm.checks((0x52120, "bl", 0x2D7B4), (0x2D7CC, "strh", "r3, [r4, #-0x70]!"),
                         (0x2D7E8, "bl", "connect"), (0x5217C, "mov", "r1, #1"),
                         (0x52184, "b", "PVC_NetEvt_sendFilter"),
                         (0x5200C, "bl", 0x2D8AC), (0x2D8B0, "mov", "r2, #0x1e8"),
                         (0x2D8C4, "bl", "recv"), (0x2D8C8, "cmp", "r0, #0x1e8"),
                         (0x5203C, "bl", 0x34E44), (0x34E54, "ldr", "r3, [r4]"),
                         (0x35060, "cmp", "r3, #0x3a"), (0x35068, "cmp", "r3, #0x38"),
                         (0x3507C, "b", 0x3AEC0))
    launch = psm.checks(
        (0x3AEE4, "ldr", "r3, [r4, #0x10]"), (0x3AEE8, "cmp", "r3, #0xa"),
        (0x3AEEC, "beq", 0x3AFB8), (0x3AFB8, "ldr", "r3, [r4, #4]"),
        (0x3AFBC, "cmp", "r3, #0"), (0x3AFC0, "beq", 0x3B06C), (0x3AFC8, "beq", 0x3B0C8),
        (0x3B06C, "movw", "r6, #0x6c50"), (0x3B070, "movt", "r6, #8"),
        (0x3B074, "ldr", "r3, [r6]"), (0x3B078, "cmn", "r3, #1"), (0x3B07C, "beq", 0x3B148),
        (0x3B148, "bl", "fork"), (0x3B14C, "subs", "r7, r0, #0"), (0x3B150, "beq", 0x3B1AC),
        (0x3B180, "ldr", "r2, [r4, #8]"), (0x3B190, "str", "r7, [r6]"),
        (0x3B194, "str", "r2, [r3]"), (0x3B1AC, "movw", "r0, #0x5c40"),
        (0x3B1B0, "mov", "r1, r7"), (0x3B1B4, "movt", "r0, #6"), (0x3B1B8, "bl", "execl"))
    hw.require(psm.string(0x65C40) == EXEC_PATH and psm.word(0x86C50) == 0xffffffff and
               one.entries[EXEC_PATH].target == "/mnt/rfs2" + EXEC_PATH, "PTP/IP target or initial PID")

    net_launch = net.checks((0x10490, "bl", "fork"), (0x104C0, "ldr", "r0, [r5, r4, lsl #2]"),
                            (0x104CC, "bl", "execl"), (0x104F0, "cmp", "r4, #6"))
    daemons = [net.string(net.word(0x2089c + i * 4)) for i in range(6)]
    hw.require("psm" in daemons and one.entries[root + "psm"].target == "/mnt/rfs2" + root + "psm",
               "missing psm startup target")
    startup = nwa.checks((0x117B4, "bl", 0x11318), (0x117C8, "bl", "NETUTIL_SetModelConfig"),
                         (0x117D4, "movw", "r0, #0x28fc"), (0x117DC, "bl", 0x113F8),
                         (0x1192C, "bl", "NETUTIL_UpdateNvRam"),
                         (0x11954, "bl", "NETUTIL_StartNetDvice"))
    hw.require(nwa.string(0x128FC) == "/etc/init.d/netstart", "nwa network script")
    netstart = hw.check_script(one, "/etc/init.d/netstart", (
        "mount -t squashfs -n -r /dev/mtdblock1 /mnt/rfs2", "cd /usr/pvc/bin", "./net&"))
    util_calls = util.checks((0x41252A78, "bl", 0x412520B8),
                             (0x412520E0, "bl", "fopen"), (0x412520FC, "bl", "fopen"),
                             (0x41252AA4, "bl", "system"), (0x41252AE0, "bl", "system"),
                             (0x41252DF0, "bl", "__xstat"), (0x41252E18, "bl", "strcmp"))
    for va, value in ((0x41254E64, "/lib/firmware/WIFI_org"), (0x41254E80, "/tmp/mediatek/WIFI"),
                      (0x41255604, "/etc/init.d/netdevstart"), (0x4125559C, "/etc/init.d/wifidevstart"),
                      (0x412556A4, "/tmp/NETUTIL_EtherDev_Is_p2p0"), (0x412556FC, "wlan0"),
                      (0x4125570C, "p2p0")):
        hw.require(util.string(va) == value, f"libnetutil path or interface at {va:#x}")
    select = psm.checks((0x35410, "sub", "r3, r3, #0xa000"),
                        (0x35418, "bls", 0x35318), (0x35324, "b", 0x3498C),
                        (0x349D4, "ldr", "r2, [r4, #4]"), (0x349DC, "bne", 0x34A3C),
                        (0x349EC, "movw", "r2, #0xa002"), (0x349F4, "bhs", 0x34AA4),
                        (0x34AA4, "mov", "r0, #8"), (0x34AAC, "cmp", "r0, #0"),
                        (0x34ABC, "bl", 0x166C0))
    interface = psm.checks((0x37798, "bl", "NETUTIL_GetEtherDevName"),
                           (0x377EC, "movw", "r1, #0x8913"), (0x377F4, "bl", "ioctl"),
                           (0x37804, "tst", "r3, #1"), (0x37C24, "bl", "NETUTIL_GetEtherDevName"),
                           (0x37C2C, "movw", "r1, #0x4d3c"), (0x37C40, "bl", "sprintf"),
                           (0x37C54, "bl", "system"),
                           (0x38B20, "bl", "system"), (0x38B44, "bl", "NETUTIL_GetEtherDevName"),
                           (0x38B6C, "bl", "execl"))
    hw.require(psm.string(0x64D3C) == "ifconfig %s %s netmask %s" and
               psm.string(0x65100) == "/sbin/dhcpcd", "IPv4 configuration entrypoints")
    listener, _ = stock._ptpip_evidence(two.read_file(EXEC_PATH))
    return dict(evidence=DISASM,
                icc1=dict(node=icc1["node"], icsm_node="/dev/icsm",
                          event_bytes=event_bytes, transfer=icc1["transfers"][1],
                          notification_bytes=icc1["notification_bytes"],
                          notification_fields=icc1["notification_fields"], shared_pools=ipc["icsm"],
                          anchors=transport),
                nwa_socket=dict(path=psm_socket, type="AF_UNIX SOCK_STREAM",
                                filter_bytes=group_size, psm_filter_id=filter_id, group_index=group,
                                psm_enabled_groups=[i for i, value in enumerate(stock_filter) if value],
                                psm_anchors=receive),
                psm_launch=dict(pid_storage_va=0x86C50, initial_pid=-1, launch_pid_required=-1,
                                path=EXEC_PATH, child_argv0_null=True, child_fork_result=0,
                                reply_control=1, anchors=launch),
                dlna_selection=dict(command=0xa003, control=0, psm_peer_slot=8,
                                    peer_result_runtime=NOT_RUN, anchors=select),
                startup=dict(nwa_model_event=0x5004, nvram_update_events=[0x5005, 0x5007],
                             rootfs2_mount="/mnt/rfs2", netstart=netstart, daemons=daemons,
                             net_anchors=net_launch, nwa_anchors=startup,
                             mt6630_nvram_copy_anchor=0x412520B8, libnetutil_anchors=util_calls),
                ipv4=dict(selected_interfaces=["wlan0", "p2p0"], if_up_ioctl=0x8913,
                          p2p_selection_marker="/tmp/NETUTIL_EtherDev_Is_p2p0",
                          static_format="ifconfig %s %s netmask %s", dhcp_program="/sbin/dhcpcd",
                          network_script="/etc/init.d/network",
                          network_script_present=any("/etc/init.d/network" in fs.entries for fs in (one, two)),
                          listener=listener, anchors=interface,
                          association_and_address_assignment=NOT_RUN,
                          required_by_local_fork_predicate=False))


def summarize(parts):
    one, two = (stock.SquashFS(parts[name]) for name in stock.ROOTFS)
    paths, modules = modules_from(two)
    kernel = hw.kernel_evidence(parts["zimage"])
    resources = hw.board_resources(parts["dtb"], kernel["gic"])
    host = hw.sd_controller_contract(resources, modules["pvc_sdio"])
    mt6630 = hw.mt6630_contract(one, two, modules)
    with Disassembler() as decoder:
        host.update(host_extra(decoder, parts, host, modules["pvc_sdio"]))
        mt6630.update(wlan_extra(decoder, modules))
        rtos = rtos_ptpip(decoder, parts)
        linux = linux_ipc(decoder, one, two, rtos, parts)
    mt6630["files"] = retail_files(one, two)
    mt6630["userspace"] = hw.wlan_user_contract(one, two)
    return dict(schema_version=SCHEMA_VERSION, model="MC892", firmware="2.40",
                evidence=OFFLINE, verified_segments={name: upd.sha256(data) for name, data in parts.items()},
                kernel=kernel, sdio_nodes=resources["sdio"],
                modules={name: dict(path=paths[name], **module.metadata()) for name, module in modules.items()},
                host=dict(evidence=DISASM, **host), mt6630=mt6630, ipc=dict(rtos=rtos, linux=linux),
                acceptance=dict(native_sdio=NOT_RUN, zero_shim_ptpip=NOT_RUN,
                                ipv4_traffic=NOT_RUN, physical_camera=NOT_RUN))


def inspect(firmware, key_file):
    # The existing verified loader also supplies postboot1, which carries the
    # veneer linking the postboot5 event constructor to the program ICC queue.
    return summarize(hw.read_parts(firmware, key_file))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--firmware", type=Path,
                        default=Path(os.environ.get("S1_FIRMWARE", stock.default_firmware())))
    parser.add_argument("--key-file", type=Path, default=Path(os.environ.get("S1_KEY_FILE", hw.KEY_PATH)))
    parser.add_argument("--json", action="store_true", help="emit the versioned model blueprint")
    args = parser.parse_args(argv)
    try:
        result = inspect(args.firmware, args.key_file)
    except (OSError, ValueError, KeyError, struct.error, BadZipFile) as error:
        detail = str(error) if isinstance(error, stock.FormatError) else type(error).__name__
        parser.exit(1, f"MC892 Wi-Fi/SDIO inspection failed ({detail})\n")
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        node = result["host"]["active_node"]["node"]
        state = result["acceptance"]["zero_shim_ptpip"]
        print(f"MC892 V2.40 {node}: stock PTP/IP launch DISASM_VERIFIED, zero-shim execution {state}")


if __name__ == "__main__":
    main()
