"""Recover the MC892 V2.40 USB gadget and SDIO driver contracts in memory."""

import argparse
import json
import os
from pathlib import Path
import struct
import zlib
from zipfile import BadZipFile

import s1_rootfs_inspector as stock
from qemu.s1_hle_runner import POSTBOOT_TABLE, PROGRAM_BASE, load_sample, parse_load


KEY_PATH = Path("/home/user/github-project/lumix/S1/S1-key.txt")
MODULES = ("dwc3", "dwc3-pvc03v", "libcomposite", "usb_f_fs", "usb_mem", "pvc_sdio",
           "mtk_hif_sdio", "mtk_stp_sdio", "mtk_stp_wmt", "mtk_wmt_wifi", "wlan_gen3")
WIFI_IMAGE = "WIFI_RAM_CODE_MT6630"
WMT_PATCHES = ("mt6630_patch_e3_0_hdr.bin", "mt6630_patch_e3_1_hdr.bin")


def require(valid, context):
    if not valid:
        raise stock.FormatError(context)


def read_parts(firmware, key_file):
    _, _, parts, payload = load_sample(firmware, key_file, (*stock.PARTS, "postboot1"))
    payload.release()
    return parts


class ArmModule:
    """Read A32 instructions, symbols and their relocation targets in an ELF .ko."""

    def __init__(self, name, data):
        self.name, self.data = name, data
        self.info = stock.elf_metadata(data)
        require(self.info["machine"] == 40 and self.info["type"] == 1, f"{name}: expected ARM ET_REL")
        sections = self.info["sections"]
        self.sections = {s["name"]: s for s in sections}
        self.modinfo = self.blob(".modinfo").decode("ascii").split("\0")
        require(any(s.startswith("vermagic=3.18.18 ") for s in self.modinfo), f"{name}: kernel version")
        self.anchors = {}
        symtab = self.sections[".symtab"]
        shoff = stock._u32(data, 32)
        shentsize = struct.unpack_from("<H", data, 46)[0]

        def links(section):
            return struct.unpack_from("<4I", data, shoff + shentsize * sections.index(section) + 24)

        strindex, _, _, stride = links(symtab)
        require(stride == 16 and strindex < len(sections), f"{name}: symbol table")
        strings = self.blob(sections[strindex]["name"])
        names, self.symbols = [], {}
        for offset, value, size, info, _, sec in struct.iter_unpack("<IIIBBH", self.blob(".symtab")):
            symbol = stock._cstring(strings, offset)
            if 0 < sec < len(sections):
                target = sections[sec]["name"]
                if symbol and (info & 15) in (1, 2):
                    self.symbols[symbol] = (target, value, size)
                if info & 15 == 3:
                    symbol = target
            names.append(symbol)

        self.relocations = {}
        for section in sections:
            if section["type"] != 9:  # SHT_REL
                continue
            symid, target, _, stride = links(section)
            require(stride == 8 and symid < len(sections) and sections[symid] == symtab
                    and target < len(sections), f"{name}: relocation table")
            target_section = sections[target]["name"]
            for offset, info in struct.iter_unpack("<II", self.blob(section["name"])):
                require(info >> 8 < len(names) and offset + 4 <= sections[target]["size"],
                        f"{name}: relocation range")
                self.relocations[target_section, offset] = (info & 255, names[info >> 8])

    def blob(self, section):
        sec = self.sections.get(section)
        require(sec is not None and sec["type"] != 8, f"{self.name}: missing file section {section}")
        return stock.region(self.data, sec["offset"], sec["size"])

    def word(self, site, section=".text"):
        sec = self.sections[section]
        require(site % 4 == 0 and 0 <= site <= sec["size"] - 4,
                f"{self.name}: invalid word {section}+{site:#x}")
        return stock._u32(self.data, sec["offset"] + site)

    def check(self, subject, words=(), calls=(), *, section=".text"):
        """Bind an interpretation to words and named, relocated branches."""
        sec = self.sections[section]
        rows = self.anchors.setdefault(subject, [])
        for site, expected in words:
            found = self.word(site, section)
            require(found == expected, f"{self.name}: {subject} at {section}+{site:#x}")
            rows.append(dict(section=section, offset=site, file_offset=sec["offset"] + site, word=found))
        for site, target in calls:
            word = self.word(site, section)
            rel = self.relocations.get((section, site))
            require(rel in ((28, target), (29, target)) and (word >> 25) & 7 == 5,
                    f"{self.name}: {subject} branch at {section}+{site:#x} to {target}")
            rows.append(dict(section=section, offset=site, file_offset=sec["offset"] + site,
                             word=word, relocation=rel[0], target=target))

    def accesses(self, subject, sites, section=".text"):
        """Decode immediate positive-offset A32 LDR/STR accesses at verified MMIO bases."""
        rows = []
        for site in sites:
            word = self.word(site, section)
            require(word & 0x0FE00000 == 0x05800000, f"{self.name}: MMIO access at {site:#x}")
            self.check(subject, ((site, word),), section=section)
            rows.append(dict(offset=word & 0xFFF, instruction=site, section=section,
                             width=4, operation="read" if word & (1 << 20) else "write"))
        return rows

    def metadata(self):
        return {"bytes": self.info["size"], "sha256": self.info["sha256"],
                "module_info": [s for s in self.modinfo if s.startswith(("alias=", "depends=", "parmtype="))],
                "anchors": self.anchors}


def fdt_nodes(data):
    """Read FDT property values without flattening away parents or node addresses."""
    magic, total, start, strings, _, version, _, _, strings_size, size = struct.unpack(
        ">10I", stock.region(data, 0, 40))
    require(magic == 0xD00DFEED and version >= 17 and
            40 <= min(start, strings) and max(start + size, strings + strings_size) <= total <= len(data),
            "invalid MC892 FDT header")
    tree, names = stock.region(data, start, size), stock.region(data, strings, strings_size)
    nodes, stack, pos = {}, [], 0
    while pos < size:
        tag, = struct.unpack(">I", stock.region(tree, pos, 4))
        pos += 4
        if tag == 1:
            name = stock._cstring(tree, pos)
            require(bool(name) == bool(stack), "invalid FDT node name or root")
            stack.append(name)
            path = "/".join(stack) or "/"
            require(path not in nodes, "duplicate FDT node")
            nodes[path] = {}
            pos = (pos + len(name) + 4) & ~3
        elif tag == 2 and stack:
            stack.pop()
        elif tag == 3 and stack:
            length, name = struct.unpack(">II", stock.region(tree, pos, 8))
            pos += 8
            props = nodes["/".join(stack) or "/"]
            name = stock._cstring(names, name)
            require(name not in props, "duplicate FDT property")
            props[name] = stock.region(tree, pos, length)
            pos = (pos + length + 3) & ~3
        elif tag == 9 and not stack and "/" in nodes:
            return nodes
        else:
            require(tag == 4, "invalid FDT structure")
    raise stock.FormatError("missing FDT end tag")


def _cells(value, length):
    require(len(value) % (length * 4) == 0, "invalid FDT cell count")
    return list(struct.iter_unpack(f">{length}I", value))


