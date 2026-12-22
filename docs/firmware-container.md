# 初代 DC-S1 V2.4 固件容器

`OFFLINE_VERIFIED`。从原厂 ZIP 的唯一成员 `S1___V24.bin` 读出 MC892。提供外部 S1 密钥后，分段明文的 SHA-256 与表内值 **53/53** 一致。下表直接取自检查器逐段 JSON。外围设备、启动字段和文件内容另从通过校验的分段静态读取。样本身份与运行命令见[基线](baseline.md)、[README](../README.md)及[运行记录](../evidence/run-20261201.json)。

## 容器与校验范围

以下区间均左闭右开，地址为 BIN 内字节偏移。BIN 全长 **90,226,176 B**（`0x0560BE00`）。

| 位置 | OFFLINE_VERIFIED |
|---|---|
| `[0x000, 0x040)` 和 `[0x2A0, 0x2E0)` | 两份 `UPD\0` 头逐字节相同，头大小和格式字段均为 `0x200`，ID 为 `MC892`，BCD `0x0240`（工具显示 2.4.0）。载荷基址 `0x200`，长度 `0x0560BC00`。 |
| `0x040` | 外层 CRC32 为 `0x48830B6A`，从载荷基址到 BIN 末端重算一致。ZIP 成员自身的 CRC 另见基线。 |
| `0x200` | ASCII 标记 `panasonic`，以 NUL 结束。 |
| `[0x220, 0x260)` | 64 B。前后各 32 B 分别作 P-256 仿射坐标 x、y，各自用大端或各自用小端解释，两个结果都未通过曲线点检验。字段用途为 `UNKNOWN`。 |
| `0x2E0` | 三个小端字段依次为首段载荷相对偏移 `0x1400`、段区总长 `0x0560A800`、条目数 53。首段 BIN 偏移为 `0x1600`。 |
| `[0x2EC, 0x15F8)` | 53 项，每项 92 B。包含名称、偏移、长度、下表 p14、标志、SHA-256、IV 和保留区。所有段按表序连续覆盖段区。 |

对固定 Luminol 版本的 S5 参考密钥只记录相等性，`s1_equals_s5 = false`。按表内 IV 运行 5 轮 AES-128-CBC，46/46 个 flag 3 段通过明文 SHA-256 核验。flag 2 的 7/7 个明文段也通过，含零长度的 `storage`。不提供密钥时，检查器只核验这 7 项，余下 46 项标为 `SKIPPED_NO_KEY`。[容器检查器](../inspect_container.py) · [回归测试](../test_container.py)

## 53 项分区表

`idx` 从 0 起，`off` 相对载荷基址，`size` 单位为 B。`p14` 是条目内 +0x14 的原始字（JSON 字段名 `flash_addr`），与文件偏移分列。其在机身物理介质上的映射为 `UNKNOWN`。

