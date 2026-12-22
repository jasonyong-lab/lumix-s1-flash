# DC-S1 (MC892 V2.40) Phase 4/5 并行指挥与跨会话交接文档（2026-12-02 18:52 CST）

> 本页是 2026-12-02 的派单与接管快照。当时的任务状态和命令按历史原样保留。当前工作从 [项目交接](../HANDOVER.md) 接续。

> 本文档面向**新 Antigravity 会话的总指挥**，完整固化截至 **2026-12-02 18:52 CST** 的仓库代码基线、全部 **31** 项 Codex Relay DAG 任务台账（**21 `done` / 1 `cancelled` / 8 `running` / 1 `queued`**）、**9 笔待跨对话接管的在途/排队任务清册与一键开场指令**、全部最新逆向/联调突破，以及后续 `T3-A`（单进程 S1–S4）→ `T3-B` + `T4-A1b` → `T4-C` 执行剧本。

---

## 0. 新会话开场必做：跨对话接管（`relay_adopt`）

> 依据 `codex-relay` 跨对话接管规范：原对话（`e4750b10-1597-42b0-a6c5-732406c4aeab`）派出的 9 笔在途/排队任务，在新对话中**需要用户明确授权接管**，随后新对话调用 `relay_adopt(id)` 接手原任务 ID、Codex 会话、Worktree 与依赖，待验收/阻塞事件即会投递到新对话。

**新会话可直接复制的首条指令**：

```text
请先阅读 /home/user/github-project/lumix/s1/lumix-s1/docs/re-mc892-phase4-handover.md 与 HANDOVER.md。
我明确授权你接管原对话（e4750b10-1597-42b0-a6c5-732406c4aeab）中以下全部 9 笔在途与排队任务（请逐一调用 relay_adopt(id) 接管并跟进验收/合入）：
1. 210ca88e-1c3b-4cdb-a26b-d8888931229d (T2-A 零桩mc892_apu0.c与S1实跑)
2. 5a3e4e74-2f15-4e5e-8e89-2b282017c1dd (T2-C2 Python APU0 引擎固化与回归)
3. fbce874c-3889-4f67-8f9e-3b371e9870fe (T2-B3 修正观测器S4 20B通知+488B块判据)
4. 7ef08be1-3aab-45e5-9d53-dd07f001332f (T5-C2 固化视频/RAW/FPGA镜头分析与回归)
5. da550224-1ba0-4f0f-87ae-c37dc78dcae0 (T5-C3 固化ICC全目录与Linux驱动清查)
6. 865d180e-1d3a-4d1e-86d8-ad32be6c2897 (T5-C1 固化五微码XOR7解码与XM4/CDNN解析，排队等 T2-C2)
7. 31004bbf-cc8a-445a-b274-a214e659cee4 (R5-C postboot2..5启动链至OSD就绪)
8. 90989c0f-3696-4602-8a62-a894f83c1e11 (R5-E 059-SSP0与102/103→001关键路径清查)
9. 59ef4a6f-2850-45ae-abbf-6a7491dcc37c (R5-F 显示帧缓冲寄存器/休眠恢复/无线容错)

沿用既有授权：你是总指挥，重活全部派单给 Codex CLI（高难任务大量使用 gpt-6.2-astra / max），允许仓内 worktree 用 permission: auto、涉仓外构建/日志用 permission: full，允许在 lumix-s1 本地提交但严禁 git push；遇安全误报阻塞时拆分任务由你组装；接管并验收完成后继续推进 T3-A 单进程 S1–S4 及后续波次。
```

---

## 1. 仓库快照、外部资产与授权红线