def board_resources(data, gic):
    nodes = fdt_nodes(data)
    root = nodes["/"]
    two = b"\0\0\0\x02"
    require(root.get("compatible") == b"panasonic,pvc03v\0" and
            root.get("#address-cells") == root.get("#size-cells") == two, "unexpected MC892 root cells")

    def matching(compatible):
        return [(path, props) for path, props in nodes.items()
                if compatible.encode() in props.get("compatible", b"").split(b"\0")]

    def windows(props):
        return [{"base": hi << 32 | lo, "bytes": sh << 32 | sl}
                for hi, lo, sh, sl in _cells(props["reg"], 4)]

    (gic_path, interrupt_controller), = matching("arm,cortex-a7-gic")
    parent = interrupt_controller["phandle"]
    require(root.get("interrupt-parent") == parent and
            interrupt_controller.get("#interrupt-cells") == b"\0\0\0\x03", "unexpected GIC binding")

    def describe(path, props):
        require(props.get("interrupt-parent", parent) == parent, "peripheral has a different IRQ parent")
        irqs = []
        for spec in _cells(props["interrupts"], 3):
            kind, index, sense = spec
            require(kind == 0 and sense in (1, 4) and index < 988, "unsupported GIC SPI specifier")
            irqs.append(dict(dt_cells=spec, intid=index + gic["spi_offset"], qemu_gpio_index=index,
                             sense="level_high" if sense == 4 else "edge_rising"))
        return dict(node=path, reg=windows(props), interrupts=irqs,
                    status=props.get("status", b"okay\0").rstrip(b"\0").decode())

    (glue_path, glue), = matching("panasonic,pvc03v-dwc3")
    (core_path, core), = matching("synopsys,dwc3")
    require(core_path.rpartition("/")[0] == glue_path and glue.get("ranges") == b"" and
            glue.get("#address-cells") == glue.get("#size-cells") == two and
            glue.get("interrupt-parent", parent) == parent, "unexpected DWC3 parent bus")
    require(core.get("dr_mode") == b"peripheral\0", "unexpected retail DWC3 role")
    resources = {"gic": dict(node=gic_path, reg=windows(interrupt_controller), **gic),
                 "glue": describe(glue_path, glue), "dwc3": describe(core_path, core), "sdio": []}
    resources["dwc3"]["dr_mode"] = "peripheral"
    dependencies = ("clocks", "resets", "phys", "usb-phy", "extcon", "vbus-supply", "maximum-speed")
    for key, props in (("glue", glue), ("dwc3", core)):
        resources[key]["present_dependency_properties"] = [name for name in dependencies if name in props]
    for path, props in matching("panasonic,sdhci"):
        [(frequency,)] = _cells(props["max-frequency"], 1)
        resources["sdio"].append(dict(**describe(path, props), max_frequency=frequency))
    require(len(resources["sdio"]) == 3, "expected three retail SDIO nodes")
    return resources


def kernel_evidence(zimage):
    image, info = stock._unpack_zimage(zimage)
    layout, symbols = stock.recover_kallsyms(image)
    addresses = {name: addr for addr, _, name in symbols}
    image_va = 0xC0008000
    names = ("gic_irq_domain_xlate", "gic_routable_irq_domain_xlate", "gic_of_init", "pvc_map_io",
             "of_platform_populate", "usb_add_gadget_udc", "sdio_register_driver",
             "_stext", "__start_rodata", "__end_rodata", "__mmap_switched")
    require(all(name in addresses for name in names), "retail kernel symbols missing")
    xlate, route = (addresses[name] for name in names[:2])
    stock._check_arm_words(image, ((xlate + 0x24 - image_va, 0xE5926004, 0xE2866010, 0xE58C6000,
                                    0xE5926000, 0xE3560000),
                                   (xlate + 0x50 - image_va, 0xE59EC00C, 0xE12FFF3C),
                                   (route + 8 - image_va, 0xE5932000, 0xE2822010, 0xE5832000),
                                   (0xC0398DA4 - image_va, route), (0xC03AE750 - image_va, route)))
    switch = addresses["__mmap_switched"] - image_va
    stock._check_arm_words(image, ((switch, 0xE28F3040, 0xE8B300F0), (switch + 0x20, 0xE1560007, 0x3486B004)))
    _, data, bss, end = struct.unpack("<4I", stock.region(image, switch + 0x48, 16))
    return dict(linux=info["linux"], image_sha256=info["kernel_sha256"], kallsyms=layout,
                symbols={name: addresses[name] for name in names},
                image_ranges=dict(text=(addresses["_stext"], addresses["__start_rodata"]),
                                  rodata=(addresses["__start_rodata"], addresses["__end_rodata"]),
                                  data=(data, bss), bss=(bss, end)),
                gic=dict(spi_offset=stock._a32_immediate(stock._u32(image, xlate + 0x28 - image_va)) +
                         stock._a32_immediate(stock._u32(image, route + 0xC - image_va)),
                         spi_xlate_va=xlate, routable_xlate_va=route,
                         routable_xlate_references=(0xC0398DA4, 0xC03AE750)))