| idx | name | off | size | p14 | flag |
|---:|---|---:|---:|---:|---:|
| 0 | loader1 | 0x00001400 | 0x00001000 | 0x00000000 | 3 |
| 1 | loader2 | 0x00002400 | 0x00009800 | 0x00001000 | 3 |
| 2 | loader3 | 0x0000BC00 | 0x0000C000 | 0x0000A800 | 3 |
| 3 | program | 0x00017C00 | 0x00E20000 | 0x00080000 | 3 |
| 4 | storage | 0x00E37C00 | 0x00000000 | 0x01240000 | 2 |
| 5 | postboot1 | 0x00E37C00 | 0x00480000 | 0x01240000 | 3 |
| 6 | postboot2 | 0x012B7C00 | 0x00020000 | 0x016C0000 | 3 |
| 7 | postboot3 | 0x012D7C00 | 0x007E0000 | 0x016E0000 | 3 |
| 8 | postboot4 | 0x01AB7C00 | 0x00020000 | 0x01EC0000 | 3 |
| 9 | postboot5 | 0x01AD7C00 | 0x000E0000 | 0x01EE0000 | 3 |
| 10 | dram_sleep | 0x01BB7C00 | 0x00001800 | 0x01FC0000 | 3 |
| 11 | eep_ow_a | 0x01BB9400 | 0x00020000 | 0x01FE0000 | 3 |
| 12 | eep_ow_b | 0x01BD9400 | 0x00020000 | 0x02000000 | 3 |
| 13 | eep_adj | 0x01BF9400 | 0x00020000 | 0x02020000 | 3 |
| 14 | eep_fix | 0x01C19400 | 0x00020000 | 0x02040000 | 3 |
| 15 | eep_act_a | 0x01C39400 | 0x00000800 | 0x02060000 | 3 |
| 16 | eep_act_b | 0x01C39C00 | 0x00000800 | 0x02080000 | 3 |
| 17 | history | 0x01C3A400 | 0x00040000 | 0x020A0000 | 2 |
| 18 | music | 0x01C7A400 | 0x00360000 | 0x020E0000 | 3 |
| 19 | osdover | 0x01FDA400 | 0x00980000 | 0x02440000 | 3 |
| 20 | osddata | 0x0295A400 | 0x009E0000 | 0x02DC0000 | 3 |
| 21 | fileinfo | 0x0333A400 | 0x000E0000 | 0x037A0000 | 2 |
| 22 | ninsho_db | 0x0341A400 | 0x000A0000 | 0x03880000 | 2 |
| 23 | koutei_kao | 0x034BA400 | 0x0001C000 | 0x03920000 | 3 |
| 24 | avchd_info | 0x034D6400 | 0x00004000 | 0x03940000 | 2 |
| 25 | wifi_info | 0x034DA400 | 0x00020000 | 0x03960000 | 2 |
| 26 | menu_save | 0x034FA400 | 0x00020000 | 0x03980000 | 2 |
| 27 | zboot | 0x0351A400 | 0x00000800 | 0x039A0000 | 3 |
| 28 | dtb | 0x0351AC00 | 0x00001000 | 0x039A0800 | 3 |
| 29 | zimage | 0x0351BC00 | 0x00280000 | 0x039C0000 | 3 |
| 30 | rootfs1 | 0x0379BC00 | 0x00400000 | 0x03C40000 | 3 |
| 31 | rootfs2 | 0x03B9BC00 | 0x00C00000 | 0x04040000 | 3 |
| 32 | apu0_data_i | 0x0479BC00 | 0x00020000 | 0x04C40000 | 3 |
| 33 | apu0_data_e | 0x047BBC00 | 0x00020000 | 0x04C60000 | 3 |
| 34 | apu0_code_i | 0x047DBC00 | 0x00010000 | 0x04C80000 | 3 |
| 35 | apu0_code_e | 0x047EBC00 | 0x00010000 | 0x04C90000 | 3 |
| 36 | lns_fpga | 0x047FBC00 | 0x00020000 | 0x04CA0000 | 3 |
| 37 | usbcharge | 0x0481BC00 | 0x00020000 | 0x04CC0000 | 3 |
| 38 | ipu_data | 0x0483BC00 | 0x00040000 | 0x04CE0000 | 3 |
| 39 | ipu_code | 0x0487BC00 | 0x00010000 | 0x04D20000 | 3 |
| 40 | rc_data | 0x0488BC00 | 0x00040000 | 0x04D40000 | 3 |
| 41 | rc_code | 0x048CBC00 | 0x00010000 | 0x04D80000 | 3 |
| 42 | nr_data | 0x048DBC00 | 0x00040000 | 0x04DA0000 | 3 |
| 43 | nr_code | 0x0491BC00 | 0x00010000 | 0x04DE0000 | 3 |
| 44 | hm_c_prog | 0x0492BC00 | 0x00010000 | 0x04E00000 | 3 |
| 45 | hm_d_prog | 0x0493BC00 | 0x00040000 | 0x04E20000 | 3 |
| 46 | hm_c_ddr | 0x0497BC00 | 0x00300000 | 0x04E60000 | 3 |
| 47 | hm_d_ddr | 0x04C7BC00 | 0x00100000 | 0x05160000 | 3 |
| 48 | hm_d_nw | 0x04D7BC00 | 0x00400000 | 0x05260000 | 3 |
| 49 | hm_d_nw_sng | 0x0517BC00 | 0x00400000 | 0x05660000 | 3 |
| 50 | hr_c_prog | 0x0557BC00 | 0x00010000 | 0x05A60000 | 3 |
| 51 | hr_d_prog | 0x0558BC00 | 0x00040000 | 0x05A80000 | 3 |
| 52 | hr_c_ddr | 0x055CBC00 | 0x00040000 | 0x05AC0000 | 3 |

## Linux 设备树

`OFFLINE_VERIFIED`。第 28 号分区 `dtb` 分配 4096 B，FDT 的 `totalsize` 为 `0xF9B B`，含根节点共 24 个节点。根 `compatible = "panasonic,pvc03v"`，无 `model` 属性。`cpus` 下仅 `cpu@3`，声明 `arm,cortex-a7` 和 `lpae`。RAM 节点为 `0x82000000 + 32 MiB` 与 `0x1f0000000 + 128 MiB`。`chosen.bootargs` 指定 `root=/dev/mtdblock0`、`console=ttyAMA,115200` 和两个 slram 区。

