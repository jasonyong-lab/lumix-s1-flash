# 初代 DC-S1 V2.40 的 Linux 启动、核间通信与联机协议

MC892 的 Linux 从 `/dev/mtdblock0` 启动，再把 `/dev/mtdblock1` 只读挂到 `/mnt/rfs2`。主根中的 `psm`、`ptpip` 和 `usbd` 都是符号链接，三个 ARM 程序实际存放在第二分区。两个文件系统共 1,017 个可达 inode，566/566 和 451/451 个引用分别与各自的导出索引逐项相符。572/572 个普通文件均已读完。

固件将 RTOS 模式 4 的 `04da:2370` 配给 Linux 的 `MNT` 厂商接口 `ff/a0/b0`，将模式 3 的 `04da:2382` 配给 `PTP` 接口 `06/01/01`。两个关联均为 `DISASM_VERIFIED`。机身菜单操作及 USB-C 主机实际枚举为 `NOT_RUN`。`postboot5` 的七个扩展操作码均已定位到各自的处理函数，其中 `9104` 成功分支可还原 12 字节头和初始化后的 32 字节数据体。

对 443 个 ELF 核对后，Linux 有两个固定 ICC 数据通道调用方。`nwa` 使用 `/dev/icc1`，`usbd` 使用 `/dev/icc2`。两者都经 `libicc.so` 打开公共控制节点 `/dev/icc0`。另外 13 个节点在镜像中存在，固定调用方仍为 `UNKNOWN`。

ICC1 环传递 20 B ICSM 通知，`0x5003` 等命令位于它指向的 488 B 事件体。ICC2 的 `usbd` 分派 120 B 帧。两条路径及 `ptpip` 的 `0.0.0.0:15740` IPv4 TCP 绑定均为 `DISASM_VERIFIED`。

零售内核恢复了 31,120 个符号，确认内置 TUN/TAP、`lo` 与 `populate_rootfs`。当前板模对应的客体网卡驱动、PL011/8250 和 USB Ethernet gadget 均未在符号与两分区实体模块中找到。Wave 4 首选通过独立 `DIAG_SHIM` 启动，在 RAM 中转发原厂 `ptpip` 的命令与事件连接。QEMU 和机身互通均为 `NOT_RUN`。

## 样本与复核口径

原始 ZIP 的 SHA-256 为 `a4bb56afe92ce767b5d12b9a03d29482106ff9ee84106811a7d84a6b303d0883`。唯一 UPD 成员长 90,226,176 B，SHA-256 为 `1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd`，模型 `MC892`，BCD `0240`。本次重算载荷 CRC32 得到 `48830b6a`，并对下列 6/6 个分段的解密结果重算 SHA-256。哈希与本包表项一致。

| 表索引 | UPD 名称 | 分段字节数 | 明文 SHA-256 |
|---:|---|---:|---|
| 03 | program | 14,811,136 | `1fd2db11a58b265755a019dd4df6f0183f6d59a61c16485408d589393cca0f06` |
| 09 | postboot5 | 917,504 | `8d54c74c4eaf5551aad10aa341bca756e1818899ae431e6ccde194d50c09b063` |
| 28 | dtb | 4,096 | `d70a6ba5647d982e006c342f5079a79b89375675bc633f4a17ded3803a9b59f2` |
| 29 | zimage | 2,621,440 | `33bcd3d059f1344a545a35d324b33f8be083a6b12f6b0df02b0f41d0387ac529` |
| 30 | rootfs1 | 4,194,304 | `96f849f84d4774a1e5c4c69f27125aab93829ec8fe9a06edb8688e43b29d08c7` |
| 31 | rootfs2 | 12,582,912 | `8a34bbf275711ee531d03c8a879150378bec950e8b2859e6147163cbc4edbdb1` |

`OFFLINE_VERIFIED` 表示从已校验的分段、目录、文件、脚本或数据表直接读取。`DISASM_VERIFIED` 表示已沿指令核对操作数或调用。偏移以所指分段、ELF 文件或明确注明的解压后内核开头为零。`UNKNOWN` 指证据尚未给出语义，`NOT_RUN` 指没有该项运行记录。以下机型数值均取自本次 MC892 样本。

## 两个根分区与一个 Linux 内核

| 文件系统 | 超级块有效长度 | 数据块 / fragment 数 | 目录 | 普通文件 | 链接 | 字符 / 块设备 | 读出的普通文件字节数 |
|---|---:|---|---:|---:|---:|---:|---:|
| rootfs1 | 2,950,869 B | 131,072 B / 20 | 67 | 181 | 272 | 42 / 4 | 5,762,988 |
| rootfs2 | 9,775,976 B | 131,072 B / 51 | 60 | 391 | 0 | 0 / 0 | 21,689,887 |