def dwc3_contract(resources, modules):
    glue, core = modules["dwc3-pvc03v"], modules["dwc3"]
    glue.check("parent_platform_population", ((0x20, 0xE59000D0), (0x28, 0xE1A03004)),
               ((0x08, "of_platform_depopulate"), (0x2C, "of_platform_populate")))
    # The complete glue .text is two functions plus a relocated error string.
    require(len(glue.blob(".text")) == 0x50 and set(glue.symbols[name][0]
            for name in ("pdwc3_probe", "pdwc3_remove")) == {".text"} and
            {(site, target) for (section, site), (kind, target) in glue.relocations.items()
             if section == ".text" and kind in (28, 29)} ==
            {(0x08, "of_platform_depopulate"), (0x2C, "of_platform_populate"), (0x40, "dev_err")},
            "unexpected register/call path in DWC3 parent glue")
    core.check("resource_and_role", ((0x640, 0xE3A01B01), (0x648, 0xE3A02000),
               (0x670, 0xE3A01C02), (0x680, 0xE3A02000), (0x6BC, 0xE3070FFF),
               (0x6F0, 0xE2922CC1), (0x724, 0xE58402D8), (0x72C, 0xE2522CC1),
               (0xA18, 0xE3A03002), (0xA20, 0xE58432DC), (0x5D0, 0xE3C66A03), (0x5DC, 0xE1863607)),
               ((0x658, "platform_get_resource"), (0x698, "platform_get_resource"),
                (0x6FC, "devm_ioremap_resource"), (0x774, "of_usb_get_dr_mode"),
                (0x1134, "dwc3_set_mode"), (0x113C, "dwc3_gadget_init")))
    core.check("core_and_phy_reset", ((0xA28, 0xE5916020), (0x1228, 0x55330000),
               (0xA40, 0xE1A03826), (0xA8C, 0xE3A00F7D), (0xAA8, 0xE3A03101),
               (0xAB0, 0xE5813604), (0xAD0, 0xE5916604), (0xAE8, 0xE3160101),
               (0xB38, 0xE3863B02), (0xB78, 0xE3863102), (0xBB8, 0xE3863102),
               (0xBD8, 0xE59402C4), (0xBF4, 0xE59402C8), (0xC10, 0xE59432CC),
               (0xC40, 0xE3C63B02), (0xF40, 0x03A06065), (0xF4C, 0xE2566001),
               (0xF84, 0xE3C63102), (0xFC4, 0xE3C63102), (0xFDC, 0xE3A06065),
               (0x1260, 0x066665B0), (0xE80, 0xE3C53701), (0xECC, 0xE5823000)),
               ((0xA94, "msecs_to_jiffies"),))
    core.check("hardware_capability_fields", ((0x950, 0xE7E587D8), (0xA70, 0xE3130003),
               (0xC8C, 0xE7E12C52), (0xCB4, 0xE7E42951), (0xCB8, 0xE7E51651), (0xCC0, 0xE0622001)))
    core.check("event_producer_and_ack", ((0x14, 0xE3A04C03), (0x34, 0xE5973018),
               (0x58, 0xE597301C), (0x60, 0xE2842004), (0x84, 0xE2842008), (0xA4, 0xE284300C),
               (0xAC, 0xE5828000), (0xC4, 0xE2844010), (0x9C8, 0xE3A01C01),
               (0x1454, 0xE3A06FC3), (0x1490, 0xE30F2FFC), (0x14D4, 0xE3883102),
               (0x3390, 0xE7922003), (0x339C, 0xE3130001), (0x33A4, 0xE7E420D3),
               (0x33D8, 0xE7E32352), (0x34DC, 0xE203300F), (0x34EC, 0x3504), (0x34F0, 0x3510),
               (0x34F4, 0x351C), (0x34F8, 0x37D4), (0x34FC, 0x372C), (0x3500, 0x3778),
               (0x3528, 0xE593660C), (0x3540, 0xE2062007), (0x3944, 0xE6EF3073),
               (0x395C, 0xE3A03004), (0x3960, 0xE5823000), (0x39A8, 0xE3C53102)),
               ((0x33CC, "dwc3_ep0_interrupt"),))
    core.check("endpoint_doorbell", ((0x23F0, 0xE1A01201), (0x240C, 0xE2815C07),
               (0x2410, 0xE285C008), (0x2434, 0xE2852004), (0x245C, 0xE5823000),
               (0x2464, 0xE285500C), (0x2474, 0xE3873B01), (0x2480, 0xE5823000),
               (0x2488, 0xE3A07F7D), (0x24B8, 0xE3160B01), (0x24C0, 0xE2160902),
               (0x2FE0, 0xE3A02009), (0x30B4, 0xE3A02001), (0x30E8, 0xE3A02002),
               (0x315C, 0xE5813620), (0x25A8, 0x03A02007), (0x2654, 0xE7E65855), (0x26E4, 0xE3862C09),
               (0x26F0, 0xE3822008)), ((0x2FF0, "dwc3_send_gadget_ep_cmd"),
                (0x30BC, "dwc3_send_gadget_ep_cmd"), (0x30F8, "dwc3_send_gadget_ep_cmd"),
                (0x27E0, "usb_gadget_map_request")))
    core.check("gadget_bind_and_ep0", ((0x3C90, 0xE3A03080), (0x3D60, 0xE5813600),
               (0x4054, 0xE3A01008), (0x40A8, 0xE3A01010), (0x4118, 0xE3A01C02),
               (0x1D94, 0xE3013E1F), (0x1D9C, 0xE5803608), (0x4CB0, 0xE3A0C020),
               (0x4CB8, 0xE3A01008), (0x4CC0, 0xE3A01000), (0x4550, 0xE5813004),
               (0x4558, 0xE5812000), (0x455C, 0xE5813008), (0x4564, 0xE3833B03),
               (0x4568, 0xE3833003), (0x456C, 0xE581300C), (0x4594, 0xE3A02006)),
               ((0x3C98, "request_threaded_irq"), (0x41BC, "usb_add_gadget_udc"),
                (0x3E08, "dwc3_ep0_out_start"), (0x4598, "dwc3_send_gadget_ep_cmd")))
    core.check("run_stop_and_bulk_trb", ((0x136C, 0xE3853102), (0x1380, 0xE3C73102),
               (0x13A8, 0xE5813604), (0x13E8, 0xE2070501), (0x1D04, 0xE3A01C02), (0x2AEC, 0xE3C234FF)))

    start = stock._a32_immediate(core.word(0x6F0))
    regs = {name: start + core.word(site) % 0x1000 for name, site in (
        ("GSNPSID", 0xA28), ("GCTL", 0xB48), ("GUSB3PIPECTL0", 0xB88), ("GUSB2PHYCFG0", 0xBC8),
        ("DCFG", 0x3D60), ("DCTL", 0xAB0), ("DEVTEN", 0x1D9C), ("DSTS", 0x3528), ("DALEPENA", 0x315C))}
    event_base = start + stock._a32_immediate(core.word(0x14))
    endpoint_base = start + stock._a32_immediate(core.word(0x240C))
    base = resources["dwc3"]["reg"][0]["base"]
    end = base + resources["dwc3"]["reg"][0]["bytes"]
    composite, ffs = modules["libcomposite"], modules["usb_f_fs"]
    composite.check("configfs_udc_bind", ((0x4B14, 0xE5D43000), (0x4B44, 0xE1A00004)),
                    ((0x4B4C, "udc_attach_driver"), (0x11B8, "usb_gadget_probe_driver")))
    ffs.check("functionfs_registration", calls=((4, "usb_function_register"),), section=".init.text")
    ffs.check("functionfs_user_io", calls=((0xA40, "__copy_from_user"),))
    require(all(name in ffs.symbols for name in ("ffs_ep0_write", "ffs_func_setup", "ffs_func_set_alt")),
            "FunctionFS EP0/alternate-setting path missing")
    modules["usb_mem"].check("user_buffer_allocator", ((0x10, 0xE3510201), (0x24, 0xE3510211)),
                            ((0x80, "__copy_from_user"), (0x94, "__kmalloc"), (0xD4, "__copy_to_user")))
    return dict(mmio=dict(base=base, end=end, core_ioremap=(base + start, end),
                          xhci_resource=(base, base + stock._a32_half(core.blob(".text"), 0x6BC, 0) + 1),
                          offsets=regs, global_params=[0xC140 + 4 * i for i in range(8)] + [0xC600]),
                intid=resources["dwc3"]["interrupts"][0]["intid"],
                glue=dict(probe="of_platform_populate", remove="of_platform_depopulate",
                          clock_reset_phy_api_calls=[], mapped_registers=[], requested_interrupts=[]),
                reset=dict(snpsid_high=core.word(0x1228), snpsid_mask=0xFFFF0000,
                           device_soft_reset=stock._a32_immediate(core.word(0xAA8)),
                           device_reset_timeout_ms=stock._a32_immediate(core.word(0xA8C)),
                           core_soft_reset=stock._a32_immediate(core.word(0xB38)),
                           phy_soft_reset=stock._a32_immediate(core.word(0xB78)),
                           settle_iterations=(100, 100), peripheral_prtcap=2 << 12,
                           run_stop=stock._a32_immediate(core.word(0x136C)),
                           device_halted=stock._a32_immediate(core.word(0x13E8))),
                event_ring=dict(GEVNTADRLO=event_base, GEVNTADRHI=event_base+4,
                                GEVNTSIZ=event_base+8, GEVNTCOUNT=event_base+12,
                                stride=stock._a32_immediate(core.word(0xC4)),
                                ring_bytes=stock._a32_immediate(core.word(0x9C8)),
                                ring_count_hwp1_bits=(20, 15), irq_mask=stock._a32_immediate(core.word(0x14D4)),
                                count_mask=stock._a32_half(core.blob(".text"), 0x1490, 2),
                                ack_bytes=stock._a32_immediate(core.word(0x395C)),
                                device_dispatch={"disconnect": 0, "reset": 1, "connect_done": 2,
                                                 "link_state": 3, "wakeup": 4, "hibernation": 5},
                                device_enable=stock._a32_half(core.blob(".text"), 0x1D94, 3),
                                endpoint_number_bits=(5, 1), endpoint_event_bits=(9, 6)),
                endpoint=dict(DEPCMDPAR2=endpoint_base, DEPCMDPAR1=endpoint_base+4,
                              DEPCMDPAR0=endpoint_base+8, DEPCMD=endpoint_base+12,
                              stride=16, write_order=("PAR0", "PAR1", "PAR2", "CMD"),
                              cmdact=stock._a32_immediate(core.word(0x2474)),
                              error_mask=stock._a32_immediate(core.word(0x24C0)),
                              poll_iterations=stock._a32_immediate(core.word(0x2488)),
                              commands={"set_ep_config": 1, "set_transfer_resource": 2, "set_stall": 4,
                                        "clear_stall": 5, "start_transfer": 6, "update_transfer": 7,
                                        "end_transfer": 8, "start_config": 9}, resource_index_bits=(22, 16),
                              intid_requested_at="gadget_bind", ep0_phys=(0, 1),
                              setup_bytes=stock._a32_immediate(core.word(0x4CB8)),
                              dma=dict(trb_bytes=stock._a32_immediate(core.word(0x40A8)),
                                       trb_words=("buf_lo", "buf_hi", "size", "control"),
                                       epn_trb_pool_bytes=stock._a32_immediate(core.word(0x1D04)),
                                       length_mask=0xFFFFFF, hwo=1, lst=2, chn=4, isp_imi=0x400, ioc=0x800,
                                       trbctl=dict(normal=1, setup=2, status2=3, status3=4, control_data=5),
                                       ep0_bounce_bytes=stock._a32_immediate(core.word(0x4118)))),
                gadget=dict(configfs_attach=0x4B4C, udc_registration=0x41BC,
                            ffs_functions={name: ffs.symbols[name][1] for name in
                                           ("ffs_ep0_write", "ffs_func_setup", "ffs_func_set_alt")}))


