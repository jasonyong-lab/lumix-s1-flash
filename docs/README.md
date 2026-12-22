# LUMIX DC-S1 文档索引

项目覆盖初代 DC-S1 的拍摄工作流、V2.40 固件只读分析、MC892 板级仿真和研究 SDK。当前代码验收基线为 `aa99bfe`。接手先定位工作树和证据，再按对应层级复跑。 [项目交接](../HANDOVER.md) · [构建与复跑](re-mc892-reproduce.md) · [BIS、APU0 和图像门控交接](re-mc892-peer-handoff.md)

## 系统与启动

`S1___V24.zip` → 容器校验与 53 分区目录 → 以原厂分区生成的 NAND 启动夹具 → QEMU 8.2.2 `-M mc892` → ARM loader 与 ThreadX → CPU3 Linux 3.18.18 → ICC/ICSM。板模的 Cortex-A7、GIC、定时器、NAND、DMA 和串口支撑四阶段启动。UI、BIS、USB、SD 和无线还要各自通过外设及业务门控。 [系统地图](system-map.md) · [固件容器](firmware-container.md) · [板级模型](../qemu/mc892_board.c) · [零售启动](re-mc892-e2e-coldboot.md)

| 阶段 | 同一零售 QEMU 进程内的通过条件 |
| --- | --- |
| S1 | RTOS 资源读取返回成功，继续执行交接路径。 |
| S2 | RTOS 写入 CPU3 邮箱并发 SGI 2，loader3 到达 Linux 交接目标。 |
| S3 | Linux 挂载两个只读根文件系统，捕获到原厂根文件系统读取证据。 |
| S4 | ICC/ICSM 双侧就绪，Linux↔RTOS 的 ICC1 传输和两个方向的 SGI 14 都出现。 |

## 证据口径

| 标签或运行方式 | 交接时如何读 |
| --- | --- |
| `OFFLINE_VERIFIED` / `DISASM_VERIFIED` | 文件哈希、解析、差分或隔离回放 / 固定版本的指令、表项和操作数。 |
| `QEMU_VERIFIED` | 指定构建和输入的观测成立。收据同时记录整机或 qtest、输入、刺激和通过条件。 |
| 零 shim 与外部诊断 | 零 shim 使用未修改的原厂客体代码。显式槽请求、QMP 定相、外部 IRQ/采样或直接串行送包分别记录，供复跑时选择同样的对照。 |
| `DIAG_SHIM` / `QEMU_RAM_LOADER` | 前者使用标注的诊断环境或对端，后者显式装载运行时插件。两类记录各自有独立收据。 |
| `SIMULATED` / `UNKNOWN` / `NOT_VERIFIED` / `NOT_RUN` | 模拟输入或模型假设 / 语义待定 / 目标尚未验收 / 对应试验未运行。机身实测计数为 `HARDWARE_VERIFIED = 0`。 |

## 功能验收矩阵

