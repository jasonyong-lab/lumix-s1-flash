# MC892 CPU3 页表与零售 USB／SDIO 契约

**零售 V2.40 NAND 的单进程冷启动通过 S1–S4。** CPU3 在 Linux 3.18.18 最终停点读到 135,257 个 4 KiB 页、16 个 2 MiB 块，共 221 个连续映射区间。内核 text、rodata、data 和 BSS 都落在同一段 6 MiB 的 PL1 `RWX` 映射中，W^X 审计为 `mismatch`。ICC 和 ICSM 元数据在 CPU3 上为 `Device`、PL1 `RW-`，CPU0–2 的 loader3 对相同 PA 使用 Normal non-cacheable、域 Manager 下 `RWX`。

**零售驱动契约为 `DISASM_VERIFIED`。** DWC3 子设备使用 `0x7c200000–0x7c270000`、INTID 151、256 B 事件环与 16 B TRB。`pvc_sdio ch=0` 使用 `0x7c304000` 和 INTID 91、92。MT6630 的 SDIO function 2 承载 STP/WMT 补丁，function 1 承载 WLAN 固件下载。原生 USB 枚举、无线关联和实机均为 `NOT_RUN`。

## 运行态证据

| 绑定 | 同一轮证据 |
|---|---|
| 来源 | QEMU 8.2.2 四核 TCG，run UUID `4e1406ff-0ea8-43fe-955f-495fc42b2813`，进程命名空间内 PID `7`，17.616 s |
| 启动阶段 | `/tmp/mc892-p6f-run/summary.json`，S1、S2、S3、S4 均为 `QEMU_VERIFIED`，SHA-256 `8ce067b1cb0a53cd2b41e790fa1cc0a944f0b681609a27ce61ad64bc38032e0c` |
| 页表 | `/tmp/mc892-p6f-run/runtime_state.json`，`post_handoff_final` 为 15.768265 s，SHA-256 `6b08b335e24829ec6d34419be2ae1b73660273b5cc76e884bb8c42cf410a420a` |
| 先决条件 | `/tmp/mc892-p6f-run/events.jsonl` 首条收据的 QEMU 参数不含 `-plugin`，并记录 `guest_code_injected=false`、`debugger_memory_writes=false`。运行前后 NAND 摘要均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414` |

### TTBR 与页属性

CPU3 交接时 MMU 关闭。末态采样安全域 `S` 的 CP15，`SCTLR=0x30c5387d`、`TTBCR=0xb5023500`、`MAIR0=0xeeaa4400`、`MAIR1=0xff000004`。`SCTLR.WXN/UWXN` 均为 0。T0SZ=0、T1SZ=2，两个 EPD 都为 0，按下列活动范围走表。TTBR0 的第四条根描述符 `0x0080000082007003` 随原字节收录，高 1 GiB 实际走 TTBR1。

| 根 | 活动 VA，半开区间 | 根 PA / 起始级 / 槽 | L2 块 | L3 页 | 表读取 |
|---|---|---|---:|---:|---:|
| TTBR0，完整寄存器 `0x004d0000837cbac0` | `[0,0xc0000000)` | `0x837cbac0` / L1 / 4，其中 3 槽活动 | 0 | 453 | 11 |
| TTBR1，完整寄存器 `0x0000000082007000` | `[0xc0000000,0x100000000)` | `0x82007000` / L2 / 512 | 16 | 134,804 | 270 |

281 张表均读到。断链、保留类型及非零块地址 SBZ 位共 0 项。页数包括映射成 4 KiB PTE 的两段 PCI 256 MiB 窗口。全部活动映射共 587,567,104 VA 字节。QMP `gva2gpa` 七处核对均一致，其中 VA `0x10000` → PA `0x1f792c000` 验证 40 位路径，VA `0xc0000000` → PA `0x82000000` 验证 TTBR1 起始槽。页表的 PA 用来计算映射区间，访存只读取已定义的 RAM 表页。

MAIR 索引 0–7 依次为 `00/44/aa/ee/04/00/00/ff`。使用到的索引为 1（Normal 双层 non-cacheable）、4（Device）、7（Normal 双层 WB、读写分配）。区间保留裸 `AP[2:1]`、XN/PXN、AF、AttrIndx、SH、nG、NS、祖先限制及解算的 PL1/PL0 与安全域。ARMv7 bit 54 是 XN，用户态执行同时受 AP 和 WXN 约束。合并要求 VA 与 PA 同步连续且来源 TTBR、叶大小、权限与属性相同。合并后的 `leaf_count` 仍按描述符计数。[Armv7-A 长描述符](https://documentation-service.arm.com/static/5f8daeb7f86e16515cdb8c4e#page=1336) · [Cortex-A7 MAIR](https://documentation-service.arm.com/static/602cf701083323480d479d18#page=111)

### W^X 与跨核重叠

W^X 唯一同 VA `RWX` 区间是 `[0xc0000000,0xc0600000)` → `[0x82000000,0x82600000)`。三个 L2 块为 AttrIndx 7、PL1 `RWX`、PL0 `---`。下列区间每一字节均匹配该权限，其对应 PA 无额外可写／可执行冲突别名。整个 RWX 段的首 4 KiB 另有 `0xfe000000` Device 别名，位于下列四节范围之前。权限和属性来自停点的 CPU3 一级翻译描述符。

| 节 | 半开 VA | PL1 实测 / 核对目标 | 覆盖字节 |
|---|---|---|---:|
| text，`_stext` 至 rodata 边界 | `[0xc0008240,0xc037c000)` | `RWX` / `R-X` | 3,620,288 |
| rodata | `[0xc037c000,0xc0476000)` | `RWX` / `R--` | 1,024,000 |
| data | `[0xc04be000,0xc04fa7c0)` | `RWX` / `RW-` | 247,744 |
| BSS | `[0xc04fa7c0,0xc051808c)` | `RWX` / `RW-` | 121,036 |

text/rodata 边界来自零售 `kallsyms`。`__mmap_switched` 的 `0xc0499328` 字面池给出复制源、data 目标、BSS 首末。`_etext=0xc04988d0` 位于 rodata 和异常／unwind 表之后，表中 text 核对使用 `__start_rodata` 结束。

CPU0–2 三张短表各与 loader3 的 4,096 项恒等映射一致，`DACR=0xffffffff`，`SCTLR.TRE=0`。`0x80000000` 起的短格式叶编码为 `TEX/C/B=1/0/0`、S=1、AP=3、XN=0、PXN=0。物理重叠按 PA 去重，再对每个已有 Linux 别名保留 VA 和权限。结果为 `live_match`。

| 物理窗口 | Linux PA 覆盖 / 窗口长度 | 关键差分 |
|---|---:|---|
| 共享 DDR `[0x80000000,0x84000000)` | 47,202,304 / 67,108,864 B | 常规 Linux RAM 使用 AttrIndx 7，loader3 用 Normal NC。`0xc0000000` 的内核别名限制 PL0，IPC 和根文件系统等映射各保留自己的属性。 |
| ICC `[0x80001000,0x80002000)` | 4,096 / 4,096 B | VA `0xc28da000`，AttrIndx 4、SH=3、PL1 `RW-`、PL0 `---`。 |
| ICSM 元数据 `[0x80002000,0x80004000)` | 8,192 / 8,192 B | VA `0xc28e0000`，属性同 ICC。 |
| ICSM 池页 `0x80004000`、`0x80005000` | 各 0 / 4,096 B | 活动地址空间中没有命中。S4 仍实测两个池中的通知分配与释放，池的其他消费上下文待采样。 |
| RTOS DRAM 窗 `[0x84000000,0x98000000)` | 0 / 335,544,320 B | 本停点没有 Linux 别名。 |
| Linux 高 DDR `[0x1f0000000,0x1f8000000)` | 2,129,920 / 134,217,728 B | Linux 命中。32 位 loader3 恒等表在该窗重叠 0 B。 |

### 全部设备类型映射

下表为此次 CPU3 末态的 22 个 Device 区间，全为 PL1 `RW-`、PL0 `---`、4 KiB 叶。12 项 PA 落在观测器 RAM 窗外，另外 10 项涵盖映射成 Device 的共享和固件 RAM。地址均为十六进制，区间右端不含。

| VA | PA | 可定位用途 |
|---|---|---|
| `c2800000–c2819000` | `70001000–7001a000` | GIC DT 第 0 资源 |
| `c281a000–c281b000` | `7f02a000–7f02b000` | SP804 |
| `c2820000–c2839000` | `70002000–7001b000` | GIC DT 第 1 资源 |
| `c2880000–c2881000` | `7c30c000–7c30d000` | PCIe ELB |
| `c2882000–c2883000` | `7c015000–7c016000` | PCIe BLK，按页映射 |
| `c2884000–c2886000` | `7c1c0000–7c1c2000` | PCIe DBI |
| `c2888000–c288c000` | `7f0f0000–7f0f4000` | PCIe PHY |
| `c2890000–c2891000` | `80008000–80009000` | 交接邮箱页 |
| `c28da000–c28db000` | `80001000–80002000` | ICC |
| `c28e0000–c28e2000` | `80002000–80004000` | ICSM 元数据 |
| `c28e8000–c28eb000` | `028d9000–028dc000` | RAM |
| `c28f0000–c28f4000` | `7f080000–7f084000` | 外设窗 |
| `c2900000–c2920000` | `70000000–70020000` | GIC/私有外设整窗别名 |
| `c2940000–c2960000` | `00150000–00170000` | RAM |
| `c2980000–c29a0000` | `001b0000–001d0000` | RAM |
| `c29c0000–c29e0000` | `00190000–001b0000` | RAM |
| `c2c00000–c2f00000` | `80400000–80700000` | rootfs1 窗 |
| `c3000000–d3000000` | `400000000–410000000` | PCIe aperture |
| `d4000000–e4000000` | `410000000–420000000` | PCIe aperture |
| `e5000000–e5a00000` | `80700000–81100000` | rootfs2 窗 |
| `fe000000–fe001000` | `82000000–82001000` | 静态 Device 别名 |
| `fe001000–fe002000` | `7f038000–7f039000` | 静态外设窗 |

本停点未出现 `0x7c20xxxx` 或 `0x7c304xxx` 映射。下文的两条驱动路径来自零售 DTB 和 ELF 指令，启动 S1–S4 的 QEMU 收据只覆盖启动和 ICC1。

## DWC3 原生外设模型

### 窗口、IRQ 与复位

| 对象 | 零售证据和模型接口 |
|---|---|
| 父节点 `/usb@7C100000` | `panasonic,pvc03v-dwc3`，`reg=<0 0x02680000 0 0x10000>`，空 `ranges`，`interrupts=<0 393 1>`，INTID 425 上升沿。父节点名与 `reg` 是两个字段，`usbd` 从 `/sys/devices/2680000.usb/…` 读 UDC。 |
| 子节点 `dwc3@7C200000` | `synopsys,dwc3`，`reg=<0 0x7c200000 0 0x70000>`，`dr_mode=peripheral`。`interrupts=<0 119 4>` → INTID `119+32=151` 高电平。内核 `gic_irq_domain_xlate` 先加 16，DT 第 0 单元为 0 时再经 routable 回调加 16，锚点 VA `0xc0196040/0xc0195c0c`。板模 `num-irq=448`，INTID 151 和 425 均在 32–447 的 SPI 范围，QEMU 外部输入索引为 119 和 393。Linux 分配的 virq 由 irqdomain 管理。 |
| 父胶水 `dwc3-pvc03v.ko` | `.text+0x14` 的 `pdwc3_probe` 只填 OF 参数并在 `+0x2c` 调 `of_platform_populate`，移除调 `of_platform_depopulate`。整段 `.text` 长 `0x50`，第三个调用是错误日志。两个节点均未声明 clocks/resets/phys/usb-phy/extcon/vbus-supply。父资源保留用于 OF 拓扑和命名。 |
| 子驱动 `dwc3.ko` | probe 取资源 IRQ[0] 和 MEM[0]。`.text+0x6f0` 将 ioremap 起点改为基址 `+0xc100`，末端保留到 `0x7c270000`，长度 `0x63f00`。`+0x6bc` 描述 `+0…0x7fff` 的 xHCI 子资源；随后的外设分支把 `GCTL.PRTCAPDIR[13:12]` 写为 2 并调用 `dwc3_gadget_init`。 |

寄存器偏移以下均相对 `0x7c200000`。probe 从 `GSNPSID +0xc120` 校验高半字 `0x5533`，从 `GHWPARAMS0..7 +0xc140…0xc15c` 和 `GHWPARAMS8 +0xc600` 读能力。`GHWPARAMS1[20:15]` 决定事件缓冲数，`GHWPARAMS3[17:12]` / `[22:18]` 分别是总端点数和 IN 数，OUT 数由减法得到。`GHWPARAMS3[1:0]=0` 时驱动把默认 SuperSpeed 能力降到 High Speed。调试和模型输出应公开采用的 GSNPSID 修订与能力值。当前输入未包含真实控制器的复位寄存器值。

1. probe 写 `DCTL +0xc704` bit 30 `CSFTRST`，在 500 ms 截止之前等它清零。依次置 `GCTL +0xc110` bit 11、`GUSB3PIPECTL0 +0xc2c0` bit 31、`GUSB2PHYCFG0 +0xc200` bit 31。可选 PHY 回调前有空指针检查。
2. 驱动走两轮各 100 次延时。先清 PIPE 和 USB2 的 bit 31，再清 GCTL bit 11。随后处理 GCTL 电源优化／修订条件、PIPE suspend 位，编排 `GSBUSCFG0 +0xc100` 低字节为 `2`。锚点为 `.text+0xaa8…0xbc8`、`+0xc40`、`+0xf40…0xfe4` 和 `+0xe80…0xecc`。PLL、时钟门、模拟 PHY、VBUS 引脚的板外动作保持 `UNKNOWN`，其触发条件需要实机总线采样或更多 OEM 代码证据。
3. `usb_add_gadget_udc` 注册 UDC。ConfigFS 写 `g1/UDC` 后经 `libcomposite .text+0x4b4c` 的 `udc_attach_driver` 进入 gadget bind，`dwc3 .text+0x3c98` 请求 IRQ。`DCFG +0xc700` 选速度，`DEVTEN +0xc708` 写 `0x1e1f`。pull-up 用 `DCTL.RUN_STOP` bit 31，驱动轮询 `DSTS +0xc70c` 的 `DEVCTRLHLT` bit 22，开启时等清零，关闭时等置位。`.text+0x351c` 在 Connect Done 后读取 DSTS 低三位，按速度重配 EP0 包长。

### 事件环与端点状态机

| 项 | 零售驱动约束 |
|---|---|
| DMA 事件缓冲 | `GEVNTADRLO/HI=0xc400/0xc404`、`GEVNTSIZ/COUNT=0xc408/0xc40c`，每环步长 `0x10`。先写地址低高和 256 B 尺寸，再写 count=0。`GEVNTCOUNT & 0xfffc` 是待处理字节数。 |
| IRQ 和环回绕 | 生产者先把 32 位 LE 事件写入缓冲，以 4 B 为单位增长可见 count，然后拉高 IRQ。top half 见 count 后设 `GEVNTSIZ` bit 31 掩蔽，thread 每读一个事件向 COUNT 写 `4` 以扣除字节，位置经 u8 截断回绕，处理后清 mask。锚点 `.text+0x14d4/0x3944/0x3960/0x39a8`。未消费内容仍需保持 pending。 |
| 设备事件 | bit 0=1 且低字节的 `[7:1]=0`，类型 `[11:8]`。驱动跳表 `.text+0x34ec` 对应 0 disconnect、1 reset、2 connect done、3 link state、4 wakeup、5 hibernation。 |
| EP 事件 | bit 0=0，`[5:1]` 为物理 EP，`[9:6]` 为事件类型，`[15:12]` 为状态，`[31:16]` 为参数。0/1 转给 `dwc3_ep0_interrupt`，其余走独立的 EP 完成、在途或 Not Ready 分支。`2×端点号+方向` 编码中 OUT=0、IN=1。 |
| 端点命令 | `PAR2/PAR1/PAR0/CMD = 0xc800/0xc804/0xc808/0xc80c + 0x10×物理 EP`。依次写 PAR0、PAR1、PAR2，写 CMD 并置 `CMDACT=0x400`。驱动在 500 次轮询内等 bit 10 清零，检查 bit 15 错误，STARTTRANSFER 读回 `[22:16]` 资源索引。 |
| 命令码 | `9 STARTCFG` → `1 SETEPCONFIG` → `2 SETTRANSFRESOURCE`（驱动写一个资源），更新 `DALEPENA` 后 `6 STARTTRANSFER`／`7 UPDATETRANSFER`／`8 ENDTRANSFER`。`4/5` set/clear stall。ENDTRANSFER 携带资源索引、force remove 和 command IRQ 选项。 |
| TRB | 16 B，四个 LE32 为 buffer low、buffer high、size/status、control。size 低 24 位是长度／剩余。control bit 0 HWO、bit 1 LST、bit 2 CHN、`[9:4]` TRBCTL、bit 10 ISP/IMI、bit 11 IOC。EP0 分配 8 B SETUP、16 B TRB 和 512 B bounce，EPn 分配 512 B TRB 池（32 项）。 |

EP0 bind 先配物理端点 0/1，将 8 B 控制 SETUP 缓冲挂到 EP0 OUT，TRBCTL=2。控制请求有数据时按 SETUP 方向使用 TRBCTL=5，再在相反方向完成 STATUS3；无数据使用 STATUS2。状态完成或 stall 后重新挂 SETUP。EPn 普通 bulk/interrupt 处理使用 TRBCTL=1。设备模型在更新剩余计数和释放 HWO 后再发 XferComplete，遇到需要补传的端点再发 XferNotReady 或继续资源。EP 配置链、TRB 写入和 STARTTRANSFER 锚点为 `.text+0x2fe0/0x30bc/0x30f8/0x4550…0x4598`。事件字段名和 TRB 类型名使用对应版本的 DWC3 定义。[Linux v3.18 DWC3 core.h](https://github.com/torvalds/linux/blob/v3.18/drivers/usb/dwc3/core.h)

### RTOS、ICC2、FunctionFS 与枚举

RTOS `postboot5+0x6946c` 检查事件指针和字节 `+2=1`，`+4` 指向配置记录。`+0x69558` 从记录首半字取模式，经跳表取对应 100 B 配置和 VID/PID。两种模式共用已安装的回调表。表 `+132` 的回调在 `postboot5+0x61eaa` 写入 Linux 函数索引，表 `+8` 的启动回调从同一缓冲取配置，经 `postboot1 0x00ffb1b4` 跳到 `program 0x267ec6`。该路径要求已初始化的会话。构造器 `0x26c1d0` 生成 120 B 命令 4 帧，发送侧将 100 B 配置写入 `+0x10`。派发 `0x26e57e` 从 scatter 初始化的操作表取 ICC2 发送包装 `0x272e9a`，tag 为 `0xc002`。

`usbd` 接收 120 B 帧，`+0` 为 LE32 命令，`+4` 为类别，`+8/+0xc` 为命令字段。命令 4 进入 VA `0x1a42c`，从 `+0x10` 复制 100 B，接受首字索引 `≤5`。此分支以 `0x1b4ac` 为线程入口，通知等候者后调用 `0x1b034` 配置 gadget，并可回类别 1 的帧。`0x1b0b4` 用索引选 16 B 函数行。

| RTOS 模式 | 函数索引 / VID:PID | 用户态 FunctionFS |
|---|---|---|
| 3 | 3，`04da:2382`。PID 选择器在模式判断不命中时返回 `2374`。 | `/tmp/ptp`，类 `06/01/01`，模板 bulk OUT `02`、IN `81`、interrupt IN `83`。 |
| 4 | 2，`04da:2370` | `/tmp/mnt`，类 `ff/a0/b0`，模板 bulk OUT `01`、IN `82`、interrupt IN `83`。 |

`usbdevstart` 启动 `usbd`。worker 落 `/tmp/usbgadget.conf`，执行 `/etc/init.d/usbgadget start`。脚本依序加载 DWC3、父胶水，创建 ConfigFS 配置与函数，按 `UseFFS=1` 挂 FunctionFS。`usbd` 提交描述符和字符串，再把 `/sys/class/udc` 枚举结果写入 `g1/UDC`，等本地 UDC state 读回 `configured`。`usb_f_fs` 的 EP0 write、setup 和 set_alt 与 `libcomposite` 的 UDC attach 从 ELF 符号和重定位复核。`usb_mem` 的已核对角色是用户态缓冲分配辅助，DWC3 的事件缓冲与 TRB 来自自身 DMA 分配路径。[ICC2 帧头与 USB 模式证据](re-mc892-linux-ipc-usb.md#icc2-的-120-b-帧与-usbd-分支)

先验证无 shim 启动到 `usb_add_gadget_udc`，再验证原厂 ICC 请求使 `g1/UDC` 非空。随后用 reset、Connect Done、EP0 SETUP、数据、状态和断开逐段验收，记录 `GEVNTCOUNT` 增减、GIC IAR/EOIR、USB VID/PID 和端点编号。PTP 验收可用模式 3 的 `GetDeviceInfo`。模式 4 验收可核对 `2370` 和两条 bulk、一条 interrupt IN，MNT 私有命令语义仍为 `UNKNOWN`。

## pvc_sdio 与 MT6630

### 主机控制器

| DT 节点 | `reg` | SPI 索引 → INTID | 状态 |
|---|---|---|---|
| `sdio@7c300000` | `0x7c300000 + 0x2000` | `55/56 → 87/88` | disabled |
| `sdio@7c302000` | `0x7c302000 + 0x2000` | `57/58 → 89/90` | disabled |
| `sdio@7c304000` | `0x7c304000 + 0x2000` | `59/60 → 91/92` | okay |

三项兼容串均为 `panasonic,sdhci`。驱动自有寄存器接口，`pvcsd_probe` 按探测计数匹配 `ch`。零售仅注册一个启用节点，`netdevstart` 带 `ch=0` 选择 `0x7c304000`。probe 取 IRQ[0] 与 IRQ[1]，两条均为高电平且注册同一 `pvcsd_irq`。`__request_region` 申请 0x400 B，`__arm_ioremap` 映射 0x1000 B；实际访问跨入 `+0x8xx`。DT `max-frequency=49,500,000` Hz 用于 `+0x90` 分频与 bit 8 门控。`pvcsd_clock` 读取 `+0x78` bit 14 检查状态，`set_ios` 依总线宽度向 `+0xa0` 写 `0xee/0x80ee`。控制器上电初值 `+0x380=7`，`+0xa0=0xee`，`+0x80=0xffe7`，`+0x88` 保留原值并置 `0x80`。锚点 `.init.text+0x38…0x26c`、`.text+0x308`、`+0xe60`。

| 偏移 | 控制器行为 |
|---|---|
| `0x10/0x18`、`0x00` | 先写参数低／高半字（32 位 MMIO 写），后写命令字启动。短响应从 `0x30/0x38/0x40` 读取，136 位响应从 `0x30` 起读八个步长为 8 的寄存器。 |
| `0x20/0x28/0x98` | stop 控制、块数、块长。CMD52 走短响应，CMD53 另外区分收发、字节／块传输。 |
| `0x70/0x78`、`0x80/0x88` | INFO1/INFO2 和掩码。INFO1 bit 0 命令完成、bit 2 数据结束，INFO2 bit 8/9 为 PIO 缓冲读／写，低位及超时分支影响请求状态。使用写零清除的确认方式，驱动写状态位的反码。 |
| `0xd0/0xd8/0xe0` | SDIO 功能中断使能、状态、掩码。`+0xd8` bit 0 随 handler 唤醒 MMC 核心的 SDIO IRQ 线程。 |
| `0xc0`、`0x360/0x390` | PIO FIFO 每次传 32 位。总字节不是 8 的倍数时走 PIO，写 `0x360=0`、`0x390=0x101`；DMA 路径写 `2/0`。 |
| `0x3e0/0x3e8`、`0x820/0x828/0x840/0x850/0x880` | DMA 前扩展状态清零。DMA 使用第一个映射 SG 的低 32 位地址写 `0x880`，写卡配置 `0x31`、读卡配置 `0x10031` 到 `0x820`。命令阶段完成后写 `1` 到 `0x828` 启动 DMA；轮询 `0x840` 完成与 `0x850` 错误，写卡／读卡状态掩码分别为 bit 16/17。状态用反码确认，随后在数据结束／错误分支收尾并调用 `mmc_request_done`。 |

DMA 布局由 `.text+0x840` 的 `arm_dma_ops` 间接调用、`+0x854` 从首 SG 取 DMA 成员、`+0x884/0x890` 实际寄存器写以及 `+0xb90` 启动共同确定。当前可见的硬件参数为单一地址、块长、块数、方向、完成与错误位。跨非连续 SG、DMA 高位寄存器和两条外部中断的硬件分流仍待实测。执行最小命令／PIO 轮次时，可先用 CMD5、CMD52 和 CMD53 检查枚举响应、功能寄存器与 FIFO，再加 DMA 完成和带数据错误的 IRQ 回归。

### 卡功能、WMT 补丁及 WLAN RAM 下载

`mtk_hif_sdio` 的匹配表含 `037a:6630`，连接 `sdio_enable_func`、`sdio_set_block_size`、`sdio_claim_irq` 及 `sdio_readl/writel/readsb/writesb`。两个 MT6630 客户端都用 512 B block size。STP function 2 在偏移 `5` 写 byte `2`，轮询偏移 `4` 的 bit 8 获取所有权，开 SDIO IRQ，再向 `0x14` 写 `0xfffe`。STP TX/RX FIFO 为 `0x18/0x1c`。客户端绑定及函数启用均可在重定位核对。

`netdevstart` 加载 HIF、WMT、STP、`mtk_wmt_wifi`、`wlan_gen3` 与 `pvc_sdio ch=0`，通过 `/dev/stpwmt` 调 `wmt_tool … 3`、启动 `wmt_launcher_sdio -m 4 -p /lib/firmware -n mt6630_patch_e3_0_hdr.bin`，再调 `wmt_tool … 1`。`wifidevstart` 写 `1` 到 `/dev/wmtWifi`。组合芯片补丁在 `mtk_stp_wmt .text+0xcb50…0xd020` 处理。两份 E3 文件分别为 36,264/63,880 B，跳过 28 B 头之后按最多 1,000 B 分成 37/64 片。

- WMT 的两个先导地址命令各 20 B，以 `01 08 10 00` 开头，各等 8 B `02 08 04 00 00 00 00 01`。第二命令 `+12` 的 4 B 来自补丁地址参数。完整模板由报告的 `address_commands` 给出。
- 每片前置 5 B，前两字节是 `01 01`，`+2` 的 LE16 为片数据长加 1，`+4` 为 first=1、middle=2、last=3。每片等待 `02 01 01 00 00`。锚点 `+0xced4/0xcf2c/0xcf4c/0xcfc8/0xd014`。

WLAN function 1 由 `wlan_gen3 .text+0x4d050` 绑定。`kalFirmwareOpen` 在 `+0x34310` 调 `request_firmware`，根分区软链接指向第二分区中的 `WIFI_RAM_CODE_MT6630`。该文件长 237,424 B，首字为 `MTKW`，文件 `+8` 至 EOF 的 CRC32 为 `0x5ea36a18`。`wlanAdapterStart +0x76d0…0x777c` 选择校验通过的两段表，逐段配置并下载。

| 段 | 文件偏移 | 芯片目的地址 | 字节 / 片数 / 尾片 | Config mode |
|---|---|---|---|---|
| 0 | `0x30` | `0x00091400` | 218,112 / 107 / 1,024 B | `0x80000009` |
| 1 | `0x35430` | `0x0209c000` | 19,264 / 10 / 832 B | `0x80000001` |

1. `wlanImageSectionConfig` 构造 20 B，长度、队列、命令、包类型和序号分别在 `+0/+2/+4/+5/+7`。队列 `0x8000`、命令 1、包类型 `0xa0`。目的地址、段长和模式分别在 `+8/+12/+16`。经 `nicTxInitCmd` 写 function 1 的 `0x34`。
2. `wlanImageSectionDownloadStatus` 从 RX0 等 12 B。读 `0x90` 的低半字确认长度，从端口 `0x50` 取数据。检查 `+4` 事件 1、`+5` 匹配序号、`+8` 状态 0。该 gate 在每段数据前运行。
3. `wlanImageSectionDownload` 发队列 `0xc000`、命令 0、类型 `0xa0`，`+8` 起最多 2,048 B 实际片数据。TX 传输按 4 B 对齐。段数据写完后发 `wlanConfigWifiFunc` 的 16 B 命令（队列 `0x8000`、命令 2、start override/address 为 0）。随后读 function 1 偏移 0，等 bit 21 `0x00200000`，最多 513 次、间隔 10 ms。该边界之后才进入正常 WLAN 状态。

下一轮模型的最小收据依次是 CMD5/52/53 成功、两条 SDIO IRQ 路径、WMT 地址／片确认、WLAN 两段下载及 READY。无线关联与数据面需要额外实现并独立采证。

## 复算

脚本复用 `inspect_container.py` 的私有内存解码和 UPD 整成员及分段哈希检查。它重新解析 DTB 父子资源、内核 kallsyms、ARM ELF 节与分支重定位、原厂脚本、两个无线固件阶段和带 scatter 表的 RTOS ICC2 路径，输出对应的 ELF 节偏移、文件偏移或 RTOS VA。本轮 JSON 位于 `/tmp/mc892-p6f-run/linux_hw_contract.json`。密钥文件路径由本地默认值或 `S1_KEY_FILE` 提供。

```sh
/home/user/github-project/lumix/s1/.venv/bin/python -B research/probes/s1_linux_hw_contract.py
/home/user/github-project/lumix/s1/.venv/bin/python -B -m unittest -v qemu.test_boot_observer test_re_linux_hw_contract
```

页表输出字段与冷启动复跑命令见[观测器文档](re-mc892-boot-observer.md#运行态快照)。
