# DC-S1（MC892 V2.40）项目进度与 T4-C 终验

**2026-12-02 T4-C 通过。** 验收以已合入 `main` 的 `bc6ab98` 为基线，在独立 worktree 仓外净重建 QEMU 8.2.2 `-M mc892`。全仓 **22 套 591/591 项通过，0 失败、0 错误、0 跳过**。零售 NAND 复验在同一零 shim 进程内完成 S1–S4，四阶段均为 `QEMU_VERIFIED`。真机 `HARDWARE_VERIFIED = 0`。

本页保存 T4-C 当次签核。 [当前交接](../HANDOVER.md) · [阶段与功能总表](README.md)

## 净重建与零售复验

净重建目录为 `/home/user/github-project/lumix/s1/build/mc892-clean-final/`，其中 `build.log` 记录全量编译，`SHA256SUMS` 记录产物摘要。QEMU 8.2.2 源码路径取自默认构建的 `source/.mc892-source`。首轮 GCC 内部段错误留档于 `failed-attempt-01/build.log`，随后以空对象目录完成全量构建。

| 净重建产物 | SHA-256 |
|---|---|
| `obj/qemu-system-arm` | `ced37a7524f3c2778eebdd916328e93b7ab0a8669ea995fe20a0142870f5cafb` |
| `obj/mc892-audit.so` | `b5a92d4736897e9a79eb5c63071c97240acc12c24fbb9201365670ad639fb82c` |