| 模块 | 已有结果 | 仍待验收 | 入口 |
| --- | --- | --- | --- |
| 固件与升级 | 53/53 分区完整性核验、BIN 内置 ECDSA P-256 双库验签。EEPROM、SFU2/OW、资源和镜头 FPGA 有离线证据。 | 实机升级、ROM 信任根的引导关系、机身授权位逐项功能映射。 | [基线](baseline.md) · [升级校验](re-mc892-updater-safety.md) · [信任链](re-mc892-trust-sfu2.md) |
| RTOS、CPU3 与 ICC | 零售 S1–S4；既有活体快照覆盖 294/294 个 TCB、四核 MMU 和两边 ICC。 | 更长应用流程、物理 SoC 及机身时序。 | [启动收据](re-mc892-e2e-coldboot.md) · [RTOS ABI](re-mc892-rtos-abi.md) · [LPAE 与 DWC3](re-mc892-linux-lpae-dwc3.md) |
| 电池与按键 | 电池 ADC、SSP3、I²C0、UART 配对复现电池提示。Q274 接收原厂键消息；外部图像节拍诊断中完成时区导航与 Clock Set，取得拍摄 HUD。 | 自然第一场、APU0 就绪、原厂主菜单、真实键扫翻页。 | [电源和菜单](re-mc892-battery-unlock-menu.md) · [模式与分派](re-mc892-mode-and-apu-dispatch.md) |
| BIS、H8S 与 APU0 | SSP0 原厂下载提取 H8S，定相诊断收齐 16 字，原厂 APU0 发反向应答后由 ARM 消费。独立夹具消费原厂命令环 17/17。 | 自然握手、原厂正向消费、连续串行包、就绪半字写入、完整 ISA 和实机波形。 | [专项交接](re-mc892-peer-handoff.md) · [APU0 命令环](re-mc892-apu0-consume.md) · [H8 采样](re-mc892-bis-h8-sampling.md) |
| DMP、LCD 与 SD | 零售 DMP 双门铃驱动模型 DMA，R5-F 读出 1024×682 非零帧。SD/SDMA qtest 覆盖 INTID 87、扇区读写和错误分支。 | 完整 DMP 绘制语义、实机像素/面板时序、媒体保存及 XQD/CFexpress。 | [光栅化](re-mc892-dmp-qemu-raster.md) · [显示、SD 与键扫](re-mc892-osd-sd-input.md) |
| JPEG CDU/JPU/JPD | 五个整页和一个部分控制窗，四路 CDU IRQ，合成 19×17 JPEG 的 Y/CbCr 由板模写回 RAM。 | 原厂回放触发任务 150、自然 JPD 完成及物理机回放。 | [JPEG 模型与触发](re-mc892-jpeg-cdu-model.md) · [板级测试](../qemu/test_jpeg_cdu.py) |
| USBCHARGE 与 DWC3 | 零售 RTOS 的 PL011 ch2 串口交互，虚拟插线进入原厂检测。诊断下原厂 Linux 驱动完成 HS/SS 枚举，OpenSession 的 OUT 数据到达 DMA/物理缓冲区。 | 零 shim UDC 启动、原生 USB 枚举、RTOS 回应 OpenSession 及 USB-PTP 会话。 | [串口和联动](re-mc892-usbcharge-ptp-sim.md) · [DWC3 实测](re-mc892-dwc3-live-usb.md) |
| PVC SDIO 与 PTP/IP | MT6630 qtest；外置 initramfs 诊断下注册 `wlan0` 并发出扫描命令。另一独立诊断由原厂 `ptpip` 加诊断对端完成双通道、Pong、设备信息和扩展会话。 | 原生驱动启动、扫描完成、无线关联与原生 PTP/IP。 | [SDIO 模型](re-mc892-wifi-sdio-model.md) · [PTP/IP 实测](re-mc892-ptp-session-findings.md) |
| IPU/XM4/CDNN | 两图 117/97 层拓扑、量化系数、4×4 上采样核及 60×16 B 宿主结果布局。 | 运行期指令、真实传感输入、机内实时推理和 AF。 | [拓扑与装载](re-mc892-xm4-cdnn-ipu.md) · [权重与结果](re-mc892-cdnn-weights-and-host-af.md) |
| SDK 和插件 | 83 个 ABI 入口和四类宿主只读回放。独立 RAM 装载轮四枚 Thumb-2 插件共调用 6/6 次，HUD 恢复原帧，21/21 条能力记录与 RAM 一致。 | 自然命中运行期钩子、硬件编码/LUT 上传/热停及官方 Windows SDK。 | [宿主 SDK](mc892-sdk-guide.md) · [插件套件](re-mc892-runtime-plugin-suite.md) |
| 桌面与拍摄工作流 | 35 个模式族，原厂 VLT 与公开 JPEG 复算，媒体元数据比对。音频、闪光、连拍、功耗、标定、联机模拟各有测试夹具。 | 机身录制、HDMI RAW、闪光/热停/卡速和联机取景的实物测量。 | [桌面工具](../BASELINE.md) · [模式表](video-modes.md) · [性能计划](../PERFORMANCE_GOALS.md) |

## 全部专题文档