def sd_controller_contract(resources, host):
    host.check("probe_channel_and_resources", ((0x1C, 0xE5923004), (0x20, 0xE59A2000), (0x24, 0xE1530002),
               (0x2C, 0x12833001), (0x30, 0x15823004), (0x38, 0xE3A02000), (0x44, 0xE3A01000),
               (0x54, 0xE3A01001), (0x90, 0xE3A00B01), (0x148, 0xE3A02A01), (0x194, 0xE3A02007),
               (0x1A0, 0xE3A020EE), (0x1AC, 0xE30F2FE7), (0x1C0, 0xE3822080), (0x338, 0x66)),
               ((0x40, "platform_get_resource"), (0x50, "platform_get_irq"), (0x60, "platform_get_irq"),
                (0xAC, "__request_region"), (0x100, "of_property_read_u32_array"), (0x168, "__arm_ioremap"),
                (0x1EC, "request_threaded_irq"), (0x220, "request_threaded_irq"), (0x26C, "mmc_add_host")),
               section=".init.text")
    require(stock._cstring(host.blob(".rodata.str1.1"), host.word(0x338, ".init.text")) == "max-frequency",
            "SDIO clock source property changed")
    host.check("clock_and_bus_width", ((0x31C, 0xE3130901), (0x33C, 0xE3C33C01), (0x374, 0xE3833C01),
               (0xED0, 0xE3A0900A), (0xED4, 0xE3A08002), (0xEF0, 0xE1A08088), (0xEFC, 0xE3881C01),
               (0xF30, 0xE30830EE), (0xF34, 0xE3520002), (0xF38, 0x03A030EE)))
    host.check("command_response_and_pio", ((0x20, 0xE5945030), (0x30, 0xE35C0008), (0xC0, 0xE1833805),
               (0xCC, 0xE20C303F), (0x588, 0xE3530035), (0x62C, 0x03866B11), (0x64C, 0x13866B06),
               (0x6AC, 0xE0030392), (0x6B0, 0xE2133007), (0x8CC, 0xE1D830B4), (0x8D8, 0xE1D830B6),
               (0x8F4, 0xE3E03001), (0xC08, 0xEAFFFFF8), (0xC4C, 0xEAFFFFF8),
               (0xC70, 0xE1E01003), (0xC98, 0xE1E01008), (0xD84, 0xE3180001)),
               ((0x974, "mod_timer"), (0xD7C, "mmc_request_done")))
    host.check("dma_single_address_and_completion", ((0x718, 0xE3003101), (0x780, 0xE3A02002),
               (0x794, 0xE3130C02), (0x840, 0xE599C018), (0x844, 0xE12FFF3C), (0x854, 0xE1C321D0),
               (0x87C, 0x03A02031), (0x9A0, 0x00010031), (0x9EC, 0xE3550001),
               (0x9F0, 0x13A05802), (0x9F4, 0x03A05801), (0xA3C, 0xE1E00005), (0xA48, 0xE1E05005),
               (0xB14, 0xE31B0001), (0xB8C, 0xE3A02001), (0xB98, 0xE31B0004)),
               ((0x800, "page_address"), (0x818, "sg_next")))
    require(host.relocations.get((".text", 0x99C)) == (2, "arm_dma_ops"), "SDIO DMA ops literal changed")
    mmio = {}
    for name, sites in {
            "command": (0x97C,), "argument_lo": (0x8D0,), "argument_hi": (0x8DC,),
            "stop_control": (0x6EC,), "block_count": (0x6F8,), "response": (0x20, 0xA8, 0xB0),
            "info1": (0x660, 0x938, 0xA60, 0xC74), "info2": (0x668, 0x960, 0xA68, 0xC90),
            "info1_mask": (0x6D4, 0x950), "info2_mask": (0x6E0, 0xB60), "clock": (0x334, 0xF04),
            "block_size": (0x6C8,), "bus_option": (0x698, 0xF48), "fifo": (0xBFC, 0xC48),
            "sdio_irq_enable": (0x2F8,), "sdio_status": (0x2DC, 0xA70, 0xC9C),
            "sdio_mask": (0x2EC,), "dma_mode": (0x710, 0x784), "fifo_mode": (0x71C, 0x78C),
            "extended_status": (0x670, 0x678), "dma_config": (0x884,), "dma_kick": (0xB90,),
            "dma_completion": (0x9FC, 0xA10), "dma_address_lo": (0x890,),
    }.items():
        mmio[name] = host.accesses("register_accesses", sites)
    mmio["init"] = host.accesses("register_accesses", (0x188, 0x198, 0x1A4, 0x1B0, 0x1B8, 0x1C4),
                                section=".init.text")
    enabled = [node for node in resources["sdio"] if node["status"] == "okay"]
    require(len(enabled) == 1 and "parmtype=ch:int" in host.modinfo, "ambiguous retail SDIO channel 0")
    return dict(active_channel=0, active_node=enabled[0],
                request_region_bytes=stock._a32_immediate(host.word(0x90, ".init.text")),
                ioremap_bytes=stock._a32_immediate(host.word(0x148, ".init.text")),
                register_access=mmio, request=dict(cmd52=52, cmd53=53, arg_halves=(0x10, 0x18),
                                                   response_stride=8, command_done=1, data_end=4,
                                                   sdio_pending=1, status_ack="write_zero_to_clear"),
                dma=dict(address_bits_written=32, format="single_dma_address_from_first_mapped_sg",
                         alignment_bytes=8, address_register=mmio["dma_address_lo"][0]["offset"],
                         config_register=mmio["dma_config"][0]["offset"],
                         config_to_card=stock._a32_immediate(host.word(0x87C)), config_from_card=host.word(0x9A0),
                         kick_register=mmio["dma_kick"][0]["offset"], kick_value=1,
                         completion_error_register=mmio["dma_completion"][1]["offset"],
                         completion_ok_register=mmio["dma_completion"][0]["offset"],
                         write_done_mask=stock._a32_immediate(host.word(0x9F4)),
                         read_done_mask=stock._a32_immediate(host.word(0x9F0)),
                         pio_fifo_offset=mmio["fifo"][0]["offset"], pio_fifo_word_bytes=4))