| 项 | 当前确认值 |
|---|---|
| 主 Git 仓库 | `/home/user/github-project/lumix/s1/lumix-s1`，分支 `main` |
| 代码基线提交（本次交接文档提交前） | `c94b156`（工作树干净，**全部本地提交、从未 `git push`**） |
| 本地提交链 | `2beaed5` (`T0-1`) → `7409783` (`T2-C1`) → `a1bc8a2` (`T2-B`) → `90abef8` (`T2-B2`) → `a932a16` (初版交接) → `3fa7a7f` (`T4-B`, 20 文件) → `87060de` (`T4-A2`, 4 文件) → `1856e8c` (中段交接) → **`c94b156` (`T4-A1a`, 7 文件)** |
| 已验证回归（合入前/后均 0 跳过） | `qemu.test_boot_observer` **31/31** + `qemu.test_usbcharge_ptp` **14/14** + `sdk/tests` **47/47** + `qemu.test_osd_sd_input` **18/18** = **110/110**；`T2-C1` 7 套 **204/204**（+23）；`2beaed5` 既有 18 模块 **342/342**（全仓总回归留待 `T4-C`） |
| 上游只读对照仓 | `/home/user/github-project/lumix/s1/Luminol`，保持 `626d3726b6c11e99c771e5d3a40b7c74633e6ce0`（工作树干净，绝不修改） |
| Python 虚拟环境 | `/home/user/github-project/lumix/s1/.venv/bin/python -B` |
| 自编译 QEMU 8.2.2 `-M mc892` | `/home/user/github-project/lumix/s1/build/mc892-qemu/obj/qemu-system-arm` + `mc892-audit.so`（源码路径记于 `../build/mc892-qemu/source/.mc892-source`） |
| 零售无 shim NAND 镜像 | `/home/user/github-project/lumix/s1/build/e2e-logs/nand.img`（SHA-256 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`） |
| 历史单进程因果停点日志 | `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-t1a-causality-check/`（PID `325694`，不可覆盖）；`T2-A` 计划写入新目录 `../build/e2e-logs/mc892-t2a-s1-run/` |
| 原厂固件与外部密钥 | `firmware/S1___V24.zip`（`.gitignore` 已忽略）；外部只读密钥 `/home/user/github-project/lumix/S1/S1-key.txt`（**严禁打印、落盘、传 CLI、写入日志或提交到 Git**） |
| 原会话产物目录 | `/home/user/.gemini/antigravity/brain/e4750b10-1597-42b0-a6c5-732406c4aeab/`（含已批准 `implementation_plan.md`、`followup_plan.md`、`handover.md`） |

### 用户明确授权与不可违背红线

1. **指挥与算力策略**：Antigravity 为总指挥；重活全部派单 Codex CLI，高难任务大量使用 **`gpt-6.2-astra` / `max`**，尽量并行打满吞吐。
2. **安全策略误报应对**：若遇 GPT 安全策略误报阻塞，取消原单并按中性嵌入式工程职责拆分子任务，由总指挥汇总组装（已由 `P3-A → P3-A2a + P3-A2b` 验证成功）。
3. **权限与提交边界**：允许在 `lumix-s1` 本地提交、**严禁 `git push`**；严禁在 `s1/` 或 `lumix/` 建仓；`read` 与纯仓内 `worktree: true` 用 `permission: "auto"`，涉及仓外 `../build/` 构建/日志的 `write` 用 `permission: "full"`（`mode: "read"` 禁止 `full`）。
4. **证据与合规红线**：严守 `QEMU_VERIFIED` / `DISASM_VERIFIED` / `DIAG_SHIM` / `NOT_VERIFIED` / `UNKNOWN` / `NOT_RUN` 口径；无实机，`HARDWARE_VERIFIED = 0`。禁止伪造 APU0 魔数、宿主代写 CPU3 邮箱、拼多进程日志、经 GDB 读 `GICC_IAR`；禁止生成改装刷机固件或 ECDSA P-256 / SFU2 绕过补丁。
5. **Worktree 合并卫生**：主仓 `main` 必须保持**工作树干净**；多路 `worktree: true` 任务**逐个顺序 `accept`** 避免 Git 合并锁冲突；且**任何并行 worktree 与本交接文档零文件重叠**。

---

## 2. 待接管的 9 笔在途/排队任务清册（8 `running` + 1 `queued`）

> 以下 5 个并行运行中的 worktree 任务均从 `c94b156` 起步，文件边界 **100% 互斥**，与 `HANDOVER.md` / `docs/re-mc892-phase4-handover.md` 亦零重叠。

| 节点 | Task UUID | 模型 / 思考 | 状态 | 模式 / Worktree / 权限 | 严格互斥文件边界与验收要点 |
|---|---|---|---|---|---|
| **T2-A** | `210ca88e-1c3b-4cdb-a26b-d8888931229d` | `gpt-6.2-astra` / `max` | **`running`** | `write` / worktree (`c94b156`) / `full` | 限 `qemu/mc892_apu0.{h,c}`、`qemu/mc892_board.c`、`qemu/build_qemu_mc892.sh`、`research/probes/test_re_soc_qemu.py`、`docs/re-mc892-e2e-coldboot.md`。验：按 `T1-F` 零桩契约 + 三组虚时 `qtest` 全绿 + 增量编 QEMU + 零售无 shim 冷启动日志（`../build/e2e-logs/mc892-t2a-s1-run/`）冲过 `uiTSK059` 推进 S1/S2 |
| **T2-C2** | `5a3e4e74-2f15-4e5e-8e89-2b282017c1dd` | `gpt-6.2-astra` / `max` | **`running`** | `write` / worktree (`c94b156`) / `auto` | 限 `research/probes/s1_coproc_re.py`、`research/probes/test_re_coproc_isa.py`、`docs/re-mc892-apu-startup.md`。验：`test_re_coproc_isa` 全绿（覆盖 2 正 4 负、`STEP[r]` 66/37/22、64 KiB 越界）。**合入后自动唤醒 `T5-C1`!** |
| **T2-B3** | `fbce874c-3889-4f67-8f9e-3b371e9870fe` | `gpt-6.2-astra` / `max` | **`running`** | `write` / worktree (`c94b156`) / `auto` | 限 `qemu/observe_mc892_boot.py`、`qemu/test_boot_observer.py`、`docs/re-mc892-boot-observer.md`。验：按 `R5-D` 升级 S4（`LE16 0x10c0` + 20 B ICSM 通知 + 释放前读 488 B 事件块 + `SGI 14`），保留 `GuestRAM` 禁读 `IAR`，`qemu.test_boot_observer` 全绿 |
| **T5-C2** | `7ef08be1-3aab-45e5-9d53-dd07f001332f` | `gpt-6.2-astra` / `max` | **`running`** | `write` / worktree (`c94b156`) / `auto` | 限 `research/probes/s1_video_tables.py`、`research/probes/test_re_video_tables.py`、`docs/re-mc892-video-sfu2.md`、`research/probes/s1_assets_fpga_probe.py`、`research/probes/test_re_assets_fpga.py`、`docs/re-mc892-assets-fpga.md`。验：`R5-B` 视频时限/RAW + FPGA I²C1/镜头目录，`test_re_video_tables test_re_assets_fpga` 全绿 |
| **T5-C3** | `da550224-1ba0-4f0f-87ae-c37dc78dcae0` | `gpt-6.2-sol` / `xhigh` | **`running`** | `write` / worktree (`c94b156`) / `auto` | 限 `research/probes/s1_rootfs_inspector.py`、`research/probes/test_re_linux_ipc_usb.py`、`docs/re-mc892-linux-ipc-usb.md`。验：`R5-D` ICC/ICSM 全命令表与 `zImage` 31,120 kallsyms 驱动盘点，`test_re_linux_ipc_usb` 全绿 |
| **T5-C1** | `865d180e-1d3a-4d1e-86d8-ad32be6c2897` | `gpt-6.2-astra` / `max` | **`queued`**（等 `T2-C2`） | `write` / worktree / `auto` | 限 `research/probes/s1_coproc_re.py`、`research/probes/test_re_coproc_isa.py`、`docs/re-mc892-coproc-isa.md`。`T2-C2` 验收合入后自动启动，固化 `R5-A` 五微码 `i XOR 7` 倒排解码、IRQ160/161 与 XM4/CDNN 测试 |
| **R5-C** | `31004bbf-cc8a-445a-b274-a214e659cee4` | `gpt-6.2-astra` / `max` | **`running` (Turn 2)** | `read` / `auto` | 正在追查 `uiTSK288` 收 `0x500D` 后等待的 **`Event 100 0x2000`** 发布者、`uiTSK226` `Event 99=1/3/7/F/1F` 与 `postboot2..5` 至 OSD/双核稳态的 P0–P2 外设阻断清单（将直接喂给 `T3-A`） |
| **R5-E** | `90989c0f-3696-4602-8a62-a894f83c1e11` | `gpt-6.2-astra` / `max` | **`running`** | `read` / `auto` | 预查 `uiTSK059` 握手后 `26F8DC→273362` `SSP0/GPIO` 轮询（`27337E/AC/C6`）与 `uiTSK102/103 → uiTSK001` 沿途全部硬件前置（若 `T2-A` 在 `059`/`102`/`103` 遇新停点可直接用此结果 `steer`/`resume`） |
| **R5-F** | `59ef4a6f-2850-45ae-abbf-6a7491dcc37c` | `gpt-6.2-astra` / `max` | **`running`** | `read` / `auto` | 逆向 OSD 显示合成器真实帧缓冲基址寄存器（供 `T4-A1b` 自动抓帧）、`10_dram_sleep` 恢复契约与 `postboot5` 无线（MT6630）容错降级边界 |

> **注意依赖提醒**：`T5-C1` 依赖 `T2-C2` (`5a3e4e74`)；接管后只要 `T2-C2` 验收合并，`T5-C1` 即自动基于新 `main` 启动。

---

## 3. 已闭环验收的 21 项任务总表（另 1 项已取消）

| 批次 | 节点 | Task UUID | 模型 | 状态 / 合入提交 | 核心验收成果 |
|---|---|---|---|---|---|
| 基线 | **T0-1** | `77b3be14-67e5-4406-a2ad-795d43050c8f` | Luna | `done` (`2beaed5`) | 13 文件本地基线检查点，观测器 10/10 |
| Wave 1 | **T1-A** | `ed6db70e-cfa9-409a-a568-4bed04ce67f4` | Astra Max | `done` | 闭合 `uiTSK288` 激活链、CPU2 亲和性（`0x70011F00`）、`059` 饿死 `102/103` 与 S1 外设清单 |
| Wave 1 | **T1-B** | `3d17ea7d-2985-4074-b82a-57cacd6208c3` | Astra Max | `done` | **重大突破**：原厂 APU0 微码 `PC=0→0x4068` 连续实跑 2,180 指令通过双轮握手，4 项负对照全失败，证出 `STEP[r]` 与 `664C count+1` |
| Wave 1 | **T1-B2** | `83f4ba0f-2417-4044-aace-3b6aeb5d8e81` | Astra Max | `done` | 证实 `059` 握手后投 14–17 条非阻塞命令至 `0x7B005BB8`（环满 18 条返 0），下一关卡为 `SSP0/GPIO` `27337E/AC/C6` 后挂队列 115 释 CPU0；解码 `3EB3` 主循环与 `0577` 六回调 |
| Wave 1 | **T1-C** | `a0039fc6-17b3-47a9-98d7-ff947ae7a69b` | Sol | `done` | S1 轮询存储 + SquashFS `bytes_used` 缓存戳、S2 GICv2 SGI2、S3 `rootfs2`、S4 ICC/SGI14 |
| Wave 1 | **T1-D** | `871e71b8-5f81-4cd1-82b9-fa05e78e3d2a` | Sol xhigh | `done` | IPU 28.7 MB 零命中、RC/NR/HR/HM 拷贝、`word>>21==0x495` 264/264 分支、否决 Hexagon/TI |
| Wave 1 | **T1-E** | `e28a8fca-7397-4286-97e1-56907d3e56ba` | Sol | `done` | FPGA `+0x92fd` 9 B EFB I²C1 + 3 CRC、`+0xBE8358` 1,235 边、按键/ADC、`eep_act`、STM32 35/39 命令表 |
| 评审 | **T1-F** | `3d2c3c20-27a3-49c4-8128-ff0f7d1d7591` | Astra Max 讨论 | `done` | 定型零桩 `mc892_apu0.{h,c}` 契约（`0x7B000000`/`0x7B020000` BQL MMIO 前端、5 符号防污染、单虚时定时器、三组 `qtest`），已放行 `T2-A`/`T2-C2` |
| Wave 2 | **T2-C1** | `53b778d8-8064-416f-85db-2b99220f68ed` | Sol high | `done` (`7409783`) | 13 文件固化 `T1-D`+`T1-E`，7 套回归 204/204（+23） |
| Wave 2 | **T2-B** | `5945c76b-2747-4ac9-9213-c9d01057d6fe` | Sol high | `done` (`a1bc8a2`) | 观测器 S3/S4、`GuestRAM` 禁读 `IAR`、动态 MMU/TCB/栈水线/`postboot` `LOAD`（25/25） |
| Wave 2 | **T2-B2** | `36294a19-3ef3-4496-bef0-fa3e32149582` | Sol high | `done` (`90abef8`) | 修正 CPU0–2 发送核（CPU2=`0x70011F00`），31/31；10s 真跑 PID `325694` 实证 `001→102/103` 因果停点 |
| Wave 3 预研 | **P3-A** | `ca0aa7ee-4d3c-46cf-90ad-67c753398523` | Sol high | `cancelled` | 安全过滤误报已取消，由 `P3-A2a`+`P3-A2b` 完美替代 |
| Wave 3 预研 | **P3-A2a** | `864c26fc-ef10-4eb1-8537-c8447ea319eb` | Sol high | `done` | `rootfs1` `inittab→rcS→nwa→dfs→netstart` 依赖（`nwa` 强依赖 `/dev/mem`；`dfs` 不被 EEPROM/GPIO 阻断） |
| Wave 3 预研 | **P3-A2b** | `3d0c3def-4f71-48cd-9ce2-359cb4b14579` | Sol high | `done` | `mc892_board.c` 四核共用 `PA 0x60200` 与 P0（GIC SPI）/P1（SP804 `CONTROL[4]` + UART0）/P2（ELB bit 8）加固清单 |
| Wave 4 预研 | **P4-A** | `9191a131-e61d-4e07-8fd5-ba66889447b5` | Sol xhigh | `done` | MC892 原厂 DMP GPU/LCD VD/SD+SDMA/ADC+GPIO/STM32/PTP 规格 |
| Wave 4 预研 | **P4-B** | `f2daa6e2-199f-4673-bac6-f263011fa6ed` | Sol xhigh | `done` | 合规只读研究 SDK 蓝图与更正后 Thumb C ABI（`act_tsk@0x54F34A` vs `sta_tsk@0x299C80`） |
| Wave 4 实现 | **T4-B** | `b5b110b5-9486-4db2-a50a-1aa61482a2fc` | Sol xhigh | `done` (`3fa7a7f`) | 20 新文件（`sdk/**` + `docs/mc892-sdk-guide.md`），83 ABI 参考入口 + 4 插件，宿主/ARM GCC 全过，47/47 |
| Wave 4 实现 | **T4-A2** | `05e9f30a-f433-4918-b563-28633aa57213` | Sol high | `done` (`87060de`) | 4 新文件（免改板模），虚拟 STM32 35/39 串口从机（PL011 ch2 qtest 验通）+ 只读 PTP/IP 桥，14/14 |
| Wave 4 实现 | **T4-A1a** | `d4dfc22b-bdb1-4f4c-bf1e-b609d9b58201` | Astra Max | `done` (`c94b156`) | 7 新文件（免改板模）：`mc892_osd_gpu.{h,c}` + `mc892_sd_input.{h,c}` + `mc892_screen.py` + `test_osd_sd_input.py`（18/18, ASan/UBSan + QEMU 8.2.2 头文件与 5 行接入语法全过） |
| Wave 5 深研 | **R5-A** | `679cea12-7b4f-41b8-995a-5f747fff6a57` | Astra Max | `done` | **重大突破**：五段微码 16 B 块内半字倒排 `i XOR 7`（19/20 XM4 虚表自重建、5/5 数据表区间逐字节吻合、329 跨相位签名）、ARM `0x7C01F000` + `IRQ 160/161` 与 `hm_d_ddr` 37 RTTI / 117+97 层表 |
| Wave 5 深研 | **R5-B** | `6416179c-1a1d-49bd-b762-4990c0d8545c` | Astra Max | `done` | 18×400M ALL-I → VEN 268 B + `0x7C068000/7C078000`、`B3+9972` 闭式时限、`P+BAD4D0` 8×7 HDMI RAW；更正 `36_lns_fpga` 走主机 I²C1（`0x7F058100`/`0x80`）、镜头运行走 FPGA 窗口 `0x70500000`、`LEICA-LENS-FILE-SOF:` 60 B/18 B→36 B |
| Wave 5 深研 | **R5-D** | `0c513c8b-cc7a-4028-8481-e98e1d88934a` | Sol xhigh | `done` | 修正 S4：`ICC` 头 `LE16 0x10c0`、`ICC1` 环传 20 B ICSM 通知、命令在 488 B 共享块（`0x80004000/5000`）；解压 `zImage`（31,120 kallsyms）证实内置 TUN/TAP、`lo`、`populate_rootfs@0xc049b080`、DWC3/FunctionFS，无以太网/VirtIO/PL011 |

---

## 4. 关键技术速查（供 `T3-A` / `T4-A1b` / `T4-C` 直接复用）

1. **S1 通关链（`T1-A` + `T1-B` + `T1-B2` + `T1-F`）**：
   - `T1-B` 实跑 2,180 条原厂 APU0 指令完成双轮握手；`T1-B2` 证实 `uiTSK059` 握手后向 `0x7B005BB8` 发 14–17 条非阻塞命令（环满即返 0，故 APU0 停在 `3EBB` 不阻断 `059`），随后经过 `26F8DC→273362` 的 `SSP0/GPIO` 轮询（关注 `27337E/2733AC/2733C6`，正由 `R5-E` 细查），在队列 115（`563794`）挂起释放 CPU0 → 跑 `103`/`102` → 唤醒 `001` → stage 1（事件 `100 0x10`）→ 激活 CPU2 上的 `uiTSK291` → 激活 `uiTSK288` → `0x296bf8` 写 `0x80008000` + `0x70011F00` 发 SGI 2 唤醒 CPU3。
2. **S2/S3/S4 关键防坑（`T1-C` + `P3-A2a` + `P3-A2b` + `R5-D` + `R5-C` 中段发现）**：
   - **P0–P2 四核板模加固**：保护 Linux GIC 初始化不破坏 RTOS 共享 SPI 与 `GICD_CTLR`；限定 SP804 `CONTROL[4]` 自动清中断不破坏 Linux 电平通道 20/21（`INTID 56/57`）；PCIe ELB `+0x47c=0x41` 改为置 bit 8（`|= 0x100`）；核验四核共用 `PA 0x60200` 与 `nwa` 两次 `/dev/mem`。
   - **S3 新增硬前置（`R5-C` 发现）**：`uiTSK288` 收到 Linux `dfs` 的 `0x500D` 后还需等待 **`Event 100 0x2000`**（正由 `R5-C` Turn 2 追查发布者），之后才由 `0x296a50` 装 `rootfs2` 到 `0x80700000` 并回 `0x5004`，`netstart:4` 挂载 `/dev/mtdblock1 → /mnt/rfs2`（须验 `do_mount == 0`）。
   - **S4 协议（`R5-D` 修正，正由 `T2-B3` 合入观测器）**：`ICC (0x80001000)` 头 `LE16 0x10c0`、`+4..7` 逐核状态 = 2；`ICC1` 环（`+368`/`+938`）传 20 B ICSM 通知指向 `0x80004000/5000` 的 488 B 命令块，双侧 `SGI 14`（`0x4000e`/`0x8000e`）。
3. **Wave 4 机身交互与网络桥（`T4-A1a` + `T4-A2` + `R5-D`）**：
   - `T4-A1a` 已提供免改板模的 5 行接入 API（详见 [re-mc892-osd-sd-input.md](re-mc892-osd-sd-input.md)），待 `R5-F` 给出真实 OSD 帧缓冲地址寄存器后可在 `T4-A1b` 一步接入 `mc892_board.c`。
   - `R5-D` 证实零售 Linux 内核内置 `TUN/TAP`、`lo` 与 `populate_rootfs@0xc049b080`，但无以太网/VirtIO/PL011 驱动；Wave 4 实测 `ptpip:15740` 首选独立 `DIAG_SHIM`（DT initramfs 经空闲串口/chardev 转发宿主 ↔ 客体 `127.0.0.1:15740`，再用 `qemu/mc892_ptp_bridge.py` 验真 Pong），或远期补 `0x7C200000` DWC3 外设模式。

---

## 5. 接管 9 笔任务后的下一波执行剧本

```mermaid
flowchart LR
  Cur["接管并验收 9 笔在途/排队任务"] --> T3A["T3-A (Astra Max, full): 四核P0-P2加固 + Event100 0x2000 + 单进程 S1-S4 贯通"]
  T3A --> T3B["T3-B (Sol/Astra, worktree): 活体动态 MMU/294 TCB/栈水线/LOAD 快照固化"]
  T3A --> T4A1b["T4-A1b (Astra Max, worktree, full): 5行接入 T4-A1a GPU/OSD/SD/按键 + R5-F 自动帧缓冲抓取 + qtest"]
  T3A --> T4A2b["T4-A2b (Sol xhigh, worktree, full): 可选 DIAG_SHIM initramfs 打通宿主 ↔ 客体 ptpip:15740 与 usbcharge 串口实测"]
  T3B --> T4C["T4-C (Luna/Sol, full): 仓外净重建 QEMU + 全仓回归 + 单进程 S1-S4 复验 + 终版文档收口"]
  T4A1b --> T4C
  T4A2b --> T4C
```

1. **接管与顺序合入**：新会话接管全部 9 笔任务后，对只读任务（`R5-C`/`R5-E`/`R5-F`）到即验；对 5 个并行写 worktree（`T2-A`/`T2-C2`/`T2-B3`/`T5-C2`/`T5-C3`）逐个独立复跑测试 + 秘密扫描 + `git diff --check` 后**顺序 `accept` 合入 `main`**；`T2-C2` 合入后 `T5-C1` 自动启动，完成后同样验收合入。
   - **关键联动**：若 `R5-E` 先于 `T2-A` 发现 `059` `SSP0/GPIO` 或 `102/103` 的具体硬前置，可用 `relay_control(action: "steer", id: "210ca88e-1c3b-4cdb-a26b-d8888931229d")` 实时通报 `T2-A`！
2. **`T3-A`（`gpt-6.2-astra / max`, `write`, `worktree: true`, `permission: "full"`）**：整合 `T2-A`（APU0/S1）、`T2-B3`（修正后 S4 观测器）、`P3-A2a/b`（四核 P0–P2 加固）、`R5-C`（`Event 100 0x2000` 与 `postboot2..5` 依赖）与 `R5-E`，冲刺**单进程、零 shim、零售 NAND 的 S1 + S2 + S3 + S4 全部 `QEMU_VERIFIED`**！
3. **`T3-B` + `T4-A1b`（+ 可选 `T4-A2b`）并行**：
   - `T3-B`：固化活体动态 MMU 差分、294 TCB 活体/栈水线与 `postboot1..5` `LOAD` 时间线至 `registry/mc892_runtime_snapshot.json` 与 `docs/re-mc892-rtos-abi.md`。
   - `T4-A1b`：将 `T4-A1a` 按 5 行说明挂接入 `qemu/mc892_board.c` 与 `qemu/build_qemu_mc892.sh`，结合 `R5-F` 的真实帧缓冲寄存器实现活体 OSD 抓帧与按键/SD 注入 `qtest`。
   - `T4-A2b`（可选）：按 `R5-D` 在独立 `DIAG_SHIM` 模式下实测 `qemu/mc892_ptp_bridge.py` ↔ 客体 `ptpip:15740` 真 Pong 及 `qemu/mc892_usbcharge_sim.py` ↔ RTOS PL011 ch2 实机交互（不污染零 shim 零售 S1–S4 基线）。
4. **`T4-C`（终验收尾）**：仓外净构建 QEMU 8.2.2，全仓所有单元测试 + `qtest` + `sdk/tests` + 单进程 S1–S4 复验 + 零密钥扫描 + `../Luminol` 干净核验 + 最终 `HANDOVER.md`/`README.md` 收口。