| 查找方向 | 文档 |
| --- | --- |
| 相机系统、机身和参考资料 | [系统地图](system-map.md) · [拍摄模式表](video-modes.md) · [硬件与通用 ARM](hardware.md) · [S5 Luminol 对照](luminol.md) |
| 可复验输入、容器与分区 | [样本/固件基线](baseline.md) · [固件容器](firmware-container.md) · [全部 53 个分区、资源和 FPGA](re-mc892-assets-fpga.md) · [固件文件清单](../evidence/dc-s1-v24.json) |
| 更新、EEPROM、模式许可 | [更新器](re-mc892-updater-safety.md) · [信任根与 SFU2](re-mc892-trust-sfu2.md) · [EEPROM](re-mc892-eeprom-cal.md) · [视频表与 SFU2](re-mc892-video-sfu2.md) · [特性门控、FPGA、FreeRTOS](re-mc892-feature-gates-fpga.md) |
| ARM 启动和板模 | [启动切片和 HLE](re-mc892-qemu-boot.md) · [板级引导](re-mc892-soc-qemu-bringup.md) · [启动观察器](re-mc892-boot-observer.md) · [同进程冷启动](re-mc892-e2e-coldboot.md) · [qtest](re-mc892-qtest.md) |
| 核间交接、驱动和任务 | [ThreadX ABI](re-mc892-rtos-abi.md) · [Linux 启动任务](re-mc892-linux-start-task.md) · [Linux、ICC、USB](re-mc892-linux-ipc-usb.md) · [LPAE/DWC3 契约](re-mc892-linux-lpae-dwc3.md) |
| 协处理器 | [ABI 与协处理器](re-mc892-abi-coproc.md) · [微码取证](re-mc892-coproc-isa.md) · [APU0 启动](re-mc892-apu-startup.md) · [原厂命令环](re-mc892-apu0-consume.md) · [自然路径 2F46 边界](re-mc892-apu0-natural-2f46.md) · [C72F 同族取证](re-mc892-apu0-c72f.md) · [BIS H8 本地采样](re-mc892-bis-h8-sampling.md) · [专项交接](re-mc892-peer-handoff.md) |
| UI、电源、显示和存储 | [电池协议](re-mc892-battery-auth.md) · [电源状态配对和菜单](re-mc892-battery-unlock-menu.md) · [原厂模式与 APU 分派](re-mc892-mode-and-apu-dispatch.md) · [显示、SD 与输入](re-mc892-osd-sd-input.md) · [DMP 指令](re-mc892-dmp-gpu.md) · [DMP 板级光栅化](re-mc892-dmp-qemu-raster.md) · [JPEG 外设](re-mc892-jpeg-cdu-model.md) |
| USB、PTP 与无线 | [DWC3 寄存器](re-mc892-dwc3-model.md) · [DWC3 活体诊断](re-mc892-dwc3-live-usb.md) · [USBCHARGE 与 PTP/IP](re-mc892-usbcharge-ptp-sim.md) · [PTP/IP 会话](re-mc892-ptp-session-findings.md) · [SDIO 契约](re-mc892-wifi-sdio-contract.md) · [SDIO 模型](re-mc892-wifi-sdio-model.md) · [无线请求门控](re-mc892-wifi-native-coldboot.md) |
| LUT 与实时监看 | [USB MNT 实时 LUT 真机首测报告](re-mc892-mnt-live-lut-hw.md) · [Stage-2 v2 机内 JPEG 17³ / 回放 Bypass / 机内 UI / 保活调试手册](re-mc892-still-jpeg-lut-v2-hw.md) · [Phase A 原厂风中文菜单（`Lumix S1 Mod`）与 400M 归档笔记](re-mc892-phase-a-ui-and-video-notes.md) · [USBMNT/MNT 通道与 LUT 进度](re-mc892-mnt-usb-lut-channel.md) · [下一轮 LUT 目标](next-goal-prompt.md) · [S1 LUT 解析器证据](re-mc892-abi-coproc.md) · [PhotoStyle 流水线](sim-pipeline-telemetry.md) |
| IPU 和视觉网络 | [XM4/CDNN 拓扑](re-mc892-xm4-cdnn-ipu.md) · [权重、Proposal 与宿主 AF](re-mc892-cdnn-weights-and-host-af.md) |
| SDK 与插件 | [宿主只读 SDK](mc892-sdk-guide.md) · [原厂 Hook](re-mc892-plugin-hooks.md) · [运行时装载器](re-mc892-runtime-plugins.md) · [活体套件](re-mc892-runtime-plugin-suite.md) |
| MMIO、登记与门禁 | [MMIO 索引](re-mc892-mmio-xref-catalog.md) · [Top-15](re-mc892-mmio-top15-semantics.md) · [验收 CLI](repo-verify-tooling.md) · [当前构建与复跑](re-mc892-reproduce.md) |
| 镜像变异与派单 | [变体镜像夹具](re-mc892-variant-image-fixture.md) · [启动自检覆盖测绘](re-mc892-boot-selfcheck-coverage.md) · [同函数同输入差分](re-mc892-variant-behavior-differential.md) · [写回路径评估](re-mc892-writeback-paths.md) · [APU0 正向消费](re-mc892-apu-forward-consume.md) · [派单交接](re-mc892-dispatch-handoff-20261204.md) · [五单补验收与当前进度总账](re-mc892-five-task-acceptance-20261204.md) · [R37–R39 阶段收尾交接](re-mc892-stage-wrapup-20261204.md) · [下一会话 /goal 提示词](next-goal-prompt.md) |
| 阶段验收与旧交接 | [Phase 4 当时的派单快照](re-mc892-phase4-handover.md) · [T4-C](re-mc892-project-progress.md) · [Phase 6](re-mc892-phase6-signoff.md) · [Phase 7](re-mc892-phase7-signoff.md) |