终验日志根目录为 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-t4c-final-signoff/`。

- 默认 `mc892-qemu` 增量构建通过，两个测试入口的默认查找均解析到该目录。两份构建的 QEMU 版本、机器列表、MC892 源码、生成配置头及审计插件一致。默认目录的历史 Kconfig 缺少 `select EXYNOS4` 行，实际生成的设备配置均有 `CONFIG_EXYNOS4=1`。默认可执行文件 SHA-256 为 `764a82add0f2498497617e66bfa2bf7b9d78bfd803e2e4c5ae8a6bc8e1c4add0`，两份可执行文件的 DWARF 含各自构建路径。见 `incremental-build.log`、`incremental-SHA256SUMS` 与 `compare-builds.log`。
- 净重建可执行文件由 [启动观测器](../qemu/observe_mc892_boot.py) 直接启动，零 shim、无插件、无客体代码注入或宿主内存写入。PID `916349` 耗时 17.136 s，31 条事件均属于该 PID 与同一运行 ID。见 `retail-s1s4/{summary.json,events.jsonl,native-trace.log,runtime_state.json}`。
- 输入为 `/home/user/github-project/lumix/s1/build/e2e-logs/nand.img`，运行前后 SHA-256 均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。

| 阶段 | 本轮观测 |
|---|---|
| S1 | `QEMU_VERIFIED`。CPU2 执行原厂资源读取并成功返回，继续进入交接路径。 |
| S2 | `QEMU_VERIFIED`。RTOS 执行邮箱写入与 SGI 2，CPU3 到达 `0x80000000`。 |
| S3 | `QEMU_VERIFIED`。CPU3 启动 Linux 3.18.18 并挂载 `rootfs1`。RTOS 从 NAND 读出 9,775,976 B 的 `rootfs2`，CPU3 挂载 `/mnt/rfs2` 返回 0。 |
| S4 | `QEMU_VERIFIED`。两侧 ICC/ICSM 就绪，双向 20 B 通知、488 B 事件块和 SGI 14 通过严格判据。 |

## 全仓回归与卫生

用项目 venv 的 `python -B` 逐套运行 unittest，`MC892_BOARD_QEMU` 与 `MC892_QEMU_BUILD` 均指向净重建产物。独立 worktree 的传统相对样本路径通过只读挂载解析。各套完整日志和 `regression-suite-counts.json` 位于终验日志根目录。

| 套件 | 通过 | 套件 | 通过 |
|---|---:|---|---:|
| `test_offline` | 13/13 | `test_re_linux_ipc_usb` | 30/30 |
| `test_workflows` | 6/6 | `test_re_abi_coproc` | 44/44 |
| `test_mode_media` | 13/13 | `test_re_soc_qemu` | 43/43 |
| `test_audio_budget` | 13/13 | `test_re_rtos_abi` | 39/39 |
| `test_calib_analysis` | 13/13 | `test_re_trust_sfu2` | 21/21 |
| `test_tether_sim` | 14/14 | `test_re_eep_checksum` | 17/17 |
| `test_container` | 9/9 | `test_re_coproc_isa` | 70/70 |
| `test_re_updater_map` | 22/22 | `test_re_assets_fpga` | 31/31 |
| `test_re_video_tables` | 27/27 | `qemu.test_boot_observer` | 59/59 |
| `test_re_qemu_boot` | 14/14 | `qemu.test_osd_sd_input` | 25/25 |
| `qemu.test_usbcharge_ptp` | 21/21 | `sdk/tests`（全目录 discover） | 47/47 |

顶层 18 套 439/439，QEMU 3 套 105/105，SDK 47/47，合计 591/591。全仓 117 个追踪文件及本次 diff 的原始字节、hex、首尾片段、Base64、十进制数组密钥扫描均为 0 命中。固件忽略规则生效，所查固件、密钥和二进制路径的索引为空，Luminol 在 `626d3726b6c11e99c771e5d3a40b7c74633e6ce0` 且工作树干净。终验 diff 仅三份总览文档，`git diff --check` 通过。见 `hygiene.json`。

## Phase 4/5 合入里程碑

以下提交均为 `bc6ab98` 的祖先。Phase 1–3 的工具与 [53/53 个官方固件分区](re-mc892-assets-fpga.md#全部-53-个官方分区)由[交接总览](../HANDOVER.md)汇总。

| 节点 | 提交 | 交付 |
|---|---|---|
| `T2-A` | `b4cc311` | QEMU 8.2.2 APU0 零桩执行，单进程首验 S1、S2。 |
| `T2-B3` | `0533b8e` | S4 严格判据，覆盖 `LE16 0x10c0`、20 B 通知、488 B 事件块和双向 SGI 14。 |
| `T2-C1` / `T2-C2` | `7409783` / `249957d` | 固化协处理器、FPGA、EEPROM、STM32 逆向工具，并验证 Python/C APU0 执行位级差分。 |
| `T3-A` | `e80600c` | GIC SPI 边界与路由、SP804 ch20/21 隔离、PCIe ELB 状态修正。零售无插件 PID `836709` 与审计 PID `838247` 各自通过 S1–S4。 |
| `T3-B` | `65d8f6e` | 两轮双停点的每份快照核验 294/294 个 TCB，固化四核 MMU 和 `postboot1..5` 的装载区间；最低剩余栈交接 656 B、末态 608 B（任务 `022`）。 [RTOS 活体快照](re-mc892-rtos-abi.md) |
| `T4-B` | `3fa7a7f` | 只读运行时研究 SDK，83 个 ABI 入口及 HUD/LUT/PTP/视频四类插件。 [SDK 指南](mc892-sdk-guide.md) |
| `T4-A1a/b/c` | `c94b156` / `3576ebc` / `bc6ab98` | 集成显示、SD/SDMA、按键。零售显示探测 PID `901609` 实测 `INTID 232+233 → gfx_refresh → 1024×682` 自动抓帧，非零像素 0/698,368。固化 5 组 10 路、34,024 对 DMP 命令。 [显示、SD 与按键](re-mc892-osd-sd-input.md) |
| `T4-A2/A2b` | `87060de` / `a094d6f` | 零售零 shim PID `874395` 的 PL011 ch2 收到 702 笔 `usbcharge` 请求（2,824 B 入、5,176 B 出）。独立 `DIAG_SHIM` 确认原厂 `ptpip:15740` 监听且两路 TCP 同时连通，12 秒内未收到 `InitCommandAck`，Pong 待验证。 [串口和 PTP/IP](re-mc892-usbcharge-ptp-sim.md) |
| `T5-C1` | `a88c0c4` | 固化五段共享微码 XOR7、IRQ160/161、XM4 虚表、37 个 RTTI 与 117/97 层 CDNN 表。 [协处理器](re-mc892-coproc-isa.md) |
| `T5-C2` | `df8aaa9` | 固化 18 个 400 Mb/s ALL-I 配置、闭式时限、HDMI RAW、FPGA I²C1 和镜头目录。 [视频表](re-mc892-video-sfu2.md) · [资源和 FPGA](re-mc892-assets-fpga.md) |
| `T5-C3` | `dde6e04` | 固化 Linux 3.18.18 的 31,120 个 kallsyms 条目、8+70 模块清查与 ICC/ICSM 命令目录。 [Linux/IPC/USB](re-mc892-linux-ipc-usb.md) |
| `T4-C` | 验收基线 `bc6ab98` | 仓外净重建、591 项零跳过总回归、单进程零售 S1–S4 复验及全仓卫生扫尾。 |

## 验证边界

- **真实菜单与 DMP 光栅化 `NOT_VERIFIED`。** 首帧和末次 RAW 均全零。扫描端像素格式、DMP 命令原语为 `UNKNOWN`。其后 CPU0 在读取 `0x7F100008` 时触发数据异常。
- **专有运行期语义 `UNKNOWN`。** APU0 握手后停于 `0x3EBB` 未实现指令，IPU/XM4 完整运行期 ISA 与 CPU3 Linux LPAE 叶映射仍待采证。
- **原生接口和物理设备。** QEMU 零售零 shim 的 DWC3 USB 外设和 MT6630 Wi-Fi/BT 数据面、诊断 PTP/IP 完整会话为 `NOT_VERIFIED`。真机 USB、无线、串口、按键、SD、镜头、热控、拍摄与 HDMI RAW 均为 `NOT_RUN`。
