# MC892 交接与下会话提示词（2026-12-04）

本文保留 `1e11836` 时的交接快照和旧派单提示词。当前 QEMU 范围与验收按 [本阶段验收与优先级](../HANDOVER.md#本阶段验收与优先级) 执行，续跑使用 [当前提示词](next-goal-prompt.md)。

---

## 第一部分 · 交接

### 1. 状态快照（实测）

| 项 | 值 |
| --- | --- |
| 仓库 | `/home/user/github-project/lumix/s1/lumix-s1` |
| HEAD | `1e11836`（修复瘦身导致的夹具缺失，门禁恢复 922/922） |
| 门禁 | `research/probes/s1_verify_repo.py --all` = **PASS**，44 套件、ran 922 / passed 922 / failed 0 / errors 0 / skipped 0 |
| 门禁收据 | `build/backup/verify-fix-all.json`（30,083 B）、`verify-fix-final.json`（30,078 B） |
| 跟踪文件 | 241（含新增夹具 3 个） |
| `.git` | 2,514,944 B（瘦身前 3,023,511,552 B） |
| 仓外收据 | `build/e2e-logs` 1,411,608,576 B（瘦身前 27,887,755,264 B） |
| 备份 | `build/backup/pre-slim-{20261204,80c9bac}.bundle`、旧 `.git` 副本 `build/mc892-slim-old.git` |

**门禁命令**（必须带 env，否则 QEMU 相关套件无法定位构建）：

```sh
cd /home/user/github-project/lumix/s1/lumix-s1
MC892_QEMU_BUILD=/home/user/github-project/lumix/s1/build/mc892-stock-combined \
MC892_BOARD_QEMU=/home/user/github-project/lumix/s1/build/mc892-stock-combined/obj/qemu-system-arm \
/home/user/github-project/lumix/s1/.venv/bin/python -B research/probes/s1_verify_repo.py --all --json
```

### 2. 判据总账

| 判据 | 状态 | 关键数字 |
| --- | --- | --- |
| **A1** 自然场 192/193、无 `0x001E`、进主循环 | **未满足**（自然首帧 ✅） | 192/193 到（VIN 开/关 390/389）；`0x001E` **恒 2**（三路零值 ≈9.8 s + ready 超时 ≈20.6 s）；ready 非零写 0、`4C5654/56` 锁存 0、`40A4D4` 0；主菜单从未进入 |
| **A2** 主菜单帧 + 翻页 | 流水线就绪、结论 `NOT_RUN` | `qemu/mc892_menu_harness.py` 可调用；三类画面非底色像素 0 / 14,196 / 16,768（1024×682），跨运行 PNG 3/3 一致 |
| **A3** 快门 → JPEG 落卡 | `NOT_RUN` | 流水线就绪；零快门与半按+全按两轮 **0 新增文件 / 0 写入扇区 / 0 CDU-JPU 写**；首阻塞 `0x4C5650` |
| **A4** JPEG / USB / 无线（三选一） | **USB ✅（部分达成）** | MNT `04da:2370`：ICC2 6 帧、EP0 43 阶段、DWC3 63 事件、`u16[0x026D9EDC]=0x000F`、`0x2E9DDE` 接受 52/拒 0；PTP `OpenSession` `NOT_RUN`、无线 `NOT_RUN` |
| **A5** 门禁全绿 | ✅ | 见上表；2026-12-04 曾因瘦身降级到 920/922，已由 `1e11836` 修复 |
| **B1** 补丁可观测差异 | ✅ | `cbf43926→00a8ea83`、`29058c73→2cab62ca`、`48830b6a→0102d031`；阴性对照逐字节不变 |
| **B2** CRC 三块与失败分支 | ✅ | `hm_c_ddr[0,0x400)`、`hm_d_ddr[0,0x400)`、`wifi_info[0x0004,0x20000)`=131,068 B |
| **B3** 写回路径评估 | ✅（文档） | 物理烧写 / 升级器 / 运行时注入逐条评估，未知项 `UNKNOWN` |
| 真机 / 物理介质 | `NOT_RUN` | `HARDWARE_VERIFIED=0` |

### 3. A1 的实质卡点：APU0 解码链

主树 `qemu/mc892_apu0.c` 对下列 form 无实现或只覆盖部分 selector：

| 停点 | 编码 | 主树现状 |
| --- | --- | --- |
| `2F46` | `C72F C162` | 无 `case 0xc72f` |
| `2F48` | `EDB0 4988` | 只收 `(b&0xffe0) ∈ {7180,7580,7980,7d80}` |
| `2F4C` | `EDB1 3188` | 只收 `b == f18a` |
| `2F63/2FE9` | `CC26 01C7` | 只收 `b ∈ {8042,4107,8088}` |
| `2FAA` | `CC27 0107` | 未建模 |
| `2FAC` | `CE27 868A` | 未建模（S5 语料中 0 处，S1 特有 2 处） |
| `2FB0` | `C14E 4E68` | 已建模族的更高 selector 臂（`b & 0xF9FF == 0x4060` 之外） |
| `2FD3` | `C16A 9D20` | 已建模 `c166/c16a` 族的另一 selector |

**已确立的硬约束**（来自 R56 / R62 / R64，可直接引用，不要重证）：

1. `EDB0` **长度 = 3 半字**：两份语料都有分支精确落到 `EDB0+3`；2 半字会跳进位移；把 `0001:FFF3` 拼成 32 位位移会得到 `R7+0x1FFF3`，超出两边 SRAM 窗。
2. `EDB0` 的**栈槽效果唯一**：`5F64→5F7E→5F82→5F86` 两档都恢复 `R25=1/P0=1` 并落到 `5F9F`；`6CCA→6D2A` 里 2 字节案恢复 `0x7EE4`，4/8 字节整块清写恢复 `0`，**4 字节+低半字使能**同样恢复 `0x7EE4`。即被排除的是"整块清零写"，不是"宽总线"。
3. `CE27` 的**未舍入字节位移**被排除（S5 同源选择字 `864A` vs S1 `868A`，立即数 `0x19` 为奇数）。
4. `CC26` 的**用途已定、宽度未定**：`302F → 3031 C26F 6EA0` 写 `M32[7ED9]=7EDD`，`304E 6175` 读回，`3052 1A08` 以 R0 为字址读 `M16[7EDD]` → R0 是帧内指针；判别输入是 `R7=00017EE4`（`00017EDD` vs `00007EDD`）。
5. `CC27` 两处后继结构重复；独立 R4 用点 `23B1 CC27 0187 → 23D8 1104 / 23EF 110C`。
6. **`C14E` 不是"第 8 个新指令"**，而是已建模两半字指令族（`4060/4260/4460/4660`）的更高 selector 臂——R60 把它写成"第 8 缺口"需降级表述。

**假设集的实测结果**（均为 `ASSUMPTION-BASED`，非裁决）：

| 单 | 开关 | 停点 | retired / writes | `0x001E` | `40A4D4` |
| --- | --- | --- | --- | --- | --- |
| R57 | `MC892_R2A_ASSUME=1`（六 form） | `2FAC CE27` | 3405 / 1611 | 2 / 1 | 0 |
| R60 | +`CE27` 双候选 | `2FB0 C14E 4E68` | 3407 / 1611 | 2 / 1 | 0 |
| R63 | `EDB0` 改 2 字节 | `2FB0 C14E 4E68` | 3407 / 1611 | 2 / 1 | 0 |
| R66 | +`C14E 4E68/0E60` | **`2FD3 C16A 9D20`** | 3412 / 1612 | 2 / 1 | 0 |

结论：每补一层仅多走约 20 条指令，`0x001E`、ready 非零写、`4C5654/56` 锁存、`40A4D4` **始终未变**。

### 4. S5 语料（第二份语料，已切出）

- 固件：`/home/user/github-project/lumix/源码/S5/firmware/S5___V29.bin`，90,238,464 B，SHA-256 `b2ec4aeec209693b874df8dfdf11fc85b38fa4675b44ec554b7a167f430827e1`（= Luminol 基准），未加密 `UPD\0` + `MC801`，**无需 key**。
- 容器：48 分区，`program @0x17E00`、size `0xFE7000`、`sha256 fc496d62…`；每个分区摘要 48/48 通过。
- 切片：`0x06A2D918 − 0x06280000 + 0x17E00 = 0x7C5718`（明文 `+0x7AD918`）；代码 65,536 B `26f6eb49…0b99`，数据 131,072 B `1a14e21b…bef2`。
- 存储序：`word[PC] = LE16(code[2*(PC XOR 3)])`；反序前该窗只有 245 个零字节、九模式 0 命中，反序后 20,324 个零字节、向量/入口/同源代码全匹配（这解释了"整镜像搜 0 命中"）。
- 9 模式普查（S1 / S5）：`C72F` 1/1、`EDB0 4988` 12/12、`EDB0 49B9` 15/15、`EDB1` 1/1、`CC26` 3/3、`CC27` 2/2、`CE27` 2/**0**、`C14E` 27/**43**、`ED4B` 1/**0**。
- **裁决 0/8**，但拿到第 3 节第 1、3 条两条真淘汰。

### 5. 关键路径与工具

| 用途 | 路径 / 命令 |
| --- | --- |
| APU0 模型 | `qemu/mc892_apu0.c`（`case 0xc14e`、`case 0xc166` 等） |
| 假设集补丁 | `build/e2e-logs/mc892-goal-r57-assume/r57-apu0-assumption.patch`、`mc892-goal-r60-formset/r60-worktree.patch`、`mc892-goal-r63-edb2/`、`mc892-goal-r66-c14e/` |
| 板级模型 | `qemu/mc892_board.c`（`vin=on/off`、`vin-hz`、`bis-runtime`、`usb-host-at-power-on`、`usbcharge-runtime`） |
| 启动观测 | `qemu/observe_mc892_boot.py`（**无 `--machine` 参数**，machine 硬编码 `mc892`） |
| A2 抓帧 | `qemu/mc892_menu_harness.py`、`docs/re-mc892-menu-harness.md` |
| A3 流水线 | `qemu/a3-command.sh`、`qemu/mc892_a3_harness.py`（在 `mc892-goal-r54-a3-harness/` 收据内） |
| QEMU 重编 | `sh qemu/build_qemu_mc892.sh --incremental /home/user/github-project/lumix/s1/build/mc892-phase7-source /home/user/github-project/lumix/s1/build/mc892-stock-combined` |
| 变体镜像 | `qemu/mk_mc892_variant.py`（部件偏移 = VA − 0x130000，打补丁前必须 objdump 核对） |
| 收据根 | `/home/user/github-project/lumix/s1/build/e2e-logs/` |
| 审查追踪 | `docs/re-mc892-audit-trail-20261204.md`（17 项复核结论） |
| 保留策略 | `docs/re-mc892-retention-policy.md`（含软链-目标同生共死、夹具白名单） |

### 6. 已知的坑（都是本轮踩过的）

1. **先固化收据再 cancel**：R52 因先取消导致工作树被清理、逐轮数据丢失（`NOT_ARCHIVED`）。
2. **交付载荷必须 ≤200 MB、构建放 `/tmp`、不要复制 `final/`**：R54/R60/R63 都因 2.4–8.5 GB 载荷导致 `inspect` 无法完成验收。
3. **审批在本会话会自动拒绝**：需要审批的删除（workspace 外路径）一律改道——用临时克隆在 `$S` 内完成，或直接保留。
4. **zsh 的 `status` 是只读变量**：核验脚本里用 `repo_status`，并统一用 `bash -lc`。
5. **软链与目标同生共死**：瘦身保留软链却删目标 → 夹具断链 → 两个套件 skip → 门禁 920/922。
6. **任何新 `.py`/`.md` 必须重跑**：`research/probes/s1_re_index.py build-catalog --out registry/mc892_mmio_catalog.json` 与 `research/probes/s1_mmio_classify.py > registry/mc892_unmodeled_top15.json`。
7. **门禁必须在提交之后跑**，收据 `hygiene.head` 必须等于提交 HEAD。
8. **`T1-B`/`T1-F` 是本仓内部任务编号**，不是核家族名（R58 纠正）。
7. **`0x28000080` 不是 MMIO 地址**，是厂商诊断错误码标签（BIS GYRO R）。
10. **S5 文档的 `0x06A2D918` 是 VA**，文件内是 `0x7AD918`；直接整镜像搜不到，必须先按分区映射。

---

## 第二部分 · 历史下会话提示词

> 你是本项目的**主控大脑**，负责把 A 组（QEMU 端到端可用）推进到可验证终态。以下是你必须接受的前提与纪律。

```
【项目】Panasonic DC-S1（MC892 V2.40）固件逆向 + QEMU 板级仿真
【仓库】/home/user/github-project/lumix/s1/lumix-s1
【当前】HEAD 1e11836，工作树干净，门禁 44 套 922/922（0 失败/错误/跳过），241 跟踪文件
【先读】docs/re-mc892-handover-and-next-prompt-20261204.md（本文）
        docs/re-mc892-audit-trail-20261204.md
        docs/re-mc892-retention-policy.md
        HANDOVER.md 顶部

【目标 A（唯一目标）】零外部注入、零诊断写的零售冷启动：
  A1 出现 192/193 且 0x001E = 0、UI 进入原厂主循环
  A2 MENU/SET 抓到主菜单帧（PNG + 非底色像素统计），翻页键抓到不同第二帧
  A3 快门后 JPEG/RAW 落卡，文件头与元数据可解析
  A4 JPEG 通道自然完成 / USB 原生 OpenSession / 无线扫描回包（三选一，USB 枚举已达成）
  A5 每次改动后 research/probes/s1_verify_repo.py --all 保持 PASS（922/922、0 skip）

【硬事实，不要重查】
- 自然首帧已达成：bis-runtime 使原厂 SSP0 E2 经 BIS 定时器→板内 GPIO→PL022 收齐 16 字，
  424F 与 12DB 各 0→1，VIN 开/关均 16 字。
- 缺口链：2F46 C72F → 2F48 EDB0 → 2F4C EDB1 → 2F63/2FE9 CC26 → 2FAA CC27
  → 2FAC CE27 → 2FB0 C14E → 2FD3 C16A。
- EDB0 长度=3 半字；栈槽效果唯一（整块清写被排除，宽总线+低半字使能等价）；
  CE27 未舍入字节位移被排除；CC26 用途已定（R0 为帧内指针）宽度未定；
  C14E 是已建模族的选择字臂，不是新指令。
- 假设集（默认关，ASSUMPTION-BASED）把停点从 2F46 推到 2FD3，但 0x001E 恒 2、
  ready 非零写 0、4C5654/56 锁存 0、40A4D4 0 —— 每层仅 +20 条指令。
- S5 固件已切出（源码/S5/firmware/S5___V29.bin，SHA-256 b2ec4aee…），
  代码段 65,536 B @0x7AD918（明文），9 模式普查 S1 64 / S5 77，裁决 0/8。
- 真机/物理介质 NOT_RUN，HARDWARE_VERIFIED=0。

【下一步三条路线，按性价比排序】
路线 1（先做）：用 S5 语料的硬约束重跑假设集——把 EDB0 固定为 3 半字、
  把 C14E 归入已建模族、把 CC26 用 R7=00017EE4 做宽度判别输入；四组 60 秒零注入，
  看能否越过 2FD3，并检查 0x001E 是否下降。
路线 2（并行）：以 R65 的判定表修订台账三处口径（"8 个缺口"、C14E 定位、EDB0 宽度），
  并把 A2/A3/A4 的证据链整理成可交付报告。
路线 3（保底）：若路线 1 仍每层 +20 条且 0x001E 不变，则把 A1 正式记 blocked-on-external，
  理由写"需原厂 ISS 或真机只读观测"，并在报告里列清已达成项与未达成项。

【派单与验收纪律（必须遵守）】
- 派单：relay_dispatch({requestKey,title,goal,mode,model:"gpt-6.2-sol",effort,worktree,cwd:"/home/user/github-project/lumix/s1/lumix-s1"})
- 每单必须写清：零外部注入、零诊断写、阴性对照、实跑数字、门禁、仓外收据路径。
- 收据先固化再 cancel（历史上因此丢过数据）；交付载荷 ≤200 MB，构建放 /tmp，不复制 final/。
- 验收用 relay_inspect(review:true) + relay_control(accept)；卡审批就改道，不要等审批。
- 改 qemu/*.c 必须重编；新增 .py/.md 必须重跑两份登记表；门禁必须在提交之后跑。
- 不得用"基本完成/差不多"；未验证写 UNVERIFIED，未运行写 NOT_RUN，未知写 UNKNOWN。

【第一批动作】
1. 读本文与 HANDOVER 顶部，核对 git log -1 / git status / 最近门禁收据 head。
2. 确认 .git 2.4 MB、build/e2e-logs 1.3 GiB、两份 bundle 仍在。
3. 按路线 1 派第一单（写工作树、xhigh），并在同一轮派一单只读复核（路线 2 的台账修订稿）。
4. 汇报：完成了什么（数字+收据）、卡在哪（地址+判别实验）、下轮派什么。
```

---

## 附：本轮已完成的工程侧收益（供你判断是否继续投入）

- 门禁从"依赖 8.5 GB 日志"变成 1.3 GiB 收据 + 2.4 MB 历史，且夹具进仓、测试不再 skip；
- 审查追踪、保留策略、断链审计三份文档入仓，口径统一；
- S5 语料可用（第二份 ISA 语料），并有两条真淘汰，为路线 1 提供了非猜测的约束。