## 验收记录

| 代码或阶段 | 当次全仓回归 | 零售 S1–S4 |
| --- | --- | --- |
| T4-C `bc6ab98` | 22 套 591/591 | 17.136 s。 [收据](re-mc892-project-progress.md) |
| Phase 6 `efae52a` | 34 套 757/757 | 17.958 s。 [收据](re-mc892-phase6-signoff.md) |
| Phase 7 整合 | 41 套 874/874 | 17.911 s。 [收据](re-mc892-phase7-signoff.md) |
| `aa99bfe` | 43 套 912/912，0 失败、错误或跳过 | 15.532 s。选用的二进制、输入与模式见 [当前复跑手册](re-mc892-reproduce.md)。 |
| `cb388f5` + 本轮改动 | **44 套 918/918**，0 失败、错误或跳过；`links` 65 篇 865 条；`hygiene` PASS。收据 `build/e2e-logs/mc892-vin-merged-gate.8y2AZX/gate.json` | 八组变体镜像：V6（CRC 例程陷阱）打断在 S3/S4，其余各组 14.9–15.3 s 全过 S1–S4。见 [派单交接](re-mc892-dispatch-handoff-20261204.md)。 |
| `ed4fbb513` + 五单补验收 | **44 套 920/920**，0 失败、错误或跳过；`links` 72 篇 912 条；`hygiene` PASS。收据 `build/e2e-logs/mc892-five-task-acceptance-20261204/final-gate-all.json` | 五张旧派单已逐单验收结单，A1–A4 仍未全部达成。见 [五单补验收与当前进度总账](re-mc892-five-task-acceptance-20261204.md)。 |
| `8708d6e` + R37–R39 阶段收尾 | **44 套 920/920**，0 失败、错误或跳过；`links` 74 篇 924 条；`hygiene` PASS。最终收据 `build/e2e-logs/mc892-five-task-acceptance-20261204/r39-acceptance-post-commit-gate-all.json` | R37/R38 负结果、R38 A4 与 R39 SSP2 验收；R39 板内夹具证明 SSP2 首帧/邮箱/反向环可触发，但仍未解除 `0x001E`、ready 和菜单阻塞。完整交接与下一会话 `/goal` 见 [阶段收尾](re-mc892-stage-wrapup-20261204.md) 与 [提示词](next-goal-prompt.md)。 |

当前 MMIO 目录有 893 个 4 KiB 页，专用 53 页、通用 64 页、风险 776 页。Top-15 从 54 个候选页中选出，共 680 条已核实读写。专用窗的分类粒度是页，具体地址和访问宽度以窗口记录与指令交叉表为准。 [MMIO 目录](../registry/mc892_mmio_catalog.json) · [Top-15](../registry/mc892_unmodeled_top15.json)
