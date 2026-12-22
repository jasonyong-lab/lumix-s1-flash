# MC892 V2.40 Wi-Fi、SDIO 与原生 PTP/IP 启动契约

**DISASM_VERIFIED**。零售固件的 PTP/IP 启动请求来自 `postboot5` 的打印机／PTP 激活流程。它经 `postboot1` 跳板进入 `program` 的 ICC1 发送队列，再经 `nwa` 的 Unix socket 转发给 `psm`。`psm` 对 `0x39/0x0a`、控制字 0 且记录 PID 为 `-1` 的请求调用 `fork`，子分支执行 `/usr/pvc/bin/ptpip`。本地 fork 条件没有 IP 检查。整条原生流程的运行验收为 **NOT_RUN**，菜单或远程请求的上游生产者为 **UNKNOWN**。

**OFFLINE_VERIFIED**。分析器从原厂更新包校验并在内存读取 7 段，用 Capstone 解码指令，用 ELF 重定位、动态导入和 RTOS scatter 表解析调用去向。零售 WLAN 模块文件名为 `wlan_gen3.ko`，其 SDIO 客户端声明 `037a:6630` function 1。硬件寄存器文档中的裸偏移相对模块 `.text`，另行指定 `.init.text` 时以该节为准。Linux 用户进程和 RTOS 代码使用链接 VA。

## PVC 主机控制器

| DTB 节点 | MMIO / 长度 | GIC SPI 索引 / INTID | DTB 状态 |
|---|---|---|---|
| `/sdio@7c300000` | `0x7c300000 / 0x2000` | 55、56 / 87、88 | disabled |
| `/sdio@7c302000` | `0x7c302000 / 0x2000` | 57、58 / 89、90 | disabled |
| `/sdio@7c304000` | `0x7c304000 / 0x2000` | 59、60 / 91、92 | okay |

**DISASM_VERIFIED**。三个节点均匹配 `panasonic,sdhci`。零售脚本 `netdevstart` 以 `ch=0` 加载控制器，探测计数选择唯一启用节点。probe 申请 `0x400` B 并映射 `0x1000` B，两条高电平 IRQ 注册到同一 `pvcsd_irq`。实际 IRQ 分流为 **UNKNOWN**。默认频率参数来自 DTB 的 49.5 MHz。`pvcsd_clock +0x308` 读 `INFO2` bit 14，`+0x90` bit 8 控制时钟。总线宽度改变时，`set_ios +0xe60` 写 `+0xa0` 为 `0xee` 或 `0x80ee`。上电分支清 `0x70/0x78/0xd8/0xe0`。DTB 无外置时钟、稳压器、复位或卡检测 GPIO 声明，模块没有相应 provider 引用。WMT 的电源、SDIO、EIRQ 平台函数仅记录并返回 0。物理电源轨、GPIO 及 RTOS 是否另行驱动 Wi-Fi 复位为 **UNKNOWN**。

| MMIO 偏移 | **DISASM_VERIFIED** 驱动访问 |
|---|---|
| `0x00`、`0x10/0x18` | 先写参数低、高 16 位，再写命令寄存器。寄存器总线访问宽度为 32 位。 |
| `0x30/0x38/0x40` | 短响应。长响应从 `0x30` 开始，八个相隔 8 字节的寄存器。 |
| `0x20/0x28/0x98` | stop、块数和块长。CMD53 带数据，主机向命令字加入 `0x4400`，写方向再加 `0x800`，读方向加 `0x1800`。CMD5 使用 `0x700` 路径，CMD52 使用 `0x400` 路径。 |
| `0x70/0x78`、`0x80/0x88` | INFO1/INFO2 与掩码，INFO1 bit 0 命令完成、bit 2 数据结束，INFO2 bit 8/9 为 PIO 读／写缓冲状态。确认时向状态寄存器写掩码反码。 |
| `0xd0/0xd8/0xe0` | SDIO 功能中断使能、状态与掩码。`0xd8` bit 0 进入 MMC SDIO IRQ 唤醒路径。 |
| `0xc0`、`0x360/0x390` | 32 位 PIO FIFO。总字节数不是 8 的倍数时走 PIO，初始化写 `0/0x101`。DMA 路径写 `2/0`。 |
| `0x3e0/0x3e8`、`0x820/0x828/0x840/0x850/0x880` | DMA 前清扩展状态。首映射 scatterlist 的低 32 位地址写到 `0x880`，写卡／读卡模式 `0x31/0x10031` 写到 `0x820`，命令完成后向 `0x828` 写 1。`0x840/0x850` 为完成／错误，写卡与读卡使用 bit 16、17。已取证的 DMA 接口由一个地址和块几何组成。高位地址与非连续 SG 行为为 **UNKNOWN**。 |

