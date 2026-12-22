# MC892 单次冷启动 RTOS→CPU3→Linux 端到端串联记录

> 目标：同一 QEMU 8.2.2 `-M mc892` 进程内，零售 NAND 冷启动 → RTOS CPU2 自然执行 `program 0x2969f6` 资源读取 → `0x296bfc` 写 `0x80008000` + SGI 2 → CPU3 离开 loader3 WFI → Linux 3.18.18 挂载 rootfs1/rootfs2 → `/dev/icc*` 双系统 IPC。
>
> 证据标签：`QEMU_VERIFIED`（本进程实测）、`NOT_VERIFIED`（未实测/未达成）、`BLOCKED`（明确卡点）、`DIAG_SHIM`（借助默认关闭的诊断开关获得，**不等于**自然路径）。
>
> 大日志存放于仓库外 `/home/user/github-project/lumix/s1/build/e2e-logs/`，本文仅收录截短摘录。按时间顺序逐步追加。

后续 `aa99bfe` 在同一进程 15.532 秒内通过 S1–S4，NAND 摘要前后一致。当前二进制路径和复跑命令见 [复跑手册](re-mc892-reproduce.md)。

## 阶段总表

S1–S4 为 T3-A 的零售冷启动结果。PID 838247 和无插件 PID 836709 各自通过全部四项。

| 阶段 | 内容 | 状态 |
|---|---|---|
| S0 | 复跑基线（冷启动进 `program+4`、CPU3 预装载根挂载，两个独立进程） | QEMU_VERIFIED |
| S1 | RTOS 自然推进至 `0x2969f6` / `0x296bf8` | QEMU_VERIFIED |
| S2 | SGI 2 唤醒 CPU3、loader3 `+0x3d0` 跳转 | QEMU_VERIFIED |
| S3 | 同进程 Linux 启动、rootfs1 + rootfs2 挂载 | QEMU_VERIFIED |
| S4 | `/dev/icc*` 双向 ICC1/ICSM 传输与 SGI14 闭环 | QEMU_VERIFIED |

## 逐步记录

### 2026-12-02 10:50 · 步骤 0.0 启动

- 原计划派单 Codex，因其额度用尽（至 2026-12-04）失败；按用户要求改为反重力亲自执行。
- 读取 `HANDOVER.md`、`docs/re-mc892-soc-qemu-bringup.md`、`qemu/mc892_board.c`、`research/probes/s1_soc_re.py`（`board_run`）。基线运行方式：QMP `stdio` + `-d exec,nochain -dfilter` 检查点。

### 10:50 · 步骤 0.1 确认构建产物与 NAND 镜像 — `QEMU_VERIFIED`

- QEMU：`build/mc892-qemu/obj/qemu-system-arm`（`QEMU emulator version 8.2.2`，2026-12-02 08:18 构建）与 `mc892-audit.so` 均在。
- `qemu/mk_mc892_flash.py -o build/e2e-logs/nand.img` → 138,412,032 B / 65,536 页，SHA-256 `3ab2d9b2…fa414`，与 bring-up 文档记载的无 shim 镜像一致。

### 10:51 · 步骤 0.2 复跑两项基线 — `QEMU_VERIFIED`

```sh
research/probes/s1_soc_re.py board --qemu $Q --nand build/e2e-logs/nand.img --timeout 90   # 3.5 s
research/probes/s1_soc_re.py linux --qemu $Q --timeout 90                                   # 3.7 s
```

- 冷启动：核 0/1/2 命中 `0x130004`，核 3 命中 loader3 `+0x370`，`0x80008000 = 0xffffffff`，RAM 中 `program` 14,811,136 B SHA-256 `1fd2db11…0f06` 吻合。
- 预装载：核 3 依次命中 `0x80000000 → 0x83c00000 → 0x82008000 → start_kernel 0xc0499898 → pvc_init_early → mount_block_root → run_init_process`，printk 含 `VFS: Mounted root (squashfs filesystem) readonly on device 31:0.`，未进 panic。
- 结论：S0 基线在本机可复现。`board` 在核 0–2 到达 `program+4` 后立即停机，不覆盖 S1。

