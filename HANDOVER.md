# DC-S1 (MC892 V2.40) 项目交接总览

## 本阶段验收与优先级

2026-12-04 对齐后，先完成可独立验收的原厂固件取证、真机验证和项目工具工作。QEMU 的交付范围是 **A1 完整原厂启动链**，从 V2.40 零售 NAND 冷启动到原厂正常 UI 主循环。板模优先补齐直接阻断这条路径的缺口。

- **A1 启动验收**沿用同一 QEMU 进程的 60 秒冷启动观测。VIN 开的零售轮全程零外部注入、零诊断写，须同时观察到自然 192/193、`0x001E` 请求计数为 0、原厂 UI 主循环的直接证据。收据保留 BIS、APU ready、ARM 锁存及 VIN 关阴性对照。
- **启动后专题**按独立证据验收。真机菜单与翻页、JPEG/RAW 落卡、PTP 和无线先做原厂取证及正常操作验证，QEMU 的对应功能复现和外设保真后置。已验证的夹具继续供离线复核。
- **A5 工程门禁**继续执行。提交后跑 `research/probes/s1_verify_repo.py --all`，核对 `hygiene.head` 和失败、错误、跳过均为 0。

目前 A1 仍为 `blocked-on-external`。自然 BIS 首帧已验证，指令裁决等待可区分 `2FD3→2FD5` 的原厂 ISS 或真机只读 APU0 证据。可并行推进有独立输入的专题。下文各轮数字按当时工况存档。 [当前续跑模板](docs/next-goal-prompt.md)