| 设备 | 地址、时钟与中断 |
|---|---|
| GIC | `arm,cortex-a7-gic`，两段 reg 起点为 `0x70001000`、`0x70002000`。 |
| SP804 | `0x7f02a000`，定时器时钟 27 MHz，IRQ 24、25。 |
| PL011 | 五口自 `0x7f050000` 起步长 `0x1000`，APB 13.5 MHz，IRQ 依次为 53、54、262、263、264。仅首口启用。 |
| SDHCI | 三口自 `0x7c300000` 起步长 `0x2000`，max-frequency 为 49.5 MHz。IRQ 依次成对为 55/56、57/58、59/60。仅第三口启用。 |
| USB | 父节点名 `usb@7C100000`，reg 地址实际为 `0x02680000`，长度 `0x10000`，IRQ 393。子节点 DWC3 在 `0x7c200000`，长度 `0x70000`，IRQ 119，dr_mode 为 `peripheral`。 |
| PCIe | elb、phy、blk、dbi 分别在 `0x7c30c000`、`0x7f0f0000`、`0x7c015000`、`0x7c1c0000`，4 lanes。interrupts 为 320–322，interrupt-map 指向 333。 |

IRQ 数字按树内 GIC 中断描述符的第二个 cell 记录。树内没有 NAND、XQD 或显示节点。NAND `0x70021000`、DMP GPU `0x7C168000` 及 syscon/GPIO 的实现取自 **S5** 模型，S1 上对应地址与接线为 `UNKNOWN`。S5 pvc03v.c（`Luminol/qemu/pvc03v.c`） · [硬件证据](hardware.md)

## 启动分段与文件系统

| 分段 | OFFLINE_VERIFIED 静态观察 |
|---|---|
| loader1 / loader2 / loader3 | 启动代码中的跳转目标依次为 `0x70029d00`、`0x7b100000`、`0x330`。实际复位路径和执行顺序为 `UNKNOWN`。 |
| program | 链接基址为 `0x130000`。以此换算段内两处含 DC-S1 和 ecdsa 的字符串起点，可分别找到 4 个与 2 个相符的 32 位地址字，+0x78 处入口值 `0x6d2cd0`。检出 ThreadX、Cortex-A7、DC-S1、MC892，以及 UPD、ECDSA、LUT 相关文本（如小写 `ecdsa`）。 |
| postboot1–5 | 均以 `LOAD` 起头。将标记后的六个小端字编号 w0…w5，五段均满足 `w0 = w3`、`w3 − w2 = w5 − w4`。从 program 链接基址起累加 program 及后续各段长度，推定这五个基址依次为 `0xf50000`、`0x13d0000`、`0x13f0000`、`0x1bd0000`、`0x1bf0000`。实机装载地址为 `UNKNOWN`。postboot1 含 UTF-16LE 的 `FreeRTOS`。 |
| osdover / 其他可识别内容 | osdover 以 `FDL Font\0` 起头。hm_d_nw、hm_d_nw_sng 以 `CDNN` 起头。history、ninsho_db、avchd_info、wifi_info、ipu_data 的本包内容全零。 |
| zimage | ARM zImage 内的 gzip 流解压为 5,187,520 B，版本串为 Linux 3.18.18。 |
| rootfs1 | SquashFS 4.0，566 inode，67 个目录（含根）。inittab 调 rcS，rcS 枚举 S02-mount、S03-modules、S10-ifup、S20urandom。inittab 另有 pcistart。netstart 将 /dev/mtdblock1 以 squashfs 只读挂到 /mnt/rfs2。etc/menuxml/MC892_allmenu.xml 可检出 V-LOG、VLOG（忽略大小写）。文件树含 usbd、usbgadget、hostapd、wpa_supplicant、ptpip。 |
| rootfs2 | SquashFS 4.0，451 inode，60 个目录（含根）。ELF usr/pvc/bin/psm 可检出 VLOG、LUT（忽略大小写），编译器标识为 GCC 4.8.5（Buildroot 2017.02-svn212187）。 |

## 字符串检索与未知项

`OFFLINE_VERIFIED`。在 53 段明文中按大小写精确搜索 ASCII 字面量 `DMW-SFU2`、`ACTIVE.LIST`、`SERIAL.LIST`、`29:59`、`MENU UNLOCK`、`TETHER`，六项均为零命中。内核 gzip 解压内容及两个 SquashFS 的普通文件也逐项作了同条件检索。此结果限于指定编码、拼写和样本版本。

`UNKNOWN`。64 B 区域的语义、签名信任根及覆盖范围、外部密钥来源及跨机型/地区/版本适用性、SFU2 激活数据的内部格式、录制时限和菜单开关的实现均待独立证据。设备树描述的是 Linux 可见资源。芯片料号、物理总核数和总内存、RTOS 与 Linux 的分工、板上真实启动轨迹及 USB 联机表现仍待机身记录。