以下 `名称/PID` 指仓外 `build/e2e-logs/power-on.eySgQoa7/名称/events.jsonl` 首行标识的独立进程。均使用同一零售 NAND（SHA-256 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`）。运行地址不是分区文件偏移；`DISASM_VERIFIED` 指原厂指令，不代表已经执行。无实机标定或实机运行。

### 步骤 1.1 · 找到原冷启动休眠分支

`QEMU_VERIFIED`：`adc-before/140296` 中 CPU0 请求 ADC0 通道 11，选择掩码 `0x800`，启动、轮询后取 `0x7f030040`。`baseline/139269` 中采样为 0，低于 `0x290`；随后在 `0x2ed332` 比较 `0x26b` 与 `0`，条件分支到 `0x2ed346` 调 `0x384baa`，LR 为 `0x2ed34b`。不是 `0x2ed286` 的关机调用。此路复制 `0x1800` B 的休眠程序到 `0x70028000`，命中 `0x70028038`。

`DISASM_VERIFIED`：SSP3 的电源寄存器是另一条路径。`0x33f174/0x33f1a8` 发两字节大端命令和一字节数据，低位区分读写；`0x33f1e0/0x33f20e` 访问 `0x424/426/428/42a`。板模用 GPIO `0x7f081c0c` 片选重置帧，不为未知状态编造非零结果。这些事务不能解释为 ADC 采样。

### 步骤 1.2 · 用电源输入做对照

`QEMU_VERIFIED`：只在 ADC0 选中通道 11 且启动转换时锁存 `battery-adc`。默认 `0x350` 是模拟有电输入，不是真机电压。`adc-on/141008` 在 `0x2ed322` 读到 `0x350`，经 `0x2ed2ea → 0x2ed314` 返回；`switch-off/141210` 保持有电只置 `power-off=on`，仍到 `0x384baa → 0x384c76 → 0x70028038`。

### 步骤 1.3 · 配置寄存器与 I²C 请求

`QEMU_VERIFIED`：`vector/141873` 在 `0x298dc8` 向 `0x7c050ef4` 写零触发 data abort。模型加入覆盖后续三组配置和表的 `0x7c050000..0x7c059fff` 窗口，`config/142562` 返回 `0x2247f2`。`io-wait/143525` 随后因 I²C0 没有 IRQ 等在同步请求中，数据 `0x60`、状态 `0xf0`。改用五个兼容 I²C 控制器后，`i2c-irq/157763` 到 `0x396538 → 0x298936 → 0x224882`。固件表号 `0x7c..0x80` 映射到物理 INTID `282..286`；没有假设物理从机应答。

### 步骤 1.4 · 定时器重装和机身配置访问

`QEMU_VERIFIED`：`tick-gic/159950` 原生 GIC trace 中，固件选择边沿后 INTID 36、42 各只被确认一次。保留 SP804，在使能的单次模式重写 LOAD 时重启计数；CONTROL[4] 有效时到期产生边沿并清锁存，其余保留电平和 INTCLR。`ticks-running/160331` 中延时返回 `0x365758`，状态索引进至 10，CPU0 到 `0x22488a`。下一次 data abort 是 `0x366426` 读半字 `0x7050003e`。增加 `0x70500000..0x7050003f` 机身配置窗口后，`body/160680` 越过此点到 `0x2248fc`。

### 步骤 1.5 · 解码下一次 data abort

`QEMU_VERIFIED`：`body/160680` 的 CPU0 进入 `0x10` 时 LR=`0x003cd4f4`、`r1=0x7f0e0000`、`r2=0`；异常处理器报告 `r4=0x003cd4ec`。邮箱仍为 `0xffffffff`。

`DISASM_VERIFIED`：故障指令 `0x3cd4ec: str r2,[r1,#4]` 向 `0x7f0e0004` 写一个字；不是在等 ready。`0x3cd4e8..0x3cd54c` 从表依次写 `0x7f0e0000`、`0x7f0e0200` 两组 `+04/08/1c/20/24/28`，以及 `0x7f0e0494` 的 `+00/10/14/18/6c`。共 17 个目标字。该运行只证实首笔出错，尚不能为设备定名。

### 步骤 1.6 · 验证配置表写完与 APU0 复制描述符

`QEMU_VERIFIED`：将 17 个字按相邻范围分开映射，保留组间空洞，未加 ready 或中断。`table-load/175784` 中 CPU0 从 `0x3cd4ec` 走到末尾 `0x3cd54c: bx lr`；`apu-descriptor/176200` 在调用者 `0x557a56` 命中，随后在 `0x2963d8` 即将向未映射的 `0x7b020000` 写入 `0xa70000fb`。现场两条描述符为 `(0x84040000,0x7b020000,0x10000)` 和 `(0x84000000,0x7b000000,0x10000)`，长度单位为字节；与 [APU 静态记录](re-mc892-coproc-isa.md#apu-的暂存按字复制与共享字轮询) 相符。`0x7c140778=0x1000`，源数据的首组握手字仍为零。现有证据支持为两段各建 64 KiB 可读写的本地存储，不支持预填握手结果。

### 步骤 1.7 · APU0 装载和实际停等

`QEMU_VERIFIED`：为上述两个目标各加入 64 KiB RAM；没有向其中注入代码、指针或状态。重新构建后，`apu-loaded/177490` 的 CPU0 执行至 `0x296400`，现场 `r0=0x17`、`r1=0x7c14071c`，随后在 `0x4c4754` 观察该控制字已从 `0x1f` 变为 `0x17`，`[0x7b020000:8]=fb0000a72a0000a7`。在接下来的 12 秒内四次采样，CPU0 均在 `0x4c4754..0x4c4758`，CPU1/2 在 idle，CPU3 在 `0x3a0`。`0x7b000400/404/408` 三个字为零，CPU3 邮箱仍为 `0xffffffff`。这是 APU0 启动后等待第一条应答，已经不再是未映射写异常。未把等到非零的消费端指令当作应答内容的证据。

### 步骤 1.8 · 停在释放指令前核对载荷与执行者

`QEMU_VERIFIED`：`apu-digests/capture.jsonl`（PID `183061`）在第一次 `0x296400` 前用 GDB `m` 分块读源缓冲和两段片上 RAM。`apu0_code_i` 全部 65,536 B 的 SHA-256 为 `14320a9f0d89a641788055d6bdbdc2a944561f96219ba02fa6e6b9cb99a6ea99`，`apu0_data_i` 前 65,536 B 为 `ac51f983017ab1d561ddfd11f7a03bd74d16ab81f0efdbcd67c9530976d708f4`；两者各自与源缓冲及零售段相同。CPU0 SP=`0x034fa538` 在 `uiTSK059` 的 `0x034f8030..0x034fa62f`，该任务入口为 `0x005b1977`。`uiTSK001` 是另一任务；当时其厂商等待原因为 1。另一机型的 `PVC03V_DSP_HS_STUB` 会填写共享区和检查字，本模型没有移植它。

### 步骤 1.9 · 复核旧 loader3 回归的差异

首轮全仓 339 项中 338 项通过；`test_qemu_82_cold_dma` 报 `2 missing, 45 new`（仓外 `checks.e6JgRrvN/suite.log`）。逐项复核，差异均在 CPU0 的 loader3 I²C 路径 `0x20a8..0x21dc`：旧窗口始终不能产生传输中断；现模型允许驱动处理 pending。未发现 NAND 载荷或 DMA 扇区提交数变化。保留原始 6,210 行作历史基线，不放宽对其他地址或旧分支的匹配。

两次复采分别为 `checks.e6JgRrvN/{current-cold,repeat-cold}.tsv`，均有 6,253 个相同的去重键，轮询计数不同。用 [47 行精确差集](../registry/mc892_loader3_i2c_delta.tsv) 叠加历史基线，检查每行对应 loader3 原厂指令字节，`test_qemu_82_cold_dma` 独立复跑通过。

### 步骤 1.10 · 在 APU 生产端定位握手

单独搜索 `0x7b000400` 的字面量没有结果；APU 侧使用本地地址。按 64 位块内半字倒序读零售 `apu0_code_i`，逻辑半字 `0x3f24` 出现 `A4E0 2100 A4E1 5678 D7E6 DB00 0000 0200 D7E6 DB01 0000 1E64`。按立即赋值和长字存储解释，`0x0200 × 2` 正是 ARM 等待的 `+0x400`，首值是 `0x2100`，不是布尔 `1`。对六处独立核对：生产端目标半字号 `0610/1e64/25d4/2718/27f2/3534` 乘二、减去基点 `2 × 0x056c`，分别恰为 ARM 读取的 `+0148/31f0/40d0/4358/450c/5f90`；值依次 `1234/5678/9012/3456/7890/5678`。随后微码自身将这六个偏移写到半字号 `0x056c..0x0576`。这是两份不同 ISA 的独立对应，不是从 ARM 检查值反填。

微码 `0x3f71` 从半字号 `0x0204` 取对象指针；该处对应 ARM 实际写的 `0x7b000408`。`apu-context/184583` 在首轮等待前读到宿主侧对象指针 `0x7b00a000`。微码 `0x3fb3` 取立即数 `0x056c`，`0x3fb7` 导出至对象 `+0x58`；`0x4025..28` 输出 `0x1234` 到对象 `+0x6c`。`0x4063..67` 取 1 并存入半字号 `0x0202`（第二应答字）。这些对应只涵盖上电共享区协议，不给其他 ISA 操作命名。

### 步骤 1.11 · 判别是停表还是 Linux 任务未激活

`QEMU_VERIFIED`：`task-state/200355` 在第一次 APU 等待处继续运行 30 秒。RTOS tick 从 `0x17d` 进至 `0x76b1`；名为 `uiTSK288` 的 TCB `0x02a5ef3c` 含入口 `0x296add`，厂商状态 `+0xec` 在 0、10、20、30 秒均为 `16`（休眠），`uiTSK059` 则为 `2`。CPU3 四次均未接到 Linux 入口，邮箱没有离开 `0xffffffff`。这排除了本次观测中系统 tick 整体停止，但不证明二者一定存在直接唤醒关系。

控制位清 bit 3 不代表 APU 已执行到发布段。曾考虑在此边沿用上传的微码提取共享区布局；这会跳过 APU 的前置调用，因而未构建、未执行、已撤回。现板模中两个窗口是普通 RAM。生产端和仍待还原的控制流见 [APU0 启动证据](re-mc892-apu-startup.md)，任务运行态见 [ID 288](re-mc892-linux-start-task.md)。

### 步骤 1.12 · 暂停时的最终验收

`../build/e2e-logs/observer-boot-no-shim-2/`：PID `201611`，QEMU 8.2.2 单次正式冷启动，四核 TCG；30 秒采集终止时 CPU0 为 `0x004c4754`（GDB `T02`）。未命中 S1 资源入口，S1–S4 均为 `NOT_VERIFIED`；运行前后 NAND SHA-256 相同。

最终板模重建及 `HANDOVER.md` 第 5 节 18 个模块 **342/342**、独立观测器 **10/10** 通过，均无跳过。完整日志 `../build/e2e-logs/accept.fXxs88Uk/`。`git diff --check` 和暂存区同项检查通过；固件 ZIP 被忽略，固件/密钥模式索引查询无条目。`../Luminol` 保持 `626d3726b6c11e99c771e5d3a40b7c74633e6ce0` 且工作树干净。按用户要求停止后台调查，不把尚未确认的任务启动者写入结论。

### 独立回归和验收器

[外设 qtest](re-mc892-qtest.md) 在暂停态无固件实例中覆盖 ADC、SSP3、I²C、定时器与配置窗口；[冷启动观测器](re-mc892-boot-observer.md) 规定如何区分 CPU0 的早期 `0x3d0`、CPU3 等待和真正的邮箱/SGI 交接。合成测试和预装载测试均不计入 S1–S4。

## 2026-12-02 · T2-A 零售 APU0 冷启动，S1 与 S2 通过

**同一 QEMU 8.2.2 进程 PID 502552 中，CPU0 的 uiTSK059 通过两轮 APU0 握手，CPU2 的 uiTSK291、uiTSK288 依次执行。资源读取成功后，CPU2 写邮箱并发送 SGI 2，CPU3 从 loader3 跳至 `0x80000000`。本轮 S1、S2 均为 `QEMU_VERIFIED`。** 开篇阶段表记录早先的基线。此次证据目录为 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-t2a-s1-run/`，下文文件名均相对该目录。

### PID 502552 的原始记录

`retail-03/events.jsonl` 记录的启动时间为 2026-12-02 19:26:37（UTC+8），run ID 为 `ce888827-a5e6-49a0-824b-fecefbb52235`。四核单线程 TCG 以 `-bios nand.img` 冷启动，输入 SHA-256 在运行前后相同。观测器的 `debugger_memory_writes` 与 `guest_code_injected` 均为 false。启动参数额外加载只读 TCG 插件 `arm_checkpoints.c`，按 CPU 记录首次执行指定指令的时间。执行判据取自仓内原观测器。直接调用相同观测器、使用相同 QEMU 的独立复跑 `retail-04-direct/summary.json`（PID 505493，无插件）也分别给出 S1、S2 `QEMU_VERIFIED`。

| 同一 PID 的观测 | 时间（秒） | 原始读写或执行位置 |
|---|---:|---|
| 释放 APU0，第 1 代 | 虚时 5.626424 | `0x7c14071c` 从 `1f` 到 `17`，APU 从 PC 0 取指 |
| 第一应答、等待、ARM 发布指针 | 虚时 5.627245 / 5.627326 / 5.627743 | APU PC `3f28` 写 `+400=2100`，实走 `3f76→3f71` 后挂起。CPU0 在 `4c4754` 读首答，在 `4c47ae` 写 `+408=7b00a000` |
| 第二应答与 ARM 消费 | 虚时 5.633273 / 5.633379 | APU PC `4064` 写 `+404=1`，CPU0 在 `4c47b2` 读取 1 |
| 059 通过检查，103 获调度 | 插件 5.707428 / 5.733734 | CPU0 执行 `4c486e`，随后执行 059 的 `5b19a4` 和 103 的 `5b1120` 回调 |
| 激活 291、288 | 插件 9.132675 / 9.135185 | CPU2 执行 291 入口 `21ab32`，经 `296fb8` 后执行 288 入口 `296adc` |
| S1 资源成功返回 | 观测器 9.063544 / 9.631899 | CPU2 进入 `2969f6`，在 `296b14` 返回 `r0=0`，随后走 `296b38`，9.633106 s 到 `296bf8` |
| S2 邮箱与中断 | 观测器 9.634063 / 9.635253 | `296bfc` 的 STR 单步将 `[80008000]` 从 `ffffffff` 改为 `80000000`。CPU2 在 `297634` 执行向本核 SGIR `70011f00` 写 `00080002` 的指令 |
| CPU3 接收交接 | 观测器 9.637124 / 9.638704 | CPU3 的 loader3 `000003d0` 命中，单步后 `PC=80000000`。交接快照中事件 99/100 位图为 `7/3f` |

虚时取自 `retail-03/native-trace.log`，插件时间相对插件安装，取自 `arm-checkpoints.tsv`。观测器时间相对 GDB 安装首个断点，取自 `events.jsonl`。三组时间各自计时。

**后续边界。** 同代 APU 已从 `4068` 自然进入 `3eb3`，在 `3ebb` 遇 `d7e6 d900 0000 02a0` 后仅停本核。`retail-03/qemu.stderr` 有一次诊断，计 2,166 条退役指令、1,385 次 SRAM 写入。该轮比 T1-B 夹具少走九次三指令等待回边，且统计终点更晚。CPU3 在观测器 11.725789 s 读到 Linux 3.18.18 的 rootfs1 只读挂载消息，根镜像 2,950,869 字节摘要匹配。13.389168 s 进入 `cpu_iccdrv` 模块检查点。36.022800 s 末次采样的 CPU3 PC 为 `c0018968`。本轮 S3、S4 为 `NOT_VERIFIED`，后续缺口为 rootfs2 挂载和双向 ICC。观测器的全链路总状态据此保留。

### 补齐的外设前置与复验

第一轮 `retail-01` 的 PID 462454 已越过两轮 APU 等待，059 转入等待态，291/288 仍休眠。`fault-01..04/stops.jsonl` 和各自的 `exceptions.log` 依次把 CPU0 的数据异常定位在 `7c0080f6`、`7c00811c`、`7c0081ae`、`7c008006`。原厂 `251ac4` 用字面量 `251ecc/251ed0` 选择两组参数表，`251ad6` 等半字存储、`2520c8` 起的读改写及 `2521a8..25268c` 的表循环给出映射范围。板模在这些位置保留客体写值。`fault-05` 随后捕获 CPU2 在 `36932a` 读取 DMP `7c169800` 的异常。板级接线复用基线提交 `c94b156` 已有的 DMP 模块。T1-A 的阶段同步字 `7c0151f4..7c015200` 使用原寄存器后备，SSP2 的 PL022 中断接 GIC INTID 402。

`suite-final.log` 中 `python -B -m unittest -v test_re_soc_qemu` **36/36 通过，0 跳过**。其中 19 项为 qtest。六项握手矩阵各用一个新实例。两组原厂输入指针 `7b00a000/7b00b000` 均产生 `2100/0001`，各自对象 `+58/+6c` 为 `056c/1234`。按表读出字节偏移 `0148/31f0/40d0/4358/450c/5f90` 和六个 32 位值 `1234/5678/9012/3456/7890/5678`。全零代码得到 `0000/0000`、零写入，退役 32,768 条后在 `8000` 越界。三个单半字改动 `3f25→2101`、`3f29→db01`、`4063→4300` 分别得到 `2101/0001`、`5678/0001`、`2100/0000`，最后一项追踪到 `4064` 实际写零。

每个 APU 写事件保存代次、退役序号、PC、原始半字、地址、宽度、值和已知位掩码。额外 qtest 覆盖真实 PL330 改码和写指针、等待时改码、复位撤销回调、符号与越界停核、同虚时 SP804 读数、两个 STEP 字段及有符号重复次数。按 T1-F 将 STEP 配对和 count+1 限于已覆盖字段，保留 T1-B 的 P/I/C/S/U 分级。五处标量由编码产生符号，SRAM 和寄存器逐位保留已知性及来源，受污染的总线读返回事务错误。孤立的每片 1 步构建与交付的每片 64 步构建逐笔核对了 1,385 次写入，66 次表写落在 66 个不同地址。详见 `slice-comparison.json` 和 `ordered-stores.txt`。

| SHA-256 对象 | 摘要 |
|---|---|
| 零售 NAND，运行前后 | `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414` |
| 本轮 QEMU 8.2.2 二进制 | `bd503972a46d013f1846e3e43d6525d5337a6b9311d8fc6351f24cee185594ef` |
| 原厂 APU0 代码窗，65,536 B | `14320a9f0d89a641788055d6bdbdc2a944561f96219ba02fa6e6b9cb99a6ea99` |
| 原厂 APU0 数据窗初值，65,536 B | `ac51f983017ab1d561ddfd11f7a03bd74d16ab81f0efdbcd67c9530976d708f4` |
| PID 502552 的 `events.jsonl` | `e1b1a59ae9658825aeec73a6812370aa569b6ca560bacd9a57f7726a1fe2d982` |
| PID 502552 的 `native-trace.log` | `08bb40908396027f5f007b8c39dc529d177e510a799bf697bed81c710e467308` |
| PID 502552 的 `arm-checkpoints.tsv` | `a814b02ceb8c2ef085cb1ae86c56e1ff5fc88cce2fe6c3837c5be940212d0bbf` |

## 2026-12-02 · T3-A 四核加固与零售冷启动

**PID 838247 与无插件 PID 836709 各自在单个 QEMU 进程内通过 S1、S2、S3、S4。** 两轮均以四核单线程 TCG 和固定无 shim 零售 NAND 冷启动，客体自然写入邮箱、ICC/ICSM 与 SGIR。`events.jsonl` 记录 `debugger_memory_writes=false`、`guest_code_injected=false`。观测器通过 `GuestRAM` 采样 RAM，IAR/EOIR 取自客体访问的原生跟踪。

证据根目录为 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-t3a-s1s4-run/`。`retail-path-audit/` 保存 PID 838247 的原始收据，`retail-direct/` 保存 PID 836709 的直接复跑。两个目录各有 `summary.json`、`events.jsonl`、`native-trace.log`、`runtime_state.json`。根目录同名链接均指向 `retail-path-audit/`。审计轮的额外断点和 TCG 插件读取指令、寄存器及访存位置，独立复跑直接调用仓内观测器。

| 固定输入 | SHA-256 |
|---|---|
| `build/e2e-logs/nand.img`，运行前后 | `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414` |
| `build/mc892-qemu/obj/qemu-system-arm`，增量构建后及运行前后 | `4d562a18105c7657f31a238e4cbcc33d19301868a523e81860965b2bf83bbe31` |

### 历史停点与板级修复

- `retail-02` PID 479946 和 `retail-03` PID 502552 均加载到 `cpu_iccdrv`。末次 CPU3 PC `0xc0018968` 紧随 `cpu_v7_do_idle` 的 `WFI`，Event 99/100 都为 `0x7fffffff`。原板模复现 PID 822286 在 `cpu_iccdrv .init.text+0x1f8` 读到 `r0=0xffffffea`，printk 为 `icc_init_driver: request_irq failed -22`。共享 ICC 状态为 `[0,0,2,1]`，双方 ICC1 环均为 `(0,0)`。硬阻塞发生在模块请求 IRQ14 时，早于 `nwa` 交换。
- **P0** 将 `GICD_TYPER` 的 INTID 总数从 512 改为 448。RTOS `0x2975ea` 和 Linux `irq_to_desc@0xc0051300` 均检查 `0x1c0` 上界。Linux `0xc04ac29c` 读取 `TYPER`，描述符分配函数 `0xc03742bc` 使用 448 位边界。修正后 `.init.text+0x284` 把 `0x80001007` 从 1 改成 2。原厂 Linux 在 `0xc04ac374..0xc04ac39c` 对当前核目标掩码命中的 SPI 改优先级和清使能。`startup-mmio.tsv` 现场记录了 CPU3 对 `0x70019438` 和 `0x70019184` 的写入。CPU3 分窗保留已有 RTOS 目标的 SPI 使能、路由、配置及全局 `GICD_CTLR`，其自有 SPI 和 SGIR 继续由同一个 GICv2 处理。
- **P0** 四核共享低 RAM。审计快照实测 CPU2 `VA 0x60200` 和 CPU3 `VA 0xfe002200` 均落到 `PA 0x60200`，末值为 0。原厂 CPU2 `0x6bb07e/0x6bb08e` 和 CPU3 `cpu_icsmdrv .text+0x100/+0x110` 的访问均命中该地址。独立四核 TCG 夹具验证 CPU0 的独占事务在 CPU1–3 依次更新后失败，并验证 CPU2↔3 的两个 SGI14 来源、投递和客体 EOI 后的空闲优先级。
- **P1** 固定 DTB 将 `0x7f02a000` 两通道分配给 Linux，INTID 为 56/57。板模对这两路保留电平锁存至 `INTCLR`。现场记录 `0xc0018c08` 写 `0x7f02a00c` 及 `0xc0018be4` 读 `0x7f02a024`。UART0 `0x7f050000` 的 PL011 ID、发送掩码和 INTID 85 拉高/清除通过 qtest。现场 `uart0.log` 为 0 B，Linux 根挂载证据来自 printk。
- **P2** PCIe ELB 在 `+0x47c=0x41` 后对 `+0x464` 置 bit 8。Linux `0xc01afaa8/0xc01afab0` 读该字并提取 bit 8。qtest 验证 `0x80500220 → 0x80500320`，其余状态位保留。板模配置无 PCIe 端点，根挂载链已完成。

### 两轮独立时间线

时间为各自 GDB 观测开始后的秒数，四笔 ICC 行使用环消费与中断闭环完成时间。审计轮窗口设为 60 s，直接复跑窗口设为 45 s。两轮总耗时分别为 21.401 s、17.309 s，含进程启动、快照采样和结束核验。

| 事件 | PID 838247 | PID 836709 | 证据 |
|---|---:|---:|---|
| S1 资源入口、成功返回 | 9.139312 / 9.686777 | 8.567261 / 9.184409 | CPU2 `0x2969f6 → 0x296b14`，`r0=0`，随后经过 `0x296b38/0x296bf8` |
| S2 写邮箱、写 SGIR、CPU3 跳转 | 9.687821 / 9.688273 / 9.689747 | 9.187081 / 9.189277 / 9.192836 | `0x80008000: 0xffffffff → 0x80000000`，CPU2 写 `0x70011f00 ← 0x80002`，CPU3 `0x3d0 → 0x80000000` |
| S3 Linux rootfs1 | 12.305280 | 11.038364 | Linux 3.18.18，31:0 只读挂载。`0x80400000` 起 2,950,869 B 与 NAND 摘要匹配 |
| ICC1 双侧就绪 | 15.834046 | 13.513019 | ICC 和 ICSM 均为 LE16 `0x10c0`，CPU2/3 状态为 2 且 ICC1 位均置 1 |
| `nwa → RTOS`，`0x5003` | 15.974441 | 13.533785 | `3→2`，控制字 2，池 1 槽 0 |
| `RTOS → nwa`，`0x500c` | 15.981159 | 13.550952 | `2→3`，控制字 2，池 0 槽 0 |
| `dfs → nwa → RTOS`，`0x500d` | 18.245325 | 14.613463 | `3→2`，控制字 2，池 1 槽 0 |
| RTOS `0x296a50` 装载 rootfs2 | 18.246615 / 19.367188 | 14.614257 / 15.716327 | `0x296a70` 请求 `0x42e00000 → 0x80700000`、10 MiB，`0x296a74` 返回 0。有效 9,775,976 B 摘要 `a671195dd2e854f2ecefbd23987d0a2ab2f05a7f11962b3644c46ffc38d9f236` |
| `RTOS → nwa`，`0x5004` | 19.389449 | 15.726523 | `2→3`，控制字 2，池 0 槽 0 |
| S3 `mount /mnt/rfs2`，S4 全部条件齐备 | 19.947928 | 15.891483 | CPU3 `0xc00d6f5c → 0xc00d6f60`，源 `/dev/mtdblock1`，`squashfs`，只读，返回 0 |

审计轮在 CPU3 实测 `S10-ifup → ./nwa`。`nwa 0x123f4` 调用的 `libicsm` 在 `0x41c109c0/0x41c109f4` 两次打开 `/dev/mem`，分别返回 fd 5、6。`mediastart → ./dfs` 后，`dfs 0x114a4` 处的 488 B `0x500d` 事件体与 ICC1 发布采样的 SHA-256 相同。`netstart` 随后执行 `/bin/mount`。末次快照的 Event 99/100 都是 `0x7fffffff`。

四笔 ICC 通知均为 20 B，声明槽长 512 B。两环游标分别按 `0 → 24 → 48` 推进，每笔在占用位为 1 时采集完整 488 B 事件体，并与 Linux 字符设备采样关联。`3→2` 的原生序列为 `0x70019f00 ← 0x4000e`、CPU2 IAR `0x0c0e`、EOIR `0x000e`。`2→3` 为 `0x70011f00 ← 0x8000e`、CPU3 IAR `0x080e`、EOIR `0x080e`。RTOS 在 `0x6d2cec` 清源核位后由 `0x6c5094` 写 EOIR。具体采集条件见 [冷启动观测器](re-mc892-boot-observer.md#s4--icc1-通知与-icsm-事件体的双向传输)。

`diagnostics/suite-final.log` 记录指定单测共 **102/102 通过，0 跳过**。其中板级套件 43 项，观测器套件 59 项。新增 qtest 覆盖 GICD 上界和分窗隔离、双向 SGI14、四核共享锁、Linux SP804、UART0 及 PCIe ELB。