内核 `mmc_rescan` 按 SDIO reset、idle、interface-condition、attach 进入枚举。`mmc_attach_sdio` 发 CMD5，内核等待 R4 bit 31，随后取得 RCA、选卡、读 common CIS 和 function CIS。主机 ops 的 `get_cd` 槽为空，`get_ro` 读取 INFO1 bit 7 的反值。卡侧冻结样本无物理枚举记录。

- CMD52 参数 bit 31 为写标志，30:28 为 function，27 为 RAW，25:9 为地址，7:0 为写数据。CMD53 的 bit 27、26 为块模式和递增地址，8:0 为计数，字节模式计数 0 表示 512 B。两者走 R5。
- CCCR `0x02/0x03` 用于各功能 enable／ready。块长通过 function 0 的 FBR `fn*0x100+0x10/+0x11` 写入。CIS 指针是 function 0 的 `fn*0x100+0x09` 起连续 3 B，小端。内核识别 `0x15/0x20/0x21/0x22` 并在 `0xff` 终止。MANFID 数据第 0、2 字节起各取 LE16，function 的 vendor 为 0 时继承 common CIS。FUNCE type 1 的最大块长在第 12 字节起的 LE16，SDIO 1.1+ 的启用超时单位为 10 ms，字段从第 28 字节起。两个驱动客户端均请求 512 B 块。实机 CCCR 版本、OCR 与 CIS 全字节为 **UNKNOWN**。命名可对照 [Linux SDIO CIS 解析器](https://kernel.googlesource.com/pub/scm/linux/kernel/git/stable/linux-stable.git/%2B/53729eb174c1589f9185340ffe8c10b3f39f3ef3/drivers/mmc/core/sdio_cis.c)。

## MT6630 上电、固件与 HIF

**DISASM_VERIFIED**。`netdevstart` 加载 HIF、STP/WMT、`mtk_wmt_wifi`、`wlan_gen3` 和 PVC 主机。HIF 总线的 `sdio_enable_func`、`sdio_set_block_size`、`sdio_claim_irq` 分别在 `mtk_hif_sdio +0x13cc/0x143c/0x2834`。STP function 2 在 `+5` 写 byte 2，请求驱动所有权并轮询 `+4` bit 8，向 `+0x14` 写 `0xfffe` 开中断，`+0x18/+0x1c` 为 TX/RX FIFO。WMT launcher 通过 `/dev/stpwmt` 检索 E3 补丁。先发送两条 20 B 地址命令，每条等待 8 B 确认，再跳过每份文件 28 B 头，按不超过 1,000 B 分片发送，逐片等待 5 B 确认。JSON 保留模板、计数及字节偏移。

`/dev/wmtWifi` 写 1 进入 WLAN enable。WLAN HIF 客户端表注册 `mtk_sdio_probe`，通过已安装的 `wlanProbe` 回调分配 netdev、设置 IRQ、映射 RAM 固件并调用 `wlanAdapterStart`。成功路径随后注册 netdev 和 P2P mode handler。WLAN function 1 的 HIF 偏移与 PVC MMIO 独立。

| Function 1 偏移 | 寄存器 | **DISASM_VERIFIED** 行为 |
|---|---|---|
| `0x00` | WCIR | 等 bit 21 READY。`wlanAdapterStart +0x787c/0x78dc` 最多轮询 513 次，间隔 10 ms。 |
| `0x04` | WHLPCR | 写 `0x200` 请求 driver-own，读 bit 8 作为回执。写 `0x100` 请求 fw-own。CMD52 byte 1/2 开／关 IRQ。 |
| `0x08` | WSDIOCSR | **UNKNOWN**。偏移可对照 MediaTek 头文件，零售路径的直接读写和值未取证。 |
| `0x0c` | WHCR | `+0x8288/0x8494` 清 bit 1/2，进入中断及 mailbox 的读取清除模式。 |
| `0x10/0x14` | WHISR / WHIER | WHISR 启动读 4 B，增强 IRQ 路径读 112 B。初始化向 WHIER 写 `0xffffff47`。 |
| `0x34/0x50/0x54/0x90` | WTDR1 / WRDR0 / WRDR1 / WRPLR | TX、RX0、RX1，以及 RX0 低半字／RX1 高半字长度。 |
| `0x70/0x74/0x78/0x7c` | H2DSM0/1、D2HRM0/1 | 两个 host→device 写邮箱、两个 device→host 读邮箱。任意邮箱回包的业务语义为 **UNKNOWN**。 |

寄存器命名对照 [MediaTek MT6630 寄存器头文件](https://android.googlesource.com/kernel/mediatek/%2B/android-mtk-3.18/drivers/misc/mediatek/connectivity/wlan/gen3/include/nic/mt6630_reg.h)。表内零售行为由本地模块指令验证。

RAM 固件的两段为 `0x91400 / 218112 B / 107 片` 与 `0x209c000 / 19264 B / 10 片`。每段先向 `0x34` 发送 20 B 配置命令，队列 `0x8000`、命令 1、类型 `0xa0`，段地址和长度在 `+8/+12`。随后通过 WRPLR / RX0 等 12 B 确认，比较 `+4` 事件 1、`+5` 序号、`+8` 状态 0。数据走队列 `0xc000`、命令 0，每片最多 2,048 B，包长按 4 B 对齐。最后发送 16 B 命令 2 并等 READY。READY 后仍有能力查询、基础配置和生产数据路径。能力查询发送 124 B、命令 `0x80`，在 RX1 读取并核对包类型 `0xe000` 与事件 1。关联、扫描结果和数据面需要独立回执，当前为 **NOT_RUN**。

**OFFLINE_VERIFIED**。以下相对路径均由 rootfs1 的 `/lib/firmware/` 链到 `/mnt/rfs2/lib/firmware/` 中的 rootfs2 文件。

| 文件 | B | 用途 |
|---|---:|---|
| `WIFI_RAM_CODE_MT6630` | 237424 | `kalFirmwareOpen` 请求的 MTKW 镜像，CRC32 `0x5ea36a18`。 |
| `mt6630_patch_e3_0_hdr.bin`、`mt6630_patch_e3_1_hdr.bin` | 36264、63880 | WMT E3 ROM patch，分别 37、64 片。 |
| `WMT.cfg` | 87 | WMT 配置文件。 |
| `wifi.cfg` | 0 | WLAN probe 经 `kalReadToFile` 尝试读取的配置。 |
| `WIFI_org` | 514 | `libnetutil.so@0x412520b8` 为运行文件准备的模板。 |

另有 `rootfs1:/lib/firmware/WIFI → /tmp/mediatek/WIFI`。`kalCfgDataRead16 +0x468d8` 打开 `WIFI` 并按 2 B 读配置。`nwa` 的 `0x5005/0x5007` 分支调用 `NETUTIL_UpdateNvRam`，参数是两处字节 `+0x28/+0x2c`。该函数中的输出路径是 Broadcom NVRAM 文本，MT6630 的模板复制则位于 `NETUTIL_StartNetDvice` 的另一条调用链。

## RTOS 到 psm 的原生启动

1. **DISASM_VERIFIED**。启动期 `nwa` 在 `0x117c8` 应用 `0x5004` 机型配置，并按分支调用 `netstart`。脚本挂载 rootfs2 到 `/mnt/rfs2` 并在 `/usr/pvc/bin` 启动 `net`。后者从 6 项常驻进程表中启动 `psm`，随后 `psm` 连接 `/tmp/unix_sockstream_nwa`。
2. **DISASM_VERIFIED**。`program` 的 `app_net_if_active_printer@0x52b73a` 调 `NETMW_activate_printer@0x37f984`。该 API 要求网络模块已初始化、状态字为 `0x010000b0`，以及调用参数与其 `+4` 字均非零。它保存参数首两字并经 `postboot1@0xffafd0` 投递内部事件 `0x0100002d`。`program@0x37d93c` 注册 `postboot5@0x1c07092` 作为分派器，事件经 `0x1c071e0` 跳表到 `0x1c07446`，继而到 `Netmw_activate_printer@0x1c0e8dc`。`0x0100002f` 在同一表经另一条回调分支进入状态机。step 0 调 `Netmw_check_dlna_target_registed`，超时参数为 30,000，并扫描目标表 byte `+9 == 1`、检查取消状态。随后 RTOS 发 DLNA 选择请求 `0xa003`，要求转换后的结果为 0。`psm@0x3498c/0x34aa4` 将该请求交给 peer slot 8。选择成功后进入 `netmw_activate_ptp@0x1c0e74a`，安装回调并调用启动请求构造器。
3. **DISASM_VERIFIED**。`postboot5@0x1c3cbc6` 通过 `0x1c365c8` 组装 488 B LE 事件，首五个 u32 依次是 `+0=0x39`、`+4=0`、`+8=递增请求号`、`+0xc=0`、`+0x10=0x0a`。构造器提供 112 B 子类型 payload，剩余尾部的内容为 **UNKNOWN**。`0x1c36606` 调 `postboot1@0xffb154`，跳到 `program@0x299daa`，经 `0x296190/0x296d96` 分配 ICSM pool 0 并复制 488 B，再投递给 `uiTSK289`。`0x21ab4c` 取队列并经 `0x296cf4` 调散装表里的 `0x6b48ca`。
4. **DISASM_VERIFIED**。CPU2 写目的标签 `0xc001` 的 ICC1 通知至 CPU3。20 B 通知已确认的字段为 `+0:u16 pool=0`、`+4:u32 PA`、`+8:u32 block_bytes=0x200`。PA 由 8 槽的 pool 0 分配，起点 `0x80004000`、步长 `0x200`。`nwa@0x12488/0x12620` 从 `/dev/icc1` 读通知，通过 `libicsm` 和 `/dev/mem` 映射共享块，`0x1157c` 复制 488 B，随后取消映射并经 `/dev/icsm` 释放块。
5. **DISASM_VERIFIED**。`psm@0x52184` 注册 `libpvc.so` 的第 1 组 21 B 过滤器。`nwa@0x11634` 检查 `command >> 12` 对应的字节，`0x39` 的索引 0 为启用。`nwa@0x11644` 发 488 B，`psm@0x2d8c4` 读取并要求长度恰为 488 B，再从 `0x5203c` 交给事件分派器。
6. **DISASM_VERIFIED**。`psm@0x3507c` 将命令 `0x39` 交给 `0x3aec0`。`0x3aee4` 读子类型，`0x3afb8` 读控制字，0 进入 `0x3b06c`。PID 记录 `0x86c50` 的初值为 `-1`，只有等于 `-1` 才走 `0x3b148` 的 `fork`。子进程在 `0x3b1b8` 调用固定路径的 `execl`，此时 `r1` 为 fork 返回的 0。父进程保存子 PID 和请求号。控制字 1 进入 `0x3b0c8` 的启动回执分支。历史诊断链的观测见 [PTP 会话发现](re-mc892-ptp-session-findings.md)。

### IPv4 与验收

**DISASM_VERIFIED**。`wifidevstart` 设 `lo` 为 `127.0.0.1`、开启 `wmtWifi`，并对 `wlan0` 调 `set_p2p_mode 0 0`。脚本引用的 `/etc/init.d/network` 在两片零售根中的存在性为 **OFFLINE_VERIFIED** 缺失。MediaTek 路径下，`NETUTIL_GetEtherDevName` 默认选 `wlan0`，依据 `/tmp/NETUTIL_EtherDev_Is_p2p0` 和状态检测可返回 `p2p0`。`psm` 有 `SIOCGIFFLAGS`／`IFF_UP` 检查、静态 `ifconfig %s %s netmask %s` 和 DHCP 客户端 `/sbin/dhcpcd` 路径。启动的 `ptpip` 绑定 TCP/IPv4 `0.0.0.0:15740`。所选网络模式下的实际 IPv4 地址、路由、链路关联和零 shim 监听均为 **NOT_RUN**。

未来设备模型可依次验收 CMD5/52/53 与两个 function 的枚举、PVC PIO/DMA 和 SDIO IRQ、WMT 补丁确认、WLAN 两段下载及 READY、能力查询与 netdev 注册、零售连接和 IPv4 分配、RTOS 激活以及原厂进程监听 15740。最后一段运行记录需要含同一次请求的 RTOS request ID、ICC1 通知、`nwa` 转发、`psm` fork/exec 与监听。冷启动本身没有观测到上述应用激活动作。既有诊断与硬件基线见 [PTP 诊断报告](re-mc892-usbcharge-ptp-sim.md) 和 [原厂 SDIO 基线](re-mc892-linux-lpae-dwc3.md)。

## 复算

```sh
/home/user/github-project/lumix/s1/.venv/bin/python -B research/probes/s1_wifi_sdio_re.py --json
/home/user/github-project/lumix/s1/.venv/bin/python -B -m unittest -v test_re_wifi_sdio
/home/user/github-project/lumix/s1/.venv/bin/python -B research/probes/s1_verify_repo.py hygiene --json
/home/user/github-project/lumix/s1/.venv/bin/python -B research/probes/s1_verify_repo.py links --json
git diff --check
```

[分析器](../research/probes/s1_wifi_sdio_re.py) 使用本机 Capstone 5，沿用 `S1_FIRMWARE` 和 `S1_KEY_FILE` 两个输入路径变量。stdout 的 schema v1 含 `host`、`mt6630`、`ipc` 和 `acceptance`，地址以 JSON 整数表示，包含哈希、寄存器与协议字段及解码锚点。固件和密钥只在进程内存中使用。