def wifi_sections(data, magic, chunk_bytes):
    """Decode the divided MTKW image layout consumed by wlanAdapterStart."""
    ident, checksum, count, reserved = struct.unpack("<4I", stock.region(data, 0, 16))
    require(ident == magic and zlib.crc32(data[8:]) == checksum, "MT6630 WLAN image signature/CRC")
    require(0 < count <= (len(data) - 16) // 16 and chunk_bytes > 0, "MT6630 WLAN section count")
    result = []
    for i, (offset, flags, size, target) in enumerate(struct.iter_unpack(
            "<4I", stock.region(data, 16, count * 16))):
        require(offset >= 16 + count * 16 and size and size <= len(data) - offset and
                all(offset >= r["offset"] + r["bytes"] or offset + size <= r["offset"] for r in result),
                "MT6630 WLAN section extent")
        result.append(dict(offset=offset, reserved_word=flags, bytes=size, target=target,
                           chunks=(size + chunk_bytes - 1) // chunk_bytes,
                           last_chunk=(size - 1) % chunk_bytes + 1,
                           config_mode=0x80000009 if i == 0 else 0x80000001))
    return dict(bytes=len(data), sha256=stock.upd.sha256(data), magic=ident, crc32=checksum,
                reserved_header=reserved, sections=result)


def mt6630_contract(root1, root2, modules):
    hif, stp, wmt, wifi, wlan = (modules[name] for name in
        ("mtk_hif_sdio", "mtk_stp_sdio", "mtk_stp_wmt", "mtk_wmt_wifi", "wlan_gen3"))
    hif.check("sdio_host_core", calls=((0x13CC, "sdio_enable_func"), (0x143C, "sdio_set_block_size"),
              (0x2834, "sdio_claim_irq"), (0x2E64, "sdio_register_driver"),
              (0xDC0, "sdio_readl"), (0xEEC, "sdio_writel"), (0xFFC, "sdio_readsb"), (0x111C, "sdio_writesb")))
    table, address, size = hif.symbols["__mod_sdio__mtk_sdio_id_tbl_device_table"]
    ids = list(struct.iter_unpack("<BxHH2xI", stock.region(hif.blob(table), address, size)))
    require((0xFF, 0x037A, 0x6630, 0) in ids and ids[-1] == (0, 0, 0, 0), "MT6630 SDIO ID table")
    stp.check("sdio_ownership_and_transport", ((0x18E4, 0xE3A01005), (0x18E8, 0xE3A02002),
              (0x193C, 0xE3A01004), (0x196C, 0xE3130C01), (0x19D8, 0xE3A01014), (0x19DC, 0xE30F2FFE),
              (0xB18, 0xE3A01018), (0x2724, 0xE3A0101C), (0x2728, 0xE3570C02)),
              ((0x18F4, "mtk_wcn_hif_sdio_writeb"), (0x1944, "mtk_wcn_hif_sdio_readl"),
               (0x19D0, "mtk_wcn_hif_sdio_enable_irq"), (0x19E0, "mtk_wcn_hif_sdio_writel"),
               (0xB20, "mtk_wcn_hif_sdio_write_buf"), (0x2744, "mtk_wcn_hif_sdio_read_buf")))
    block_size, vendor, device, function, _ = struct.unpack("<HHHBB", stock.region(stp.blob(".rodata"), 0x334, 8))
    require((vendor, device, function, block_size) == (0x037A, 0x6630, 2, 512), "STP SDIO client tuple")
    wmt.check("combo_rom_patch_handshake", ((0xCB54, 0xE3A0201C), (0xCC78, 0xE244401C),
              (0xCC6C, 0xE3A01FFA), (0xCCC4, 0xE3A01014), (0xCD08, 0xE3A01008),
              (0xCD44, 0xE28A1080), (0xCD64, 0xE28A0094), (0xCD6C, 0xE3A02004),
              (0xCE2C, 0xE59F1A44), (0xCED4, 0xE3A02003), (0xCEEC, 0x13A02002),
              (0xCEF0, 0x03A02001), (0xCF24, 0xE3A02005), (0xCF3C, 0xE282B005),
              (0xCFC0, 0xE3A01005), (0xD010, 0xE28B10A9)),
              ((0x3E08, "mtk_wcn_hif_sdio_wmt_control"), (0xCB30, "wmt_ctrl"),
               (0xCB70, "osal_memcpy"), (0xCCD4, "wmt_core_tx"), (0xCD10, "wmt_core_rx"),
               (0xCDB4, "wmt_core_tx"), (0xCDF4, "wmt_core_rx"), (0xCF4C, "wmt_core_tx"),
               (0xCFC8, "wmt_core_rx"), (0xD014, "osal_memcmp")))
    wifi.check("wmt_wifi_power", calls=((0x120, "mtk_wcn_wmt_func_on"),))
    wlan.check("read_firmware_and_divide", ((0x76D0, 0xE5982000), (0x83F4, 0x574B544D),
               (0x76E0, 0xE2880008), (0x76E4, 0xE24A1008), (0x76EC, 0xE5983004),
               (0x7700, 0xE5983008), (0x7714, 0xE59A101C), (0x771C, 0xE59A2018),
               (0x7758, 0xE2803B02), (0x775C, 0xE59A2010), (0x7770, 0x33A01B02), (0x34308, 0xE7961109)),
               ((0x34310, "request_firmware"), (0x76E8, "wlanCRC32"), (0x7720, "wlanImageSectionConfig"),
                (0x777C, "wlanImageSectionDownload"), (0x780C, "wlanConfigWifiFunc")))
    wlan.check("wifi_bootrom_commands", ((0x338C, 0xE3540B02), (0x3404, 0xE3A02903),
               (0x340C, 0xE3E0105F), (0x3424, 0xE5402004), (0x3428, 0xE5402001),
               (0x367C, 0xE3A03014), (0x3698, 0xE58C600C), (0x36A4, 0xE3A03902),
               (0x36A8, 0xE58C9008), (0x36B0, 0xE3A03001), (0x36C0, 0x13A03106),
               (0x36C4, 0x03A03126), (0x36C8, 0xE58C3010), (0x36D0, 0xE5CC0007),
               (0x35AC, 0xE3A01000), (0x35B4, 0xE3A0300C), (0x35C4, 0xE5DD3010),
               (0x35C8, 0xE3530001), (0x35D0, 0xE5DD3011), (0x35D4, 0xE1530005),
               (0x35DC, 0xE5DD0014), (0x35E0, 0xE3500000), (0x3924, 0xE3A03010),
               (0x3948, 0xE3A02902), (0x3950, 0xE3A02002), (0x7800, 0xE3A01000),
               (0x7808, 0xE1A02001), (0x20354, 0xE3A01034), (0x7878, 0xE3A01000),
               (0x78DC, 0xE3130602), (0x7828, 0xE3008201), (0x7954, 0xE3A0000A),
               (0x267F8, 0xE3A01090), (0x26874, 0x06FF5075), (0x26878, 0x11A05825),
               (0x2698C, 0x13A01054), (0x26990, 0x03A01050), (0x4D08C, 0x239C)),
               ((0x3440, "nicTxInitCmd"), (0x3728, "nicTxInitCmd"), (0x3758, "wlanImageSectionDownloadStatus"),
                (0x35B8, "nicRxWaitResponse"), (0x20368, "kalDevPortWrite"), (0x787C, "kalDevRegRead"),
                (0x26804, "kalDevRegRead"), (0x269A0, "kalDevPortRead"), (0x4D050, "mtk_wcn_hif_sdio_client_reg"),
                (0x4D350, "mtk_wcn_hif_sdio_readl"), (0x4D6C0, "mtk_wcn_hif_sdio_write_buf")))
    wlan_vendor, wlan_device, wlan_function, wlan_block_size = struct.unpack(
        "<4H", stock.region(wlan.blob(".data"), 0x23B0, 8))
    require((wlan_vendor, wlan_device, wlan_function, wlan_block_size) == (vendor, device, 1, block_size),
            "WLAN SDIO client tuple")
    require((WIFI_IMAGE + "\0").encode() in wlan.data, "WLAN firmware filename missing")
    file = "/lib/firmware/" + WIFI_IMAGE
    require(root1.entries[file].target == "/mnt/rfs2" + file, "WLAN rootfs1 firmware symlink changed")
    chunk_bytes = stock._a32_immediate(wlan.word(0x338C))
    image = wifi_sections(root2.read_file(file), wlan.word(0x83F4), chunk_bytes)
    patch_header = stock._a32_immediate(wmt.word(0xCB54))
    patch_chunk = stock._a32_immediate(wmt.word(0xCC6C))
    patches = {}
    for filename in WMT_PATCHES:
        data = root2.read_file("/lib/firmware/" + filename)
        require(len(data) > patch_header and root1.entries["/lib/firmware/" + filename].target ==
                "/mnt/rfs2/lib/firmware/" + filename, "MT6630 patch file/symlink changed")
        payload_bytes = len(data) - patch_header
        patches[filename] = dict(bytes=len(data), sha256=stock.upd.sha256(data),
                                 payload_bytes=payload_bytes, fragments=(payload_bytes + patch_chunk-1)//patch_chunk)
    data_base = wmt.word(0xD7F4)
    require(wmt.relocations.get((".text", 0xD7F4)) == (2, ".data") and
            wmt.relocations.get((".text", 0xD86C)) == (2, ".data"), "WMT command template relocation changed")
    wmt_data = wmt.blob(".data")
    patch_commands = [dict(tx=stock.region(wmt_data, tx, 20).hex(), rx=stock.region(wmt_data, rx, 8).hex())
                      for tx, rx in ((data_base + 108, data_base + 128), (wmt.word(0xD86C), wmt.word(0xD878)))]
    return dict(sdio_id=dict(vendor=vendor, device=device),
                stp=dict(function=function, block_bytes=block_size, ownership_write8=(5, 2),
                         ownership_poll32=(4, 0x100), interrupt_enable=(0x14, 0xFFFE),
                         tx_port=0x18, rx_port=0x1C),
                wmt_patch=dict(files=patches, header_bytes=patch_header, fragment_bytes=patch_chunk,
                               address_commands=patch_commands, second_address_field=dict(offset=12, bytes=4),
                               fragment_prefix=stock.region(wmt_data, data_base + 164, 5).hex(),
                               fragment_ack=stock.region(wmt_data, data_base + 169, 5).hex(),
                               stages=dict(first=1, middle=2, last=3)),
                wlan=dict(file=file, **image, function=wlan_function, block_bytes=wlan_block_size,
                          chunk_bytes=chunk_bytes, tx_port=0x34,
                          envelope=dict(length_le16=0, queue_le16=2, command_u8=4, packet_type_u8=5, sequence_u8=7),
                          config=dict(bytes=20, queue=0x8000, command=1, packet_type=0xA0,
                                      target_offset=8, length_offset=12, mode_offset=16),
                          config_ack=dict(rx_port_index=0, rx_port=0x50, rx_length_register=0x90,
                                          rx_length_bits=(15, 0), bytes=12, event_id=1,
                                          event_offset=4, seq_offset=5, status_offset=8, status_ok=0),
                          data_packet=dict(queue=0xC000, command=0, packet_type=0xA0, payload_offset=8,
                                           alignment=4),
                          start=dict(bytes=16, queue=0x8000, command=2, packet_type=0xA0,
                                     override_start=0, start_address=0),
                          ready=dict(register=0, mask=stock._a32_immediate(wlan.word(0x78DC)),
                                     iterations=513, delay_ms=10)))


def check_script(fs, path, ordered_lines):
    lines = [line.strip() for line in fs.read_file(path).decode("ascii").splitlines()]
    matches, cursor = [], 0
    for expected in ordered_lines:
        try:
            line = lines.index(expected, cursor)
        except ValueError as error:
            raise stock.FormatError(f"retail script flow changed: {path}") from error
        matches.append(dict(line=line + 1, text=lines[line]))
        cursor = line + 1
    return matches


def _user_calls(blob, calls, words=()):
    sections = stock.elf_metadata(blob)["sections"]
    plt = stock._arm_plt(blob, {"sections": sections})
    stock._check_arm_words(blob, words, sections)
    for site, name in calls:
        stock._check_plt_call(blob, sections, plt, site, name)
    return sections, plt


def rtos_mode_transport(program, post1, post5, builders):
    """Trace the mode builders through the installed RTOS ICC2 send callback."""
    bases = []
    for index, blob in ((0, post1), (4, post5)):
        _, destination, base, size = struct.unpack_from("<4I", program, POSTBOOT_TABLE + 16 * index)
        require(size == len(blob) and destination == base, "unexpected postboot load row")
        bases.append(base)
    veneer_base, post_base = bases
    load = parse_load(post5, post_base)
    init = stock._thumb_bl_target(post5, 0x69560)
    install = stock._thumb_bl_target(post5, init + 4)
    callbacks = stock._u32(post5, stock._thumb_literal(post5, init, 0))
    dest, end = load["copy_destination"]
    require(dest <= callbacks <= end - 136, "USB callback table outside copied data")
    table = load["copy_source_offsets"][0] + callbacks - dest
    convert, start = (stock._u32(post5, table + slot) for slot in (132, 8))
    wrapper = 0x61A9A
    for site in builders:
        require(stock._thumb_bl_target(post5, site) == wrapper, "mode builder bypasses USB start callback")
    stock._expect(post5, wrapper + 2, "0068 10b1 8068 00b1 0047")
    require(stock._thumb_literal(post5, wrapper, 0) == stock._thumb_literal(post5, install, 1) and
            (convert, start) == (post_base + 0x61E65, post_base + 0x61F73), "USB callback route")
    stock._expect(post5, 0x61E70, "783d")
    stock._expect(post5, 0x61FB6, "0021 7838")
    shared = stock._thumb_literal(post5, 0x61E68, 5)
    require(shared == stock._thumb_literal(post5, 0x61FB4, 0), "USB start reads a different configuration")
    send_site = 0x61FBA
    veneer = post_base + stock._thumb_bl_target(post5, send_site)
    require(veneer == 0xFFB1B4, "unexpected USB transport veneer")
    send = veneer_base + stock._thumb_wide_target(post1, veneer - veneer_base, link=False)
    require(send == 0x267EC6, "USB transport veneer bypasses program")

    def expect(va, words):
        stock._expect(program, va - PROGRAM_BASE, words)

    def branch(va, target, link=True):
        require(PROGRAM_BASE + stock._thumb_wide_target(program, va - PROGRAM_BASE, link=link) == target,
                f"USB transport route at {va:#x}")

    expect(send, "08b1")
    branch(send + 2, 0x26C6A0, link=False)
    expect(0x26C6AC, "4568 15b3 2846")
    branch(0x26C6B2, 0x26CB7A)
    expect(0x26C6B6, "00b3 96f86000 10b1")
    expect(0x26C6C4, "0420")
    branch(0x26C6C6, 0x26C1D0)
    expect(0x26C6CA, "6422 0446 1030 3146 5ef2a8ef")
    expect(0x26C1E2, "7821")
    expect(0x26C1FC, "45f83070")
    branch(0x26C6E2, 0x26C348)
    expect(0x26C398, "7821 2846 ec60")
    branch(0x26C39E, 0x26E57E)
    branch(0x26E58C, 0x26E5D0)
    expect(0x26E5A6, "ef68 7068 5b46 019a 5146 b847")
    expect(0x26E5D2, "0068 0068 7047")

    branch(0x26E502, 0x272EB2, link=False)
    branch(0x272EBE, 0x26E506, link=False)
    expect(0x26E508, "0860 7047")

    def literal(va, reg):
        return stock._u32(program, stock._thumb_literal(program, va - PROGRAM_BASE, reg))

    require(literal(0x26E506, 1) == literal(0x26E5D0, 0), "ICC2 registration and sender use different tables")
    provider = literal(0x272EBC, 0)
    src, dst, size, handler = struct.unpack_from("<4I", program, 0xFC)
    require(handler == PROGRAM_BASE + 0xC4 and
            dst <= provider <= dst + size - 4, "ICC2 transport provider lacks scatter backing")
    ops = stock._u32(program, src + provider - dst - PROGRAM_BASE)
    require(dst <= ops <= dst + size - 16, "ICC2 operations outside copied data")
    sender = stock._u32(program, src + ops - dst + 12 - PROGRAM_BASE)
    require(sender == 0x272E9B, "ICC2 sender does not use the retail write wrapper")
    tag = stock._thumb_movw(program, (sender & ~1) - PROGRAM_BASE, 0)
    require(tag == 0xC002, "unexpected ICC2 send tag")
    branch((sender & ~1) + 6, 0x278654)
    return dict(mode_config_va=stock._u32(post5, shared) - 120, conversion_callback_va=convert & ~1,
                start_callback_va=start & ~1, mode_start_call_offsets=list(builders),
                postboot5_transport_call_va=post_base + send_site,
                postboot1_veneer_va=veneer, program_entry_va=send, session_check_va=0x26CB7A,
                frame_constructor_va=0x26C1D0, frame_bytes=120, command=4, payload_offset=16,
                payload_bytes=100, program_send_dispatch_va=0x26E57E, provider_va=provider,
                write_wrapper_va=sender & ~1, command_tag=tag)


def usbd_contract(program, post1, post, usbd, root1):
    descriptors, strings = stock.functionfs_descriptors(usbd), stock.functionfs_strings(usbd)
    mnt = stock.mnt_interface_evidence(usbd, descriptors, strings)
    capabilities = stock.ptp_capability_evidence(post, stock.standard_ptp_prefixes(post))
    mode4 = stock.mnt_pid_evidence(post, capabilities, mnt)
    mode3 = stock.still_imaging_pid_evidence(post, usbd, mode4, descriptors, strings)
    case = 0x6956C + 2 * post[0x6956C + 3]
    builder = stock._thumb_wide_target(post, case + 6, link=False)
    selector = stock._thumb_bl_target(post, builder + 24)
    mode3["alternate_selector_pid"] = stock._thumb_movw(post, selector + 2, 0)
    mode3["pid_selector_offset"] = selector
    mode4["mount_path"] = mnt["mount_path"]
    mode4["descriptor_offset"] = mnt["descriptor_offset"]

    calls = ((0x1AE90, "pthread_cond_wait"), (0x1B4F0, "pthread_cond_signal"),
             (0x1D4B8, "pthread_create"), (0x1B140, "sprintf"),
             (0x1B154, "fopen"), (0x1B178, "fwrite"), (0x1B1B4, "system"),
             (0x1B214, "system"), (0x1B294, "fopen"), (0x1B2C0, "fread"),
             (0x1B340, "system"), (0x1B390, "system"), (0x1B3A8, "memcmp"))
    sections, plt = _user_calls(usbd, calls, ((0x1A458, 0xE5943180, 0xE3530005), (0x1A464, 0x9A000280),
                                             (0x1AE6C, 0xE30B04AC), (0x1AE74, 0xE3400001, 0xE2811008, 0xEB000977),
                                             (0x1D468, 0xE1A05000), (0x1D4AC, 0xE1A02005),
                                             (0x1B500, 0xE3530005, 0x9A000010), (0x1B54C, 0xEBFFFEB8),
                                             (0x1B1C4, 0xE597C008),
                                             (0x1B1E0, 0xE12FFF3C),
                                             (0x1B354, 0xE5933014), (0x1B360, 0xE12FFF33),
                                             (0x1B2C4, 0xE240000A, 0xE3500001), (0x1B3A4, 0xE3A0200A)))
    icc = stock._icc2_catalog(program, (usbd, sections, plt))
    stock._expect(post, 0x6946C, "0028 05d0 8178 4068 0129 01d1")
    require(stock._thumb_wide_target(post, 0x69478, link=False) == 0x69558, "RTOS USB mode dispatch changed")
    icc["rtos_config_send"] = rtos_mode_transport(program, post1, post, (builder + 42, mode4["identity_argument_offset"] + 12))

    def string_at(va):
        return stock._cstring(usbd, stock._elf_offset(sections, va))

    def string_argument(low, high, register):
        lo = stock._a32_half(usbd, stock._elf_offset(sections, low, 4), register)
        hi = stock._a32_half(usbd, stock._elf_offset(sections, high, 4), register, high=True)
        return string_at(lo | hi << 16)

    start_format = string_argument(0x1B190, 0x1B198, 1)
    start_script = string_argument(0x1B194, 0x1B1A8, 2)
    config_path = string_argument(0x1B19C, 0x1B1A0, 3)
    bound_state = string_argument(0x1B398, 0x1B3A0, 1)
    bind_path = string_argument(0x1B320, 0x1B324, 2)
    require((start_format, start_script, config_path, bound_state, bind_path) ==
            ("%s start %s", "/etc/init.d/usbgadget", "/tmp/usbgadget.conf", "configured",
             "/sys/kernel/config/usb_gadget/g1/UDC"), "unexpected USB gadget start/bind path")
    return dict(modes=[mode3, mode4], icc2=icc,
                rtos_gate=dict(postboot5_offset=0x69470, event_flag_offset=2, event_flag=1,
                               event_nonnull=True, config_pointer_offset=4, mode_dispatch_offset=0x69558),
                configuration=dict(command=icc["incoming"][4]["command"], case_va=icc["incoming"][4]["target_va"],
                                   mode_index_offset=16, bytes=100, max_mode_index=5, worker_thread=0x1B4AC,
                                   gadget_setup=0x1B034,
                                   start_script=start_script, config_path=config_path, configfs_bind=bind_path,
                                   udc_state_path=mnt["udc_state"]["path"], ready_state=bound_state,
                                   ep0_event=mnt["ep0_event"]),
                scripts={"usbdevstart": check_script(root1, "/etc/init.d/usbdevstart", ("./usbd&",)),
                         "usbgadget": check_script(root1, start_script, (
                             "insmod $modpath/kernel/drivers/usb/dwc3/$usb3_module_name.ko",
                             "insmod $modpath/kernel/drivers/usb/dwc3/$venus_usb_module_name.ko",
                             "modprobe libcomposite", "mount -t configfs none $configfs_home",
                             'result=\u0060mount -t functionfs $1 $ffsmntpt/$1\u0060', ". $2 #load configfile"))},
                usbd_sha256=stock.upd.sha256(usbd), calls={hex(va): name for va, name in calls})


def wlan_user_contract(root1, root2):
    paths = {
        "netdevstart": ("modprobe mtk_hif_sdio", "modprobe mtk_stp_wmt", "modprobe mtk_stp_sdio",
                        "modprobe mtk_wmt_wifi", "modprobe wlan_gen3", "modprobe pvc_sdio ch=0",
                        "./wmt_tool /dev/stpwmt 3",
                        "./wmt_launcher_sdio -m 4 -p /lib/firmware -n mt6630_patch_e3_0_hdr.bin -d /dev/stpwmt &",
                        "./wmt_tool /dev/stpwmt 1"),
        "wifidevstart": ('sh -c "echo 1 > /dev/wmtWifi"', "iwpriv wlan0 set_p2p_mode 0 0"),
    }
    result = {name: check_script(root1, "/etc/init.d/" + name, lines) for name, lines in paths.items()}
    for name, calls in (("wmt_tool", ((0x10664, "open"), (0x10788, "ioctl"), (0x10810, "write"))),
                        ("wmt_launcher_sdio", ((0x11720, "open"), (0x11C2C, "ioctl"), (0x11CEC, "ioctl")))):
        blob = root2.read_file("/usr/pvc/bin/" + name)
        _user_calls(blob, calls)
        result[name] = dict(sha256=stock.upd.sha256(blob), calls={hex(va): symbol for va, symbol in calls})
    return result


def summarize(parts):
    one, two = (stock.SquashFS(parts[name]) for name in stock.ROOTFS)
    modules, paths = {}, {}
    for name in MODULES:
        paths[name], = (path for path, inode in two.entries.items()
                        if path.endswith("/" + name + ".ko") and inode.kind == "file")
        modules[name] = ArmModule(name, two.read_file(paths[name]))
    kernel = kernel_evidence(parts["zimage"])
    board = board_resources(parts["dtb"], kernel["gic"])
    dwc3 = dwc3_contract(board, modules)
    dwc3["usbd"] = usbd_contract(parts["program"], parts["postboot1"], parts["postboot5"],
                                two.read_file("/usr/pvc/bin/usbd"), one)
    sd = sd_controller_contract(board, modules["pvc_sdio"])
    sd["mt6630"] = mt6630_contract(one, two, modules)
    sd["userspace"] = wlan_user_contract(one, two)
    return dict(status="DISASM_VERIFIED", model="MC892", firmware="2.40",
                kernel=kernel, board=board, dwc3=dwc3, sdio=sd,
                verified_upd_components={name: stock.upd.sha256(data) for name, data in parts.items()},
                modules={name: dict(path=paths[name], **module.metadata()) for name, module in modules.items()},
                native_gadget="NOT_RUN", native_sdio="NOT_RUN", physical_camera="NOT_RUN")


def inspect(firmware, key_file):
    return summarize(read_parts(firmware, key_file))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--firmware", type=Path, default=Path(os.environ.get("S1_FIRMWARE", stock.default_firmware())))
    args = parser.parse_args(argv)
    try:
        result = inspect(args.firmware, Path(os.environ.get("S1_KEY_FILE", KEY_PATH)))
    except (OSError, ValueError, KeyError, BadZipFile, struct.error) as error:
        # Path failures (including key-file access) need no path or data in the transcript.
        detail = str(error) if isinstance(error, stock.FormatError) else type(error).__name__
        parser.exit(1, f"MC892 contract inspection failed ({detail})\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