下一轮真机专题是 S1 实时 LUT，先用 USB 验证 100 项库、普通照片风格监看及 JPEG 成片，再迁移到 SD 卡。机内视频烘焙由录制原片单独验收。**2026-12-05 已在零售 DC-S1 V2.40 真机上完成纯易失 RAM 的 USB MNT 实时监看 LUT（Standard 普通风格三态对照、100 项库 `item_001/005/100` 乒乓热切与原子卸载，`HARDWARE_VERIFIED`）**，下一步推进机内 JPEG 直出烘焙与 SD 卡脱离 USB 加载。 [真机首测报告](docs/re-mc892-mnt-live-lut-hw.md) · [下一轮 LUT 目标](docs/next-goal-prompt.md#dc-s1-实时-lut-下一轮目标) · [USBMNT/MNT 通道与实时 LUT 进度](docs/re-mc892-mnt-usb-lut-channel.md)

### A1 验收结论 · blocked-on-external（2026-12-04）

本节复核从 `2849e5d709e0a661bf77f9c7468d4587d7c2096b` 起步。该 HEAD 的历史门禁收据为 `/home/user/github-project/lumix/s1/build/backup/verify-handover-doc.json`，`hygiene.head` 匹配，44 套 922/922，0 失败、0 错误、0 跳过。下方旧轮的代码、计数和派单状态沿用原工况。

自然 BIS 首帧已确立。原厂 SSP0 E2 经 BIS 定时器、板内 GPIO 和 PL022，VIN 开/关均收齐 16 字，`424F/12DB` 各从 0 到 1。既有自然首帧对照的 APU 模型停在 `2F46 C72F C162`，VIN 开/关仍有 `0x001E` 请求 2/1 次，ready 非零写、ARM `4C5654/56` 锁存和 `40A4D4` 均为 0。R57 停于 `2FAC CE27 868A`、R60 停于 `2FB0 C14E 4E68`，均为历史开启候选的负结果。`4E68` 是已建模 `C14E` 族的 selector 缺口。

R56/R65 的两条栈槽链要求 `EDB0 4988` 有效写入限低半字，排除 4/8 B 整块覆盖。宽总线仅使能低半字时效果等价。该形式长度为 3 半字，物理事务宽及 `49B9` 副作用为 `UNVERIFIED`。R62 已补齐 S5 同源语料，排除 `CE27` 的未舍入字节位移。完整形式与工况见[派单台账](docs/re-mc892-dispatch-handoff-20261204.md)和[R65 判定表](docs/re-mc892-audit-trail-20261204.md)。

**A1 正式状态为 `blocked-on-external`。** 已验收的 A1-S5 归档覆盖 4×60 秒固定 V2.40 NAND 冷启动，`bis-runtime=on`，无外部注入和诊断写。A1 达标 **0/4**。本次文档续跑只核对归档。收据为 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-20261204-a1-s5-cold/{REPORT.md,matrix.json}`。

| 配置（VIN 关为阴性） | 模型停点 | 退役 | APU SRAM 读 / 写 | `0x001E` |
|---|---|---:|---:|---:|
| 默认关、VIN 开 | `2F46 C72F C162` | 3386 | 414 / 1609 | 2 |
| 默认关、VIN 关 | `2F46 C72F C162` | 3386 | 414 / 1609 | 1 |
| CC26 16 位候选、VIN 开 | `2FD3 C16A 9D20` | 3412（+26） | 420 / 1612（+6 / +3） | 2 |
| CC26 32 位候选、VIN 开 | `2FD3 C16A 9D20` | 3412（+26） | 420 / 1612（+6 / +3） | 2 |

增量均相对同 VIN 的默认关轮。四轮 `35AD/366A`、`0x7B005FC8` ready 非零写、ARM `4C5654/56` 锁存和主菜单入口 `40A4D4` 均为 0。正常原厂 UI 主循环为 `UNVERIFIED`。

候选留在私有检出，未合入主树，`MC892_R2A_ASSUME` 未设或为 0 时关闭。两开启轮采用同一组 `ASSUMPTION-BASED` 配置，固定 `C72F` 无符号比较、`EDB0` 三半字与 2 B 槽写、`CE27` 候选半字地址位移及 `C14E 4E68` 候选选择字，沿用 `EDB1/CC27/ED4B` 假设，只切换 `CC26 01C7` 结果低 16 位零扩展或保留 32 位。自然 `2F63` 的 R7 两轮均为 `00007EE4`，R0 退役后均为 `00007EDD`，`2FE9` 均 0 命中。这组自然输入无法区分位宽。独立高位夹具的 `R7=00017EE4` 才区分结果 `00007EDD/00017EDD`，原厂位宽仍为 `UNVERIFIED`。候选没有执行 `2FD3 C16A 9D20`。

优先获取原厂 ISS 或自然路径的真机只读观察，采 `2FD3 C16A 9D20 → 2FD5 CD0F 1063` 两次退役前后的 PC、R2/R3、STEP5/STEP1、P0–P7、访存地址与字节使能，选择 STEP 与固定步长不同的现场值，对照 R2/R3 增量及后继消费。下一次零外部注入、零诊断写冷启动须核对自然 192/193、`35AD/366A`、ready 非零发布与 ARM 锁存、`0x001E=0`、正常 UI 主循环的直接证据，并保留 VIN 关阴性对照。

[A2/A3/A4 验收证据报告](docs/re-mc892-r65-a234-evidence-20261204.md)记录抓帧和拍摄负例、已确立的原生 MNT 枚举及待验收项目。该轮 A2 主菜单/翻页、A3 JPEG/RAW 落卡、A4 JPEG 自然完成、PTP `OpenSession` 与无线自然扫描回包均 `NOT_RUN`。该轮真机/物理介质 `NOT_RUN`，`HARDWARE_VERIFIED=0`。

### 目标轮 R43 合入：USB 原生枚举达成（2026-12-04）

`R43-usbcharge`（`efe099c7`）已验收并合入主树 `5294437`：新增默认关闭的 `usbcharge-runtime` 板内字符设备接 PL011 ch2，按 35 项命令表与 `01` 帧格式回包，`GPIOC bit13/14` 与 I²C `0x09/0x31` 状态 2 由设备自然产生。四组零诊断写冷启动中「响应器开 + VIN 开」**自然枚举为 MNT `04da:2370`**（ICC2 6 帧、EP0 43 阶段、DWC3 63 事件、`u16[0x026D9EDC]=0x000F`、`0x2E9DDE` 接受 52/拒 0），响应器关两轮 `FF 00 00` 被拒。响应器开、VIN 关时在 `0x3FE644` 采到 `r0=1`，`0x4026DE` 的返回为 0，未枚举。personality 为 **MNT 不是 PTP**（`0x40282E` 的 selector=3 比较 0 次），PTP `OpenSession` 与真机仍 `NOT_RUN`。主树重编后门禁 **922/922 PASS**（新增 2 项 usbcharge 用例）。合并时 `mc892_board.c` 结构体冲突手工并为 `bis_runtime`/`usb_host_at_power_on`/`usbcharge_runtime` 三项并存，两份 registry 用仓内命令重算。

并行单 R42-decode 的中期结论：自然谓词链已从 `2F46 C72F C162` 推进到 **`2F63/2FE9 CC26 01C7`**（又一个未建模点），`0x001E` 仍 2/1，`C72F`/`EDB0` 多候选仍兼容无唯一裁决；`ED4B` 三候选在隔离执行器内均可推进到 `17B0` 写非零，但整机自然路径 `17B0` 仍 0 次。

### 目标轮 R40：门禁复核、停点性质订正与三单并行（2026-12-04）

**R40-natural 已合入主树（`85a627e`）**：SSP2 首帧不再靠注入夹具，改由原厂 `SSP0 E2` 启动命令经 BIS 设备虚拟定时器、板内 GPIO 与 PL022 从机时钟自然触发；四组 60 秒零注入零诊断写冷启动中，`bis-runtime` 开的两轮（VIN 开/关）均收齐 16 字、`424F` 与 `12DB` 各 `0→1`（≈6.0 s），关的两轮全 0。合并时因主树 `firmware/` 是未跟踪目录（工作树把软链接 `git add` 了）自动合并被挡，改为只合 `qemu/` + `registry/`；主树重编后门禁 **44 套 920/920 PASS**。仍未达标：`0x001E` 2/1、停点仍 `2F46`（`unmodeled instruction`）、ready 非零写/`4C5654/56`/`40A4D4` 全 0。R40-A4 按部分交付 `accept + skip`（USB 首分歧 `0x026D9F74` 回调 `FF 00 00` vs 原厂 `01`；无线两条路径 `0x4906C8`/`0x49DCEA` 未触发；OpenSession/扫描/真机 `NOT_RUN`），并据此派出 R43-usbcharge（USBCHARGE MCU 最小自然响应器）。

按固定循环读状态：HEAD `d6f4caf`，工作树干净，Relay 无在飞单。主控用 venv python 加 `MC892_QEMU_BUILD`/`MC892_BOARD_QEMU` 重跑全仓门禁：**44 套 920/920 PASS**、失败/错误/跳过 0、links 74 篇 924 条、hygiene PASS，收据 `build/e2e-logs/mc892-five-task-acceptance-20261204/r40-round1-gate-all.json`（HEAD `d6f4caf`）。同目录 `r40-round1-gate-all-misinvoked.json` 是误用系统 python 的一次失败调用，留档以区分，不是基线退化。

**停点性质订正（R39/R35 原始日志复查）**：`2F46 C72F C162` 与候选轮 `2F48 EDB0 4988 FFF3` 在原始 `qemu.stderr` 里都写作 `APU0 HALT ... reason=unmodeled instruction`，detail 分别为 `c72f`、`edb0`。主树 `qemu/mc892_apu0.c` 没有 `case 0xc72f`；`case 0xedb0` 只接受 `(b & 0xffe0) ∈ {0x7180,0x7580,0x7980,0x7d80}`，停点字节 `0x4988` 给出 `0x4980`，故两者都落到 default。A1 当前阻塞是**解码缺口**，不是"谓词不满足的自然停点"；`C72F` 语义裁决会同时影响同族 5 个位点（`40C8 C560`、`410F C660`、`4189 C160`、`41CE C260`、`2F46 C162`）。`C72F/EDB` 语义仍 `UNVERIFIED`，候选模型不入主树。

**R40 派单（4 单，基线 `d6f4caf`）**：ISA 语义裁决 `45e8c64e`、SSP2 自然首帧 `e23e8a13`、A4 原生触发判别 `83eadbd6` 三张 write 工作树在飞；只读复核 `6ad36370` 已 `accept`（R39 清单 132/132 通过、四项关键声明与原始记录一致，指出两处文档滞后，本提交已修正）。

**S5M2 调试台情报核对（不迁移）**：同级机型 S5M2 逆向出的文本调试台（`dbgon`/`dbgoff`/`brklst`/`brksrm`/`XMODEM rx,sx`）在本仓 S1 V2.40 全 24 段解密明文里**零命中**；`postboot3:0x184cbc4` 的 `ymodem` 是 C++ 符号块的跨串子串，`postboot3:0x18063c0–0x180646f` 的 `StdBgm::` 是音频转换类名。按 `0x2015/0x2006/0x2001/0x2004/0x2018/0x2080` 常量指纹扫四个主机段假阳性过多，无法定论。S1 是否存在等价调试通道：`UNKNOWN`；S1 已知厂商串口只有 USBCHARGE 共用 PL011 通道 2 / STM32 USART2（二进制命令表，35 项一致）。

**判据总账不变**：B1/B2/B3/A5 ✅；A1 自然场/模式已验证但仍有 `0x001E`，正常 UI 主循环 `UNVERIFIED`；A2/A3/A4 未达标；真机 `NOT_RUN`，`HARDWARE_VERIFIED=0`。目标保持 active。

### 阶段收尾：R37–R39 文档、下一会话 `/goal` 与 R39 验收（2026-12-04）

用户要求完成当前阶段后完整撰写文档/交接，并给下一会话写 `/goal` 提示词。新增 [阶段收尾交接](docs/re-mc892-stage-wrapup-20261204.md) 与 [下一会话 /goal 提示词](docs/next-goal-prompt.md)：前者列清权威状态、判据总账、已固化收据目录、R39 验收结果、工程铁律与验收警戒线；后者是可直接复制的完整 `/goal` 文本。文档索引与派单台账已加入链接。

当前阶段收尾后的状态（R40 复核口径）：HEAD `d6f4caf`，当前 HEAD 门禁 **44 套 920/920 PASS**，0 失败/错误/跳过，links 74 篇 924 条、hygiene PASS，收据 `mc892-five-task-acceptance-20261204/r39-wrapup-final-post-commit-gate-all.json`；目标保持 active。R38 A4 单 `d2165bdf` 已按 `expectedNotice` review 后 `accept + skip`，33 MB/216 项收据固化到 `build/e2e-logs/mc892-goal-r38-a4/`；R38 APU ready 单 `d934d1a5` 因隔离门禁反复 blocked，证据在 cancel 前固化到 `mc892-goal-r38-ready/`；R39 SSP2 单 `ea0cab56` 已 `accept + skip`，95 MB/132 项收据固化到 `mc892-goal-r39-ssp2/`。当前 Relay 无在飞 write 单；下一会话按 `/goal` 固定循环恢复 2–4 单并行，不要重复派已结单目标。

R39 是没有完成 A1 的中间突破：七轮 60 秒零注入冷启动中，四个无夹具对照的 SSP2 帧、`M[0210]` 置 1、反向环发布均为 0，APU 停 `3EB3`；三个板内夹具轮收齐 16 字，原厂微码在 `424F` 将 `M[0210]` 从 0 写成 1、在 `12DB` 将反向生产计数从 0 推到 1；VIN 开时 ARM 消费 1 项、VIN 关时消费 0 项。但夹具轮均停 `2F46 C72F C162`，`0x001E` VIN 开/关仍为 2/1 次，ready 非零写、ARM `4C5654/56` 锁存、`40A4D4` 命中均 0。夹具接线和定时属板模假设，`C72F/EDB` 仍 `UNVERIFIED`，原生 ready 发布与菜单仍 `NOT_RUN`。

**判据未全部达成**：B1/B2/B3/A5 ✅；A1 自然场/模式已验证但 R37/R38/R39 均仍有 `0x001E`，正常 UI 主循环 `UNVERIFIED`；A2 主菜单帧/翻页、A3 自然 JPEG 落卡、A4 原生 `OpenSession`/无线回包均 `NOT_RUN`。真机/物理介质 `NOT_RUN`。不能 `update_goal complete`。

### 目标轮 R39：R38 ready 负结果固化与 SSP2 首帧续派（2026-12-04）

按固定循环读状态：HEAD `8708d6e`，工作树干净；当前 HEAD 门禁 **44 套 920/920 PASS**、0 失败/错误/跳过、links 72 篇 912 条、hygiene PASS（`build/e2e-logs/mc892-five-task-acceptance-20261204/r39-round5-gate-all.json`）。`HANDOVER.md` 旧第 6 节为 Phase 3 历史记录，不作为当前判据。

R38 APU ready 单 `d934d1a5` 最终为 blocked，因 Relay 不接受把 blocked 直接标完成、续跑后仍因隔离条件回到 blocked，主控已 `cancel` 清理台账；**取消前**已把证据包固化到 `build/e2e-logs/mc892-goal-r38-ready/`（113 文件、59 MB，109 项 `SHA256SUMS` 在目的地复核通过），因此没有丢证据。核心结果：五轮控制/阴性/候选诊断中，`0x001E` 请求为 control=2、vin_off=1、candidate A/B=2、control corroboration=2；五轮 APU 均停 `3EB3`，ready 非零写、ARM `4C5654/56` 锁存、`40A4D4` 命中均为 0。三组 C/Python 差分各 8/8；专项 29/29、38/38、67/67。工作树隔离 `--all` 两次 FAIL 来自密钥与 Luminol 输入隔离，主树当前 HEAD 全仓门禁仍 PASS；候选模型未入主树，`C72F/EDB` 仍 `UNVERIFIED`。

R38 定位到的新前置是：SSP2 配置后无运行期数据帧，APU→ARM 反向环生产计数始终 0；`7B000420` / `M[0210]` 整轮只被清零、没有首次置 1。R39 随后用板内夹具验证：三个夹具轮可收齐 16 字、在 `424F` 将 `M[0210]` 置 1、在 `12DB` 将反向生产计数推到 1；但四个无夹具对照仍全为 0，且夹具轮仍停 `2F46`、仍出现 `0x001E`，不能计入 A1 原生达标。R38 A4 `d2165bdf`、R39 SSP2 `ea0cab56` 均已验收结单，实验模型均 `skip` 未合入主树；`mc892-goal-r39-ssp2/` 已固化 95 MB/132 项收据。

**当前判据总账不变**：B1/B2/B3 ✅、A5 ✅；A1 自然 192/193 与模式 1108 已验证，但 R37/R38/R39 均仍有 `0x001E`，无错误进入正常 UI 仍 `UNVERIFIED`；A2 主菜单帧/翻页、A3 自然 JPEG 落卡、A4 原生 `OpenSession`/无线回包均 `NOT_RUN`。真机/物理介质 `NOT_RUN`，`HARDWARE_VERIFIED=0`。**A1–A4 未全部达成，目标保持 active。** 下一轮按 `/goal` 固定循环恢复 2–4 单并行，优先裁决 `2F46 C72F C162` / `C72F/EDB` 的真实 ISA 语义并让零刺激自然 ready 锁存；不要把显式寄存器写、按键、`0007` 或扫描 shim 计入原生证据。完整下一会话 `/goal` 见 `docs/next-goal-prompt.md`。

### R37 收单：四张积压交付已逐张验收（2026-12-04 目标轮 4）

四张积压通知（`035f77a7`、`2396782c`、`c0660798`、`5ea4c37a`）均已按各自 `expectedNotice` review 后结单；三个 write 工作树用 `accept + mergeStrategy: skip`，实验探针和板模改动未合入主树。结单前已把收据固化到仓外，全部 `SHA256SUMS` 复核通过；当前 Relay 13 项全部 terminal。

- **A1/A2 探针** `build/e2e-logs/mc892-goal-r37-a1-ui/`：65 项校验文件、24 MB；`176/176` 与全仓 `920/920` PASS，S1–S4 全过。uiTSK024 进入消息循环，但 60 秒末仍为重启画面、模式 1108、APU 等待 `3EB3`；两次 `0x001E` 请求分别来自三路零值和 APU ready 超时；`40A4D4` 主菜单处理器 0 次，ready 运行期发布与 ARM `4C5654/56` 锁存均 0。按键诊断/真机 `NOT_RUN`，正常主菜单 `UNVERIFIED`。
- **A3 快门落卡** `build/e2e-logs/mc892-goal-r37-a3-shutter/`：225 项校验文件、14 MB；12 轮固定 NAND（4 组零刺激 + 8 组诊断），专项 59/59、私有副本全仓 `920/920`。零刺激轮首个缺口是 APU ready 未锁存且原厂未使能 INTID 412；JPEG/CDU/JPU/CMD24/25/扇区变化/SOI 全 0。诊断轮只证明 FPC ISR 与机械快门初始化可触发，不能计入 A3 原生证据；A3 仍 `NOT_RUN`。
- **A4 无线** `build/e2e-logs/mc892-goal-r37-a4-wireless/`：143 项校验文件、12 MB；专项 90/90、零售契约 14/14、受限 QEMU `--all` 225/225。零刺激 `vin=on/off` 均写请求 0、无 `0x5005/0`、无 SDIO 访存与扫描回包；双门控诊断才有驱动加载与 SDIO 22838/47265，独立扫描诊断采到 236 B 命令但回包 0 B。原生非零请求来源 `UNKNOWN`，A4 无线 `NOT_RUN`。受限 `--all` 顶层 FAIL 仅因隔离工作树 `LUMINOL_GIT_ERROR` 与 `git_check_ignore FAIL`，225 项测试和 links/registries 全通过；主树门禁仍 920/920。
- **只读复核** `035f77a7`：`changedFiles=0`；确认 `7ad48fc` 的 B1/B2/B3/A5 达标、A1–A4 未全部达标；三条警戒线为“有限探针零命中不等于全量证明 / 显式诊断轮不计入 A 组原生证据 / 未裁决 `C72F` 与 `EDB` 候选不入主树”。

**当前判据总账**：B1/B2/B3 ✅、A5 ✅；A1 自然 192/193 与模式 1108 已验证，但无 `0x001E` 与 UI 主循环明确为 `UNVERIFIED`，R37 探针轮实测仍有两次 `0x001E`；A2 主菜单帧、A3 自然 JPEG 落卡、A4 原生 OpenSession/无线回包均 `NOT_RUN`。真机/物理介质 `NOT_RUN`，`HARDWARE_VERIFIED=0`。**A1–A4 未全部达成，目标保持 active。** 下一轮按固定循环恢复 2–4 单并行，优先攻 APU ready 自然发布、三路零值采样源头、MNT/PTP personality 与无线非零请求的原厂触发条件；不要再重跑 DELETE 路线，也不要把显式按键/寄存器/门控写当原生证据。

### R36 收单：R35 两张 write 单已验收（2026-12-04）

`3ba96215` 与 `31d887ad` 已按各自 `expectedNotice` review 后 `accept + skip`，收据在结单前由主控固化：

- **ISA 差分** `build/e2e-logs/mc892-goal-r35-isa/`（93 文件、9.8 MB、持久化清单）：C/Python 三轮差分各 8/8；三套定向测试各 176/176；`verify-all.json` 920/920、0 失败/错误/跳过；NAND 前后一致。控制轮停 `2F46`，两候选停 `2F48`，三轮正向环均 `64/1/0000`，各 1 次 `0x001E` 请求；`366A`、ready 写入、ARM `4C5654/56` 锁存均 0。`C72F` 与 `EDB` 保存/恢复语义仍 `UNVERIFIED`，候选模型不入主树。
- **USB 枚举** `build/e2e-logs/mc892-goal-r35-usb/`（56 文件、12 MB，`SHA256SUMS` 复核通过）：默认 USBCHARGE 的 HS/SS 零注入轮模式 1108、门控 `FF/0/03`，ICC2/控制阶段/DWC3 事件均 0；显式 `0007` 诊断轮门控 `FF/0/02`，HS/SS 各 6 帧 ICC2、43 控制阶段、DWC3 62/63 事件，VID:PID=MNT `04da:2370`；两组 `vin=off` 停 1017 且枚举 0；`OpenSession` 请求/DMA/响应均 0，标 `NOT_RUN`。选择链为 setting 2 → connect 2 → RTOS mode 4 → Linux index 2。专项测试 58/58，两份登记表重建一致，六轮 NAND 前后一致。诊断轮不计入零注入原生证据。

**当前判据总账**：B1/B2/B3 ✅、A5 ✅；A1 自然场/模式已由当前 HEAD 零刺激收据重新验证，但“无 `0x001E`、UI 主循环”仍 `UNVERIFIED`，ISA 候选轮还各出现 1 次 `0x001E` 请求；A2 主菜单帧与 A3 自然 JPEG 落卡 `NOT_RUN`；A4 USB 只有诊断轮枚举且无 `OpenSession`，无线非零请求来源 `UNKNOWN`。`HARDWARE_VERIFIED = 0`，真机/物理介质 `NOT_RUN`。**A1–A4 未全部达成，目标保持 active。** 下一轮优先做零刺激 UI/错误状态判别探针（覆盖 `54F868/54F8B2` 对话框调用与 `0x001E` 参数、ready 写与 UI 主循环入口），以及能区分 MNT/PTP personality 的原生条件判别；不要合入未裁决 `C72F` 候选或把 `0007` 诊断轮写成原生枚举。

### 目标轮 R36：当前 HEAD 零刺激基线复核（2026-12-04）

按目标轮固定动作重新读状态：HEAD `730f616`，工作树干净；当前 HEAD 门禁 **44 套 920/920 PASS**、0 失败/错误/跳过、links 72 篇 912 条、hygiene PASS，收据 `build/e2e-logs/mc892-five-task-acceptance-20261204/r36-gate-all.json`（`hygiene.head=730f616...`）。R35 两张 write 单 `3ba96215`、`31d887ad` 仍在 running，只读复核 `23daa1ee` 已 done，`6fedad36` 已 cancelled；无新交付可收单。

主控另跑了两轮零刺激、零诊断写零售冷启动，不复用带刺激的 `2F48` 候选模型结论：

1. `observe_mc892_boot.py --seconds 60 --collect-runtime-state`：`S1–S4` 全 `QEMU_VERIFIED`，43.406 s，NAND 前后 SHA-256 一致；收据 `build/e2e-logs/mc892-goal-r36-a1-baseline/summary.json`。该观察器只证明四阶段启动，不输出 A1 所需的 VIN/IRQ/UI 计数。
2. 复用已固化的 VIN 原生跟踪夹具，在当前 QEMU 二进制上跑 60 秒：`cpu0_gic_acknowledgements 192/193 = 390/389`，ISR `29D754/29D77E = 390/389`，Q117 `3B0048 = 1557`，Event 43 `2D0366 = 389`，模式提交 `4BC8CA = 1`，最终 `mode=1108/gate=65535/mode_ack=4099/request=1/confirm_retries=0/capture_state=4`；收据 `build/e2e-logs/mc892-goal-r36-vin-baseline/final-30/vin-receipt.json`。本轮 trace 中 `literal 0x001E`、`3BAB56`、`2D6F44`、`28000080`、`ready 5fc8 write`、`40A4D4` 的命中数均为 0，但该 PC 插件只覆盖有限地址，**不能据此宣称 `0x001E` 已消失或 UI 已进入主循环**。汇总与证据边界见 `build/e2e-logs/mc892-goal-r36-a1-baseline.json`。

**本轮结论**：A1 的“自然 192/193 + 模式 1108 + S1–S4”已用当前 HEAD 重新验证为 `QEMU_VERIFIED`；“无 `0x001E`、UI 主循环”仍 `UNVERIFIED`；A2/A3 与原生 PTP `OpenSession` 仍 `NOT_RUN`。A1–A4 未全部达成，目标保持 active。下轮先收 `3ba96215`/`31d887ad` 的交付，再把 A1 的 UI/错误状态做成可判别探针，不要把有限 PC 插件的零命中误写成全量证明。

### 五单补验收与当前交接（2026-12-04）

旧会话遗留的五张 `review` 派单已按各自 `expectedNotice` 全部验收并 `accept` 为 `done`：`6c30e36a`（首场侦察）、`d3931185`（APU0 正向消费）、`6cafdcc9`（启动自检绘时）、`1c18e05c`（DMP 光栅原语）、`4078f9f0`（VIN 场时序）。三棵旧工作树用 `mergeStrategy: skip` 结单，因为交付文件已按同哈希并入主树 `ed4fbb513`，不需要把 `cb388f5` 旧基线合回来。结单前已把收据与五篇文档快照固化到仓外 `build/e2e-logs/`，避免工作树清理丢证据。

当前写入文档时主树 HEAD 仍为 `ed4fbb513`，本轮新增/更新四篇文档待提交；本次复跑 `links → hygiene → --all` 全 PASS：**44 套 920/920**，失败/错误/跳过 0，links 72 篇 912 条。最终收据 `build/e2e-logs/mc892-five-task-acceptance-20261204/final-gate-all.json`。逐单数字、阴性对照、旧门禁差异解释与持久化收据路径见 [五单补验收与当前进度总账](docs/re-mc892-five-task-acceptance-20261204.md)。

**当前判据总账（按本文下方 R35/R37 修正理解）**：B1/B2/B3 ✅、A5 ✅；A1 仍有 `0x001E` 双来源，`2F48` 只属带刺激的候选模型边界、不可写作零刺激自然停点，`366A → 0x7B005FC8 → 4C5654/56` 仍 0 次；A2 主菜单帧与 A3 落卡 JPEG 为 `NOT_RUN`，DELETE 路线已否证；A4 早轮“USB 原生枚举达成”已按 R35 复核收紧为**默认零注入轮不枚举，显式 `0007` 诊断轮才枚举 MNT**，`OpenSession` 仍未达成，无线为固件请求条件未满足。`HARDWARE_VERIFIED = 0`，真机/物理介质仍 `NOT_RUN`。**目标未结束；R38 目标轮已恢复并行派单。**

下一班先读 [五单补验收](docs/re-mc892-five-task-acceptance-20261204.md) 和下面的判据表，不要按旧段落里「四单在飞」或「在 worktree 中」的表态找任务。若以后恢复派单，关键路径是 `2F48` 谓词栈保存/恢复对的独立 ISA 依据 → 自然 ready 锁存 → 解除 `0x001E`；未裁决的 `C72F` 候选不要合入主树。

### R35 复核后的证据边界修正（2026-12-04）

只读复核 `23daa1ee` 已验收结单。它指出三条必须固定的边界：① `2F48 EDB0 4988 FFF3` 是 `mc892-c72f-20261204T0444` 中**候选模型 + 原厂 H8 首包 + 60 对场节拍**的停点，不是主树零刺激零售冷启动的已验证自然停点；主树自然路径引用仍按各自零刺激收据，候选语义为 `UNVERIFIED`、自然 ready 锁存为 `NOT_RUN`。② B2 第三段 CRC 的不等分支在零售冷启动日志中实跑命中；两个同名 V6 分属不同实验，旧交接里的 `udf` 表述与覆盖矩阵的 `38 b5 → c7 b5` Thumb `push` 不可混用。③ A3 快门落卡负结果原始证据已由主控从可清理工作树固化到 `build/e2e-logs/mc892-a3-capture-card-20261204/`（`verification.json`：`QEMU_VERIFIED` / `physical_camera=NOT_RUN`，4 组工况；`cmd24-readback.json`：512 B 读回摘要一致、DMA 完成字 `0x10000`）。旧 USB 枚举、DELETE 逐轮细节与最早 `923693fa` 轨迹的原始材料不可恢复，只能按转述引用。

当前 R35 在飞：ISA 差分夹具 `3ba96215`、USB personality `31d887ad` 两个 write 工作树；原 APU `6fedad36` 因上游内容过滤取消后已按纯微码 ISA 口径重派。R35 只读复核 `23daa1ee` 已 `done`。所有判据仍未全部达成，目标保持 active。

### 第 34 轮更新：A1 停点前移、A4-无线门控定性

- **APU0 `C72F C162`（`4fb31597`）**：C7xx 同族八实例位域矩阵（DISASM_VERIFIED）已固化于 `build/e2e-logs/mc892-c72f-20261204T0444/re-mc892-apu0-c72f.md`。两个候选（无符号/有符号全字 ≤1）各 8/8 组 C/Python 差分一致，真实语义仍 `UNVERIFIED`；但**零诊断写自然冷启动由 `2F46` 前移到 `2F48 EDB0 4988 FFF3`**（三轮终态均 `64/1/0000`，阴性对照停 `2F46`）。`366A`/`0x7B005FC8`/`4C5654/56` 仍 0 次。模型代码未合并（未裁决语义不入树）。
- **A4-无线（`48b65564`）**：钉死为**固件请求条件**，非板模缺口——CPU2 在 `0x4BD138` 把 `u32[0x026D2218]` 写 0（5.63 s），`0x4BC830` 读到 0 后 `CBZ` 跳 `0x4BC870`，绕过 `app_m_net_init → NETMW_init → 0x5005/0` 链；`netdevstart`/`pvc_sdio`/`mmc_add_host`/`0x7C304000` 窗访问全 0。两轮 `0x5004/2` 均出现、`0x5005/0` 均 0 次。非零请求的原厂触发来源 `UNKNOWN`，真机 `NOT_RUN`。收据 `build/e2e-logs/mc892-wifi-native-20261204-0453/`。
- 两篇新文档已入仓并索引：`docs/re-mc892-apu0-c72f.md`、`docs/re-mc892-wifi-native-coldboot.md`；门禁 44 套 **920/920**，links **71 篇 897 条**，hygiene PASS（`mc892-r34-gate.*/gate.json`）。
- **A 组关键路径更新**：`2F46 C72F C162` → `2F48 EDB0 4988 FFF3`（谓词栈保存/恢复对）→ … → `366A` 写 `0x7B005FC8` → ARM `4C5654/56` 锁存 → 才谈 `0x001E` 消失与主菜单/快门落卡。

### 判据对照表（2026-12-04 第 20 轮快照，收据路径可直接复核）

| 判据 | 状态 | 收据 |
|---|---|---|
| **B1** 补丁行为差异前后对照 | ✅ | `docs/re-mc892-variant-behavior-differential.md`；`build/b1/b1-differential.json`；工具 `qemu/table_diff.py`。**口径已收紧**：C 组只作「装载切片外改动无影响」的对照，真正的阴性对照 `NOT_RUN` |
| **B2** CRC 三块覆盖范围与失败分支 | ✅ | `docs/re-mc892-boot-selfcheck-coverage.md`；`build/e2e-logs/mc892-b2-selfcheck-coverage/`（13 份 summary + results.json）。**区内实测 6 点**（不是 8），区外 5 点；唯一被拦是改入口 `push` 编码（`38 b5 → c7 b5`），**不是 `udf`** |
| **B3** 落地路径逐条评估 | ✅ | `docs/re-mc892-writeback-paths.md`；物理烧写/升级器/运行时注入三条，未知项全标 `UNKNOWN`/`NOT_RUN`，并已把「工程判断」与「实测结论」分开 |
| **A5** 全仓门禁 | ✅ | `build/e2e-logs/mc892-r12-gate.*/gate.json`：44 套 **920/920**，失败/错误/跳过 0，links 69 篇 891 条 |
| **A1** 自然场 | ⛔ 卡 `2F46 C72F C162` | 已达成：192/193 各 833、Q117 4046、Event 43 833、uiTSK 3.208 s、1108 于 18.03 s；首个 `0x001E` 在 9.64 s（三路零值）与 17.5 s（APU ready 超时 `2D6F44`）两来源 |
| **A2** 主菜单帧 | ⛔ 排在 A1 之后 | `build/e2e-logs/mc892-menu-delete-20261204/`：DELETE 路线**已否证**——时区未锁窗口与 1108 从不重叠（5 组），`40A4D4` 12 轮 0 次 |
| **A3** 落卡 JPEG | ⛔ 排在 A1 之后 | 夹具已就位（快门进 Q274、CDU/JPU 写 0、CMD24/25 0、扇区变化 0、JPEG SOI 0）；卡写通路独立验证通过（CMD24 → `0x7C300840=0x10000`，512 B 逐字节一致） |
| **A4** 外设原生触发 | ⚠️ 部分 | 早轮转述称 USB 原生枚举（HS/SS 各 43 控制阶段、DWC3 65/63 事件），但原始逐轮收据已丢失；R35 可校验结论为默认零注入门控 `FF/0/03` 不枚举，显式 `0007` 诊断轮才门控 `FF/0/02`、HS/SS 各 43 控制阶段、DWC3 62/63 事件，personality=MNT 非 PTP，`OpenSession` 未达成；无线 `0x7c304000` 窗零访问，非零请求来源 UNKNOWN |

**A 组唯一关键路径**：零注入冷启动停 `2F46 C72F C162`（正向 `64/1/0000`）→ 越过它才可能让 `366A` 写 `0x7B005FC8`、ARM `4C5654/56` 锁存 → 才谈 `0x001E` 消失、主菜单与快门落卡。`C7xx` 同族归纳单（`4fb31597`）正在攻此点。**R40 订正**：原始日志显示这两处停点的原因是 `unmodeled instruction`（见本页顶部 R40 段），即解码缺口；下文「区内 8 点 / 被拦是 `udf`」属该轮历史表述，现行口径为区内 6 点、区外 5 点、被拦样本是 `push` 编码改动。

## 当前交接（2026-12-04 第三轮：自检覆盖测绘、镜像差分、写回路径）

**B 组的三个判据本轮全部有收据：** 覆盖测绘 13 组注入证明**三段 CRC 都不是启动完整性门**（区内 8 点、区外 5 点全部 S1–S4 通过；唯一被拦的是把 CRC32 例程入口换 `udf`）→ [覆盖测绘](docs/re-mc892-boot-selfcheck-coverage.md)；同函数同输入的两份镜像差分证明**表字节改变会改变函数输出**（`cbf43926→00a8ea83`、`29058c73→2cab62ca`、`48830b6a→0102d031`，阴性对照逐字节不变，补丁镜像仍过 S1–S4）→ [同函数同输入差分](docs/re-mc892-variant-behavior-differential.md)；写回路径逐条评估（物理烧写=唯一有实跑证据，升级器被 ECDSA P-256 覆盖 `[0x2A0,0x15F8)` 挡住，运行时注入本仓只读）→ [写回路径评估](docs/re-mc892-writeback-paths.md)。

**A 组的现状与阻塞：** 零注入零售冷启动已达成 192/193 各 833、Q117 消费 4046、Event 43 833、uiTSK001 于 3.208 s 进入、模式 1108 于 18.03 s 提交；但首个 `0x001E` 在 9.64 s 出现，来自三路零值（`0x3BAB56` → `0x28000080`）与 APU ready 超时（`0x2D6F44`，`0x7B005FC8` 读 495 次全零）。**主菜单帧、按键翻页、落卡 JPEG 仍为 `NOT_RUN`。**

**APU0 自然路径已从 `3154` 推进到 `2F46 C72F C162`**（正向环 `63/0 → 64/1`，`131A` 于虚时 5.524962524 s 写 `7B005FC4=1`），但 `366A` 与 ARM `4C5654/56` 锁存尚未执行 → [2F46 边界](docs/re-mc892-apu0-natural-2f46.md)。在飞四单：APU0 `2F46`（`6eba7405`）、菜单缺口 `0x403C12→0x40A4D4`（`8a7baa54`）、USB 原生枚举（`ceb41bfe`）、快门→JPEG 落卡夹具（`c44602ba`）。

**第四轮实测补充（2026-12-04）：** ① **菜单与快门被同一个具名掩码挡住**——`[0x026D2034].bit4`（时区弹窗 slot 4）= `0x10`，由 CPU2 `0x40C328: STR r1,[r0,#0x40]` 在 5.536865 s 置起，正常清除路径 `556826/556834 → 4BD72C(4) → 40C336`；`0x3FD184: CBNZ r0,0x3FD1DA` 因此把 MENU/SET 与快门都分到备用路径，`0x40A4D4`、`0x403DDE`、`0x400C3A` 全 0 次。② **掩码与 APU ready 是两条独立阻塞**：掩码 5.5–5.8 s 就置起，首个 `0x001E` 在 9.8 s，ready 超时 17.5 s 命中 `0x2D6F44`。③ **A3 夹具已就位但仍未落卡**：快门 `0x200`/`0x800` 到达 Q274（21.186/21.742 s），CDU/JPU 写 0、CMD24/25 0、变化扇区 0/131072、JPEG SOI 0；卡介质写通路独立验证通过（CMD24 → `0x7C300840=0x10000`，512 B 逐字节读回一致）。快门 FPC ISR `0x2C26DA`/发布点 `0x2C2528` 全零，说明"键位到 Q274"与"快门硬件事件进 ISR"是两件事。④ **APU0 新停点**：`2F46` 的两个候选都能越过，但都停在 `CC26 01C7`（现有 `CC26` 只登记 `8002`）。

**A2/A3 的决定性负结果（2026-12-04，不要再重跑 DELETE 路线）：** 零注入零售冷启动里，时区弹窗未锁窗口与模式 1108 **从不重叠** —— 掩码 bit4 在 5.3–5.5 s 置起、首个 `0x001E` 在 9.2–9.8 s，而 1108 要到 18.0–18.8 s 才写入（5 组测量：早轮 5.501065–9.816670 / 18.810388 s；`committed-icount` 2.742069–9.171213 / 18.553303 s）。因此 DELETE 永远在"时区/重启对话框 + 非 1108"时期按下：`556834 → 4BD72C(4) → 40C336(r1=0x10)` 清除分支 0 次，`4BBADE: CMP r0,#1` 实测 r0=2，`400D5E`/`40A4D4` 均 0 次。**结论：主菜单入口与快门落卡都必须先解掉 APU ready（`CC26 01C7` 之后的链）与三路零值，再谈 UI 分派；DELETE 复验收据在 `build/e2e-logs/mc892-menu-delete-20261204/`。**

**流程教训（2026-12-04，两次踩到，已定为硬规则）：** 任务工作树的 `.evidence/` 在**关闭任务时被清理** —— `accept`（含 `mergeStrategy: skip`）保留工作树，`cancel` 立即删除。已发生两次证据丢失：① APU0 `2F46` 最早那轮（`923693fa`）的 `verification.json` 与逐步 `apu.log`；② USB 原生枚举（`ceb41bfe`）的 `receipt.md` / `summary.json` / `replay.sh` / `SHA256SUMS` 与 25 个 case 的 `events.jsonl`。①已用后继任务的等价控制收据补齐到 `build/e2e-logs/mc892-apu0-2f46/`；②的原始收据**不可恢复**，其数字只能按「转述」引用，不能当可复跑证据。**硬规则：凡打算写进仓内文档或作为验收依据的收据，必须在调用 `cancel`/`accept` 之前复制到仓外 `build/e2e-logs/<name>/`；部分交付优先用 `accept` + `mergeStrategy: skip`，不要用 `cancel`。**

**门禁基线：** 主树 `c51d292`，44 套 **920/920**，失败/错误/跳过均为 0，`links` 69 篇 886 条，`hygiene` PASS；收据 `build/e2e-logs/mc892-r2-gate.*/gate.json` 与 `mc892-r2-b3-gate.*/gate.json`（仓外）。机身实测仍为 `NOT_RUN`（`HARDWARE_VERIFIED = 0`）。

## 上一轮交接（2026-12-04 第二轮：镜像变异与 APU0 正向消费）

本轮在 `cb388f5` 上做了三件事，全部有实跑证据：

1. **冷启动只做局部 CRC 自检，不验签。** CRC32 包装例程（部件 `0x457938` = VA `0x587938`）在零售冷启动中被调用 3 次，分别扫描 1,024、1,024、131,068 B；把它的入口换成 `udf #0xFE`（V6）直接打断启动，S1/S2 过后停在 S3/S4（61.7 s）。反过来，改坏 `ecdsa-p256` 算法名（V1）、改坏升级公钥坐标（V2）、把验签调用点（部件 `0x3316A2` = VA `0x4616A2`）换成 `udf`（V7），三组都照常 15 s 跑完 S1–S4。**这三段 CRC 是"装载器 RAM 副本是否与介质一致"的记录，不是完整性门：覆盖区内 8 个注入点实测全部走完 S1–S4，覆盖区外 5 个点同样全过；会拦启动的只有把例程本身改坏。** 正文其余 14.8 MB 与整个签名体系在启动路径上没人看；改过的镜像能开机。矩阵、分支与收据见 [启动自检覆盖测绘](docs/re-mc892-boot-selfcheck-coverage.md)。 注：本页第一版曾把 `VA` 当部件偏移，V3/V4/V5 三组是误测，结论已按 V6/V7 更正。
2. **APU0 正向命令环可被原厂消费者取走。** 诊断轮中原厂 APU0 在 `131A` 提交，正向计数 `17/0/0 → 17/1/0`，节拍跑完 `64/1/0`，四个半字与 ARM 实发一致。ready 半字的写入指令钉死为 `366A 1200`（R16 低半字 → `M[R0]`，R0=`2FE4`），四组延迟槽替代证明写址与取值链。自然路径的卡点已确认在仿真器：`3140 CE26` 停核与 `3668 D5C6` 第一延迟槽。
3. **原生首场的缺口在板模，不在固件。** 固件侧 GIC 路由（loader3 `+0x11EA`）、边沿触发（`+0x11D4`）、使能（`223DC2/223DC8`）与驱动写序列（`7B193448=1`、`7B197020=01050107`）全部实跑到；`0x7B19xxxx` 没有设备接收，写落进 loader2 RAM。外部注入 192/193 时整条链路完好。

派单侧：B（首场侦察）、A2（自检绘时）、W2（APU0 正向消费）、W3（DMP 光栅原语）已交付并入主树；**D（板模 VIN 场时序）已合并**——无外部注入下 192/193 各自 406/405 次、Q117 消费 1643、Event 43 405、提交模式 1108、S1–S4 全过，`vin=off` 回 1017/FF0D；冷启动审计新增两条 loader2 stage 2 记录，`cold_trace_rows` 基线按“只在末尾追加 + `previous_capture` 按当时行数切片”换代；E（APU0 自然路径）已实现 `CE26` 的 32 位地址加法、3140→3142 推进，仍停在 `3154 C0A6 70A0`，正向 63/0/0、ready 未锁存。在飞任务、派单台账、合并流程与风险见 [派单交接](docs/re-mc892-dispatch-handoff-20261204.md)；两组实测见 [变体镜像夹具](docs/re-mc892-variant-image-fixture.md) 与 [APU0 正向消费](docs/re-mc892-apu-forward-consume.md)。本轮改动尚未提交 Git，但已按合并前标准跑完整门禁：**44 套 918/918，0 失败、错误或跳过**，`links` 65 篇 865 条全通，`hygiene` PASS，收据 `build/e2e-logs/mc892-vin-merged-gate.8y2AZX/gate.json`。DMP 原语代码已并入并按新源码重编 QEMU（`build/mc892-stock-combined`），`qemu.test_osd_sd_input` 43/43。**注意：新增 `.py`/`.md` 会改变 `registry/mc892_mmio_catalog.json` 与 `registry/mc892_unmodeled_top15.json`，合并后必须用 `research/probes/s1_re_index.py build-catalog` 与 `research/probes/s1_mmio_classify.py` 重生成，否则 `test_re_index`/`test_re_mmio_classify` 会失败。**机身实测仍为 `NOT_RUN`（`HARDWARE_VERIFIED = 0`），原厂主菜单仍为 `NOT_VERIFIED`。

### 会话收尾状态（2026-12-04 03:20）

本次会话在此收尾，全部派单已停止。

- **已合并并提交**：提交 `a408e61`（VIN 场时序、DMP 光栅原语、变体镜像夹具、六篇文档）。全仓 **44 套 918/918**、链接 65 篇 865 条、卫生检查全过，收据 `build/e2e-logs/mc892-vin-merged-gate.8y2AZX/gate.json`。工作树干净。
- **已交付未合并**：无。
- **被中止的任务**：M（自然场推进主菜单，`3e4cc2da`）与 E2（APU0 越过 3154，`199803d4`），各自 worktree 分支停在 `a408e61`、无未提交改动，可直接重派。详见 [派单交接](docs/re-mc892-dispatch-handoff-20261204.md) 第六节。
- **仓库外遗留**：`build/e2e-logs/mc892-variant-manual-20261204-022022/`（八组变体实测收据）、`mc892-vin-natural.*`（自然场首测）、`mc892-vin-merged-gate.8y2AZX/`（当前门禁）。
- **工作树**：已完成的单仍保留 `codex-relay/1c18e05c`、`d3931185`、`4078f9f0`、`4c744a66` 四棵树，其 `build/e2e-logs/` 里有多份被文档直接引用的收据（尤其 D 的 `mc892-vin-field-20261204`）。清理时要先把需要的收据拷到 `build/e2e-logs/`，再用 `git worktree remove --force` 删树、`git branch -D` 删分支。

下次接手第一件事：确认 `git log -1` 是 `a408e61`，跑一遍 `research/probes/s1_verify_repo.py --all` 对齐 918/918，然后按派单交接第六节重派 M 与 E2。

## 首轮交接（2026-12-04）

最新代码验收基线为 `aa99bfeddbcf2e570a612f16d25be4d93c38cd12`。同一 QEMU 8.2.2 二进制跑过 43 套 **912/912** 项回归，失败、错误、跳过均为 0。同一零售冷启动进程在 **15.532 s** 内通过 S1–S4，两处活体快照各读取 **294/294** 个 ThreadX TCB。原厂主菜单和按键翻页为 `NOT_VERIFIED`，机身测试为 `NOT_RUN`。 [构建与验收](docs/re-mc892-reproduce.md) · [全部文档与功能矩阵](docs/README.md)

### 接手时定位的输入和证据

| 项目 | 位置与版本 |
| --- | --- |
| Git 与协作 | 主仓 `/home/user/github-project/lumix/s1/lumix-s1` 的 `main`。在交接版本上用独立工作树分开设备与文档任务。各路报告 Git 基线、构建摘要、刺激、原始日志和结论。子代理用 Sol，按任务复杂度选择推理强度。分析流程见 [AGENTS.md](AGENTS.md)。 |
| 固件与 NAND | 主仓忽略的 `firmware/S1___V24.zip`，内含 MC892 V2.40。外部密钥按本机文件路径传给分析工具。零售 NAND 夹具在 `/home/user/github-project/lumix/s1/build/e2e-logs/nand.img`，SHA-256 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。 [输入与签名](docs/baseline.md) |
| 板模、通用夹具与依赖 | 板模使用 `/home/user/github-project/lumix/s1/build/mc892-stock-combined/obj/qemu-system-arm`，SHA-256 `c35bd1114d6fc22ab632c103fd767d09048979b2341e2d35016adb8b1b5b0232`。通用 ARM 夹具使用另外的 11.1.3；后者路径和构建源见 [复跑手册](docs/re-mc892-reproduce.md)。 |
| 最新整仓与冷启动 | 仓外 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-stream-irq/` 下的 `gate-aa99bfe.json`、`mirror-cold/summary.json` 与 `mirror-cold/runtime_state.json`。S1 证实资源读取，S2 证实 CPU3 交接，S3 证实两份只读根挂载，S4 证实 ICC/ICSM 双向通信。 |
| 原厂 BIS 首包 | 同目录的 `verified-reply-mirror.json` 索引三组同二进制对照。诊断中 H8 实发 16 字；标志 0 时 APU0 反向发布，追加外部图像节拍后 ARM 原样消费，停 `3140`。标志 1 时停 `17A5`。三轮正向消费计数和就绪半字均为 0。 [收据、操作码与复跑](docs/re-mc892-peer-handoff.md) |
| 图像与键扫 | `mc892-key-types-root/verified.json` 记录外部 192/193 节拍下的实体键位、时区左右导航和时钟提交。 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-menu-992/verified.json` 记录 MENU/SET 到 992、后回 1108 的诊断，末态是 `0x001E` 重启提示。 [电源和菜单](docs/re-mc892-battery-unlock-menu.md) · [模式分派](docs/re-mc892-mode-and-apu-dispatch.md) |
| Relay | P7-A2 原任务 `b11be13b-9b29-48d1-bb37-59933d9da6d0` 的数据库状态为 `done`，电源/电池模型已进 `main`。主菜单工程验收以同次原厂运行的屏幕、键扫和模式记录为准。 [Phase 7 验收](docs/re-mc892-phase7-signoff.md) |

### 私有实验与剩余工作

| 路线 | 已保留的材料 | 下一轮验收点 |
| --- | --- | --- |
| 标志 0 的 APU0 拷贝 | 独立 `mc892-isa` 工作树提交 `68485f2`。隔离回放读写三路样本，停在 `3154 C0A6 70A0`。 | 保持边界和延迟槽的真实语义，复跑整机首包和 C/Python 对照。 |
| 标志 1 的 APU0 运算 | 零样本实验的 `17B0` 实写与 `17C0 C488 E00E` 停点，以及 `ED4B` 的系数候选。 | 用可区分宽度、符号和副作用的输入取证，再判断支持的位型。 |
| SSP2 与 H8 下一包 | `0x23` 隔离桥和 SSP2 TX16 私有补丁。迁移修订复跑旧队列顺序、回绕、复位及 H8 校验，61/61。 | 验证实际握手线、时钟、排队容量。由原厂正向消费、发送组包到下游 H8、再回 ARM 需要同一轮证据。 |
| 原生第一场 | 已找到原厂图像窗口、正常电池下的请求及 GIC 192/193 使能。无注入的配对轮均未收首场中断。 | 识别启动寄存器写入者及第一场来源，确认真实中断顺序和模式提交。 |
| 其余外围 | USB、无线、JPEG、DMP、SD 与运行时插件各有独立验收。 | 原生 USB/无线联机、JPEG 原厂回放、设备时序及机身录像等按功能矩阵分别复验。 |

私有停点、迁移补丁、依赖和可复跑命令见 [专项交接](docs/re-mc892-peer-handoff.md)。主线的默认冷启动和外部刺激对照各用新输出目录。延续主菜单目标时，在同轮证明原厂 `4C5650` 从 `0x7B005FC8` 读到就绪值、原生图像到达、按实体键位进入主菜单并翻页。留存输入与 IRQ 记录、原厂状态转换、前后画面和 NAND 前后摘要。

## 历史交接（2026-12-02）

> **2026-12-02 T4-C 终验通过。** Phase 4/5 代码交付已合入 `main`，验收基线为 `bc6ab98`。独立 worktree 仓外净重建 QEMU 8.2.2 `-M mc892`，**22 套共 591/591 项通过，0 失败、0 跳过**。零售零 shim 在同一 PID `916349` 完成 S1–S4，四阶段均为 `QEMU_VERIFIED`。项目已解包校验并建档 [53/53 个官方固件分区](docs/re-mc892-assets-fpga.md#全部-53-个官方分区)。真机实测为 `NOT_RUN`，`HARDWARE_VERIFIED = 0`。

---

## 1. 工作区、约束与安全红线

| 项目 | 约定与现状 |
|---|---|
| 主 Git 仓库 | `/home/user/github-project/lumix/s1/lumix-s1`（`main`，只在此仓提交；**不要**对上级 `s1/` 或 `lumix/` 初始化 Git） |
| 外部只读固件 | `firmware/S1___V24.zip`（88,129,170 B，`.gitignore` `/firmware/` 已忽略，Git 索引零追踪）；内部 `S1___V24.bin`（90,226,176 B，`MC892` V2.4.0） |
| 外部密钥路径 | `/home/user/github-project/lumix/S1/S1-key.txt`（16 B / 32 hex，用于 5 轮 AES-128-CBC 分段解密）。**严禁写入磁盘、打印输出、传命令行参数、提交到 Git 或保存在任意日志中**；所有工具均通过 `inspect_container.py` 在内存解密 |
| 对照参考仓 | `/home/user/github-project/lumix/s1/Luminol`（DC-S5 `MC801` V2.90，只读参考，保持 `626d3726`，绝不改动） |
| 宿主机环境 | Arch Linux x86-64，Python `.venv`（`/home/user/github-project/lumix/s1/.venv/bin/python` 3.14.10 + NumPy 2.5.5 + Pillow 13.0.0），Node.js，FFmpeg/ffprobe n9.1，Info-ZIP 6.00，7z，GNU `arm-none-eabi-*`（Binutils 2.47.20260726），`llvm-objdump`，`dtc`，QEMU `11.1.3`（`/home/user/github-project/lumix/s1/tools/qemu/usr/bin/qemu-system-arm`），自编译 QEMU `8.2.2` `-M mc892`（`/home/user/github-project/lumix/s1/build/mc892-qemu/obj/qemu-system-arm` + TCG 审计插件 `mc892-audit.so`） |
| 事实与合规边界 | 1. 当前无 DC-S1 实机，**所有真机/录机/物理介质/实拍实测均为 `NOT_RUN`（`HARDWARE_VERIFIED = 0`）**。
2. **必须做**固件逆向、架构测绘、离线校验、QEMU 仿真与相关桌面工具开发；**可生成**运行时插件，不改变原固件

---

## 2. 仓库全量工具与文档清单

### 2.1 通用离线/仿真工具链（Phase 1 + Stage 2a）

| 工具 / 测试 / 文档 | 核心能力与证据口径 |
|---|---|
| [inspect_firmware.py](inspect_firmware.py) · [dc-s1-v24.json](evidence/dc-s1-v24.json) | 校验原厂 `S1___V24.zip` 与内部 BIN 尺寸/SHA-256；修复损坏 ZIP 成员漏报 |
| [inspect_container.py](inspect_container.py) · [test_container.py](test_container.py) · [firmware-container.md](docs/firmware-container.md) | 解析 `MC892` 双 `UPD\0` 与 53 项分区表；经私有 Node.js 管道运行 5 轮 AES-128-CBC 验通 `46/46` 加密段 + `7/7` 明文段（53/53 `OFFLINE_VERIFIED`） |
| [inspect_vlt.py](inspect_vlt.py) · [baseline.md](docs/baseline.md) | 批量校验 35 份 VariCam VLT、短名检查、三线性查点、色卡 PPM 与 CUBE 导出（FFmpeg 独立读回验证） |
| [shooting_modes.py](shooting_modes.py) · [inspect_media.py](inspect_media.py) · [video-modes.md](docs/video-modes.md) · [test_mode_media.py](test_mode_media.py) | 35 个公开拍摄模式族按地区/版本/SFU2/帧率筛选；与 ffprobe 联动校验封装、帧率有理数、BT.709、PCM 与时间码（`SIMULATED`） |
| [image_analysis.py](image_analysis.py) · [flash_sim.py](flash_sim.py) · [test_offline.py](test_offline.py) · [test_workflows.py](test_workflows.py) | 公开 DC-S1 JPEG 波形/直方图/斑马/假色、合成阶梯卡动态范围（8 EV @ SNR≥2，7 EV @ SNR≥4）、手动直闪模拟与通用 ARM `virt-11.1`（`qemu/smoke.py`） |
| [audio_sync.py](audio_sync.py) · [capture_budget.py](capture_budget.py) · [test_audio_budget.py](test_audio_budget.py) | 双声道脉冲延迟/削波测量与连拍缓存/6K 录像容量续航估算（`SIMULATED`） |
| [calib_analysis.py](calib_analysis.py) · [test_calib_analysis.py](test_calib_analysis.py) | 合成图测果冻读出、ROI 对焦曲线、1.5× 水平去挤压与定时曝光序列校验（`SIMULATED`） |
| [tether_sim.py](tether_sim.py) · [test_tether_sim.py](test_tether_sim.py) | USB 联机连接/取景/保卡或传 PC/断线重连 8 状态有限状态机（`SIMULATED`） |

### 2.2 五路 Astra Max 并行逆向交付（Phase 2，`e1952ac`..`a641ee9`）

| 轨道 | 提交号 | 工具 / 注册表 / 测试 | 文档 |
|---|---|---|---|
| **A · 升级器/验签与防砖** | `b3fd52b` | [research/probes/s1_updater_map.py](research/probes/s1_updater_map.py) · [research/probes/test_re_updater_map.py](research/probes/test_re_updater_map.py) | [re-mc892-updater-safety.md](docs/re-mc892-updater-safety.md) |
| **B · 视频表/SFU2/时限** | `a641ee9` | [research/probes/s1_video_tables.py](research/probes/s1_video_tables.py) · [research/probes/test_re_video_tables.py](research/probes/test_re_video_tables.py) | [re-mc892-video-sfu2.md](docs/re-mc892-video-sfu2.md) |
| **C · 启动链与 QEMU HLE** | `e1952ac` | [qemu/s1_hle_runner.py](qemu/s1_hle_runner.py) · [research/probes/test_re_qemu_boot.py](research/probes/test_re_qemu_boot.py) | [re-mc892-qemu-boot.md](docs/re-mc892-qemu-boot.md) |
| **D · 双系统 IPC 与 USB/PTP** | `24b7f68` | [research/probes/s1_rootfs_inspector.py](research/probes/s1_rootfs_inspector.py) · [research/probes/test_re_linux_ipc_usb.py](research/probes/test_re_linux_ipc_usb.py) | [re-mc892-linux-ipc-usb.md](docs/re-mc892-linux-ipc-usb.md) |
| **E · ABI/LUT/校准/协处理器** | `7cea333` | [registry/mc892_v24.json](registry/mc892_v24.json) · [research/probes/s1_abi_probe.py](research/probes/s1_abi_probe.py) · [research/probes/test_re_abi_coproc.py](research/probes/test_re_abi_coproc.py) | [re-mc892-abi-coproc.md](docs/re-mc892-abi-coproc.md) |

### 2.3 六路 Astra Max 深度逆向与 QEMU 板级建模交付（Phase 3，`e391ffe`..`850baa5`）

| 轨道 | 提交号 | 工具 / 板级代码 / 注册表 / 测试 | 文档 |
|---|---|---|---|
| **Track 1 · SoC/Boot/Linux 与 QEMU `-M mc892`** | `850baa5` | [research/probes/s1_soc_re.py](research/probes/s1_soc_re.py) · [qemu/mc892_board.c](qemu/mc892_board.c) · [qemu/mk_mc892_flash.py](qemu/mk_mc892_flash.py) · [qemu/build_qemu_mc892.sh](qemu/build_qemu_mc892.sh) · [registry/mc892_hw_map.json](registry/mc892_hw_map.json) · [research/probes/test_re_soc_qemu.py](research/probes/test_re_soc_qemu.py) | [re-mc892-soc-qemu-bringup.md](docs/re-mc892-soc-qemu-bringup.md) |
| **Track 2 · 运行期 MMU/ThreadX SMP/核心 ABI** | `715dd6b` | [research/probes/s1_rtos_probe.py](research/probes/s1_rtos_probe.py) · [registry/mc892_rtos_abi.json](registry/mc892_rtos_abi.json) · [research/probes/test_re_rtos_abi.py](research/probes/test_re_rtos_abi.py) | [re-mc892-rtos-abi.md](docs/re-mc892-rtos-abi.md) |
| **Track 3 · 信任根/升级链与 SFU2 算法** | `ed5a4a7` | [research/probes/s1_trust_sfu2_probe.py](research/probes/s1_trust_sfu2_probe.py) · [research/probes/test_re_trust_sfu2.py](research/probes/test_re_trust_sfu2.py) | [re-mc892-trust-sfu2.md](docs/re-mc892-trust-sfu2.md) |
| **Track 4 · EEPROM 非线性校验与校准布局** | `e391ffe` | [research/probes/s1_eep_probe.py](research/probes/s1_eep_probe.py) · [research/probes/test_re_eep_checksum.py](research/probes/test_re_eep_checksum.py) | [re-mc892-eeprom-cal.md](docs/re-mc892-eeprom-cal.md) |
| **Track 5 · `0x7B`/APU0/IPU/STM32L0 协处理器** | `38986fd` | [research/probes/s1_coproc_re.py](research/probes/s1_coproc_re.py) · [research/probes/test_re_coproc_isa.py](research/probes/test_re_coproc_isa.py) | [re-mc892-coproc-isa.md](docs/re-mc892-coproc-isa.md) |
| **Track 6 · 资源/FPGA/休眠段与 53/53 全分区解读** | `79e0920` | [research/probes/s1_assets_fpga_probe.py](research/probes/s1_assets_fpga_probe.py) · [research/probes/test_re_assets_fpga.py](research/probes/test_re_assets_fpga.py) | [re-mc892-assets-fpga.md](docs/re-mc892-assets-fpga.md) |

---

## 3. MC892 V2.40 核心逆向实证速查

1. **内存、MMU 与冷启动链（`DISASM_VERIFIED` + `QEMU_VERIFIED`）**
   - `program` 链接基址 **`0x00130000`**（有别于 S5 `0x06280000`）：`loader3` 构建 4 张 16 KiB 恒等 L1 页表（`0x120000/124000/128000/12C000`，`0x000..0x160` 标 `0x15C06`，`0x700..0x7FF` 标 `0x02002`，其余 `0x11C02`），切 `TTBR0` 后核 0–2 跳至 **`program +4`（`0x00130004`）**，`program +0x78` 所指 **`0x006D2CD0`** 位于静态 IRQ 路径。
   - `loader2` 写入启动窗口值 **`0x116`**（有别于 S5 `pvc03v.c` 仅认 `0x102`/`0x104`），访问 `0x7C015210` 与 `0x7F038000`。
   - `program +0xB4D948` 索引 `postboot1..5` 的 `LOAD` 头及拷贝/清零区间（例：`postboot1` 在 `0x00F50000`，`postboot3` 在 `0x013F0000`）；`dram_sleep` 由 `0x384AE4` 加载至 `0x70028000`（栈 `0x7002A3F0`）。
   - **QEMU `11.1.3`（`-M none -cpu cortex-a7`）实跑 3 项原厂切片全部逐字节核对通过**：`loader3` L1 建表（16,384 字）、`program` CRC32（`0x587938` 计算完整 90,225,664 B 载荷得 `48830b6a`）、`zImage` 自解压（输出完整 5,187,520 B Linux `3.18.18` 内核）。
2. **容器头、密码原语与外部 MCU**
   - 两份 `UPD\0` 控制字 `[0x20, 0x24)` 均为 `0x00010004`；外层 IEEE CRC32（`[4578EC, 457918)`）、SHA-256（`[4E4DFA, 4E4EC4)`）、正/逆 AES S-box 查表与 `ecdsa-p256\0` 唯一字串已在 `program` 定位，DER OID 与 `[0x220, 0x260)` 64 B 字段常见摘要/仿射坐标测试均阴性。
   - 外部 `usbcharge` 为 **STM32L0**（`stm32l0xx_hal_msp.c`、`USB HID 1.11`），链接基址 `0x08000C00`（`SP=0x20004690`、`Reset=0x08011631`），声明载荷 `68,983 B` 后全为 `0xFF`。
   - `program` 末尾连续 `0xFF` 为 `[0xCC6000, 0xE20000)`（1,417,216 B），`postboot3` 为 `[0x7C1984, 0x7E0000)`（124,540 B）。
3. **视频规格体系、隐藏 400M ALL-I、时长限制与 SFU2 路径**
   - 还原 4 张菜单模板（57 个去重 QID）→ **217 个 UI 属性行** → **222 槽分发表** → **216 条 60 B 格式记录** → **284 条 116 B 编码配置**；Open Gate `0xCF` 经格式 `673`、选择号 `4179` 对应 `5952×3968`、`24000/1001 fps`、`200 Mb/s` HEVC。
   - **重要新发现**：固件保留 **18 个未进常规菜单模板和远程 XML 的 `400 Mb/s` H.264 4:2:2 ALL-Intra QID**（覆盖 `3840×2160`、`4096×2160`、`3328×2496`，可录性 `NOT_RUN`）；`postboot3 +0x9972` 锁定 **600 秒**、**900 秒**（6K/5.9K/5.4K）与 **1799 秒（29:59）**（高速 50/60p）分支；`program +0xBAD4D0` 列出 HDMI RAW 栅格 `5888×3312`、`4128×2176`、`3536×2656`。
   - **SFU2 激活文件与 `AVIO_ReadLUTFile`**：卡路径使用 8.3 文件名 `\PRIVATE\PANA_GRP\PAVC\LUMIX\ACTV\SERIAL.LST`（写出 66 B）与 `ACTIVE.LST`（请求读 128 B），`eep_act_a/b` 在包内一致且 `+0x1FE = 0x1234`。**`program +0x43C58E` 的 `AVIO_ReadLUTFile` 解析器仅接受 `9³` 和 `17³` 输入，在 `17³` 时跳过奇数坐标（只采样 729 个偶坐标点，等效 `9³`）并把 RGB 截断到上限 `4,032`**。
4. **Linux `rootfs1/2`、核间 IPC 与 USB/PTP 协议**
   - 纯 Python SquashFS 4.0 LZO1X（并经 `liblzo2` 复核）读通 `566 + 451` 个 inode、全部 `572/572` 个普通文件；审计 443 个 ELF 确认 `/dev/icc0`（`libicc.so` 公共控制）、`nwa → /dev/icc1` + `/dev/icsm`、`usbd → /dev/icc2`，其余守护进程经 `/tmp/unix_sockstream_*` 协同。
   - `09_postboot5` ↔ `usbd` 跨系统绑定：模式 `4` → `04da:2370` → `/tmp/mnt`（FunctionFS `ff/a0/b0` `MNT`）；模式 `3` → `04da:2382`/`2374` → `/tmp/ptp`（`06/01/01` Still Imaging `PTP`）。定位 `postboot5 +0x76c76` `GetDeviceInfo` 三表条件与全部 7 个扩展操作码（`9102..9104`、`9801..9805`，含 `9104` 12 B 头 + 32 B 初始载荷），`ptpip` 监听 TCP `15740` 并发送 8 B Pong `08 00 00 00 0e 00 00 00`。
5. **图形 ABI、EEPROM、21 段协处理器与全 53 部件闭环**
   - `mc892_v24.json` 收录 **43/43 个 `EGL`/`OpenVG` 接口**的 Thumb 入口、`uiTSK/uiALM/uiCYC/uiMPL` 初始化与 74 个定点锚点；Track 2 补充 `loader3` 4 张 4,096 项恒等表、`program+0x25740C`/`+0xBE8358` 三列地址域转换表（含 `0xDEAD` 哨兵、`LOAD` 使用的域 2→3 原值保留路径）、6 行 scatter 初始化（`.data [0x026B0000,0x026F0F3C)`、`.bss [0x026F0F3C,0x02E7FD04)`）、连续 `00`/`FF` 区间与 ARM `c7` 缓存编码普查、`ThreadX SMP/Cortex-A7/RVDS Version G5.6.1.5.1`（324 B TCB、`0x02A48400`、`0x02A5FBE4`）全部 **294 个编号任务 / 245 应用入口 / 38 种栈尺寸**（含 `uiTSK001` `program+0x0F464A`、18,944 B 栈）、FAT32 (`0xA402`)/exFAT (`0xA403`)/`VclJpuControlEnc` (`0x7C157034`)/27 音表、`osdover` (`+0x32200000`) 与 `FreeRTOS V9.0.0`（29 语 `ID 5762/5763` `XLR` 版权串）。
   - **QEMU 8.2.2 `-M mc892` 与硬件建模**：[mc892_board.c](qemu/mc892_board.c) + [mk_mc892_flash.py](qemu/mk_mc892_flash.py) 建模 NAND (`0x70021000`、512 B+8 B OOB 布局、`0xC9/0xBB/0x59/0xDD` 标记)、3 路 PL330 DMA (`0x7f000000..`)、DDR PHY (`0x7c3c0000`)、`0x7c148000` (`0x102`/`0x116`)、4×0x8000 步长 GIC、26 路 SP804、PL011、PL022、GPIO 断电拨杆、PCIe ELB 等；在**零 shim 原厂镜像**下实跑完成 `loader1→loader2→loader3→program` 冷启动（28,928 笔 DMA 提交后 RAM 中 14,811,136 B `program` SHA-256 逐字节吻合，6,210 条动态轨迹、`cpu3` 发布 `0xffffffff` 到 `0x80008000`）、`--power-off` 读取 `dram_sleep` 至 `0x70028000` 逐字节一致，并独立验证核 3 预装载 Linux 3.18.18 挂载 SquashFS `rootfs1`；另保留 `cold-read` / `phy-result` 可选测试 shim 与 `0x8006→0xdaec` ID 模型。
   - **信任根与 `DMW-SFU2`（只读破译）**：OpenSSL + Libgcrypt 1.12.4 双重验通 `[0x220, 0x260)` 为小端 ECDSA P-256 `(r, s)` 签名，覆盖 `[0x2A0, 0x15F8)` 4,952 B（53/53 组件 SHA-256 全匹配），签名公钥 `+0xB4E4BA`（记录 `+0xB4E4FC`）；还原 22 条正常升级直接调用边；`SERIAL.LST` (`0x0143` + 64 B AES-128-ECB) 与 `ACTIVE.LST` (SHA-256 + 第二枚公钥 `+0xB4E558` P-256 验签 + AES-128-ECB 64 B 明文校验) 已对齐至指令级。
   - **EEPROM 非线性校验破译**：`eep_ow_a/b` 页尾 2 B 实为 `program +0x489E3A` 遍历 `+0xB08440`（792 B）的 **198 项固定半字标记** + 25 个 LUT 颜色高半字 + 33 个空页（256/256 全闭合），QEMU 11.1.3 Cortex-A7 实跑通过 OW/ACT 校验与 A/B 选择；LCD/EVF PL022 序列与 `eep_fix +0x18018` Phase C 保活掩码均已还原。
   - **协处理器、微码、STM32L0 与全资源/FPGA 部件**：`apu0_code_i` 64-bit 块内四半字逆序 `LE16(data, 2*(i^3))` 取得 `3,055/3,075` 致密同构对齐并排除 5 套标准 ISA 直接跳转，主机驱动通过 `0x7C14071C`/`778`/`77C` 与 `0x7B000400/404/408` 交互；14/14 协处理器源满足 `src - p14 == 0x3EDC0000`（其中 `0x43A80000` 由 `+28D804` 传入 `USBCHARGE` 载荷路径，另被 `+25752E` 用于 `LEICA-LENS-FILE-SOF:` 目录区），`hm_d_ddr` 37 个 `XM4`/`CDNN` 类型名自引用收敛至 `0x84568000`；`usbcharge` 完成全 68,983 B GNU Thumb 反汇编、48 向量、1,212 B RAM 解压与 HID 19 B 声明 vs 2 B `05 01` 实返分析；Track 6 完整解读 `18_music`（4 首 16 kHz U8 PCM）、`19_osdover`（7 组 FDL 54,109 字形与 29×12,358 UTF-16LE 表）、`20_osddata`（8,985 UI 对象、RLE/OpenVG/852 渐变）、`23_koutei_kao` (`DYC0` 320×240)、`36_lns_fpga`（Lattice `LCMXO2-4000ZE` 623 帧 124,600 B 与 3 CRC）、`10_dram_sleep`（83 入口 1,269 指令与 `loader2` `0x70029cf4` 标志）及其余 9 个存储/空桩/持久库分区（含 `wifi_info` IEEE CRC32、`CAMSET`/`FILEINFO.TBL`）。

---

## 4. Phase 4/5 合入里程碑与 T4-C 证据

| 节点 | 已验收的交付 |
|---|---|
| `T2-A` / `T2-B3` / `T2-C1` / `T2-C2` | APU0 零桩执行、S4 严格校验、协处理器/FPGA/EEPROM/STM32 离线解析和 Python/C 位级差分。 |
| `T3-A` / `T3-B` | 单进程零售 S1–S4 首次贯通。两轮双停点各采集 294/294 个 TCB、四核 MMU 与 `postboot1..5`，最低剩余栈从交接时 656 B 到末态 608 B（任务 `022`）。[活体快照](docs/re-mc892-rtos-abi.md) |
| `T4-B` | 只读 SDK、83 个 ABI 入口及 HUD/LUT/PTP/视频四类插件，终验 47/47。 [SDK 指南](docs/mc892-sdk-guide.md) |
| `T4-A1a/b/c` | DMP/LCD、SD/SDMA、按键接入板模。零售探测中 `INTID 232+233 → gfx_refresh → 1024×682` 自动抓取 RAW，非零像素 0/698,368。留档 5 组 10 路、34,024 对 DMP 命令。 [显示、SD 与按键实证](docs/re-mc892-osd-sd-input.md) |
| `T4-A2/A2b` | 零售零 shim 的 PL011 ch2 收到 702 笔 `usbcharge` 请求，与虚拟 STM32 交互。独立 `DIAG_SHIM` 下原厂 `ptpip:15740` 监听，两路 TCP 流连通，会话停在 `InitCommandAck` 前，Pong 尚未取得。 [串口和 PTP/IP 实证](docs/re-mc892-usbcharge-ptp-sim.md) |
| `T5-C1/C2/C3` | 五段微码 XOR7、XM4/CDNN、视频时限/HDMI RAW/FPGA I²C1/镜头目录与 Linux 3.18.18 驱动、ICC/ICSM 全目录均固化。 [提交链与分套计数](docs/re-mc892-project-progress.md) |

---

### 4.1 T4-C 终验收据

净重建根目录为 `/home/user/github-project/lumix/s1/build/mc892-clean-final/`，`build.log` 与 `SHA256SUMS` 位于该目录。终验日志根目录为 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-t4c-final-signoff/`。

| 净重建产物 | SHA-256 |
|---|---|
| `obj/qemu-system-arm` | `ced37a7524f3c2778eebdd916328e93b7ab0a8669ea995fe20a0142870f5cafb` |
| `obj/mc892-audit.so` | `b5a92d4736897e9a79eb5c63071c97240acc12c24fbb9201365670ad639fb82c` |

- `retail-s1s4/{summary.json,events.jsonl,runtime_state.json}` 记录 PID `916349`、17.136 s、31 条同进程事件、两处活体快照。S1 资源读取返回成功，S2 由 RTOS 写邮箱及发 SGI 2 并交接 CPU3，S3 挂载 `rootfs1` 与 `rootfs2`，S4 通过双向 ICC/ICSM 与 SGI 14 校验。零售 NAND 前后 SHA-256 均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。
- `regression-suite-counts.json` 汇总顶层 18 套 439/439、QEMU 3 套 105/105、SDK 47/47。两个 MC892 环境变量均指向净重建目录，通用 ARM 夹具继续用既有工具。独立 worktree 通过只读挂载提供旧测试的相对样本路径。
- `incremental-build.log` 和 `compare-builds.log` 记录 `mc892-qemu` 默认增量构建。两构建版本、机器列表、板模源码、生成配置头和审计插件匹配。可执行文件摘要不同，DWARF 含各自构建路径。默认目录的历史 Kconfig 缺少净构建的 `select EXYNOS4` 行，两个已生成设备配置均含 `CONFIG_EXYNOS4=1`。
- `hygiene.json` 记录全部 117 个追踪文件及本次 diff 的密钥扫描 0 命中。固件忽略规则生效，固件和密钥/二进制路径模式的索引查询为空，对照仓 Luminol 在 `626d3726b6c11e99c771e5d3a40b7c74633e6ce0` 且工作树干净。

### 4.2 仍待验证

- 真实菜单像素与 DMP 光栅化为 `NOT_VERIFIED`，扫描像素格式和专有命令语义为 `UNKNOWN`。已捕获的 RAW 两次读回均为全零。
- APU0 握手后的完整 ISA、IPU/XM4 运行期指令、MachXO2 `0x72` 记录字段、CPU3 Linux LPAE 叶映射权限、相机物理按键映射及授权位语义仍有 `UNKNOWN`。
- 真机录像/HDMI RAW、USB、无线、物理串口与实卡/镜头均为 `NOT_RUN`。零 shim 原生 DWC3 或 MT6630 联机与 `DIAG_SHIM` 上的完整 PTP/IP 会话均为 `NOT_VERIFIED`。

## 5. 一键复跑验收命令

在主仓根目录复用已验收净重建产物。每次零售复跑都使用新的仓外输出目录。

```sh
base=/home/user/github-project/lumix/s1
py="$base/.venv/bin/python"
export MC892_QEMU_BUILD="$base/build/mc892-clean-final"
export MC892_BOARD_QEMU="$MC892_QEMU_BUILD/obj/qemu-system-arm"
"$py" -B -m unittest -v \
  test_offline test_workflows test_mode_media test_audio_budget \
  test_calib_analysis test_tether_sim test_container \
  test_re_updater_map test_re_video_tables test_re_qemu_boot \
  test_re_linux_ipc_usb test_re_abi_coproc \
  test_re_soc_qemu test_re_rtos_abi test_re_trust_sfu2 \
  test_re_eep_checksum test_re_coproc_isa test_re_assets_fpga \
  qemu.test_boot_observer qemu.test_osd_sd_input qemu.test_usbcharge_ptp
"$py" -B -m unittest discover -s sdk/tests -v
replay=$(mktemp -d "$base/build/e2e-logs/mc892-t4c-replay.XXXXXX")
"$py" -B qemu/observe_mc892_boot.py --qemu "$MC892_BOARD_QEMU" \
  --nand "$base/build/e2e-logs/nand.img" --seconds 45 \
  --collect-runtime-state --out "$replay/retail-s1s4"
git status --short && git diff --check && git diff --cached --check
git check-ignore -v firmware/S1___V24.zip
git ls-files -- firmware/ '*-key.txt' '*.key' '*.bin'
git -C "$base/Luminol" rev-parse HEAD && git -C "$base/Luminol" status --porcelain
```

---

## 6. Phase 3 并行逆向收尾记录（2026-12-02）

1. 自 `2e25690`（5 路通过 `takeover` 暂存为 `host`）恢复后，已逐一 `resume`、`inspect` 核实证据/无密钥泄漏并合入 `main`：依次完成 Track 5（`38986fd`）、Track 3（`ed5a4a7`）、Track 6（`79e0920`）、Track 2（`715dd6b`）、Track 1（`850baa5`），连同早先合入的 Track 4（`e391ffe`），Phase 3 六路任务**全部闭环验收（6/6 `done`）**。
2. 已使用 [build_qemu_mc892.sh](qemu/build_qemu_mc892.sh) 在仓库外持久化目录 `/home/user/github-project/lumix/s1/build/mc892-qemu` 编译产出 `obj/qemu-system-arm` 与 TCG 插件 `obj/mc892-audit.so`，并在 [research/probes/test_re_soc_qemu.py](research/probes/test_re_soc_qemu.py) 中增加本地构建二进制自动回落，在 `main` 上实跑通过全部 18 模块 **334/334** 测试（0 跳过）。
