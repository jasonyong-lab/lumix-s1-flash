# USBMNT / MNT 通道调查与实时 LUT 进度（步骤 2–20）

本文把 2026-12-04 至 2026-12-05 的 USBMNT（`04DA:2370`）静态调查收拢成一份可续跑的档案，并把结论挂到当前的小目标上。基线：本仓库 `77926d5`（工作区干净）、`../Luminol` `626d372`（只读）。全程只读分析，所有脚本、切片与中间 JSON 只写入 `/tmp/sim_diag/phase1_stepN/`，仓库与 Luminol 零改动（每步都核过 `git status -s` 为空）。

本轮目标本身见 [下一轮 LUT 目标](next-goal-prompt.md#dc-s1-实时-lut-下一轮目标)，本文只负责回答“技术上走到哪一步”。

> **2026-12-05 真机更新**：本文记录步骤 2–20 的早期静态调查。后续步骤 21–39 已在零售 DC-S1 V2.40 真机上完成 `04DA:2370` 入口、`0x9B`/`0x9C`/`0x5C`/`0x3A` 协议、Standard 风格实时监看 LUT 与 100 项库热切及原子卸载闭环（`HARDWARE_VERIFIED`），并纠正了本文 §3.4 中关于 `0x68711c` 与 `0x40283c` 的旧映射结论。最新权威文档与实测收据见 [USB MNT 实时 LUT 真机首测报告](re-mc892-mnt-live-lut-hw.md)。

---
## 0. 必读参考：S5 的 Luminol（只读）

**规矩（与本轮教训同级）：凡是 LUT、USB MNT、常驻载荷、卡上清单相关的工作，动手前必须先读一遍 `../Luminol`。** 固定版本 `626d372`（`fix/lut17-lv-preview` 合并点），只读使用：不改其仓库、不复制其地址。

| Luminol 位置 | 它已经解决了什么 | S1 侧对应动作 |
| --- | --- | --- |
| `tools/bake_s5l.py` | `S5L1` 容器全定义（22,660 B）：头 64 B（`magic=0x314C3553`、version 1、`flags` bit0 `BEEF9_LV` / bit1 `YCBCR17_JPG`、CRC32 over `[0x40,0x5884)`、24 B 标题）；`0x40..0xBBF` = `0xBEEF` 9³ 八分区 6-bit RGB（729 项，供 Live View ISP 3D-LUT）；`0xBC0..0x5883` = 17³ 8-bit Direct-YCbCr（4,913×u32 `Y\|Cb<<8\|Cr<<16`，索引 `cr*289+cb*17+y`，节点 k→`min(k*16,255)`，中性色度 128 正落节点 8）；文件名严格 8.3，放 `A:\LUT\` | 直接复用"预览 9³ + 成片 17³"双表结构。S1 原厂解析器只吃 9³/17³、且 17³ 退化成 729 点，正好与这套双表对齐 |
| `tools/test_lut17_qemu.py` | 端到端像素级验收口径：恒等 17³ 零误差、Cinema TealOrange 与 float64 真值 RMSE（dither 开/关、100%/50% 强度）、与 9³ 6-bit 量化对比、缩略图零开销旁路、CRC32 损坏拒绝、Slot2 回退 `B:\LUT\`、`core_shutdown()` 原子复原 | S1 的 G1/G3 验收直接照抄这套判据：色差量化 + 负例 + 回退 + 复原 |
| `tools/s5_usb_deploy.py` | `04DA:2370` 的 MNT 帧格式（EP OUT `0x01`/IN `0x82`、`[kind,0,0xFF,op]`、`checksum=sum(f[1:-2])&0xFF`、`0x9B`/`0x9C`/`0x5C`）、2 字节对齐 + RMW + 回读校验、`unlock_snapshot.json` / `restore-ram` 纪律 | S1 的 `0x9B`/`0x9C`/`0x5C` 语义相同但承载方式不同（见 §4.3）：**帧格式要重推，写入纪律可照搬** |
| `docs/NEW_CAMERA_DEPLOY_GUIDE.md` | 进入/干净退出服务模式的按键流程，以及"空闲 4–7 分钟自动关机"等现场经验 | S1 的工程模式入口仍 `UNRESOLVED`；Luminol 的流程只能当操作习惯参考，不可当 S1 证据 |
| `docs/VPATCH_OPENGATE_PITFALLS.md` | 补丁门控的已知坑 | 对应本仓库 `firmware/platform_glue/s1_patch_sites.h` 的门控设计 |
| `docs/PLUGIN_LIFECYCLE_GUIDE.md` | 插件 register/deinit 生命周期 | 对应 `sdk/runtime/` 的插件 ABI 与常驻载荷 |
| `loader/s5_devkit_loader.c`、`registry/s5_v29.json` | 常驻 loader 形态与地址登记方式 | 与 S1 的 `0x00E04000` 常驻载荷逐项对照 |

读法：按"**结论 → 判据 → 负例**"三样抄，**不要抄地址**。S1 是 MC892、S5 是 MC801，寄存器与函数地址不可移植。

## 1. 当前小目标

| 编号 | 目标 | 里程碑判据 |
| --- | --- | --- |
| **G1** | **实时 LUT** | 机身监看（屏幕/EVF/HDMI）在保持原厂风格的前提下，实时套用所选 LUT；切换关闭/恒等/变色三组可见差异 |
| **G2** | **实时 LUT 烧录** | 不刷整机固件的前提下，经 USB 把 LUT 表与常驻载荷写入机身 RAM 并即时生效，可断电回滚 |
| **G3** | **不限量 LUT** | 突破原厂自定义 LUT 的数量上限，一套库导入/列出/识别/选择，第 1、5、100 项实测生效 |
| **G4** | **风格中加入 LUT（可切换）** | 在 PhotoStyle（照片风格）列表里出现可切换的 LUT 条目，与原厂风格并列且可回退 |

四项是递进关系：G2 是 G1/G3/G4 的落地手段，G1 是验收口径，G3/G4 是产品形态。

---

## 2. 进度总表

| 目标 | 已证（证据等级） | 未证 | 下一步 |
| --- | --- | --- | --- |
| G1 实时 LUT | 原厂 LUT 解析器 `program+0x43C58E` `AVIO_ReadLUTFile` 只接受 `9³`/`17³`；`17³` 时跳到奇数坐标、等效只采样 729 点；RGB 上限截断到 `4032`（`DISASM_VERIFIED`，见 [ABI/协处理器](re-mc892-abi-coproc.md)） | 监看像素链的注入点；ISP 代理在真机是否可达（`NOT_RUN`） | 先定“LUT 输入/输出色域与电平”，再找取景帧的消费点 |
| G2 实时 LUT 烧录 | 常驻载荷 1952 B 可装入 `0x00E04000`，QEMU 装钩后 `loader_return_code 0`、滚动回滚、60 s 稳态、NAND SHA 不变（`QEMU_VERIFIED`，见 步骤 5 收据 (`../../build`) 与本仓库 `firmware/platform_glue/`） | 真机未发过任何 bulk 帧；模式 4 无法从正常菜单进入（见 §4.4） | 先解 `0x6870a8` 的 `r0=4` 上游，或走 R43 的 `usbcharge` 双开工况 |
| G3 不限量 LUT | 原厂上限 4 个自定义 LUT（V-Log View Assist）；库文件走卡上的 `\PRIVATE\PANA_GRP\PAVC\LUMIX\` 体系（`OFFLINE_VERIFIED`，见 [ABI/协处理器](re-mc892-abi-coproc.md)、[更新器](re-mc892-updater-safety.md)） | 库数量上限的判定点在哪一层（解析器/UI/风格表） | 依赖 G1 的注入点；先做 100 项库的离线转换与边界用例 |
| G4 风格中加入 LUT | PhotoStyle 内部事件 `0x01000070 → 0x1c0739c → 0x1c0758a → 0x1c16806`；`TBH 0x1c1698a` 把本地 ID `0xdb/0xdf` 分派到 `0x1c16e6c`（`DISASM_VERIFIED`，见 [流水线遥测](sim-pipeline-telemetry.md)） | PhotoStyle 枚举表与 UI 字符串未定位；风格切换如何触发重算未证 | 先切 `0x1c16e6c` 与风格枚举表，再谈挂 LUT 条目 |

工程侧已完成的基础设施（都可复用）：`firmware/platform_glue/`（`s1_lut_poc.ld`、`Makefile`、`s1_lut_poc_plugin.c`、`gen_mc892p_installer.py`、`s1_patch_sites.h`）、插件 ABI（头 48 B `MC892PLG`、ABI 1、`MC892_V240`、`RESULT_STRUCT=0x3154524D`、上限 16/16/32 KiB）、`contracts/lut_wire_v1.h`（`LUT_WIRE_MAGIC=0x54554C31`）、`sdk/runtime/qemu_loader.py`（`SCRATCH=0x17FE0000`，双 socket + peer-PID/board 校验）。

---

## 3. 方法与约定

### 2.1 数据源
- RAM 快照：`/tmp/sim_diag/phase0c/ram_windows.json`，6 个 60 秒稳态窗口。`rtos_low` base `0x0`（384 MiB），覆盖 `program [0x130000,0xF50000)`、`postboot1 [0xF50000,0x13D0000)`、`postboot3 [0x13D0000,0x1BF0000)`、`postboot5 [0x1BF0000,0x1CD0000)`。
- 寻址：`addr - base` 即文件偏移；一律 `mmap` + `bytes.find`，不做逐字节 Python 循环。
- 不启 QEMU 也能做：字符串、常量池、xref、函数切片、TBB/TBH 表解码、结构特征扫描。

### 2.2 工具链
- `PY=/home/user/.conda/envs/deeplearning/bin/python3`（3.9）跑分析脚本；`sdk/runtime/*` 需 `.venv` 的 3.14（PEP 604 注解）。
- 反汇编：`arm-none-eabi-objdump -D -b binary -m armv7 -M force-thumb --adjust-vma=0x<addr>`。
- 常量池标注：解析 `@ (0x…)` 后从快照回读 32 位值，写成 `/* =0x… */`。

### 2.3 xref 四件套（缺一必漏）
1. Thumb-16 `B.N`（`E0xx`）、`Bcc.N`（`D0xx`，排除 `DE/DF`）；
2. Thumb-32 `BL` / `B.W`（含 `s/J1/J2/imm10/imm11` 展开与符号扩展）；
3. 4 字节对齐 `PTR32`（覆盖函数指针表）；
4. `ADR`（T16 `A0xx` / T32 `F2AF`），用于字符串与只读表。

### 2.4 TBB/TBH 解码
`tbb [pc, rX]` 的 PC = 指令地址 + 4，表字节在 PC 处，目标 = `PC + 2*byte`。objdump 打印的半字是大端文本，**内存里是小端**：`0x1405` 实际是 `05 14`。曾因此把索引 4/5 读反，步骤 17 已重算并回填勘误。

---

## 4. 关键事实档案

### 3.1 补丁与常驻载荷

| 项 | 值 |
| --- | --- |
| 常驻基址 / span | `0x00E04000` / `0x2C00`（`.bss 0xE04640–0xE06890`，实测 1952 B） |
| 补丁点 1 | `0x0057B1E4`：`F5BD FAAB` → `F086 DF0C` |
| 补丁点 2 | `0x01C66D9A`：`F242 0005` → `F049 F931` |
| veneer 槽 | `0x00E02000` / `0x01CB0000`（16 B 已擦除，RW+X，描述符 `0x00E15C06` / `0x01C15C06`） |
| 常驻布局 | init `+0x54`、ISP 代理 `+0x8E`、PTP 钩 `+0x2EC`、`g_poc_install_rc +0x60C`、`g_state +0x610` |

### 3.2 USB 身份与模式状态机（postboot5）

| 站点 | 含义 |
| --- | --- |
| `0x1c5bcf4` | PTP PID 选择器：`movw r0,#0x2374`；`cmp #3` → `0x2382` |
| `0x1c5a578` | **MNT 身份构造器**：`movw r5,#0x4DA` + `movw r0,#0x2370`（全段唯一） |
| `0x1c59568` | 模式 TBB（9 项）：索引 4 → `0x1c59576` → `0x1c5a310`（MNT）；索引 5 → `0x1c59594` → `0x1c58906` |
| `0x1c59416` | 初始化：把 `9` 写入 `[0x0562AC60+8]`（空闲态） |
| `0x1c59440` | 状态分发（表 `0x1c5944a`）：idx4 → `0x1c5ac26`；idx9 → `0x1c5946c`：`[msg+2]==1` 时 `b.w 0x1c59558(msg[+4])` |
| `0x1c5947e` | 运行期副分发（表 `0x1c5948c`）：idx4 → `0x1c5a852` |
| `0x1c59558` | 模式派发入口，唯一引用 `0x1c59478`；`r5 = ldrh [r0]`（调用方传记录） |

### 3.3 MNT 命令集（S1 自有格式，与 S5 不共用）

| 命令 | 处理者 | 关键点 |
| --- | --- | --- |
| 帧分派 | `0x1c54c26` | `msg+4` 处 u16 码；`subw #0x101`；`cmp #9`；`tbb [pc,r1]`（表 `0x1c54c4a`） |
| 入口包装 | `0x1c54c8a` | 先写 `[0x0562A2CC+2]=3`、`+4=2`；`ldrb [r0,#5]`，`cmp #1` 才进分派 |
| `0x0101..0x0109` | `0x1c54bd0 / 0x1c54b6a / 0x1c54b12 / 0x1c54aa8 / 0x1c549c8 / 0x1c54978 / 0x1c54902 / 0x1c547d2 / 0x1c54782` | 9 个处理者 |
| **`0x9B` 半字读** | **`0x1c53224`** | 地址取 `msg[4..7]`；`[0x0552f43c]` 为 0 时 `ldrh` 并回 2 B，否则回 1 B `0x01` |
| **`0x9C` 半字写** | **`0x1c531f2`** | 地址 `msg[4..7]`、值 `msg[8..9]` → `strh r3,[r2]`；成功后 `b.w 0x1c52378` |
| **`0x5C` 块读** | **`0x1c53036`** | 起止 `msg[4..11]`；长度写 `[0x0552f43c+0x34]=1030`；按 `[r0+12]` 选 2 B/4 B 步长 → `bl 0x1c5225c` |
| `0x75` / `0x38` | `0x1c532ae` / `0x1c537b0` | `0x38` 内有 `movw #0xC00` 边界与 `cmp #16/#17/#0x21/#0x22/#0x60–0x63` |
| 发帧器 | `0x1c522bc`（33 个调用点）、`0x1c5225c`（裸发）、`0x1c522a8`（构头）、`0x1c5228a`（补零） | 长度分类 `cmp #1/#2/#3/#4/#5/#8/#16` |
| 回包 | `0x1c52378`（成功）、`0x1c52390`、`0x1c5239c` | — |

> 与 Luminol 的 S5 协议对照（`04DA:2370`、EP OUT `0x01`/IN `0x82`、帧 `[kind,0,0xFF,op]`、`checksum=sum(f[1:-2])&0xFF`、`0x9B`→`rep[3]=0x36`、`0x9C`→`rep[3]=0x01`、`0x5C` 1 KiB 块读）：S1 全段对 `08 00 FF 9B/9C` 字面量 **0 命中**，结构扫描也未检出 S5 式 opcode 表，因此**不共用帧格式**；但 `0x9B/0x9C/0x5C` 三种语义在 S1 上**都存在**，只是承载方式不同。

### 3.4 program 侧消息与触发链

| 项 | 值 |
| --- | --- |
| 消息 ID | `0x00081043`，唯一常量池 `0x1c4dbd8`，39 处 LDR 引用（8 个宿主函数） |
| 队列句柄 | `0x00C740EC`，3 处引用：`0x1c4de74`（发送器 `0x1c4dd38`）、`0x1c52114`（`0x1c51f72`）、`0x1c5c7ac`（USB 任务循环 `0x1c5c77c`） |
| USB API | `0x1c4d844`（16 B）/ `0x1c4d87c`（60 B `USB_Connect_Ex`）/ `0x1c4d8b6`（`USB_Disconnect`） |
| 跳板 | `0xffad5c` → `0x1c4d87c`；`0xffad58` → `0x1c4d8b6` |
| 连接服务 | `0x523c20`，内部 `tbb`（表 `0x523c4c`）把 `r0` 映射成 `r7 = 0/1/4/2/3/8` |
| 13 个调用点 | `0x2c1df8`(r0=0)、`0x402668/7d6/80a`(7)、`0x40283c`(5)、`0x4d3f60`(1)、`0x4d3f68`(5)、`0x4d3fc8`(5)、`0x5547fa`(动态)、`0x55480c`(5)、`0x554862`(动态)、`0x560ce0`(0)、`0x68711c`(**4**) |
| 激活器 | `0x1c4e466`（MNT 60 B 配置块）、`0x1c4df24`、`0x1c4ed76`、`0x1c4f716`；共同上游 `0x1c4de04 ← 0x1c4dcea ← 0x1c5c77c` |
| 结论 | **13 处调用点无一处传 `r0=2`**；动态两处（`0x5547fa`/`0x554862`）只覆盖 `0/1/5`；唯一硬编码 `4` 是 `0x68711c`（宿主 `0x6870a8`） |

### 3.5 EEPROM 分区（[EEPROM 页尾与布局](re-mc892-eeprom-cal.md)）

| 名称 | 逻辑介质地址 | RAM 镜像基址 | 大小 |
| --- | --- | --- | --- |
| eep_ow_a / eep_ow_b | `0x01FE0000` / `0x02000000` | `0x40DA0000` / `0x40DC0000` | 128 KiB |
| eep_adj / eep_fix | `0x02020000` / `0x02040000` | `0x40DE0000` / `0x40E00000` | 128 KiB |
| eep_act_a / eep_act_b | `0x02060000` / `0x02080000` | `0x40E20000` / `0x40E40000` | 512 B 有效 |

> 未解释差异：`0x1c5391c` 常量池里出现 `0x40C50000` / `0x40C70000`，与上表 `0x40DA0000/0x40DC0000` 不同，待定。

### 3.6 R43 原生枚举条件（[R65 证据](re-mc892-r65-a234-evidence-20261204.md)）

`usb-host-at-power-on=on`，固定 NAND，**仅**切换 `usbcharge-runtime` 与 VIN。双开唯一一轮：ICC2 6 帧、EP0 43 阶段、DWC3 63 事件、`u16[0x026D9EDC]=0x000F`、`0x2E9DDE` 接受 52/52 → **MNT `04da:2370`、接口 `FF/A0/B0`**。`0x2e9d80..0x2e9e80` 切片显示 `0x2e9dde` 判 `[r1]==1` 且 `r2==3` 才写 `[0x026d9e8c+0x50]`；`0x026d9e8c` 常量池 7 处（`0x2d8970 / 0x2d8b7c / 0x2e9eb4 / 0x2eb3b0 / 0x2eb7e8 / 0x2ebabc / 0x3cbf34`）。

---

## 5. 当前判定

| 判据 | 状态 |
| --- | --- |
| 存在任意半字读/写、块读原语 | **是**（`0x9B`/`0x9C`/`0x5C`，`DISASM_VERIFIED`） |
| 与 S5 同源帧格式 | 否（字面量与结构双负结果） |
| 模式 4 = MNT `04da:2370` 静态闭合 | **是**（TBB idx4 → `0x1c5a310` → `0x1c5a730` → `0x1c5a578`） |
| 正常菜单能否进模式 4 | **否**（13 处调用点无 `r0=2`） |
| 触发源 | 已知两个入口：`0x68711c`（`r0=4`）、R43 的 `usbcharge` 双开；**零售固件里谁置 4 未定位** |
| 真机验证 | 全部 `NOT_RUN`，`HARDWARE_VERIFIED = 0` |

---

## 6. 教训

### 6.1 开干之前先查本地文档，再看网络（最重要）

本轮至少四次重复造轮子，答案都在 `docs/` 里：

| 重复做的事 | 文档早有 |
| --- | --- |
| 步骤 8 才去读 S5 帧格式 | [Linux/IPC/USB](re-mc892-linux-ipc-usb.md):230 已写“模式 4 → `+0x69576` → `+0x6a310`” |
| 步骤 18 才查 `0x026D9EDC` / `0x2E9DDE` | [R65 证据](re-mc892-r65-a234-evidence-20261204.md):61 已写全 6 帧/43 阶段/52-52 |
| 步骤 16 才统计 EEPROM 分区 | [EEPROM](re-mc892-eeprom-cal.md):53-58 已列六个分区与 512 B 页尾规则 |
| 追问“工程模式按键组合” | [显示、SD 与输入](re-mc892-osd-sd-input.md):115 已有 `KEY_PLAY=0x40`、`KEY_CENTER=0x20`、`KEY_DISPLAY=0x80` 与键值表 |

**同一条规矩的另一半**：凡是 LUT / USB MNT / 常驻载荷 / 卡上清单，除了本仓库 `docs/`，还必须先读 `../Luminol`（见 §0）。本轮 G2 的写入纪律、G1 的双表结构、G3 的清单与回退，Luminol 都已给出可直接对照的实现。

**规矩**：任何新课题，先 `rg` 一遍 `docs/`（含 `docs/evidence/`、`contracts/`、`registry/`）与 `HANDOVER.md`；命中就标 `LOCAL_DOC` 直接引用，只有文档缺/矛盾时才动静态分析；网络资源只用于确认外部手册（如 ST RM0376、Panasonic OSS 发布页、相机说明书）。

### 6.2 扫描方法

1. **字面量盲区**：用连续 4 字节（如 `08 00 FF 9B`）判接收端协议必然 0 命中——接收端是逐字节 `cmp`/查表。应改用结构特征（字节比较簇、步幅表、TBB 项）。
2. **TBB 字节序**：objdump 半字是大端文本，内存是小端，务必按字节展开。
3. **xref 要四路齐上**，少一路就会得出“零引用”的错误结论（步骤 9 漏 `B.W`，把 `0x1c59558` 判成无引用）。
4. **`Address … is out of bounds.`** 是 objdump 在切片边界的提示，不是错误。
5. **每步重写 `dump_stepNN.py` 是浪费**：20 个脚本 90% 逻辑重复，应固化成一个工具（`xrefs / slice / tbb / pools / strings`）。

### 6.3 流程

6. 平台安全过滤会拦“协议/内存写入”类外部派单，此类任务本地执行更快，不要反复重派。
7. 诚实标 `STATIC_NA` / `UNRESOLVED` 比强行给结论好；步骤 4 的 FAIL 与步骤 8 的“未命中”都保住了可信度。
8. 只读纪律成本极低：20 步下来仓库 `git status` 一直是空的，全部产物在 `/tmp` 按步号可回查。

---

## 7. 产物清单（均在 `/tmp/sim_diag/`）

```
phase0c/ram_windows.json        6 个稳态 RAM 窗口（全部分析的数据源）
phase1_step5/                   常驻安装器 QEMU 验证（gate-mc892p.json、verify5.py）
phase1_step6b/                  SD 进入锚点（sd_entry_anchors.json + 2 份 md）
phase1_step7/                   四路径评估（5 份 md + step7_static.json）
phase1_step8/                   MNT 协议与双核链路（5 份 md + extract_step8.py）
phase1_step9/                   USBMNT 锚点（4 份 md + extract_step9.py + slices/）
phase1_step10/                  USBMNT 核心段 + PTP 处理者
phase1_step11..step20/          逐级反追：消息 0x81043、队列 0x00C740EC、0x523c20 的 13 个调用点
phase1_step17/tbb_correction.md TBB 字节序勘误（重算表）
```

---

## 8. 未闭合项（下一轮入口）

1. **`0x6870a8` 的调用者**：唯一静态传 `r0=4` 的点，其上游决定零售固件能否进模式 4。
2. **`0x1c4e466` 的 `r0=1` 语义**：`0x1c4de04` 的 `cmp r0,#9; tbb` 9 号槽走激活路径，`[msg+2]==1` 由谁置位未定。
3. **`0x5547fa` / `0x554862` 的 `0` 值**：菜单值 1 且 `0x496e80` 返回 0 时会以 `r0=0` 调用，`0` 在 `0x523c20` 的 tbb 里对应哪一档未查。
4. **`0x40C50000/0x40C70000` 与 `0x40DA0000/0x40DC0000`** 的基址差异未解释。
5. **LUT 侧的三个硬点**：监看像素消费点、PhotoStyle 枚举表、库数量上限判定层——都还没切。
6. **真机零措**：任何真机步骤前先做 EEPROM 只读备份、零写、断电退出；R43 口径（`usb-host-at-power-on=on` + `usbcharge-runtime=on` + VIN）是唯一有证据的 `2370` 工况。