两个分段均以 `hsqs` 开头。超级块报告小端 4.0，压缩编号均为 `3`（LZO1X）。检查器在 8 KiB 元数据块间读取目录和 inode，解码数据块、稀疏块及共享 fragment，并识别未压缩块的标志位。它按真实目录引用遍历，再按 inode 号与导出索引核对。另以本机 `liblzo2` 独立解码同一批压缩数据块，逐文件比较 181/181 与 391/391 份内容，结果相同。运行检查器和测试只需 Python 标准库及现有 UPD 解密器使用的 Node.js。[SquashFS 格式](https://docs.kernel.org/filesystems/squashfs.html) · [磁盘结构定义](https://raw.githubusercontent.com/torvalds/linux/master/fs/squashfs/squashfs_fs.h) · [LZO 流编码](https://docs.kernel.org/staging/lzo.html)

逐文件账本按完整路径排序，依次串联“UTF-8 路径、NUL、文件 SHA-256 的 32 个原始字节”，最后取总 SHA-256。两个结果分别为 `e31f1cf2c0eec67acb62e348298cf029f319cc16cf58f6073c2dcb3692e7f33a` 和 `c676507d9650ecbbea0c4f687227f71070664116500d23b21dd05e58da2d91e7`。文末清单逐项给出两棵树的路径、inode、权限与链接目标。

`dtb` 的根兼容串为 `panasonic,pvc03v`。按 FDT 节点读取 `/chosen/bootargs`，其中 `root=` 的值从分段 `+0xb4d` 开始，为 `/dev/mtdblock0`。DWC3 子节点的 `dr_mode` 为 `peripheral`，PCIe 节点 `num-lanes` 为 4。`zimage+0x24` 的 ARM 魔数为 `0x016f2818`。分段内的 gzip 流占区间 `[0x406f, 0x279aaf)`，解压后长 5,187,520 B，SHA-256 为 `f6a11cac6f92a813cd4fad67488f941b49fb416eccc494e9a4b4b8f698519c1c`。内核正文 `+0x37406d` 为 `Linux version 3.18.18`，另有 SquashFS、PCI host bridge、mtdblock 字符串。

### 零售内核和模块的通信能力

在解压后的内核中，地址数组、符号计数、压缩名流、标记数组、token 表与 token 索引分别从 `+0x39dac0`、`+0x3bc100`、`+0x3bc110`、`+0x414850`、`+0x414a40`、`+0x414dd0` 开始。检查器还原 31,120 个符号的地址、名称和类型，验证地址顺序、256 个 token 的边界及每 256 个名称一项的 122 个标记。未找到内嵌 IKCONFIG 标记对。

| 来源 | `OFFLINE_VERIFIED` 结果 |
|---|---|
| 内置网络 | `tun_init@0xc04af060`、`tun_chr_ioctl@0xc01e6850`、`loopback_net_init@0xc01e4828`。还有 IPv4、IPv6、veth、MACVLAN/MACVTAP、bridge 与 SIT。TAP 和 veth 是客体内的虚拟接口，跨宿主运输仍需要链路。 |
| 内置启动及总线 | `populate_rootfs@0xc049b080`、`unpack_to_rootfs`、TTY/PTY、`usb_udc_init@0xc04af0f8`、SDIO、cfg80211/mac80211、蓝牙和 PVC PCIe。 |
| `rootfs1` 8 个实体 `.ko` | 包括 ICC、ICSM 和 PCI 电源控制模块。另有一个指向 `rootfs2` 的 `usb_mem.ko` 链接。 |
| `rootfs2` 70 个实体 `.ko` | `dwc3`、`dwc3-pvc03v`、`usb_mem`、`libcomposite`、`configfs`、`usb_f_fs`、`g_ffs`、`u_serial`、`usb_f_acm`。无线模块包括 `pvc_sdio`、`mtk_hif_sdio`、`mtk_stp_sdio`、`mtk_stp_wmt`、`mtk_wmt_wifi`、`mtk_stp_bt`、`wlan_gen3`。 |
| 全量符号与实体 `.ko` 的命名匹配 | PL011/8250、SLIP/PPP、VirtIO/virtio-net、SMC91x/LAN911x/e1000 等有线网卡、USB host NIC、USB ECM/NCM/RNDIS 和所查 PCIe Wi-Fi 驱动族均为 `NOT_FOUND`。`ttyAMA` 节点或 DTB 配置、脚本对 `dhd.ko` 的引用只代表配置线索。 |

### 从 init 到网络进程

| 入口及图像内行号 | S1 静态执行路径 |
|---|---|
| `rootfs1:/etc/inittab`，5、7–13、30 | 默认运行级别 3。sysinit 挂载 proc、建立 `/dev/pts`、执行 `mount -a` 和 hostname。`rcS:12345:wait` 执行 `/etc/init.d/rcS`。独立的 `pci:3:wait` 条目执行 `pcistart`。 |
| `/etc/init.d/rcS`，7–25 | 遍历 `/etc/init.d/S??*`。本镜像恰有 `S02-mount`、`S03-modules`、`S10-ifup`、`S20urandom` 四项。普通脚本接受 `start` 参数。 |
| `S02-mount`，21–35 与 `S03-modules`，19–24、37–42 | 挂载 proc、sysfs、fstab 项及 `/usr/pvc/etc` 的 tmpfs。模块加载器逐行读取 `/etc/modules`，其中恰有 `cpu_iccdrv`、`cpu_icsmdrv`，随后还检查两个模块配置目录。 |
| `S10-ifup`，4–9 与 `S20urandom`，9–18 | 前者设置库路径，进入 `/usr/pvc/bin` 并启动 `nwa`。后者先检查随机设备和种子文件是否可写，包含只读根文件系统的退出分支。 |
| `pcistart`，4–9 与 `nwa` ELF | `pcistart` 启动主根中的 `pcictrl`。两个二进制均包含 `/tmp/unix_sockstream_nwa`，`nwa` 还引用 `/dev/pvc_pci_power`。 |
| `nwa` 文件 `+0x17d4`、`+0x17e0` 及 `netstart`，4–12 | 一条 ARM 路径依次把 `/etc/init.d/netstart` 和 `/etc/init.d/usbdevstart` 交给同一辅助函数。另有只引用后一个脚本的分支。`netstart` 将 `/dev/mtdblock1` 以 `squashfs -r` 挂到 `/mnt/rfs2`，随后启动 `./net`。 |
| `rootfs2:/usr/pvc/bin/net`，文件 `+0x490`、`+0x4c0`、`+0x4cc`、`+0x4f0` | `fork`、按索引取表项、`execl`、比较循环计数 6。六个程序名按表顺序为 `picm`、`link`、`psm`、`lvdp`、`nws`、`bt`。各进程是否在某次开机成功启动为 `NOT_RUN`。 |
| `usbdevstart`，4–9 | 进入 `/usr/pvc/bin` 后启动 `./usbd`。主根中该文件链接到 `/mnt/rfs2/usr/pvc/bin/usbd`。 |

`rootfs1` 中共有 156 个绝对链接指向 `/mnt/rfs2/`，去掉挂载点前缀后 156/156 个目标都在 `rootfs2`。`/dev/mtdblock0` 和 `/dev/mtdblock1` 为块设备 31:0 和 31:1。

## 核间通信、PCIe 与用户态边界

| 直接证据 | 解释 |
|---|---|
| `rootfs1:/lib/modules/3.18.18/extra/cpu_iccdrv.ko`，inode 257 | `.modinfo` 声明 `Inter CPU Communication driver`。未定义内核符号包括 `register_chrdev_region`、`request_threaded_irq`、`prepare_to_wait_event`、`__wake_up`。主根实际存有 `/dev/icc0`…`/dev/icc15`，主设备号 123，次设备号 0…15。 |
| 同目录 `cpu_icsmdrv.ko`，inode 258 | `.modinfo` 声明 `Inter CPU Shared Memory driver`，模块引用 `__arm_ioremap` 和字符设备注册接口。`/dev/icsm` 为 124:0。两个通信模块的 vermagic 均含 `3.18.18 SMP mod_unload ARMv7 p2v8`。 |
| 主根 `libicc.so`、`libicsm.so`、`nwa` | 前两库分别含 `/dev/icc0`、`/dev/icsm` 路径和对应的 `CPU_Icc_Open`、`CPU_Icsm_Open` 动态符号。`nwa` 的 `DT_NEEDED` 同时包含两库，在 ELF 文件 `+0x23e4` 和 `+0x23f4` 分别 `bl` 调用这两个导入函数。 |
| `pvc_pci_power.ko`、`pcictrl`、`nwa` | `/dev/pvc_pci_power` 为 126:0。PCI 电源模块引用 `pvc03v_pcie0_phy_on`、`pvc03v_pcie0_phy_off` 和 `pvc03v_pcie0_wait_linkup`。这些证据支持独立的 PCIe 电源/链路控制路径。 |
| 第二分区 `usbd`、`psm`、`ptpip` | `usbd` 导入 `CPU_Icc_Open/Read/Write/Close`，有对 `CPU_Icc_Write@plt` 和 `CPU_Icc_Read@plt` 的实际分支调用。`psm` 与 `ptpip` 共享 Unix socket 名，二者的 `DT_NEEDED` 都含 `libpvc.so`。 |

Linux 侧可直接定位应用、用户态库、字符设备和内核模块四层。`postboot5` 又包含网络/PTP 请求、应答及传输完成的回调名称。下文给出可定位的双向路由与共享内存布局。单条 PTP 事务是否经 PCIe 为 `UNKNOWN`，驱动握手和中断时序的运行验证为 `NOT_RUN`。

主根有 8 个实体 `.ko` 和 1 个指向第二分区 `usb_mem.ko` 的链接。实体为 `cpu_iccdrv`、`cpu_icsmdrv`、`nvmd`、`pvc_eepromdrv`、`pvc_gpiodrv`、`pvc_pci_power`、`sdd` 和 `ultrap2_mod`。第二分区有 70 个实体 `.ko`，含 MediaTek SDIO/WLAN、DWC3、FunctionFS、ACM、libcomposite、configfs 及 netfilter。两个分区合计 78 个实体模块文件，逐路径清单见文末。

### ICC 通道分配与共享内存入口

在 572 个实体普通文件中，主根有 93 个 ELF（21 个可执行文件、64 个共享对象、8 个可重定位文件），第二分区有 350 个（84、196、70）。检查器读取全部 ELF 的节与动态符号，检查设备路径字面量，对导入者再把 ARM 的 `B/BL`、PLT 桩和 `R_ARM_JUMP_SLOT` 重定位逐项对齐。只有两个库含 `/dev/icc` 或 `/dev/icsm` 路径。`libicc.so` 中 `+0x101c` 为 `/dev/icc0`，`+0x1028` 为 `%s%d`，`+0x1030` 为 `/dev/icc`。

| 节点 | 所有者及归属 | 决定该结论的指令（ELF 文件偏移） |
|---|---|---|
| `/dev/icc0`，123:0 | `libicc.so` 的公共控制节点 | `+0xab0` 调用内部辅助函数，辅助函数从 `+0xa08` 引用固定路径，在 `+0xa18` 调用 `open@plt`。 |
| `/dev/icc1`，123:1 | 主根 `nwa`，网络与子系统启动协调 | `nwa+0x23e0` 的 `movw r0,#0xc001` 紧接 `+0x23e4 bl CPU_Icc_Open@plt`。同一程序引用 `netstart`、`usbdevstart` 和自己的 Unix socket。 |
| `/dev/icc2`，123:2 | 第二分区 `usbd`，USB gadget 通信 | `usbd+0x976c` 的 `movw r0,#0xc002` 紧接 `+0x9770 b CPU_Icc_Open@plt`，属于尾调用。 |
| `/dev/icc3` 至 `/dev/icc15`，123:3 至 123:15 | 13 个字符节点，固定用户态所有者 `UNKNOWN` | 文件系统逐项给出次设备号。全包中直接导入的两个程序只传入上述两个常数。JSON 对这 13 个节点分别保留一行。 |
| `/dev/icsm`，124:0 | `nwa` 经 `libicsm.so` 打开共享内存驱动 | `nwa+0x23f0` 的 `add r0,r4,#316` 计算句柄地址，`+0x23f4` 调用 `CPU_Icsm_Open@plt`。库在 `+0x980` 取路径，在 `+0x990` 调用 `open@plt`。 |

`libicc.so+0xae4` 执行 `ubfx r3,r3,#0,#14`。`+0xaf0/+0xaf4` 和 `+0xafc/+0xb00` 把数据通道限制为 1…15。`+0xb34` 用前缀和十进制编号组成设备名，`+0xb54` 调用 `open@plt`。ICC0 查询从参数高两位取目的 CPU，与当前 CPU 比较。

`psm`、`ptpip`、`link`、`picm`、`lvdp`、`bt`、`nws` 和 `pcictrl` 的动态符号均未导入这两个 Open 接口。下表列 ELF 中实际出现的 Unix socket 名后缀，公共前缀为 `/tmp/unix_sockstream_`。这些名字可用于核对本机进程间连接，间接走到哪个 ICC 节点取决于调用路径。

| 程序 | socket 名后缀 |
|---|---|
| `psm` | `nwa`、`nws_psm`、`psm_cgi`、`psm_lvdp`、`psm_picmate`、`ptpip` |
| `ptpip` / `lvdp` / `picm` | 各自为 `ptpip` / `psm_lvdp` / `psm_picmate` |
| `link` | `nwa`、`nws_link` |
| `nws` | `nwa`、`nws_link`、`nws_psm` |
| `bt` / `pcictrl` | 各自均为 `nwa` |

### ICC0 控制、共享环和 ICSM 池

以下 RTOS 和 Linux 用户态地址为 VA，`.ko` 地址为节内偏移。多字节字段均为小端。机器可读结果在 `ipc.protocol_catalog`。

- ICC 映射物理地址 `0x80001000`、长度 `0x1000`。`program 0x37a4a0` 在 `+0` 写 LE16 `0x10c0`，在 `+2` 写 u8 `0`，`+3` 未见写入。`+4..7` 是逐核状态字节，`+8+4×CPU` 是逐核通道开放位图（Linux `.text+0x1570`、RTOS `0x33bee2`）。RTOS 清状态为 0，在 `0x33bfca` 发布本核状态 2。Linux `.init.text+0x1b4/1f4/284` 依次写 1、注册 IRQ14，成功后写 2。
- 环头为 `<u32 total, u16 read, u16 write>`，数据从 `+8` 开始，容量为 `total−8`。读写游标相等表示空，写入检查读游标以防追越。帧头是 `<u16 dst_cpu:2|channel:14, u16 aligned_payload_bytes>`，通道 1–15，载荷按 4 B 对齐。
- 写游标先发布，随后向 `0x70001f00+source_cpu×0x8000` 写 `((1<<destination_cpu)<<16)|14`。3→2 为 `0x4000e`，2→3 为 `0x8000e`。锚点为 Linux `.text+0x870/930` 和 RTOS `0x38234a/381f52`。两条发送路径在游标写入至 SGIR 之间均未见显式前置 DMB。RTOS 注册回调时另向本核发 SGI14（`0x33bf10`）。

| 源 CPU | 到 CPU0 | 到 CPU1 | 到 CPU2 | 到 CPU3 |
|---:|---|---|---|---|
| 0 | — | `+0x18 / 0x10` | `+0x28 / 0x10` | `+0x38 / 0x2e0` |
| 1 | `+0x318 / 0x10` | — | `+0x328 / 0x10` | `+0x338 / 0x10` |
| 2 | `+0x348 / 0x10` | `+0x358 / 0x10` | — | `+0x368 / 0x2e0` |
| 3 | `+0x648 / 0x2e0` | `+0x928 / 0x10` | `+0x938 / 0x2e0` | — |

环表为 ICC 基址相对偏移 / 总长，见 `program 0x381d88`。ICSM 元数据独立映射 PA `0x80002000`，窗口 `0x2000`，`+0/+2` 的标识与 ICC 相同。`+4` 为 u32 元数据长度 `0x28`。`+8` 和 `+0x18` 各有四个 u32，依次是块池 PA、块长、块数、占用位图。池 0、1 的 PA 为 `0x80004000`、`0x80005000`，各 8 块，每块 `0x200` B。初始位图 `0xffffff00`，低 8 位的 0 表示空闲。共享锁 PA 为 `0x60200`，Linux VA `0xfe002200`。双端用 LDREX/STREX 与 DMB 获取锁，释放时清零。锚点为 `program 0x37a560/0x6bb07e` 与 `cpu_icsmdrv.ko .text+0x100/1c0`。

| 节点 | ioctl | 字节及语义 | 用户态调用 VA / 模块 `.text` 偏移 |
|---|---|---|---|
| `/dev/icc0` | `0xc0085c03` | 8 B，`+0` u16 目的 CPU 与通道，`+4` u32 跨核结果 | `libicc.so 0x41940a50` / `cpu_iccdrv+0x16ec` |
| `/dev/icc1`…`/dev/icc15` | `0x5c01` | 4 B，读超时 | `libicc.so 0x41940f1c` / `cpu_iccdrv+0x16d0` |
| 同上 | `0x5c02` | 4 B，写超时 | `libicc.so 0x41940d4c` / `cpu_iccdrv+0x16b4` |
| 同上 | `0x5c04` | 4 B，停机标记地址，映射写 `0x11111111`，屏蔽 IRQ 后循环 WFE | `nwa 0x125c8` / `cpu_iccdrv+0x16e0` |
| `/dev/icsm` | `0x40085d04` | 8 B，`+0` u16 池，`+4` u32 超时 | `libicsm.so 0x41c10bfc` / `cpu_icsmdrv+0x38c` |
| 同上 | `0xc0145d01` | 20 B，分配池块 | `libicsm.so 0x41c10c74` / `cpu_icsmdrv+0x3a8` |
| 同上 | `0x40145d02` | 20 B，释放池块 | `libicsm.so 0x41c10d74` / `cpu_icsmdrv+0x370` |
| 同上 | `0x80145d03` | 20 B，取池块 PA | `libicsm.so 0x41c110d4` / `cpu_icsmdrv+0x39c` |

20 B ICSM 块参数的已知字段为 `+0` u16 池、`+4` u32 PA、`+8` u32 长度，其余字节语义为 `UNKNOWN`。用户态经 `/dev/mem` 和 `mmap` 访问共享块。

### ICC1 的 20 B 通知和 488 B 事件目录

Linux CPU3 的 `nwa` 在 `0x12520` 分配池 1，经 `0x11368` 把 488 B 事件拷入块，再在 `0x124f8` 发 `0x8001`（3→2）的 20 B 通知。RTOS `0x6b482a` 检查池 1，在 `0x6b48ec` 发 `0xc001`（2→3）、池 0。`nwa 0x12488` 读通知，`0x12620` 映射描述的块。通知已知字段仍为 `+0` u16 池、`+4` u32 PA、`+8` u32 长度。Linux 分配路径把 `0x200` B 的池块长返回给调用者，应用按 488 B 拷贝。事件起始处 `+0` 为 u32 命令，`+4` 为 u32 控制字。`uiTSK291/289/290` 的 `program` 入口 `0x21ab32/21ab4c/21ab88` 分别执行初始化、处理发送队列、取 488 B 并回调。

| 命令 | 证据方向 | 构造或分派锚点及字段 |
|---|---|---|
| `0x5000` | 3→2 | `program 0x2967e0` 比较后进入处理，业务语义 `UNKNOWN`。 |
| `0x5001` | 2→3 | `program 0x296c06` 机型初始化，模板引用 `0x296c0a`，机型字段写到 `+0x10`…`+0x28`，EEPROM 四字复制到 `+0x70`…`+0x7c`。 |
| `0x5003` | 3→2 | `nwa 0x11b7c` 写控制字 2，`program 0x2967ae` 分派。 |
| `0x5004` | 2→3 | `program 0x296bc6` 构造，调用 `0x296924` 写机型配置，`nwa 0x115b4` 分派。 |
| `0x5005` | 2→3 | `program 0x3814d0` 构造，`nwa 0x115e4/11914` 从 `+0x28/+0x2c` 取 NVRAM 字节。 |
| `0x5006` | 2→3，另有 Linux 本地分支 | `program 0x381500` 发送，`nwa 0x11ed8` 处理本地事件。 |
| `0x5007` | 2→3 入站分派 | `nwa 0x115e4/11944`，与 `0x5005` 共用 `+0x28/+0x2c` NVRAM 字节解析。 |
| `0x5008` | Linux 本地 | `nwa 0x11c8c` 分派，跨核线路 `UNKNOWN`。 |
| `0x5009` | 2→3 入站分派 | `nwa 0x115cc/11690`，`+0x10` 停机参数。 |
| `0x500c` | 2→3 | `program 0x296b56` 构造，EEPROM 四个 u32 在 `+0x10..0x1c`，PCI 电源 GPIO 四个 u16 在 `+0x20..0x26`。`nwa 0x115c0` 分派。 |
| `0x500d` | 3→2 | `dfs 0x11488` 构造控制字 2 的 488 B 事件，经 `/tmp/unix_sockstream_nwa` 交给 `nwa`，`program 0x2967cc` 分派。 |
| `0x500e` | 2→3 | `program 0x297076` 构造，`+0x10` 携带参数，`nwa 0x115d8` 进入挂起流程。 |
| `0x500f` | 3→2 | `nwa 0x117a0` 写控制字 2，`program 0x2967e6` 分派。 |
| `0x5002`、`0x500b`、`0x5011`、`0x5012` | `UNKNOWN` | 分别见 `program 0x6ab77a/6b2cb0/6b2802/6b28b6` 的内部事件。 |
| `0x500a`、`0x5013` | `UNKNOWN` | 分别见 `postboot5 0x1c64f80/1c60f00` 分派。 |
| `0x12000`、`0x13000`、`0x13002`、`0x13003`、`0x14000` | RTOS 通用发送链 | 分别见 `program 0x48eabe/2bcfe0/2bcbda/2bcf88/2978ce`。Linux 消费方 `UNKNOWN`。 |

`postboot5 0x1c36d28/1c39cea/1c39d3e` 另构造 `0x5001/0x5005/0x5006`。S4 后续采集可先按方向核对 20 B 通知、池号、PA 所在池及块对齐，再关联池位图和释放前的 488 B 事件。读写游标、SGIR 与客体 IAR/EOI 的运行关联在本次交付中为 `NOT_RUN`。

### ICC2 的 120 B 帧与 `usbd` 分支

`usbd 0x1976c` 用 `0xc002` 打开节点，发送包装 `0x19774` 把 `0x0001` 交给 `CPU_Icc_Write`，读取包装 `0x197c4` 将读长度上限设为 128 B。RTOS `program 0x272e9a` 用 `0xc002` 发送。打开参数和两个写入标签分别保留原值。`usbd 0x1a180` 只接受 120 B 才进入下列分派。帧头 `+0/+4/+8/+0xc` 为四个 u32，前两词是命令、类别，后两词随命令而变。参数从 `+0x10` 起。

| 十进制命令 | 跳表目标 VA | 十进制命令 | 跳表目标 VA | 十进制命令 | 跳表目标 VA |
|---:|---|---:|---|---:|---|
| 0 | `0x1a95c` | 8 | `0x1a820` | 16 | `0x1a4b8` |
| 1 | `0x1a2a0` | 9 | `0x1a8b4` | 17 | `0x1a194` 默认 |
| 2 | `0x1ab88` | 10 | `0x1a194` 默认 | 18 | `0x1a194` 默认 |
| 3 | `0x1a69c` | 11 | `0x1adb8` | 19 | `0x1a3b8` |
| 4 | `0x1a42c` | 12 | `0x1a194` 默认 | 20 | `0x1ab34` |
| 5 | `0x1abd0` | 13 | `0x1a520` | 21 | `0x1a218` |
| 6 | `0x1a6f8` | 14 | `0x1a584` | 22 | `0x1aad8` |
| 7 | `0x1a78c` | 15 | `0x1a610` | 23 | `0x1a91c` |

跳表起始 VA 为 `0x1a1b8`，命令大于 23 也走 `0x1a194`。入站命令 4 从 `+0x10` 拷贝 100 B，随后可见类别 1 的回复构造。`usbd` 主动发类别 2 的命令 4、10、12、17、18，发送调用分别在 `0x1b9fc/19b30/19af0/1d5a8/1d60c`。命令 4 复制 100 B，17 和 18 各复制 8 B。其余参数语义为 `UNKNOWN`。USB PTP 操作码见本页上层协议目录。

## 应用 ELF、无线与菜单

`psm`、`ptpip`、`usbd` 均是 `ELF32-LE`、`e_machine=40` 的 ARM 程序，解释器均为 `/lib/ld-linux.so.3`，各有 30 个节。下表的“符号”计 `.dynsym` 里名字非空的条目，括号为其中在本 ELF 定义的条目数。

| rootfs2 程序 | 字节数 / inode | `.text` 偏移、长度 | `.rodata` 偏移、长度 | `.dynsym` 偏移、符号 | ELF SHA-256 |
|---|---|---|---|---|---|
| `psm` | 426,000 / 400 | `0x29bc`，261,992 B | `0x4292c`，138,412 B | `0x650`，180（9） | `fd72bb54008a4be99715029aceb173f7bb9c252ad5d9b551551f9cb38d3138a4` |
| `ptpip` | 40,632 / 401 | `0x1068`，30,520 B | `0x87a8`，1,200 B | `0x3d8`，78（38） | `87d35b8ec8758daa8f0e90ad41b108ec4c2959a51cfa05a82dd27a0d8ba16168` |
| `usbd` | 63,176 / 402 | `0x14d0`，49,940 B | `0xd7ec`，2,604 B | `0x3fc`，87（9） | `709c13c95ab60aa01188c0487712d1f97259da20916d133914572cd6d4f6ae52` |

- **进程间调用。** `psm+0x2b1ac` 起的 ARM 指令为 `movw r0,#0x5c40`、`mov r1,r7`、`movt r0,#6`、`bl execl@plt`。按该 ELF 的节映射，`r0` 所指字符串是文件 `+0x55c40` 的 `/usr/pvc/bin/ptpip`。两程序均含 `/tmp/unix_sockstream_ptpip`。`ptpip` 导出 `ptpip_recv_task` 和 `ptpip_send_task`，其中可分别定位 `accept@plt` 和 `send@plt`。
- **Wi-Fi 入口。** `rootfs1:/etc/init.d/netdevstart` 显式列出 `mtk_hif_sdio`、`mtk_stp_wmt`、`mtk_stp_sdio`、`mtk_wmt_wifi`、`wlan_gen3`、`pvc_sdio`。`wifidevstart` 操作 `wlan0`，随后调用 `/etc/init.d/network start` 和 `/etc/init.d/lighttpd start`。前一脚本路径在静态主根中缺失。`hostapd`、`wpa_supplicant` 及 CLI 的实体位于第二分区。实际接口上线与关联为 `NOT_RUN`。
- **HTTP 入口。** `/etc/init.d/lighttpd` 第 21、44 行选择并启动 `/etc/lighttpd.conf`。该配置第 41、224–229 行把 `/cam.cgi` 交给 `/etc/www/cam.fcgi`，使用 `/tmp/cam.fcgi.socket`。`cam.fcgi` 和 `psm` 又分别在文件 `+0x2094`、`+0x6447c` 引用 `/tmp/unix_sockstream_psm_cgi`。镜像中另一份 `/etc/lighttpd/lighttpd.conf` 显式写有端口 80，前述启动脚本默认选用前一份配置。实际 HTTP 监听端口为 `NOT_RUN`。
- **查询和返回模板。** `psm` 的 `+0x57134` 是 `cam.cgi?mode=getinfo&type=capability`，`+0x57224` 是 `cam.cgi?mode=getstate`，`+0x571b4` 有 `startstream` 参数模板。`+0x5c22a` 出现 `<camrply><result>%s</result></camrply>`。这些字节确立字符串和 XML 表达形式，实机 HTTP 应答值为 `NOT_RUN`。

`rootfs1:/etc/menuxml/MC892_allmenu.xml` 长 297,574 B，SHA-256 为 `2fbc360cc60662c9accbe6fc4d50534dbd710df272f5f72e9e1f8566b006c6cd`。根元素 `camrply` 含 `result=ok` 和 `menuset`，后者的 `model=S1`、`version=2.0`、`date=20210520`。`record_top`、`record_qmenu`、`record_menu`、`record_tab`、`record_tab2` 各含 223、137、361、6、5 个 `item`。`home_menu` 和 `play_menu` 在本文件各有一个空 `menu`。

732 个 `item` 中有 668 个带 `cmd_mode=setsetting`，共 37 种 `cmd_type`。例如 `iso=50`、`shtrspeed_angle=180`、`whitebalance=auto`、`photostyle=vlog`。视频画质占 112 个条目，照片风格 74 个、ISO 50 个、白平衡 32 个。`titlelist` 含 11 个语言节点、2,889 个标题。这些是 XML 条目计数，同一项目可在多个菜单出现。当前镜头、许可证和拍摄模式下的可用状态为 `NOT_RUN`。

## USB 设备标识与接口模板

对 `03_program` 和 `09_postboot5` 的每个字节检查了两种结构。一种要求连续 18 字节 USB 设备描述符、目标 VID、合理 bcdUSB 与 EP0 大小。另一种从配置头开始，核验总长、接口数及各接口端点数。两段各有 0 个通过的目标设备描述符和 0 条完整配置链。`program+0x9c000`、`+0x9c020`、`+0x9c040` 依次是 `Panasonic`、`DC-S1`、`S1___`。设备标识的正面证据来自下面的指令和配置文件。

对全段半字对齐的 Thumb BL 编码反查同一标识构造函数，共命中 6 处直接调用。4 处传入固定 PID 参数，另 2 处均取下表最后一行的选择结果。这一计数覆盖该函数的直接调用。其他入口和运行时构造方式仍为 `UNKNOWN`。

| `postboot5` 内偏移 | `DISASM_VERIFIED` 的 ID 参数 |
|---|---|
| `+0x68922` | `movw r1,#0xfffe`，`movw r0,#0x04da`。第一参数位置上的 VID 与其余调用相同。`fffe` 的枚举含义为 `UNKNOWN`。 |
| `+0x69636` | `movw r1,#0x2381`，`movw r0,#0x04da`，随后进入相同的被调函数。 |
| `+0x6a32c` | `movw r1,#0x2370`，`movw r0,#0x04da`，随后进入相同的被调函数。 |
| `+0x6aee6` | `movw r1,#0x2372`，`movw r0,#0x04da`，随后进入相同的被调函数。 |
| `+0x6bcf4` | 选择函数先给 `r0` 赋 `0x2374`，读取一个半字，比较 `3`，相等时改为 `0x2382` 后返回。调用处将结果移入 `r1`，把 `0x04da` 装入 `r0`，进入上述同一函数。 |

`rootfs1:/etc/init.d/usbgadget` 是 5,457 B 的脚本，SHA-256 为 `a525958b2d344109679433d04bbb793e71c2c9ba2417872da47b55f31a631f8c`。第 20–23 行默认 `bcdUsb=0200`、`bcdDevice=0100`、`idVendor=04da`、`idProduct=2372`（十六进制）。第 258 行先读取调用方提供的配置，再创建 gadget。第 65–68 行写入 configfs。`rootfs2:/usr/pvc/bin/usbd` 自身含 `/tmp/usbgadget.conf` 和 `idProduct=%#04x`。脚本默认值、指令参数与实际枚举值分别记录。

在 `usbd` 中依据 FunctionFS v2 的长度、flags 和各速率描述符计数，完整解出了四组记录。每组都含 FS、HS、SS 三套，模板的接口号和备用设置都是 0。端点号是提交给 FunctionFS 的逻辑值。内核可在组合配置中重新编号。[FunctionFS 描述符](https://docs.kernel.org/usb/functionfs-desc.html) · [FunctionFS 对接口和端点的映射](https://docs.kernel.org/usb/functionfs.html)

| `usbd` 文件偏移 / 长度 | 类 / 子类 / 协议 | 端点地址与类型 | 各速率的包长 |
|---|---|---|---|
| `+0xda78` / 105 B | `03/00/00` HID | `83` interrupt IN | 三速均 64 B |
| `+0xe130` / 132 B | `ff/a0/b0` 厂商类 | `01` bulk OUT、`82` bulk IN、`83` interrupt IN | bulk 依次 64/512/1024 B，interrupt 均 64 B |
| `+0xe60c` / 105 B | `08/06/50` 大容量存储 | `02` bulk OUT、`81` bulk IN | 64/512/1024 B |
| `+0xe678` / 132 B | `06/01/01` Still Imaging | `02` bulk OUT、`81` bulk IN、`83` interrupt IN | bulk 依次 64/512/1024 B，interrupt 均 64 B |

`usbd` 另有四张长度均为 22 B 的 FunctionFS 字符串表。`+0xda60`、`+0xe118`、`+0xe1cc`、`+0xe1f0` 各自包含一种语言、一个字符串，语言 ID 均为 `0x0409`，原文依次为 `HID`、`MNT`、`MSC`、`PTP`。`summary` 的 `usb.functionfs` 保留每条接口、HID、端点及 SuperSpeed companion 描述符的文件偏移、长度、类型和原字节。

厂商类记录的 flags 为 `0x47`，其余三组的初始值为 `0x07`。Still Imaging 的 interrupt `bInterval` 在 FS/HS/SS 模板中分别为 8、8、5。`usbd+0xd188` 的分支会更新 Still Imaging 描述符的 flags，三速接口类均为 `06/01/01`。[USB-IF 接口类定义](https://www.usb.org/defined-class-codes)

### MNT 与 PTP 的 PID 关联

| RTOS 模式和身份 | 模式转换证据（`09_postboot5` 文件偏移） | Linux 所选接口（`usbd` 文件偏移） |
|---|---|---|
| 模式 4，`04da:2370` | `+0x69568` 按记录首半字查表，索引 4 到 `+0x69576`，再进入 `+0x6a310`。复制的 100 字节配置与 `+0x6a32c` 的 PID、`+0x6a330` 的 VID 同时传给身份构造函数。`+0xa6210` 的七行转换表中，`+0xa6230` 是小端 32 位二元组 `(4,2)`。 | 索引 2 的 16 字节表项位于 `+0xdd24`，字段为 `usb_f_fs / ffs / mnt / 1`。`+0xbf6c` 的调用将 `/tmp/mnt`、`+0xe130` 的描述符和 `+0xe118` 的 `MNT` 字符串表一起注册。 |
| 模式 3，`04da:2382` | 同一查表分支进入 `+0x6b7e6`。`+0x6bcf4` 的 PID 选择函数读取复制后配置的首半字，等于 3 时返回 `2382`。七行转换表中 `+0xa6220` 是 `(3,3)`。 | 索引 3 的表项位于 `+0xdd34`，接口名 `ptp`。`+0xce60` 注册 `/tmp/ptp`、`+0xe678` 的 Still Imaging 描述符及 `+0xe1f0` 的 `PTP` 字符串表。 |

转换表的用途可从指令复核。RTOS 在 `+0x69544` 取同一配置的首半字交给配置回调。回调从 `+0x61e74` 引用七行表，复制 56 字节，查到键后取同行第二个字，在 `+0x61eaa` 保存为配置首字。Linux 的 `usbd+0xa440` 复制 100 字节配置，`+0xb0b4/+0xb0b8` 用首字按 16 字节索引函数名表。`+0xb140` 的配置格式化调用分别接收两项半字 VID、PID 及所选接口名。这条跨段证据支持两组静态关联。主机观察到的端点重编号、速度，以及机身菜单对应关系仍待实机记录。

### MNT 的描述符、控制事件与设备状态

`usbd+0xe130` 的 FunctionFS v2 头依次是三个 LE32 字段 `magic=3`、`length=132`、`flags=0x47`，其后三个 LE32 计数为 4、4、7。`+0xe118` 的字符串头给出 `magic=2`、总长 22、一个字符串、一种语言，随后是 LE16 `0x0409` 和 `MNT\0`。这些记录由 Linux 应用提交给 FunctionFS。

S1 的公共 EP0 事件读取在 `usbd+0x8ae4`。`read@plt` 一次最多读 64 B，`+0x8af0` 用返回字节数除以 12，`+0x8c00` 每轮前移 12 B。`+0x8b00` 取记录第 8 字节的事件类型。类型 4 的 SETUP 分支按下表读取前 8 B。第 9…11 字节是 Linux ABI 的填充。事件类型及填充属于内核交给 `usbd` 的记录，USB 控制传输上的 SETUP 包长 8 B。[Linux 3.18 FunctionFS 事件定义](https://raw.githubusercontent.com/torvalds/linux/v3.18/include/uapi/linux/usb/functionfs.h)

| SETUP 内偏移 | 字段及类型 | `usbd` 读取位置 |
|---|---|---|
| 0、1 | `bmRequestType`、`bRequest`，各 u8 | `+0x8b48`、`+0x8b40` |
| 2、4、6 | `wValue`、`wIndex`、`wLength`，各 LE16 | `+0x8b4c`、`+0x8b58`、`+0x8b5c` |

只读连接状态入口是 `usbd+0xb748`。`+0xb7b8` 以 `r` 打开 `/sys/devices/2680000.usb/7c200000.dwc3/udc/7c200000.dwc3/state`，`+0xb7e4` 最多读取 256 B。`+0xdd64` 的九行表从 0 至 8 依次对应 `not attached`、`attached`、`powered`、`reconnecting`、`unauthenticated`、`default`、`addressed`、`configured`、`suspended`。它描述设备端 UDC 的本地状态。`MNT` 厂商 bulk 上专用于只读状态或设备信息的请求码、私有包头与回包仍为 `UNKNOWN`，USB 总线抓包为 `NOT_RUN`。

## PTP、PTP/IP 与实际应答

`postboot5` 的三个小端 16 位数组均以 `1001 1002 1003 1004 1005` 开头。`GetDeviceInfo`（`1001`）的能力构造路径消费这三张数组，运行时所通告的集合取决于会话状态。

| 分段偏移 | 连续标准操作码 | 紧邻的扩展码 |
|---|---|---|
| `+0xa6280` | `1001–100a, 100c, 100d, 1014, 1015, 1016, 101b`（16） | 0 个 |
| `+0xa62ac` | `1001–100b, 100f, 1010, 1014, 1015, 1016, 101b`（17） | `9801, 9802, 9803, 9805` |
| `+0xa6350` | `1001–100b, 100f, 1014, 1015, 1016, 101b`（16） | `9102, 9103, 9104` |

`postboot5+0x76c76` 从命令记录 `+6` 取 16 位操作码。标准区间归一化后，`+0x76c9c` 的 `tbb` 用索引 0 处理 `1001`，表首字节 `0x85` 从 `+0x76ca0` 指向 `+0x76daa`。此处先比较状态半字 `[r5+6]`，再按需比较 `[r5+16]`。下列三个构造函数都把能力数组复制到栈上 `sp+148`。每个 literal pool 中的链接值减去对应数据文件偏移，都得到相同的段基址。

| `GetDeviceInfo` 选择条件 | 调用 → 构造函数 | 引用指令 → literal pool → 数组 | 复制长度 |
|---|---|---|---|
| `[+6] == 3` | `+0x76dca → +0x76770` | `+0x7677a → +0x76b78 → +0xa6350` | 40 B，含 2 B 尾零 |
| `[+6] != 3` 且 `[+16] == 5` | `+0x76dd0 → +0x76398` | `+0x763a2 → +0x76730 → +0xa62ac` | 44 B，含 2 B 尾零 |
| 其余 | `+0x76db8 → +0x75fac` | `+0x75fb6 → +0x76244 → +0xa6280` | 32 B |

### 七个扩展操作的分支与参数

下表均为 `09_postboot5` 文件偏移，状态为 `DISASM_VERIFIED`。P1…P5 表示命令记录 `+12/+16/+20/+24/+28` 的 32 位参数槽。事务号在 `+8`。字段读取宽度以 S1 指令为准。四项 MTP 查询的参数名称采用 USB-IF 的 MTP 术语。[USB-IF MTP 1.1 规范](https://www.usb.org/document-library/media-transfer-protocol-v11-spec-and-mtp-v11-adopters-agreement)

| 操作码 / 能力数组项 | case 起点 → 原厂调用 → 处理函数 | 相机侧读取及响应 |
|---|---|---|
| `9102` / `+0xa6370` | `+0x76fd6 → +0x76fd6 → +0x72a92` | 会话打开。`+0x72a9c` 取 P1。P1 高 16 位等于 1 进入成功分支。响应记录保存 `2001` 或 `201d`，`+0x72ac4` 给响应参数槽赋 `00010001`。 |
| `9103` / `+0xa6372` | `+0x76fdc → +0x76fdc → +0x72a58` | 会话关闭。先检查已保存的会话状态，非零时清零并走 `2001`，为零走 `2003`。该处理函数中未出现命令 P1 的读取。 |
| `9104` / `+0xa6374` | `+0x76fe8 → +0x76fea → +0x72952` | `+0x7296a` 读取事务号。成功分支构造数据容器，回填操作码、事务号和总长。初始化后的完整数据体见下文。 |
| `9801` / `+0xa62ce` | `+0x76e9e → +0x76ea0 → +0x74a48` | GetObjectPropsSupported。`+0x74a9c` 读取 P1 对象格式，数据容器总长取 `16 + 2 × 属性数`。 |
| `9802` / `+0xa62d0` | `+0x76ea6 → +0x76ea8 → +0x74920` | GetObjectPropDesc。`+0x7492e` 读 P2 对象格式后分支，一条分支的 `+0x748b2` 读 P1 属性码。数据阶段对应对象属性描述。 |
| `9803` / `+0xa62d2` | `+0x76eae → +0x76eb0 → +0x73f56` | GetObjectPropValue。`+0x73f72/+0x73f76` 将 P1 对象句柄、P2 属性码各按 32 位取出。返回值类型由属性决定。 |
| `9805` / `+0xa62d4` | `+0x76eb6 → +0x76ec8 → +0x73eac` | GetObjPropList。`+0x73ecc…+0x73edc` 依次取对象句柄、格式、属性、组和深度。五次装载宽度分别为 32、16、32、32、32 位。第二槽仅取低半字。 |

`9104` 成功路径的 USB 数据容器按小端排列，总长 u32、类型 `0002`、操作码 `9104`、事务号 u32，随后是数据体。`+0x6ef68` 初始化八个字，`+0x582e4` 的序列化函数将它们逐字转为 LE32。初始值依次为 `00010001 07e30002 00000014 00000000 00000000 00000000 00000003 fffff011`。`+0x58350` 取第三字加 12 得 32 B，外层 `+0x729e2` 再加 12 得 44 B。各厂商字段名称为 `UNKNOWN`。这里复原的是初始化值经过成功路径时形成的字节，机身当次返回的值为 `NOT_RUN`。

`9801` 给出了另一条可核对的返回路径。P1 为 `3800` 时取 `+0xa6338` 处 11 个 LE16 属性码 `dc01 dc02 dc03 dc04 dc07 dc0b dc41 dc44 dc87 dc88 dcd3`。数据体为 LE32 计数 11 加这 11 个属性码，含头总长 38 B。`postboot5+0x77cd4` 另有标准 `GetDevicePropDesc` 的日志，`+0xa618c` 的应答通知文本含设备属性代码、枚举项数及范围值。`netmw_ptp_Operation_Request_cb`、`netmw_ptp_Operation_Response_cb`、数据收发完成回调及 `v_PTP_Leica_Req_ObjTrnsRedy` 均在本段。诊断文本只用作名称旁证。

### 无线 PTP/IP

| Linux `ptpip` 内的 ARM 证据 | 可复核的结论 |
|---|---|
| 文件 `+0x64b8` 调用 `socket(AF_INET, SOCK_STREAM, 0)`。`+0x6528/+0x6530` 清零 `sin_addr`，`+0x652c/+0x6550` 写端口半字 `0x7c3d`。`+0x6554/+0x6568` 调用 `bind@plt`、`listen@plt` | 小端 ARM 写出的端口字节为 `3d 7c`，按网络字节序解为 15740。绑定地址为 `0.0.0.0:15740`。 |
| 文件 `+0x8330` 起先计算栈缓冲区，写入类型 14 和长度 8。`+0x835c` 将栈地址传给 `send`，`+0x8360` 传长度 8，`+0x8368` 调用 `send@plt` | PTP/IP 探测应答（Pong）在线上预期为 `08 00 00 00 0e 00 00 00`，固件构造为 `DISASM_VERIFIED`，实际收包为 `NOT_RUN`。 |

PTP/IP 的 8 字节应答、`cam.cgi` 的 XML 模板、USB 的 Still Imaging 端点各有独立来源。`tether_sim.py` 中的连接成功、首帧、重连和保存目标属于模拟状态。USB-C 上每次事务的响应码、事务号及跨固件回包差异都需要实机数据，当前为 `NOT_RUN`。

### Wave 4 宿主机到客体的 PTP/IP 桥

首选 `DIAG_SHIM`。目标是让宿主客户端连接客体原厂 `ptpip`，先验证真实命令与事件双连接，然后再决定是否为客体提供通用 IP。该路线为静态方案，QEMU 互通和实机互通均为 `NOT_RUN`。

| 路线 | 静态依据、工作量和前置条件 | 互通 |
|---|---|---|
| `DIAG_SHIM` 原厂内核 + RAM 转发器 | 用独立诊断启动和 DT `/chosen/linux,initrd-start`、`linux,initrd-end` 指向外置 initramfs。内核已有 `populate_rootfs`。将诊断进程保留在 RAM，再接续零售 init。优先验证板模中候选 UART1 `0x7f051000` 的 RTOS 归属，确认空闲后由来宾辅助进程经 `/dev/mem` 轮询 PL011 MMIO，宿主接 Unix chardev。两条独立转发流均连接客体 `127.0.0.1:15740`。需要通用 IP 时才考虑在同一传输上承载 TUN。最先验证此路线。 | `NOT_RUN` |
| DWC3 外设 | 原厂 `dwc3`、`u_serial`、ACM、FunctionFS 可作客体端，宿主经 ACM 或自定义 FunctionFS 和用户态转发。需实现来宾外设模式 `0x7c200000`、INTID151、事件环、DMA 及端点。现有 xHCI 宿主模型缺少外设数据面。 | `NOT_RUN` |
| SDIO 无线 | 原厂 `pvc_sdio`、MediaTek 模块及 `wlan_gen3` 可走 `wlan0`。需仿真 MT6630 启动、固件交互和数据面，适用于必须保留原厂 Wi-Fi 行为的场景，建模工作量最大。 | `NOT_RUN` |
| PCIe 网卡 | PVC PCIe 和电源控制已有证据，已知客体驱动面向存储和电源。需要补兼容端点和来宾驱动，并验证总线枚举与链路。 | `NOT_RUN` |
| 仅启用 Slirp | Slirp 提供宿主网络后端。客体仍需要匹配的网卡前端和驱动，零售镜像缺少适用于当前板模的这一组合。 | `NOT_RUN` |

诊断路线的运行验收依次检查外置 initramfs 接续原厂 init、`lo` 可用、实际启动的 `ptpip` 监听、两条会话建立以及宿主经桥收到客体进程返回的 `08 00 00 00 0e 00 00 00`。后续可用宿主 `mc892_ptp_bridge.py` 验证。原厂启动未启动 `ptpip`、UART 已占用或外置 initramfs 交接失败时，按对应阶段记录阻塞。独立的 USB 枚举、相机会话和外部网络连接仍需各自采集。

## 复跑

在工作树根目录运行。`S1_KEY_FILE` 指向外部密钥文件。默认优先查找本仓 `firmware/S1___V24.zip`，再查找委托指定的原仓路径。所有提取均在内存进行，`read` 向标准输出写入指定文件的原始字节。`list` 保留符号链接本身。

```sh
py=/home/user/github-project/lumix/s1/.venv/bin/python
"$py" -B research/probes/s1_rootfs_inspector.py --key-file "$S1_KEY_FILE" summary
"$py" -B research/probes/s1_rootfs_inspector.py --key-file "$S1_KEY_FILE" --part rootfs1 list
"$py" -B research/probes/s1_rootfs_inspector.py --key-file "$S1_KEY_FILE" --part rootfs2 list
"$py" -B research/probes/s1_rootfs_inspector.py --key-file "$S1_KEY_FILE" read /etc/init.d/netstart
"$py" -B research/probes/s1_rootfs_inspector.py --key-file "$S1_KEY_FILE" read /etc/menuxml/MC892_allmenu.xml | sha256sum
"$py" -B research/probes/s1_rootfs_inspector.py --key-file "$S1_KEY_FILE" --part rootfs2 elf /usr/pvc/bin/psm
"$py" -B research/probes/s1_rootfs_inspector.py --key-file "$S1_KEY_FILE" --part rootfs2 read /usr/pvc/bin/ptpip | llvm-objdump --triple=armv7 -d --start-address=0x18330 --stop-address=0x1836c -
"$py" -B -m unittest -v test_re_linux_ipc_usb
```

`read_segments(path, key_file, names)` 返回经过表内哈希校验的分段。`SquashFS(data)` 接受原始镜像和单个 gzip 外层，`listing()` 给出路径和类型，`read_file(path)` 读取普通文件，`elf_metadata(data)` 返回 ELF 节头、解释器、直接依赖及具名动态符号。CLI 的 `--image` 也可读取独立镜像。该版本支持本机型用到的 SquashFS 4.0 小端 LZO1X，以及使用 zlib 的 4.0 镜像。单个逻辑文件与 gzip 外层解压上限为 128 MiB。[检查器](../research/probes/s1_rootfs_inspector.py) · [合成格式与实包测试](../research/probes/test_re_linux_ipc_usb.py)

`summary` 中，`kernel.kallsyms` 给出符号目录布局及计数，`driver_inventory` 给出两个分区的实体模块计数和驱动族检查。`recover_kallsyms(blob)` 接受解压后的内核字节，返回布局与完整的 `(VA, 类型, 名称)` 行。`ipc.channel_map` 给出节点和调用者，`ipc.protocol_catalog` 给出 ioctl、共享环、ICSM 池、ICC1 事件、ICC2 分支与 `ptpip` 监听。`tether.wave4` 给出桥接路线和运行状态。`usb.mnt` 给出静态 PID、EP0 与本地 UDC 状态，`usb.still_imaging_mode` 给出模式 3 的 PTP 接口，`tether.capabilities` 和 `tether.extensions` 给出上层能力与扩展操作。

指定单测命令通过 30/30 项，0 项跳过。新增覆盖 kallsyms/模块清查、ICC/ICSM 协议表、ICC2 跳表和 PTP/IP 绑定。篡改反例均在内存构造。密钥扫描覆盖三件交付物、Git diff 及测试捕获的 CLI 输出，检查密钥文件全文、原始密钥、十六进制及其首尾片段、Base64 和 UTF-16 拼写，结果为 0 命中。

## 完整目录清单

每棵树按绝对路径排序，包含根目录。普通文件的详情是字节数，链接是目标原文，设备是主次设备号。两张表中的 inode 号各自独立。

<details>
<summary>rootfs1 · 566 个路径</summary>

<!-- inventory rootfs1 -->
```text
inode	类型	权限	详情	路径
566	dir	0775	-	/
1	dir	0775	-	/bin
2	file	0755	641808	/bin/bash
3	file	0755	17616	/bin/cat
4	symlink	0777	/mnt/rfs2/bin/chmod	/bin/chmod
5	symlink	0777	/mnt/rfs2/bin/clockdiff	/bin/clockdiff
6	symlink	0777	/mnt/rfs2/bin/cp	/bin/cp
7	symlink	0777	/mnt/rfs2/bin/date	/bin/date
8	symlink	0777	/mnt/rfs2/bin/dmesg	/bin/dmesg
9	file	0755	14932	/bin/echo
10	symlink	0777	/mnt/rfs2/bin/free	/bin/free
11	file	0755	11028	/bin/hostname
12	symlink	0777	/mnt/rfs2/bin/ln	/bin/ln
13	file	0755	26952	/bin/login
14	file	0755	72216	/bin/ls
15	file	0755	18992	/bin/mkdir
16	symlink	0777	/mnt/rfs2/bin/more	/bin/more
17	file	0755	32636	/bin/mount
18	symlink	0777	/mnt/rfs2/bin/mv	/bin/mv
19	symlink	0777	/mnt/rfs2/bin/netstat	/bin/netstat
20	symlink	0777	/mnt/rfs2/bin/pgrep	/bin/pgrep
21	symlink	0777	/mnt/rfs2/bin/ping	/bin/ping
22	symlink	0777	/mnt/rfs2/bin/pkill	/bin/pkill
23	symlink	0777	/mnt/rfs2/bin/pmap	/bin/pmap
24	symlink	0777	/mnt/rfs2/bin/ps	/bin/ps
25	symlink	0777	/mnt/rfs2/bin/pwdx	/bin/pwdx
26	file	0755	36176	/bin/rm
27	symlink	0777	/mnt/rfs2/bin/rmdir	/bin/rmdir
28	symlink	0777	/mnt/rfs2/bin/run-parts	/bin/run-parts
29	symlink	0777	bash	/bin/sh
30	symlink	0777	/mnt/rfs2/bin/slabtop	/bin/slabtop
31	symlink	0777	/mnt/rfs2/bin/tar	/bin/tar
32	symlink	0777	/mnt/rfs2/bin/tload	/bin/tload
33	symlink	0777	/mnt/rfs2/bin/top	/bin/top
34	symlink	0777	/mnt/rfs2/bin/tracepath	/bin/tracepath
35	symlink	0777	/mnt/rfs2/bin/traceroute6	/bin/traceroute6
36	file	0755	23072	/bin/umount
37	symlink	0777	/mnt/rfs2/bin/vmstat	/bin/vmstat
38	symlink	0777	/mnt/rfs2/bin/w	/bin/w
39	symlink	0777	/mnt/rfs2/bin/watch	/bin/watch
40	dir	0755	-	/dev
41	char	0666	5:1	/dev/console
42	char	0666	249:0	/dev/exP2a
43	char	0666	248:0	/dev/exP2aNvme
44	char	0666	123:0	/dev/icc0
45	char	0666	123:1	/dev/icc1
46	char	0666	123:10	/dev/icc10
47	char	0666	123:11	/dev/icc11
48	char	0666	123:12	/dev/icc12
49	char	0666	123:13	/dev/icc13
50	char	0666	123:14	/dev/icc14
51	char	0666	123:15	/dev/icc15
52	char	0666	123:2	/dev/icc2
53	char	0666	123:3	/dev/icc3
54	char	0666	123:4	/dev/icc4
55	char	0666	123:5	/dev/icc5
56	char	0666	123:6	/dev/icc6
57	char	0666	123:7	/dev/icc7
58	char	0666	123:8	/dev/icc8
59	char	0666	123:9	/dev/icc9
60	char	0644	124:0	/dev/icsm
61	symlink	0777	../tmp/log	/dev/log
62	char	0640	1:1	/dev/mem
63	char	0640	90:0	/dev/mtd0
64	char	0640	90:2	/dev/mtd1
65	char	0640	90:4	/dev/mtd2
66	char	0640	90:6	/dev/mtd3
67	block	0640	31:0	/dev/mtdblock0
68	block	0640	31:1	/dev/mtdblock1
69	block	0640	31:2	/dev/mtdblock2
70	block	0640	31:3	/dev/mtdblock3
71	char	0666	1:3	/dev/null
72	char	0666	125:0	/dev/nvmd
73	char	0666	5:2	/dev/ptmx
74	dir	0755	-	/dev/pts
75	char	0660	251:0	/dev/pvc_eeprom
76	char	0660	247:0	/dev/pvc_gpio
77	char	0666	126:0	/dev/pvc_pci_power
78	char	0666	1:8	/dev/random
79	char	0666	80:0	/dev/sdd
80	dir	0777	-	/dev/shm
81	char	0660	250:0	/dev/smt
82	char	0666	192:0	/dev/stpbt
83	char	0666	190:0	/dev/stpwmt
84	char	0600	204:64	/dev/ttyAMA
85	char	0666	252:0	/dev/ttyGS
86	char	0666	1:9	/dev/urandom
87	char	0666	240:0	/dev/usb_mem
88	char	0666	153:0	/dev/wmtWifi
89	char	0666	1:5	/dev/zero
90	dir	0775	-	/etc
91	dir	0755	-	/etc/dhcp
92	file	0644	1566	/etc/dhcp/dhclient.conf
93	file	0644	3551	/etc/dhcp/dhcpd.conf
94	file	0644	1376	/etc/dhcpcd.conf
95	file	0664	189	/etc/fstab
96	file	0644	307	/etc/group
97	file	0644	10	/etc/hostname
98	file	0644	40	/etc/hosts
99	dir	0775	-	/etc/init.d
100	file	0775	1262	/etc/init.d/S02-mount
101	file	0775	1107	/etc/init.d/S03-modules
102	file	0775	135	/etc/init.d/S10-ifup
103	file	0755	1321	/etc/init.d/S20urandom
104	file	0775	186	/etc/init.d/btdevstart
105	file	0775	644	/etc/init.d/btdevstop
106	file	0775	841	/etc/init.d/btteststart
107	file	0775	456	/etc/init.d/btteststop
108	file	0775	125	/etc/init.d/cfxfactstart
109	file	0775	564	/etc/init.d/ifup
110	file	0775	1625	/etc/init.d/lighttpd
111	file	0775	71	/etc/init.d/mediastart
112	file	0775	1186	/etc/init.d/mount
113	file	0775	733	/etc/init.d/netdevstart
114	file	0775	1322	/etc/init.d/netdevstop
115	file	0775	222	/etc/init.d/netstart
116	file	0775	125	/etc/init.d/pcistart
117	file	0755	423	/etc/init.d/rcK
118	file	0755	408	/etc/init.d/rcS
119	file	0775	113	/etc/init.d/usbdevstart
120	file	0775	5457	/etc/init.d/usbgadget
121	file	0775	372	/etc/init.d/wait_if_down
122	file	0775	366	/etc/init.d/wait_if_up
123	file	0775	799	/etc/init.d/wait_supp_start
124	file	0775	323	/etc/init.d/wait_supp_stop
125	file	0775	1476	/etc/init.d/wifidevrestart
126	file	0775	481	/etc/init.d/wifidevstart
127	file	0775	546	/etc/init.d/wifidevstop
128	file	0644	791	/etc/inittab
129	dir	0755	-	/etc/iproute2
130	file	0644	21	/etc/issue
131	dir	0755	-	/etc/libnl
132	file	0644	1130	/etc/libnl/classid
133	file	0644	1532	/etc/libnl/pktloc
134	dir	0755	-	/etc/lighttpd
142	file	0664	11746	/etc/lighttpd.conf
135	dir	0755	-	/etc/lighttpd/conf.d
136	file	0644	742	/etc/lighttpd/conf.d/access_log.conf
137	file	0644	1043	/etc/lighttpd/conf.d/debug.conf
138	file	0644	1398	/etc/lighttpd/conf.d/dirlisting.conf
139	file	0644	21589	/etc/lighttpd/conf.d/mime.conf
140	file	0644	13431	/etc/lighttpd/lighttpd.conf
141	file	0644	3305	/etc/lighttpd/modules.conf
143	dir	0775	-	/etc/menuxml
144	file	0764	297574	/etc/menuxml/MC892_allmenu.xml
145	file	0664	23	/etc/modules
146	symlink	0777	../proc/self/mounts	/etc/mtab
147	dir	0775	-	/etc/network
148	dir	0755	-	/etc/network/if-down.d
149	dir	0755	-	/etc/network/if-post-down.d
150	dir	0755	-	/etc/network/if-pre-up.d
151	file	0755	576	/etc/network/if-pre-up.d/wait_iface
152	dir	0755	-	/etc/network/if-up.d
153	file	0644	77	/etc/network/interfaces
154	symlink	0777	/usr/pvc/etc/network/run	/etc/network/run
155	file	0644	230	/etc/nsswitch.conf
156	dir	0755	-	/etc/pam.d
157	file	0644	307	/etc/pam.d/login
158	file	0644	120	/etc/pam.d/other
159	file	0644	400	/etc/pam.d/su
160	file	0644	400	/etc/pam.d/su-l
161	file	0644	340	/etc/passwd
162	file	0644	324	/etc/profile
163	dir	0755	-	/etc/profile.d
164	file	0644	10	/etc/profile.d/umask.sh
165	dir	0775	-	/etc/rc3.d
166	symlink	0777	/usr/pvc/etc/resolv.conf	/etc/resolv.conf
167	dir	0755	-	/etc/security
168	file	0644	4620	/etc/security/access.conf
169	file	0644	3635	/etc/security/group.conf
170	file	0644	1835	/etc/security/limits.conf
171	dir	0755	-	/etc/security/limits.d
172	file	0644	1440	/etc/security/namespace.conf
173	dir	0755	-	/etc/security/namespace.d
174	file	0755	1016	/etc/security/namespace.init
175	file	0644	2972	/etc/security/pam_env.conf
176	file	0644	2179	/etc/security/time.conf
177	file	0600	243	/etc/shadow
178	dir	0755	-	/etc/ssl
179	dir	0755	-	/etc/ssl/certs
180	file	0664	1242	/etc/ssl/certs/Security_Communication_Root_CA.pem
181	dir	0755	-	/etc/ssl/man
182	dir	0755	-	/etc/ssl/man/man1
183	dir	0755	-	/etc/ssl/man/man3
184	dir	0755	-	/etc/ssl/man/man5
185	dir	0755	-	/etc/ssl/man/man7
186	dir	0755	-	/etc/ssl/misc
187	file	0755	5175	/etc/ssl/misc/CA.sh
188	file	0755	119	/etc/ssl/misc/c_hash
189	file	0755	152	/etc/ssl/misc/c_info
190	file	0755	112	/etc/ssl/misc/c_issuer
191	file	0755	110	/etc/ssl/misc/c_name
192	file	0644	10835	/etc/ssl/openssl.cnf
193	dir	0755	-	/etc/ssl/private
194	dir	0775	-	/etc/wpa_supplicant
195	file	0664	74203	/etc/wpa_supplicant/hostapd.conf
196	file	0664	81	/etc/wpa_supplicant/wpa_supplicant.conf
197	dir	0775	-	/etc/www
198	file	0755	10624	/etc/www/cam.fcgi
199	dir	0775	-	/lib
200	symlink	0777	/mnt/rfs2/lib/dhcpcd	/lib/dhcpcd
201	dir	0775	-	/lib/firmware
202	symlink	0777	/tmp/mediatek/WIFI	/lib/firmware/WIFI
203	symlink	0777	/mnt/rfs2/lib/firmware/WIFI_RAM_CODE_MT6630	/lib/firmware/WIFI_RAM_CODE_MT6630
204	symlink	0777	/mnt/rfs2/lib/firmware/WIFI_org	/lib/firmware/WIFI_org
205	symlink	0777	/mnt/rfs2/lib/firmware/WMT.cfg	/lib/firmware/WMT.cfg
206	symlink	0777	/mnt/rfs2/lib/firmware/entropy.bin	/lib/firmware/entropy.bin
207	symlink	0777	/mnt/rfs2/lib/firmware/mt6630_patch_e3_0_hdr.bin	/lib/firmware/mt6630_patch_e3_0_hdr.bin
208	symlink	0777	/mnt/rfs2/lib/firmware/mt6630_patch_e3_1_hdr.bin	/lib/firmware/mt6630_patch_e3_1_hdr.bin
209	symlink	0777	/mnt/rfs2/lib/firmware/wifi.cfg	/lib/firmware/wifi.cfg
210	symlink	0777	/mnt/rfs2/lib/ifupdown	/lib/ifupdown
211	file	0755	135432	/lib/ld-2.23.so
212	symlink	0777	ld-2.23.so	/lib/ld-linux.so.3
213	symlink	0777	libatomic.so.1.0.0	/lib/libatomic.so
214	symlink	0777	libblkid.so.1.1.0	/lib/libblkid.so.1
215	file	0755	208064	/lib/libblkid.so.1.1.0
216	file	0755	1222520	/lib/libc-2.23.so
217	symlink	0777	libc-2.23.so	/lib/libc.so.6
218	symlink	0777	/mnt/rfs2/lib/libcrypt-2.23.so	/lib/libcrypt-2.23.so
219	symlink	0777	libcrypt-2.23.so	/lib/libcrypt.so.1
220	file	0755	11128	/lib/libdl-2.23.so
221	symlink	0777	libdl-2.23.so	/lib/libdl.so.2
222	file	0644	132	/lib/libgcc_s.so
223	file	0644	122180	/lib/libgcc_s.so.1
224	symlink	0777	/mnt/rfs2/lib/libm-2.23.so	/lib/libm-2.23.so
225	symlink	0777	libm-2.23.so	/lib/libm.so.6
226	symlink	0777	libmount.so.1.1.0	/lib/libmount.so.1
227	file	0755	235396	/lib/libmount.so.1.1.0
228	file	0755	73008	/lib/libnsl-2.23.so
229	symlink	0777	libnsl-2.23.so	/lib/libnsl.so.1
230	file	0755	17868	/lib/libnss_dns-2.23.so
231	symlink	0777	libnss_dns-2.23.so	/lib/libnss_dns.so.2
232	file	0755	38404	/lib/libnss_files-2.23.so
233	symlink	0777	libnss_files-2.23.so	/lib/libnss_files.so.2
234	symlink	0777	libpam.so.0.84.2	/lib/libpam.so
235	symlink	0777	libpam.so.0.84.2	/lib/libpam.so.0
236	file	0755	44872	/lib/libpam.so.0.84.2
237	symlink	0777	libpam_misc.so.0.82.1	/lib/libpam_misc.so
238	symlink	0777	libpam_misc.so.0.82.1	/lib/libpam_misc.so.0
239	file	0755	9340	/lib/libpam_misc.so.0.82.1
240	symlink	0777	libpamc.so.0.82.1	/lib/libpamc.so
241	symlink	0777	libpamc.so.0.82.1	/lib/libpamc.so.0
242	symlink	0777	/mnt/rfs2/lib/libpamc.so.0.82.1	/lib/libpamc.so.0.82.1
243	file	0755	90748	/lib/libpthread-2.23.so
244	symlink	0777	libpthread-2.23.so	/lib/libpthread.so.0
245	file	0755	73600	/lib/libresolv-2.23.so
246	symlink	0777	libresolv-2.23.so	/lib/libresolv.so.2
247	file	0755	28260	/lib/librt-2.23.so
248	symlink	0777	librt-2.23.so	/lib/librt.so.1
249	symlink	0777	/mnt/rfs2/lib/libutil-2.23.so	/lib/libutil-2.23.so
250	symlink	0777	libutil-2.23.so	/lib/libutil.so.1
251	symlink	0777	libuuid.so.1.3.0	/lib/libuuid.so.1
252	file	0755	13772	/lib/libuuid.so.1.3.0
253	dir	0775	-	/lib/modules
254	dir	0775	-	/lib/modules/3.18.18
255	dir	0775	-	/lib/modules/3.18.18/extra
256	symlink	0777	/mnt/rfs2/lib/modules/3.18.18/extra/common	/lib/modules/3.18.18/extra/common
257	file	0664	16452	/lib/modules/3.18.18/extra/cpu_iccdrv.ko
258	file	0664	6988	/lib/modules/3.18.18/extra/cpu_icsmdrv.ko
259	file	0664	61352	/lib/modules/3.18.18/extra/nvmd.ko
260	file	0664	6044	/lib/modules/3.18.18/extra/pvc_eepromdrv.ko
261	file	0664	5608	/lib/modules/3.18.18/extra/pvc_gpiodrv.ko
262	file	0664	12820	/lib/modules/3.18.18/extra/pvc_pci_power.ko
263	file	0664	134844	/lib/modules/3.18.18/extra/sdd.ko
264	file	0644	57608	/lib/modules/3.18.18/extra/ultrap2_mod.ko
265	symlink	0777	/mnt/rfs2/lib/modules/3.18.18/extra/usb_mem.ko	/lib/modules/3.18.18/extra/usb_mem.ko
266	symlink	0777	/mnt/rfs2/lib/modules/3.18.18/extra/wlan	/lib/modules/3.18.18/extra/wlan
267	symlink	0777	/mnt/rfs2/lib/modules/3.18.18/kernel	/lib/modules/3.18.18/kernel
268	file	0644	3641	/lib/modules/3.18.18/modules.alias
269	file	0644	5692	/lib/modules/3.18.18/modules.alias.bin
270	file	0664	2881	/lib/modules/3.18.18/modules.builtin
271	file	0644	4597	/lib/modules/3.18.18/modules.builtin.bin
272	file	0644	3999	/lib/modules/3.18.18/modules.dep
273	file	0644	6922	/lib/modules/3.18.18/modules.dep.bin
274	file	0644	52	/lib/modules/3.18.18/modules.devname
275	file	0664	2221	/lib/modules/3.18.18/modules.order
276	file	0644	131	/lib/modules/3.18.18/modules.softdep
277	file	0644	6366	/lib/modules/3.18.18/modules.symbols
278	file	0644	7005	/lib/modules/3.18.18/modules.symbols.bin
279	dir	0755	-	/lib/security
280	file	0755	10840	/lib/security/pam_access.so
281	file	0755	4812	/lib/security/pam_debug.so
282	file	0755	2984	/lib/security/pam_deny.so
283	file	0755	5020	/lib/security/pam_echo.so
284	file	0755	10272	/lib/security/pam_env.so
285	file	0755	10272	/lib/security/pam_exec.so
286	file	0755	4808	/lib/security/pam_faildelay.so
287	dir	0755	-	/lib/security/pam_filter
289	file	0755	10024	/lib/security/pam_filter.so
288	file	0755	5240	/lib/security/pam_filter/upperLOWER
290	file	0755	4556	/lib/security/pam_ftp.so
291	file	0755	9372	/lib/security/pam_group.so
292	file	0755	6724	/lib/security/pam_issue.so
293	file	0755	5624	/lib/security/pam_keyinit.so
294	file	0755	10172	/lib/security/pam_lastlog.so
295	file	0755	14080	/lib/security/pam_limits.so
296	file	0755	7080	/lib/security/pam_listfile.so
297	file	0755	4368	/lib/security/pam_localuser.so
298	file	0755	4600	/lib/security/pam_loginuid.so
299	file	0755	7672	/lib/security/pam_mail.so
300	file	0755	5636	/lib/security/pam_mkhomedir.so
301	file	0755	3924	/lib/security/pam_motd.so
302	file	0755	25556	/lib/security/pam_namespace.so
303	file	0755	4596	/lib/security/pam_nologin.so
304	file	0755	3264	/lib/security/pam_permit.so
305	file	0755	10228	/lib/security/pam_pwhistory.so
306	file	0755	4352	/lib/security/pam_rhosts.so
307	file	0755	3500	/lib/security/pam_rootok.so
308	file	0755	5676	/lib/security/pam_securetty.so
309	file	0755	4064	/lib/security/pam_shells.so
310	file	0755	9176	/lib/security/pam_stress.so
311	file	0755	8668	/lib/security/pam_succeed_if.so
312	file	0755	9780	/lib/security/pam_tally.so
313	file	0755	9784	/lib/security/pam_tally2.so
314	file	0755	8416	/lib/security/pam_time.so
315	file	0755	13380	/lib/security/pam_timestamp.so
316	file	0755	6192	/lib/security/pam_umask.so
317	file	0755	35956	/lib/security/pam_unix.so
318	file	0755	3896	/lib/security/pam_warn.so
319	file	0755	5184	/lib/security/pam_wheel.so
320	file	0755	13216	/lib/security/pam_xauth.so
321	symlink	0777	/mnt/rfs2/libexec	/libexec
322	symlink	0777	/mnt/rfs2/media	/media
323	dir	0775	-	/mnt
324	dir	0775	-	/mnt/CamShare
325	dir	0775	-	/mnt/rfs2
326	dir	0755	-	/opt
327	dir	0755	-	/proc
328	dir	0700	-	/root
329	dir	0755	-	/run
330	dir	0775	-	/sbin
331	file	0755	44036	/sbin/agetty
332	symlink	0777	/mnt/rfs2/sbin/arping	/sbin/arping
333	symlink	0777	../usr/bin/kmod	/sbin/depmod
334	symlink	0777	/mnt/rfs2/sbin/dhclient	/sbin/dhclient
335	symlink	0777	/mnt/rfs2/sbin/dhclient-script	/sbin/dhclient-script
336	symlink	0777	/mnt/rfs2/sbin/dhcpcd	/sbin/dhcpcd
337	symlink	0777	agetty	/sbin/getty
338	symlink	0777	/mnt/rfs2/sbin/ifconfig	/sbin/ifconfig
339	symlink	0777	/sbin/ifup	/sbin/ifdown
340	symlink	0777	/sbin/ifup	/sbin/ifquery
341	symlink	0777	/mnt/rfs2/sbin/ifup	/sbin/ifup
342	file	0755	30012	/sbin/init
343	symlink	0777	../usr/bin/kmod	/sbin/insmod
344	symlink	0777	/mnt/rfs2/sbin/iwconfig	/sbin/iwconfig
345	symlink	0777	iwconfig	/sbin/iwgetid
346	symlink	0777	iwconfig	/sbin/iwlist
347	symlink	0777	iwconfig	/sbin/iwpriv
348	symlink	0777	iwconfig	/sbin/iwspy
349	file	0755	14680	/sbin/killall5
350	symlink	0777	../usr/bin/kmod	/sbin/lsmod
351	symlink	0777	../usr/bin/kmod	/sbin/modinfo
352	symlink	0777	../usr/bin/kmod	/sbin/modprobe
353	symlink	0777	/mnt/rfs2/sbin/rdisc	/sbin/rdisc
354	symlink	0777	../usr/bin/kmod	/sbin/rmmod
355	symlink	0777	/mnt/rfs2/sbin/route	/sbin/route
356	symlink	0777	/mnt/rfs2/sbin/sulogin	/sbin/sulogin
357	symlink	0777	/mnt/rfs2/sbin/sysctl	/sbin/sysctl
358	dir	0755	-	/sys
359	dir	1777	-	/tmp
360	dir	0775	-	/usr
361	dir	0775	-	/usr/bin
362	symlink	0777	/mnt/rfs2/usr/bin/bunzip2	/usr/bin/bunzip2
363	symlink	0777	/mnt/rfs2/usr/bin/bzcat	/usr/bin/bzcat
364	symlink	0777	bzdiff	/usr/bin/bzcmp
365	symlink	0777	/mnt/rfs2/usr/bin/bzdiff	/usr/bin/bzdiff
366	symlink	0777	bzgrep	/usr/bin/bzegrep
367	symlink	0777	bzgrep	/usr/bin/bzfgrep
368	symlink	0777	/mnt/rfs2/usr/bin/bzgrep	/usr/bin/bzgrep
369	symlink	0777	/mnt/rfs2/usr/bin/bzip2	/usr/bin/bzip2
370	symlink	0777	/mnt/rfs2/usr/bin/bzip2recover	/usr/bin/bzip2recover
371	symlink	0777	bzmore	/usr/bin/bzless
372	symlink	0777	/mnt/rfs2/usr/bin/bzmore	/usr/bin/bzmore
373	symlink	0777	/mnt/rfs2/usr/bin/cgi-fcgi	/usr/bin/cgi-fcgi
374	symlink	0777	/mnt/rfs2/usr/bin/curl	/usr/bin/curl
375	symlink	0777	/mnt/rfs2/usr/bin/egrep	/usr/bin/egrep
376	symlink	0777	/mnt/rfs2/usr/bin/fgrep	/usr/bin/fgrep
377	file	0755	85408	/usr/bin/grep
378	file	0755	16428	/usr/bin/id
379	symlink	0777	/mnt/rfs2/usr/bin/iperf	/usr/bin/iperf
380	symlink	0777	/usr/sbin/xtables-multi	/usr/bin/iptables-xml
381	file	0755	17436	/usr/bin/kill
382	file	0755	99940	/usr/bin/kmod
383	symlink	0777	/mnt/rfs2/usr/bin/less	/usr/bin/less
384	symlink	0777	/mnt/rfs2/usr/bin/lspci	/usr/bin/lspci
385	symlink	0777	/mnt/rfs2/usr/bin/openssl	/usr/bin/openssl
386	symlink	0777	/mnt/rfs2/usr/bin/pcregrep	/usr/bin/pcregrep
387	symlink	0777	/mnt/rfs2/usr/bin/pcretest	/usr/bin/pcretest
388	symlink	0777	/mnt/rfs2/usr/bin/setpci	/usr/bin/setpci
389	symlink	0777	/mnt/rfs2/usr/bin/strace	/usr/bin/strace
390	symlink	0777	/mnt/rfs2/usr/bin/strace-log-merge	/usr/bin/strace-log-merge
391	symlink	0777	/mnt/rfs2/usr/bin/time	/usr/bin/time
392	symlink	0777	/mnt/rfs2/usr/bin/update-pciids	/usr/bin/update-pciids
393	symlink	0777	/mnt/rfs2/usr/bin/uptime	/usr/bin/uptime
394	dir	0775	-	/usr/lib
395	symlink	0777	/mnt/rfs2/usr/lib/engines	/usr/lib/engines
396	symlink	0777	../../lib/libblkid.so.1.1.0	/usr/lib/libblkid.so
397	symlink	0777	libbz2.so.1.0.6	/usr/lib/libbz2.so
398	symlink	0777	libbz2.so.1.0.6	/usr/lib/libbz2.so.1.0
399	symlink	0777	/mnt/rfs2/usr/lib/libbz2.so.1.0.6	/usr/lib/libbz2.so.1.0.6
400	symlink	0777	libcrypto.so.1.0.0	/usr/lib/libcrypto.so
401	symlink	0777	/mnt/rfs2/usr/lib/libcrypto.so.1.0.0	/usr/lib/libcrypto.so.1.0.0
402	symlink	0777	libcurl.so.4.4.0	/usr/lib/libcurl.so
403	symlink	0777	libcurl.so.4.4.0	/usr/lib/libcurl.so.4
404	symlink	0777	/mnt/rfs2/usr/lib/libcurl.so.4.4.0	/usr/lib/libcurl.so.4.4.0
405	symlink	0777	libncurses.so.5.9	/usr/lib/libcurses.so
406	symlink	0777	libexpat.so.1.6.2	/usr/lib/libexpat.so
407	symlink	0777	libexpat.so.1.6.2	/usr/lib/libexpat.so.1
408	symlink	0777	/mnt/rfs2/usr/lib/libexpat.so.1.6.2	/usr/lib/libexpat.so.1.6.2
409	symlink	0777	libfcgi++.so.0.0.0	/usr/lib/libfcgi++.so
410	symlink	0777	libfcgi++.so.0.0.0	/usr/lib/libfcgi++.so.0
411	symlink	0777	/mnt/rfs2/usr/lib/libfcgi++.so.0.0.0	/usr/lib/libfcgi++.so.0.0.0
412	symlink	0777	libfcgi.so.0.0.0	/usr/lib/libfcgi.so
413	symlink	0777	libfcgi.so.0.0.0	/usr/lib/libfcgi.so.0
414	symlink	0777	/mnt/rfs2/usr/lib/libfcgi.so.0.0.0	/usr/lib/libfcgi.so.0.0.0
415	symlink	0777	libffi.so.6.0.4	/usr/lib/libffi.so
416	symlink	0777	libffi.so.6.0.4	/usr/lib/libffi.so.6
417	symlink	0777	/mnt/rfs2/usr/lib/libffi.so.6.0.4	/usr/lib/libffi.so.6.0.4
418	symlink	0777	libip4tc.so.0.1.0	/usr/lib/libip4tc.so
419	symlink	0777	libip4tc.so.0.1.0	/usr/lib/libip4tc.so.0
420	symlink	0777	/mnt/rfs2/usr/lib/libip4tc.so.0.1.0	/usr/lib/libip4tc.so.0.1.0
421	symlink	0777	libip6tc.so.0.1.0	/usr/lib/libip6tc.so
422	symlink	0777	libip6tc.so.0.1.0	/usr/lib/libip6tc.so.0
423	symlink	0777	/mnt/rfs2/usr/lib/libip6tc.so.0.1.0	/usr/lib/libip6tc.so.0.1.0
424	symlink	0777	libiptc.so.0.0.0	/usr/lib/libiptc.so
425	symlink	0777	libiptc.so.0.0.0	/usr/lib/libiptc.so.0
426	symlink	0777	/mnt/rfs2/usr/lib/libiptc.so.0.0.0	/usr/lib/libiptc.so.0.0.0
427	symlink	0777	libkmod.so.2.3.1	/usr/lib/libkmod.so
428	symlink	0777	libkmod.so.2.3.1	/usr/lib/libkmod.so.2
429	symlink	0777	/mnt/rfs2/usr/lib/libkmod.so.2.3.1	/usr/lib/libkmod.so.2.3.1
430	symlink	0777	../../lib/libmount.so.1.1.0	/usr/lib/libmount.so
431	symlink	0777	libncurses.so.5	/usr/lib/libncurses.so
432	symlink	0777	libncurses.so.5.9	/usr/lib/libncurses.so.5
433	file	0755	182808	/usr/lib/libncurses.so.5.9
434	symlink	0777	libnl-3.so.200.22.0	/usr/lib/libnl-3.so
435	symlink	0777	libnl-3.so.200.22.0	/usr/lib/libnl-3.so.200
436	symlink	0777	/mnt/rfs2/usr/lib/libnl-3.so.200.22.0	/usr/lib/libnl-3.so.200.22.0
437	symlink	0777	libnl-genl-3.so.200.22.0	/usr/lib/libnl-genl-3.so
438	symlink	0777	libnl-genl-3.so.200.22.0	/usr/lib/libnl-genl-3.so.200
439	symlink	0777	/mnt/rfs2/usr/lib/libnl-genl-3.so.200.22.0	/usr/lib/libnl-genl-3.so.200.22.0
440	symlink	0777	libnl-idiag-3.so.200.22.0	/usr/lib/libnl-idiag-3.so
441	symlink	0777	libnl-idiag-3.so.200.22.0	/usr/lib/libnl-idiag-3.so.200
442	symlink	0777	/mnt/rfs2/usr/lib/libnl-idiag-3.so.200.22.0	/usr/lib/libnl-idiag-3.so.200.22.0
443	symlink	0777	libnl-nf-3.so.200.22.0	/usr/lib/libnl-nf-3.so
444	symlink	0777	libnl-nf-3.so.200.22.0	/usr/lib/libnl-nf-3.so.200
445	symlink	0777	/mnt/rfs2/usr/lib/libnl-nf-3.so.200.22.0	/usr/lib/libnl-nf-3.so.200.22.0
446	symlink	0777	libnl-route-3.so.200.22.0	/usr/lib/libnl-route-3.so
447	symlink	0777	libnl-route-3.so.200.22.0	/usr/lib/libnl-route-3.so.200
448	symlink	0777	/mnt/rfs2/usr/lib/libnl-route-3.so.200.22.0	/usr/lib/libnl-route-3.so.200.22.0
449	symlink	0777	libnl-xfrm-3.so.200.22.0	/usr/lib/libnl-xfrm-3.so
450	symlink	0777	libnl-xfrm-3.so.200.22.0	/usr/lib/libnl-xfrm-3.so.200
451	symlink	0777	/mnt/rfs2/usr/lib/libnl-xfrm-3.so.200.22.0	/usr/lib/libnl-xfrm-3.so.200.22.0
452	symlink	0777	libpci.so.3	/usr/lib/libpci.so
453	symlink	0777	libpci.so.3.5.2	/usr/lib/libpci.so.3
454	symlink	0777	/mnt/rfs2/usr/lib/libpci.so.3.5.2	/usr/lib/libpci.so.3.5.2
455	symlink	0777	libpcre.so.1.2.8	/usr/lib/libpcre.so
456	symlink	0777	libpcre.so.1.2.8	/usr/lib/libpcre.so.1
457	symlink	0777	/mnt/rfs2/usr/lib/libpcre.so.1.2.8	/usr/lib/libpcre.so.1.2.8
458	symlink	0777	libpcrecpp.so.0.0.1	/usr/lib/libpcrecpp.so
459	symlink	0777	libpcrecpp.so.0.0.1	/usr/lib/libpcrecpp.so.0
460	symlink	0777	/mnt/rfs2/usr/lib/libpcrecpp.so.0.0.1	/usr/lib/libpcrecpp.so.0.0.1
461	symlink	0777	libpcreposix.so.0.0.4	/usr/lib/libpcreposix.so
462	symlink	0777	libpcreposix.so.0.0.4	/usr/lib/libpcreposix.so.0
463	symlink	0777	/mnt/rfs2/usr/lib/libpcreposix.so.0.0.4	/usr/lib/libpcreposix.so.0.0.4
464	symlink	0777	libpng16.so	/usr/lib/libpng.so
465	symlink	0777	libpng16.so.16.28.0	/usr/lib/libpng16.so
466	symlink	0777	libpng16.so.16.28.0	/usr/lib/libpng16.so.16
467	symlink	0777	/mnt/rfs2/usr/lib/libpng16.so.16.28.0	/usr/lib/libpng16.so.16.28.0
468	symlink	0777	libprocps.so.6.0.0	/usr/lib/libprocps.so
469	symlink	0777	libprocps.so.6.0.0	/usr/lib/libprocps.so.6
470	symlink	0777	/mnt/rfs2/usr/lib/libprocps.so.6.0.0	/usr/lib/libprocps.so.6.0.0
471	symlink	0777	libssl.so.1.0.0	/usr/lib/libssl.so
472	symlink	0777	/mnt/rfs2/usr/lib/libssl.so.1.0.0	/usr/lib/libssl.so.1.0.0
473	symlink	0777	libstdc++.so.6.0.19	/usr/lib/libstdc++.so
474	symlink	0777	libstdc++.so.6.0.19	/usr/lib/libstdc++.so.6
475	symlink	0777	/mnt/rfs2/usr/lib/libstdc++.so.6.0.19	/usr/lib/libstdc++.so.6.0.19
476	symlink	0777	../../lib/libuuid.so.1.3.0	/usr/lib/libuuid.so
477	symlink	0777	libxtables.so.12.0.0	/usr/lib/libxtables.so
478	symlink	0777	libxtables.so.12.0.0	/usr/lib/libxtables.so.12
479	symlink	0777	/mnt/rfs2/usr/lib/libxtables.so.12.0.0	/usr/lib/libxtables.so.12.0.0
480	symlink	0777	libz.so.1.2.11	/usr/lib/libz.so
481	symlink	0777	libz.so.1.2.11	/usr/lib/libz.so.1
482	file	0755	74100	/usr/lib/libz.so.1.2.11
483	symlink	0777	/mnt/rfs2/usr/lib/lighttpd	/usr/lib/lighttpd
484	dir	0775	-	/usr/lib/tc
485	symlink	0777	/mnt/rfs2/usr/lib/tc/experimental.dist	/usr/lib/tc/experimental.dist
486	symlink	0777	m_xt.so	/usr/lib/tc/m_ipt.so
487	symlink	0777	/mnt/rfs2/usr/lib/tc/m_xt.so	/usr/lib/tc/m_xt.so
488	symlink	0777	/mnt/rfs2/usr/lib/tc/normal.dist	/usr/lib/tc/normal.dist
489	symlink	0777	/mnt/rfs2/usr/lib/tc/pareto.dist	/usr/lib/tc/pareto.dist
490	symlink	0777	/mnt/rfs2/usr/lib/tc/paretonormal.dist	/usr/lib/tc/paretonormal.dist
491	symlink	0777	../share/terminfo	/usr/lib/terminfo
492	symlink	0777	/mnt/rfs2/usr/lib/xtables	/usr/lib/xtables
493	symlink	0777	/mnt/rfs2/usr/local	/usr/local
494	dir	0775	-	/usr/pvc
495	dir	0775	-	/usr/pvc/bin
496	symlink	0777	/mnt/rfs2/usr/pvc/bin/bt	/usr/pvc/bin/bt
497	symlink	0777	/mnt/rfs2/usr/pvc/bin/bt_drv	/usr/pvc/bin/bt_drv
498	symlink	0777	/mnt/rfs2/usr/pvc/bin/cfx_apl	/usr/pvc/bin/cfx_apl
499	file	0755	450016	/usr/pvc/bin/dfs
500	symlink	0777	/mnt/rfs2/usr/pvc/bin/dlna	/usr/pvc/bin/dlna
501	symlink	0777	/mnt/rfs2/usr/pvc/bin/get_noise	/usr/pvc/bin/get_noise
502	symlink	0777	/mnt/rfs2/usr/pvc/bin/hci_cmd	/usr/pvc/bin/hci_cmd
503	symlink	0777	/mnt/rfs2/usr/pvc/bin/hostapd	/usr/pvc/bin/hostapd
504	symlink	0777	/mnt/rfs2/usr/pvc/bin/hostapd_cli	/usr/pvc/bin/hostapd_cli
505	symlink	0777	/mnt/rfs2/usr/pvc/bin/ipdiagDup	/usr/pvc/bin/ipdiagDup
506	symlink	0777	/mnt/rfs2/usr/pvc/bin/link	/usr/pvc/bin/link
507	symlink	0777	/mnt/rfs2/usr/pvc/bin/lvdp	/usr/pvc/bin/lvdp
508	symlink	0777	/mnt/rfs2/usr/pvc/bin/mtkbt	/usr/pvc/bin/mtkbt
509	symlink	0777	/mnt/rfs2/usr/pvc/bin/myMsleep	/usr/pvc/bin/myMsleep
510	symlink	0777	/mnt/rfs2/usr/pvc/bin/mySleep	/usr/pvc/bin/mySleep
511	symlink	0777	/mnt/rfs2/usr/pvc/bin/myTouch	/usr/pvc/bin/myTouch
512	symlink	0777	/mnt/rfs2/usr/pvc/bin/net	/usr/pvc/bin/net
513	file	0755	15808	/usr/pvc/bin/nwa
514	symlink	0777	/mnt/rfs2/usr/pvc/bin/nws	/usr/pvc/bin/nws
515	file	0775	9708	/usr/pvc/bin/pcictrl
516	symlink	0777	/mnt/rfs2/usr/pvc/bin/picm	/usr/pvc/bin/picm
517	symlink	0777	/mnt/rfs2/usr/pvc/bin/psm	/usr/pvc/bin/psm
518	symlink	0777	/mnt/rfs2/usr/pvc/bin/ptpip	/usr/pvc/bin/ptpip
519	symlink	0777	/mnt/rfs2/usr/pvc/bin/usbd	/usr/pvc/bin/usbd
520	symlink	0777	/mnt/rfs2/usr/pvc/bin/usleep	/usr/pvc/bin/usleep
521	symlink	0777	/mnt/rfs2/usr/pvc/bin/wifitest	/usr/pvc/bin/wifitest
522	symlink	0777	/mnt/rfs2/usr/pvc/bin/wmt_launcher_sdio	/usr/pvc/bin/wmt_launcher_sdio
523	symlink	0777	/mnt/rfs2/usr/pvc/bin/wmt_tool	/usr/pvc/bin/wmt_tool
524	symlink	0777	/mnt/rfs2/usr/pvc/bin/wpa_cli	/usr/pvc/bin/wpa_cli
525	symlink	0777	/mnt/rfs2/usr/pvc/bin/wpa_supplicant	/usr/pvc/bin/wpa_supplicant
526	dir	0775	-	/usr/pvc/etc
527	dir	0775	-	/usr/pvc/lib
528	file	0755	8036	/usr/pvc/lib/libDFSLib.so
529	symlink	0777	/mnt/rfs2/usr/pvc/lib/libbluetooth.blueangel.so	/usr/pvc/lib/libbluetooth.blueangel.so
530	symlink	0777	/mnt/rfs2/usr/pvc/lib/libbtcust.so	/usr/pvc/lib/libbtcust.so
531	symlink	0777	/mnt/rfs2/usr/pvc/lib/libbtcust_tab.so	/usr/pvc/lib/libbtcust_tab.so
532	symlink	0777	/mnt/rfs2/usr/pvc/lib/libbtdrv.so	/usr/pvc/lib/libbtdrv.so
533	symlink	0777	/mnt/rfs2/usr/pvc/lib/libbtstd.so	/usr/pvc/lib/libbtstd.so
534	file	0755	7200	/usr/pvc/lib/libicc.so
535	file	0755	7484	/usr/pvc/lib/libicsm.so
536	symlink	0777	/mnt/rfs2/usr/pvc/lib/libipsearch.so	/usr/pvc/lib/libipsearch.so
537	file	0755	26740	/usr/pvc/lib/libnetutil.so
538	symlink	0777	/mnt/rfs2/usr/pvc/lib/libnfs.so	/usr/pvc/lib/libnfs.so
539	symlink	0777	/mnt/rfs2/usr/pvc/lib/libpcurl.so	/usr/pvc/lib/libpcurl.so
540	file	0755	7456	/usr/pvc/lib/libpvc.so
541	file	0755	7000	/usr/pvc/lib/libpvc_eeprom.so
542	file	0755	7256	/usr/pvc/lib/libpvc_gpio.so
543	symlink	0777	/mnt/rfs2/usr/pvc/lib/libsbc_dec.so	/usr/pvc/lib/libsbc_dec.so
544	symlink	0777	/mnt/rfs2/usr/pvc/lib/libsbc_enc.so	/usr/pvc/lib/libsbc_enc.so
545	symlink	0777	/mnt/rfs2/usr/pvc/sbin	/usr/pvc/sbin
546	dir	0775	-	/usr/pvc/tmp
547	symlink	0777	/mnt/rfs2/usr/sbin	/usr/sbin
548	dir	0775	-	/usr/share
549	symlink	0777	/mnt/rfs2/usr/share/dhcpcd	/usr/share/dhcpcd
550	file	0644	245667	/usr/share/pci.ids.gz
551	symlink	0777	/mnt/rfs2/usr/share/terminfo	/usr/share/terminfo
552	dir	0775	-	/var
553	symlink	0777	../tmp	/var/cache
554	dir	0755	-	/var/db
555	dir	0775	-	/var/lib
556	dir	0755	-	/var/lib/arpd
557	symlink	0777	/tmp/var	/var/lib/dhcp
558	symlink	0777	/tmp/var	/var/lib/lighttpd
559	symlink	0777	../../tmp	/var/lib/misc
560	symlink	0777	../tmp	/var/lock
561	symlink	0777	../tmp	/var/log
562	symlink	0777	../run	/var/run
563	symlink	0777	../tmp	/var/spool
564	symlink	0777	../tmp	/var/tmp
565	dir	0755	-	/var/www
```

</details>

<details>
<summary>rootfs2 · 451 个路径</summary>

<!-- inventory rootfs2 -->
```text
inode	类型	权限	详情	路径
451	dir	0775	-	/
1	dir	0755	-	/bin
2	file	0755	35952	/bin/chmod
3	file	0755	11452	/bin/clockdiff
4	file	0755	52640	/bin/cp
5	file	0755	41312	/bin/date
6	file	0755	57788	/bin/dmesg
7	file	0755	17608	/bin/free
8	file	0755	23064	/bin/ln
9	file	0755	28068	/bin/more
10	file	0755	58628	/bin/mv
11	file	0755	97136	/bin/netstat
12	file	0755	19564	/bin/pgrep
13	file	0755	49144	/bin/ping
14	file	0755	19564	/bin/pkill
15	file	0755	23888	/bin/pmap
16	file	0755	72688	/bin/ps
17	file	0755	8416	/bin/pwdx
18	file	0755	14328	/bin/rmdir
19	file	0755	14000	/bin/run-parts
20	file	0755	16976	/bin/slabtop
21	file	0755	266672	/bin/tar
22	file	0755	14116	/bin/tload
23	file	0755	85596	/bin/top
24	file	0755	11456	/bin/tracepath
25	file	0755	15164	/bin/traceroute6
26	file	0755	28868	/bin/vmstat
27	file	0755	17964	/bin/w
28	file	0755	20032	/bin/watch
29	dir	0775	-	/lib
30	dir	0755	-	/lib/dhcpcd
31	dir	0755	-	/lib/dhcpcd/dhcpcd-hooks
32	file	0444	283	/lib/dhcpcd/dhcpcd-hooks/01-test
33	file	0444	120	/lib/dhcpcd/dhcpcd-hooks/02-dump
34	file	0444	5588	/lib/dhcpcd/dhcpcd-hooks/20-resolv.conf
35	file	0444	3503	/lib/dhcpcd/dhcpcd-hooks/30-hostname
36	file	0444	3482	/lib/dhcpcd/dhcpcd-hooks/50-ntp.conf
37	file	0555	8654	/lib/dhcpcd/dhcpcd-run-hooks
38	dir	0775	-	/lib/firmware
39	file	0664	237424	/lib/firmware/WIFI_RAM_CODE_MT6630
40	file	0664	514	/lib/firmware/WIFI_org
41	file	0664	87	/lib/firmware/WMT.cfg
42	file	0664	21	/lib/firmware/entropy.bin
43	file	0664	36264	/lib/firmware/mt6630_patch_e3_0_hdr.bin
44	file	0664	63880	/lib/firmware/mt6630_patch_e3_1_hdr.bin
45	file	0664	0	/lib/firmware/wifi.cfg
46	dir	0755	-	/lib/ifupdown
47	file	0755	666	/lib/ifupdown/settle-dad.sh
48	file	0755	31652	/lib/libcrypt-2.23.so
49	file	0755	670640	/lib/libm-2.23.so
50	file	0755	8096	/lib/libpamc.so.0.82.1
51	file	0755	9684	/lib/libutil-2.23.so
52	dir	0775	-	/lib/modules
53	dir	0775	-	/lib/modules/3.18.18
54	dir	0775	-	/lib/modules/3.18.18/extra
55	dir	0775	-	/lib/modules/3.18.18/extra/common
56	dir	0775	-	/lib/modules/3.18.18/extra/common/combo
57	file	0664	45812	/lib/modules/3.18.18/extra/common/combo/mtk_hif_sdio.ko
58	file	0664	11208	/lib/modules/3.18.18/extra/common/combo/mtk_stp_bt.ko
59	file	0664	46904	/lib/modules/3.18.18/extra/common/combo/mtk_stp_sdio.ko
60	file	0664	281828	/lib/modules/3.18.18/extra/common/combo/mtk_stp_wmt.ko
61	file	0664	9468	/lib/modules/3.18.18/extra/common/combo/mtk_wmt_wifi.ko
62	file	0664	4188	/lib/modules/3.18.18/extra/usb_mem.ko
63	dir	0775	-	/lib/modules/3.18.18/extra/wlan
64	dir	0775	-	/lib/modules/3.18.18/extra/wlan/gen3
65	file	0664	908712	/lib/modules/3.18.18/extra/wlan/gen3/wlan_gen3.ko
66	dir	0775	-	/lib/modules/3.18.18/kernel
67	dir	0775	-	/lib/modules/3.18.18/kernel/crypto
68	file	0664	4380	/lib/modules/3.18.18/kernel/crypto/deflate.ko
69	dir	0775	-	/lib/modules/3.18.18/kernel/drivers
70	dir	0775	-	/lib/modules/3.18.18/kernel/drivers/mmc
71	dir	0775	-	/lib/modules/3.18.18/kernel/drivers/mmc/host
72	file	0664	11500	/lib/modules/3.18.18/kernel/drivers/mmc/host/pvc_sdio.ko
73	dir	0775	-	/lib/modules/3.18.18/kernel/drivers/usb
74	dir	0775	-	/lib/modules/3.18.18/kernel/drivers/usb/dwc3
75	file	0664	3988	/lib/modules/3.18.18/kernel/drivers/usb/dwc3/dwc3-pvc03v.ko
76	file	0664	51524	/lib/modules/3.18.18/kernel/drivers/usb/dwc3/dwc3.ko
77	dir	0775	-	/lib/modules/3.18.18/kernel/drivers/usb/gadget
78	dir	0775	-	/lib/modules/3.18.18/kernel/drivers/usb/gadget/function
79	file	0664	12304	/lib/modules/3.18.18/kernel/drivers/usb/gadget/function/u_serial.ko
80	file	0664	8072	/lib/modules/3.18.18/kernel/drivers/usb/gadget/function/usb_f_acm.ko
81	file	0664	28256	/lib/modules/3.18.18/kernel/drivers/usb/gadget/function/usb_f_fs.ko
82	dir	0775	-	/lib/modules/3.18.18/kernel/drivers/usb/gadget/legacy
83	file	0664	7340	/lib/modules/3.18.18/kernel/drivers/usb/gadget/legacy/g_ffs.ko
84	file	0664	43560	/lib/modules/3.18.18/kernel/drivers/usb/gadget/libcomposite.ko
85	dir	0775	-	/lib/modules/3.18.18/kernel/fs
86	dir	0775	-	/lib/modules/3.18.18/kernel/fs/configfs
87	file	0664	29068	/lib/modules/3.18.18/kernel/fs/configfs/configfs.ko
88	dir	0775	-	/lib/modules/3.18.18/kernel/lib
89	file	0664	4016	/lib/modules/3.18.18/kernel/lib/ts_bm.ko
90	file	0664	5192	/lib/modules/3.18.18/kernel/lib/ts_fsm.ko
91	file	0664	3832	/lib/modules/3.18.18/kernel/lib/ts_kmp.ko
92	dir	0775	-	/lib/modules/3.18.18/kernel/lib/zlib_deflate
93	file	0664	18484	/lib/modules/3.18.18/kernel/lib/zlib_deflate/zlib_deflate.ko
94	dir	0775	-	/lib/modules/3.18.18/kernel/net
95	dir	0775	-	/lib/modules/3.18.18/kernel/net/ipv4
96	dir	0775	-	/lib/modules/3.18.18/kernel/net/ipv4/netfilter
97	file	0664	10448	/lib/modules/3.18.18/kernel/net/ipv4/netfilter/ipt_CLUSTERIP.ko
98	file	0664	4268	/lib/modules/3.18.18/kernel/net/ipv4/netfilter/ipt_ECN.ko
99	file	0664	3820	/lib/modules/3.18.18/kernel/net/ipv4/netfilter/ipt_REJECT.ko
100	file	0664	4156	/lib/modules/3.18.18/kernel/net/ipv4/netfilter/iptable_mangle.ko
101	file	0664	3848	/lib/modules/3.18.18/kernel/net/ipv4/netfilter/iptable_raw.ko
102	file	0664	4024	/lib/modules/3.18.18/kernel/net/ipv4/netfilter/nf_reject_ipv4.ko
103	dir	0775	-	/lib/modules/3.18.18/kernel/net/netfilter
104	file	0664	28160	/lib/modules/3.18.18/kernel/net/netfilter/nf_conntrack_netlink.ko
105	file	0664	8480	/lib/modules/3.18.18/kernel/net/netfilter/nfnetlink.ko
106	file	0664	12796	/lib/modules/3.18.18/kernel/net/netfilter/nfnetlink_log.ko
107	file	0664	14228	/lib/modules/3.18.18/kernel/net/netfilter/nfnetlink_queue.ko
108	file	0664	3132	/lib/modules/3.18.18/kernel/net/netfilter/xt_CLASSIFY.ko
109	file	0664	4404	/lib/modules/3.18.18/kernel/net/netfilter/xt_DSCP.ko
110	file	0664	4284	/lib/modules/3.18.18/kernel/net/netfilter/xt_HL.ko
111	file	0664	3328	/lib/modules/3.18.18/kernel/net/netfilter/xt_NFLOG.ko
112	file	0664	4688	/lib/modules/3.18.18/kernel/net/netfilter/xt_NFQUEUE.ko
113	file	0664	5312	/lib/modules/3.18.18/kernel/net/netfilter/xt_RATEEST.ko
114	file	0664	5016	/lib/modules/3.18.18/kernel/net/netfilter/xt_TCPMSS.ko
115	file	0664	3672	/lib/modules/3.18.18/kernel/net/netfilter/xt_TCPOPTSTRIP.ko
116	file	0664	4168	/lib/modules/3.18.18/kernel/net/netfilter/xt_cluster.ko
117	file	0664	3024	/lib/modules/3.18.18/kernel/net/netfilter/xt_comment.ko
118	file	0664	4192	/lib/modules/3.18.18/kernel/net/netfilter/xt_connbytes.ko
119	file	0664	8296	/lib/modules/3.18.18/kernel/net/netfilter/xt_connlimit.ko
120	file	0664	4364	/lib/modules/3.18.18/kernel/net/netfilter/xt_connmark.ko
121	file	0664	5340	/lib/modules/3.18.18/kernel/net/netfilter/xt_conntrack.ko
122	file	0664	4552	/lib/modules/3.18.18/kernel/net/netfilter/xt_dccp.ko
123	file	0664	3936	/lib/modules/3.18.18/kernel/net/netfilter/xt_dscp.ko
124	file	0664	3424	/lib/modules/3.18.18/kernel/net/netfilter/xt_esp.ko
125	file	0664	11056	/lib/modules/3.18.18/kernel/net/netfilter/xt_hashlimit.ko
126	file	0664	3752	/lib/modules/3.18.18/kernel/net/netfilter/xt_helper.ko
127	file	0664	3532	/lib/modules/3.18.18/kernel/net/netfilter/xt_hl.ko
128	file	0664	3712	/lib/modules/3.18.18/kernel/net/netfilter/xt_iprange.ko
129	file	0664	3304	/lib/modules/3.18.18/kernel/net/netfilter/xt_length.ko
130	file	0664	4152	/lib/modules/3.18.18/kernel/net/netfilter/xt_limit.ko
131	file	0664	3120	/lib/modules/3.18.18/kernel/net/netfilter/xt_mac.ko
132	file	0664	3400	/lib/modules/3.18.18/kernel/net/netfilter/xt_mark.ko
133	file	0664	3984	/lib/modules/3.18.18/kernel/net/netfilter/xt_multiport.ko
134	file	0664	6340	/lib/modules/3.18.18/kernel/net/netfilter/xt_osf.ko
135	file	0664	3292	/lib/modules/3.18.18/kernel/net/netfilter/xt_owner.ko
136	file	0664	3128	/lib/modules/3.18.18/kernel/net/netfilter/xt_pkttype.ko
137	file	0664	3548	/lib/modules/3.18.18/kernel/net/netfilter/xt_quota.ko
138	file	0664	4060	/lib/modules/3.18.18/kernel/net/netfilter/xt_rateest.ko
139	file	0664	3020	/lib/modules/3.18.18/kernel/net/netfilter/xt_realm.ko
140	file	0664	12360	/lib/modules/3.18.18/kernel/net/netfilter/xt_recent.ko
141	file	0664	3628	/lib/modules/3.18.18/kernel/net/netfilter/xt_state.ko
142	file	0664	3732	/lib/modules/3.18.18/kernel/net/netfilter/xt_statistic.ko
143	file	0664	3484	/lib/modules/3.18.18/kernel/net/netfilter/xt_string.ko
144	file	0664	3576	/lib/modules/3.18.18/kernel/net/netfilter/xt_tcpmss.ko
145	file	0664	4852	/lib/modules/3.18.18/kernel/net/netfilter/xt_time.ko
146	file	0664	3484	/lib/modules/3.18.18/kernel/net/netfilter/xt_u32.ko
147	dir	0755	-	/libexec
148	file	0755	21264	/libexec/rmt
149	dir	0755	-	/media
150	dir	0775	-	/sbin
151	file	0755	15524	/sbin/arping
152	file	0755	1337420	/sbin/dhclient
153	file	0755	8097	/sbin/dhclient-script
154	file	0555	215540	/sbin/dhcpcd
155	file	0755	56200	/sbin/ifconfig
156	file	0755	68904	/sbin/ifup
157	file	0755	66080	/sbin/iwconfig
158	file	0755	15940	/sbin/rdisc
159	file	0755	43880	/sbin/route
160	file	0755	37528	/sbin/sulogin
161	file	0755	16476	/sbin/sysctl
162	dir	0755	-	/usr
163	dir	0755	-	/usr/bin
164	file	0755	72376	/usr/bin/bunzip2
165	file	0755	72376	/usr/bin/bzcat
166	file	0755	2128	/usr/bin/bzdiff
167	file	0755	1677	/usr/bin/bzgrep
168	file	0755	72376	/usr/bin/bzip2
169	file	0755	9128	/usr/bin/bzip2recover
170	file	0755	1259	/usr/bin/bzmore
171	file	0755	13896	/usr/bin/cgi-fcgi
172	file	0755	98544	/usr/bin/curl
173	file	0755	33	/usr/bin/egrep
174	file	0755	33	/usr/bin/fgrep
175	file	0755	62968	/usr/bin/iperf
176	file	0755	105368	/usr/bin/less
177	file	0755	62080	/usr/bin/lspci
178	file	0755	497920	/usr/bin/openssl
179	file	0755	27988	/usr/bin/pcregrep
180	file	0755	56252	/usr/bin/pcretest
181	file	0755	16444	/usr/bin/setpci
182	file	0755	376364	/usr/bin/strace
183	file	0755	944	/usr/bin/strace-log-merge
184	file	0755	11512	/usr/bin/time
185	file	0755	1731	/usr/bin/update-pciids
186	file	0755	16576	/usr/bin/uptime
187	dir	0775	-	/usr/lib
188	dir	0755	-	/usr/lib/engines
189	file	0755	12252	/usr/lib/engines/lib4758cca.so
190	file	0755	10804	/usr/lib/engines/libaep.so
191	file	0755	9336	/usr/lib/engines/libatalla.so
192	file	0755	2896	/usr/lib/engines/libcapi.so
193	file	0755	16176	/usr/lib/engines/libchil.so
194	file	0755	14404	/usr/lib/engines/libcswift.so
195	file	0755	2896	/usr/lib/engines/libgmp.so
196	file	0755	70604	/usr/lib/engines/libgost.so
197	file	0755	7840	/usr/lib/engines/libnuron.so
198	file	0755	2900	/usr/lib/engines/libpadlock.so
199	file	0755	16508	/usr/lib/engines/libsureware.so
200	file	0755	12612	/usr/lib/engines/libubsec.so
201	file	0755	53972	/usr/lib/libbz2.so.1.0.6
202	file	0755	1369104	/usr/lib/libcrypto.so.1.0.0
203	file	0755	320116	/usr/lib/libcurl.so.4.4.0
204	file	0755	111500	/usr/lib/libexpat.so.1.6.2
205	file	0755	12144	/usr/lib/libfcgi++.so.0.0.0
206	file	0755	29724	/usr/lib/libfcgi.so.0.0.0
207	file	0755	23628	/usr/lib/libffi.so.6.0.4
208	file	0755	20676	/usr/lib/libip4tc.so.0.1.0
209	file	0755	21220	/usr/lib/libip6tc.so.0.1.0
210	file	0755	2896	/usr/lib/libiptc.so.0.0.0
211	file	0755	60040	/usr/lib/libkmod.so.2.3.1
212	file	0755	96304	/usr/lib/libnl-3.so.200.22.0
213	file	0755	16852	/usr/lib/libnl-genl-3.so.200.22.0
214	file	0755	23372	/usr/lib/libnl-idiag-3.so.200.22.0
215	file	0755	65280	/usr/lib/libnl-nf-3.so.200.22.0
216	file	0755	289212	/usr/lib/libnl-route-3.so.200.22.0
217	file	0755	53892	/usr/lib/libnl-xfrm-3.so.200.22.0
218	file	0644	29472	/usr/lib/libpci.so.3.5.2
219	file	0755	231508	/usr/lib/libpcre.so.1.2.8
220	file	0755	22684	/usr/lib/libpcrecpp.so.0.0.1
221	file	0755	7096	/usr/lib/libpcreposix.so.0.0.4
222	file	0755	153736	/usr/lib/libpng16.so.16.28.0
223	file	0755	53088	/usr/lib/libprocps.so.6.0.0
224	file	0755	312096	/usr/lib/libssl.so.1.0.0
225	file	0755	666964	/usr/lib/libstdc++.so.6.0.19
226	file	0755	44752	/usr/lib/libxtables.so.12.0.0
227	dir	0755	-	/usr/lib/lighttpd
228	file	0755	5192	/usr/lib/lighttpd/mod_access.so
229	file	0755	16684	/usr/lib/lighttpd/mod_accesslog.so
230	file	0755	5176	/usr/lib/lighttpd/mod_alias.so
231	file	0755	15588	/usr/lib/lighttpd/mod_auth.so
232	file	0755	9924	/usr/lib/lighttpd/mod_authn_file.so
233	file	0755	19996	/usr/lib/lighttpd/mod_cgi.so
234	file	0755	7888	/usr/lib/lighttpd/mod_compress.so
235	file	0755	6524	/usr/lib/lighttpd/mod_deflate.so
236	file	0755	18944	/usr/lib/lighttpd/mod_dirlisting.so
237	file	0755	5116	/usr/lib/lighttpd/mod_evasive.so
238	file	0755	7188	/usr/lib/lighttpd/mod_evhost.so
239	file	0755	8072	/usr/lib/lighttpd/mod_expire.so
240	file	0755	8280	/usr/lib/lighttpd/mod_extforward.so
241	file	0755	41556	/usr/lib/lighttpd/mod_fastcgi.so
242	file	0755	6124	/usr/lib/lighttpd/mod_flv_streaming.so
243	file	0755	5960	/usr/lib/lighttpd/mod_indexfile.so
244	file	0755	19284	/usr/lib/lighttpd/mod_proxy.so
245	file	0755	4708	/usr/lib/lighttpd/mod_redirect.so
246	file	0755	4056	/usr/lib/lighttpd/mod_rewrite.so
247	file	0755	11380	/usr/lib/lighttpd/mod_rrdtool.so
248	file	0755	32740	/usr/lib/lighttpd/mod_scgi.so
249	file	0755	7196	/usr/lib/lighttpd/mod_secdownload.so
250	file	0755	5164	/usr/lib/lighttpd/mod_setenv.so
251	file	0755	6256	/usr/lib/lighttpd/mod_simple_vhost.so
252	file	0755	24476	/usr/lib/lighttpd/mod_ssi.so
253	file	0755	5664	/usr/lib/lighttpd/mod_staticfile.so
254	file	0755	20992	/usr/lib/lighttpd/mod_status.so
255	file	0755	6912	/usr/lib/lighttpd/mod_uploadprogress.so
256	file	0755	6664	/usr/lib/lighttpd/mod_userdir.so
257	file	0755	6784	/usr/lib/lighttpd/mod_usertrack.so
258	file	0755	19136	/usr/lib/lighttpd/mod_webdav.so
259	dir	0755	-	/usr/lib/tc
260	file	0644	23077	/usr/lib/tc/experimental.dist
261	file	0755	7520	/usr/lib/tc/m_xt.so
262	file	0644	23573	/usr/lib/tc/normal.dist
263	file	0644	23729	/usr/lib/tc/pareto.dist
264	file	0644	23447	/usr/lib/tc/paretonormal.dist
265	dir	0755	-	/usr/lib/xtables
266	file	0755	4588	/usr/lib/xtables/libebt_802_3.so
267	file	0755	6980	/usr/lib/xtables/libebt_ip.so
268	file	0755	5924	/usr/lib/xtables/libebt_log.so
269	file	0755	4132	/usr/lib/xtables/libebt_mark_m.so
270	file	0755	6808	/usr/lib/xtables/libip6t_DNAT.so
271	file	0755	4176	/usr/lib/xtables/libip6t_DNPT.so
272	file	0755	4260	/usr/lib/xtables/libip6t_HL.so
273	file	0755	6336	/usr/lib/xtables/libip6t_LOG.so
274	file	0755	4956	/usr/lib/xtables/libip6t_MASQUERADE.so
275	file	0755	4076	/usr/lib/xtables/libip6t_NETMAP.so
276	file	0755	5056	/usr/lib/xtables/libip6t_REDIRECT.so
277	file	0755	5992	/usr/lib/xtables/libip6t_REJECT.so
278	file	0755	7044	/usr/lib/xtables/libip6t_SNAT.so
279	file	0755	4176	/usr/lib/xtables/libip6t_SNPT.so
280	file	0755	5076	/usr/lib/xtables/libip6t_ah.so
281	file	0755	5864	/usr/lib/xtables/libip6t_dst.so
282	file	0755	3080	/usr/lib/xtables/libip6t_eui64.so
283	file	0755	6004	/usr/lib/xtables/libip6t_frag.so
284	file	0755	5868	/usr/lib/xtables/libip6t_hbh.so
285	file	0755	4472	/usr/lib/xtables/libip6t_hl.so
286	file	0755	6816	/usr/lib/xtables/libip6t_icmp6.so
287	file	0755	6016	/usr/lib/xtables/libip6t_ipv6header.so
288	file	0755	5964	/usr/lib/xtables/libip6t_mh.so
289	file	0755	7116	/usr/lib/xtables/libip6t_rt.so
290	file	0755	6016	/usr/lib/xtables/libipt_CLUSTERIP.so
291	file	0755	6864	/usr/lib/xtables/libipt_DNAT.so
292	file	0755	4520	/usr/lib/xtables/libipt_ECN.so
293	file	0755	6340	/usr/lib/xtables/libipt_LOG.so
294	file	0755	4976	/usr/lib/xtables/libipt_MASQUERADE.so
295	file	0755	3960	/usr/lib/xtables/libipt_NETMAP.so
296	file	0755	5076	/usr/lib/xtables/libipt_REDIRECT.so
297	file	0755	6052	/usr/lib/xtables/libipt_REJECT.so
298	file	0755	7100	/usr/lib/xtables/libipt_SNAT.so
299	file	0755	4272	/usr/lib/xtables/libipt_TTL.so
300	file	0755	4848	/usr/lib/xtables/libipt_ULOG.so
301	file	0755	4380	/usr/lib/xtables/libipt_ah.so
302	file	0755	6996	/usr/lib/xtables/libipt_icmp.so
303	file	0755	5840	/usr/lib/xtables/libipt_realm.so
304	file	0755	4624	/usr/lib/xtables/libipt_ttl.so
305	file	0755	4108	/usr/lib/xtables/libxt_AUDIT.so
306	file	0755	3712	/usr/lib/xtables/libxt_CHECKSUM.so
307	file	0755	4424	/usr/lib/xtables/libxt_CLASSIFY.so
308	file	0755	7772	/usr/lib/xtables/libxt_CONNMARK.so
309	file	0755	4212	/usr/lib/xtables/libxt_CONNSECMARK.so
310	file	0755	9140	/usr/lib/xtables/libxt_CT.so
311	file	0755	6140	/usr/lib/xtables/libxt_DSCP.so
312	file	0755	9264	/usr/lib/xtables/libxt_HMARK.so
313	file	0755	3836	/usr/lib/xtables/libxt_IDLETIMER.so
314	file	0755	4984	/usr/lib/xtables/libxt_LED.so
315	file	0755	6556	/usr/lib/xtables/libxt_MARK.so
316	file	0755	5304	/usr/lib/xtables/libxt_NFLOG.so
317	file	0755	7412	/usr/lib/xtables/libxt_NFQUEUE.so
318	file	0755	9140	/usr/lib/xtables/libxt_NOTRACK.so
319	file	0755	8100	/usr/lib/xtables/libxt_RATEEST.so
320	file	0755	3908	/usr/lib/xtables/libxt_SECMARK.so
321	file	0755	12320	/usr/lib/xtables/libxt_SET.so
322	file	0755	4604	/usr/lib/xtables/libxt_SYNPROXY.so
323	file	0755	4424	/usr/lib/xtables/libxt_TCPMSS.so
324	file	0755	5248	/usr/lib/xtables/libxt_TCPOPTSTRIP.so
325	file	0755	4884	/usr/lib/xtables/libxt_TEE.so
326	file	0755	6164	/usr/lib/xtables/libxt_TOS.so
327	file	0755	5220	/usr/lib/xtables/libxt_TPROXY.so
328	file	0755	3248	/usr/lib/xtables/libxt_TRACE.so
329	file	0755	6768	/usr/lib/xtables/libxt_addrtype.so
330	file	0755	6196	/usr/lib/xtables/libxt_bpf.so
331	file	0755	4988	/usr/lib/xtables/libxt_cgroup.so
332	file	0755	4956	/usr/lib/xtables/libxt_cluster.so
333	file	0755	3952	/usr/lib/xtables/libxt_comment.so
334	file	0755	5900	/usr/lib/xtables/libxt_connbytes.so
335	file	0755	6268	/usr/lib/xtables/libxt_connlimit.so
336	file	0755	4680	/usr/lib/xtables/libxt_connmark.so
337	file	0755	20920	/usr/lib/xtables/libxt_conntrack.so
338	file	0755	3876	/usr/lib/xtables/libxt_cpu.so
339	file	0755	7360	/usr/lib/xtables/libxt_dccp.so
340	file	0755	6064	/usr/lib/xtables/libxt_devgroup.so
341	file	0755	6132	/usr/lib/xtables/libxt_dscp.so
342	file	0755	4876	/usr/lib/xtables/libxt_ecn.so
343	file	0755	4288	/usr/lib/xtables/libxt_esp.so
344	file	0755	20084	/usr/lib/xtables/libxt_hashlimit.so
345	file	0755	4076	/usr/lib/xtables/libxt_helper.so
346	file	0755	4416	/usr/lib/xtables/libxt_ipcomp.so
347	file	0755	8208	/usr/lib/xtables/libxt_iprange.so
348	file	0755	7200	/usr/lib/xtables/libxt_ipvs.so
349	file	0755	4188	/usr/lib/xtables/libxt_length.so
350	file	0755	5924	/usr/lib/xtables/libxt_limit.so
351	file	0755	4084	/usr/lib/xtables/libxt_mac.so
352	file	0755	7420	/usr/lib/xtables/libxt_mangle.so
353	file	0755	4592	/usr/lib/xtables/libxt_mark.so
354	file	0755	9252	/usr/lib/xtables/libxt_multiport.so
355	file	0755	3988	/usr/lib/xtables/libxt_nfacct.so
356	file	0755	4764	/usr/lib/xtables/libxt_osf.so
357	file	0755	10648	/usr/lib/xtables/libxt_owner.so
358	file	0755	5300	/usr/lib/xtables/libxt_physdev.so
359	file	0755	4824	/usr/lib/xtables/libxt_pkttype.so
360	file	0755	9104	/usr/lib/xtables/libxt_policy.so
361	file	0755	3880	/usr/lib/xtables/libxt_quota.so
362	file	0755	11620	/usr/lib/xtables/libxt_rateest.so
363	file	0755	8820	/usr/lib/xtables/libxt_recent.so
364	file	0755	4676	/usr/lib/xtables/libxt_rpfilter.so
365	file	0755	10192	/usr/lib/xtables/libxt_sctp.so
366	file	0755	14692	/usr/lib/xtables/libxt_set.so
367	file	0755	6380	/usr/lib/xtables/libxt_socket.so
368	file	0755	3292	/usr/lib/xtables/libxt_standard.so
369	file	0755	20920	/usr/lib/xtables/libxt_state.so
370	file	0755	7436	/usr/lib/xtables/libxt_statistic.so
371	file	0755	6980	/usr/lib/xtables/libxt_string.so
372	file	0755	8640	/usr/lib/xtables/libxt_tcp.so
373	file	0755	3940	/usr/lib/xtables/libxt_tcpmss.so
374	file	0755	9224	/usr/lib/xtables/libxt_time.so
375	file	0755	5108	/usr/lib/xtables/libxt_tos.so
376	file	0755	6324	/usr/lib/xtables/libxt_u32.so
377	file	0755	5932	/usr/lib/xtables/libxt_udp.so
378	dir	0775	-	/usr/local
379	dir	0775	-	/usr/local/sbin
380	dir	0775	-	/usr/pvc
381	dir	0775	-	/usr/pvc/bin
382	file	0755	92288	/usr/pvc/bin/bt
383	file	0775	10572	/usr/pvc/bin/bt_drv
384	file	0755	15456	/usr/pvc/bin/cfx_apl
385	file	0755	1059816	/usr/pvc/bin/dlna
386	file	0775	368	/usr/pvc/bin/get_noise
387	file	0775	14072	/usr/pvc/bin/hci_cmd
388	file	0775	579004	/usr/pvc/bin/hostapd
389	file	0775	45180	/usr/pvc/bin/hostapd_cli
390	file	0755	9576	/usr/pvc/bin/ipdiagDup
391	file	0755	122740	/usr/pvc/bin/link
392	file	0755	39976	/usr/pvc/bin/lvdp
393	file	0775	1555428	/usr/pvc/bin/mtkbt
394	file	0755	4828	/usr/pvc/bin/myMsleep
395	file	0755	4800	/usr/pvc/bin/mySleep
396	file	0755	4816	/usr/pvc/bin/myTouch
397	file	0755	5544	/usr/pvc/bin/net
398	file	0755	12192	/usr/pvc/bin/nws
399	file	0755	58492	/usr/pvc/bin/picm
400	file	0755	426000	/usr/pvc/bin/psm
401	file	0755	40632	/usr/pvc/bin/ptpip
402	file	0755	63176	/usr/pvc/bin/usbd
403	file	0775	5580	/usr/pvc/bin/usleep
404	file	0775	38472	/usr/pvc/bin/wifitest
405	file	0775	27580	/usr/pvc/bin/wmt_launcher_sdio
406	file	0775	6860	/usr/pvc/bin/wmt_tool
407	file	0775	74768	/usr/pvc/bin/wpa_cli
408	file	0775	1128832	/usr/pvc/bin/wpa_supplicant
409	dir	0775	-	/usr/pvc/lib
410	file	0664	694172	/usr/pvc/lib/libbluetooth.blueangel.so
411	file	0664	7644	/usr/pvc/lib/libbtcust.so
412	file	0664	6652	/usr/pvc/lib/libbtcust_tab.so
413	file	0664	33276	/usr/pvc/lib/libbtdrv.so
414	file	0664	594424	/usr/pvc/lib/libbtstd.so
415	file	0755	78928	/usr/pvc/lib/libipsearch.so
416	file	0755	33724	/usr/pvc/lib/libnfs.so
417	file	0755	7196	/usr/pvc/lib/libpcurl.so
418	file	0664	20692	/usr/pvc/lib/libsbc_dec.so
419	file	0664	18288	/usr/pvc/lib/libsbc_enc.so
420	dir	0775	-	/usr/pvc/sbin
421	dir	0775	-	/usr/sbin
422	file	0755	1528660	/usr/sbin/dhcpd
423	file	0755	173048	/usr/sbin/lighttpd
424	file	0755	6556	/usr/sbin/lighttpd-angel
425	file	0755	73240	/usr/sbin/xtables-multi
426	dir	0755	-	/usr/share
427	dir	0755	-	/usr/share/dhcpcd
428	dir	0755	-	/usr/share/dhcpcd/hooks
429	file	0444	2866	/usr/share/dhcpcd/hooks/10-wpa_supplicant
430	file	0444	885	/usr/share/dhcpcd/hooks/15-timezone
431	file	0444	811	/usr/share/dhcpcd/hooks/29-lookup-hostname
432	dir	0755	-	/usr/share/terminfo
433	dir	0755	-	/usr/share/terminfo/a
434	file	0644	1481	/usr/share/terminfo/a/ansi
435	dir	0755	-	/usr/share/terminfo/d
436	file	0644	308	/usr/share/terminfo/d/dumb
437	dir	0755	-	/usr/share/terminfo/l
438	file	0644	1790	/usr/share/terminfo/l/linux
439	dir	0755	-	/usr/share/terminfo/p
440	dir	0755	-	/usr/share/terminfo/s
441	file	0644	1564	/usr/share/terminfo/s/screen
442	dir	0755	-	/usr/share/terminfo/v
443	file	0644	1194	/usr/share/terminfo/v/vt100
444	file	0644	1188	/usr/share/terminfo/v/vt102
445	file	0644	1279	/usr/share/terminfo/v/vt200
446	file	0644	1279	/usr/share/terminfo/v/vt220
447	dir	0755	-	/usr/share/terminfo/x
448	file	0644	3270	/usr/share/terminfo/x/xterm
449	file	0644	1551	/usr/share/terminfo/x/xterm-color
450	file	0644	2247	/usr/share/terminfo/x/xterm-xfree86
```

</details>
