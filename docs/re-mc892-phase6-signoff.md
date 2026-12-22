# MC892 第六阶段整合签核（P6W2-Z）

基线为 `efae52a`。统一 QEMU 8.2.2 的 `-M mc892` 已接入 DWC3。零售 V2.40 零 shim 冷启动 S1–S4 全部通过，独立显示轮抓得 698,368/698,368 个非零 RGBA 像素。全仓门禁通过 34 套、757 项测试，失败、错误、跳过、断链、密钥命中均为 0。`HARDWARE_VERIFIED = 0`。

本页保存 Phase 6 当次验收。后续原厂枚举、APU0 和全仓门禁的收据见 [当前功能矩阵](README.md)。

## Wave 1

| 跟踪项 | 交付与结果 |
| --- | --- |
| P6-A | 从零售双路命令流核对 DMP 寄存器和作业语义，交付离线光栅化器。 [DMP 逆向](re-mc892-dmp-gpu.md) |
| P6-B | 核对首帧后的 `0x7F100008` HDMI 状态读取，覆盖多帧刷新、R5-F 描述符和物理输入映射。 [显示、SD 与按键](re-mc892-osd-sd-input.md) |
| P6-C | 组装原厂 `ptpip` 与诊断对端，双通道握手、Pong、GetDeviceInfo 和扩展会话闭合。 [组装实证](re-mc892-ptp-session-findings.md) |
| P6-D | Python 与 C 对照 APU0 握手和主循环，零售执行越过 `0x3EBB`，隔离夹具执行命令消费者及首级分派。 [APU0 验证](re-mc892-apu-startup.md) |
| P6-E | 扫描 IPU/XM4 装载线索和 XM4 相对跳转，重建 CDNN 的 117 层与 97 层拓扑。 [图与装载](re-mc892-xm4-cdnn-ipu.md) |
| P6-F | 核对 CPU3 LPAE 页表、内核 W^X、ICC/ICSM 属性，建立 DWC3/MT6630 建模契约。 [Linux 硬件契约](re-mc892-linux-lpae-dwc3.md) |
| P6-G | 核对 ACT、OW、录制限时、镜头 MachXO2 配置/EFB 和 `usbcharge` FreeRTOS 调度路径。 [特性与 FPGA](re-mc892-feature-gates-fpga.md) |
| P6-H | 建立密钥卫生、文档链接、注册表和测试的四项总控。 [验收工具](repo-verify-tooling.md) |
| P6-I | 建立八个固件段的 MMIO 交叉索引、覆盖分类和缺口榜。 [MMIO 目录](re-mc892-mmio-xref-catalog.md) |

## Wave 2

| 跟踪项 | 交付与结果 |
| --- | --- |
| P6W2-A | 将 DMP 双路光栅化接入板模，零售客体双门铃触发 DMA 写回，R5-F 读出非零首帧。 [整机光栅化](re-mc892-dmp-qemu-raster.md) |
| P6W2-B | 实现 DWC3 寄存器、DMA 事件环、端点命令和虚拟主机队列。standalone 回放覆盖 EP0、TRB、Bulk 和中断。 [DWC3 模型](re-mc892-dwc3-model.md) |
| P6W2-C | 定位模式 1017 的 `0x0F` 门控、`uiTSK237–239` 激活条件、17 条启动命令和 APU0 `3196` 首级分派。 [模式与分派](re-mc892-mode-and-apu-dispatch.md) |
| P6W2-D | 对比 CDNN 权重定标，复核两图各 256 个 4×4 上采样核，解出宿主 60×16 B 对焦框记录。 [权重与宿主对焦](re-mc892-cdnn-weights-and-host-af.md) |
| P6W2-E | 复核 Top-15 的 800 条静态读写，确认 5/15 页为 JPEG CDU 或 JPU/JPD，余 10 页归属为 `UNKNOWN`。 [Top-15 语义](re-mc892-mmio-top15-semantics.md) |
| P6W2-F | 修复文档断链并同步 P6-B 覆盖。整合后再次从 C 源和固件重建目录。 [MMIO 分类](re-mc892-mmio-xref-catalog.md) |
| P6W2-G | 同步 P6-C 的纯 Python IPC 状态机回放与诊断链实证，覆盖 `0x07/0x0D/0x15/0x0E` 以及数据完成后才发响应。 [协议回归](../qemu/test_ptp_peer.py) · [实证](re-mc892-ptp-session-findings.md) |

## 统一设备栈

私有构建从清理过的 QEMU 8.2.2 源码重新配置和编译。统一板模包含四核 Cortex-A7、GIC、SP804、NAND、PL330 DMA、PL011、PL022、电源 SPI、I²C、APU0 微码执行器、OSD/DMP 双路光栅化、SD/SDMA、按键/ADC 和 DWC3。二进制 SHA-256 为 `794a7f1ea5e5b648fb108e34b5a4259002247728a2e803c3e185e517b36038f1`，同次编出的 `mc892-audit.so` SHA-256 为 `b5a92d4736897e9a79eb5c63071c97240acc12c24fbb9201365670ad639fb82c`。 [板模](../qemu/mc892_board.c) · [构建脚本](../qemu/build_qemu_mc892.sh)

DWC3 占用 `[0x7C200000, 0x7C270000)`，区间与其他板模窗无交集，INTID 151 对应空闲的 GIC 外部输入 119。3 项板级 qtest 验证 `GSNPSID=0x5533250A`、`GCTL`、`DCTL`、事件环地址/大小、设备软复位、整机复位及 `/machine/mc892-dwc3` 的 `state`。含 standalone 和编译检查的 DWC3 套件共 18 项。重建后 MMIO 目录为 478,277 B、120 个窗口，893 页中专用 47 页、通用 64 页、风险 782 页。Top-15 由 60 个候选页排序得到，15 项名次和访问数一致。 [板级测试](../qemu/test_dwc3_device.py) · [MMIO 目录](../registry/mc892_mmio_catalog.json) · [Top-15 注册表](../registry/mc892_unmodeled_top15.json)

## 零 shim 零售收据

冷启动、显示和接线前对照均只读复用固定 NAND。运行前后 SHA-256 均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。冷启动使用 `--seconds 45 --collect-runtime-state`，在 S4 判定完成后结束。显示轮使用 QMP 配对 VD 232/233、LCD 同步和输入刺激，R5-F `auto_capture` 读回活体客体显存，由 `mc892_screen frame` 转码。 [启动观测器](re-mc892-boot-observer.md) · [显示流程](re-mc892-dmp-qemu-raster.md)

| 收据 | 实测 |
| --- | --- |
| 冷启动 `d409c80e-1248-4072-b644-7463b83724f9`，`boot/summary.json` | 17.958 s，S1 资源读取及交接、S2 CPU3 邮箱/SGI2、S3 两份根文件系统、S4 双向 ICC/ICSM 均为 `QEMU_VERIFIED`。 |
| `boot/native-trace.log`、`boot/runtime_state.json` | APU0 第 2,167 条执行 `0x3EBB`，最终在 `0x3EB3` 待命，累计退役 2,187 条、写入 1,386 次。两个快照均为 294/294 个活体 ThreadX TCB。 |
| CPU3 LPAE | 统一构建快照为 199 个连续区间（TTBR0 164、TTBR1 35）。接线前对照 `e1c5360d-0832-4c15-935e-e0b8ffe31ce4` 为 221 个（170、51），P6-F 历史快照也为 221 个。两次现采均完整遍历，TTBR1 的 134,820 个叶条目虚拟地址集合、权限和内存类型一致，46 个叶的物理落点不同。设备类型区间同为 22 个，内核 W^X 结果一致，各自 7/7 个地址翻译抽查一致。 |
| 显示轮 `c6b45c28-d597-4abb-be13-9bf540275fb8`，`osd/summary.json` | 67.078 s 末态共完成 281 个 DMP 作业、光栅化 220 个，失败作业和拒绝批次均为 0。两类显示刺激各 892 次，观察到 6 次 `gfx_refresh`。 |
| `osd/capture-43.rgba` 与 `osd/capture-43.png` | 43.077 s 时在 `0x08CBE800` 采到 1024×682 RGBA，源步幅 6400 B。245 个作业已完成，184 个进入光栅化。非零像素 698,368/698,368。紧排 RGBA 和 PNG 分别为 2,793,472 B、7,657 B，SHA-256 分别为 `1088ef2bb22ba43def826fb5726edd11d018aa30b072608e9758bdd94298588e`、`1be2561344cd3659f6c547e72b7c24995ed748490c8ba3cb49940b8f04b338d4`。 |
| `osd/data-aborts.json`、`osd/gic.log` | RTOS CPU0–2 Data Abort 为 0，外部总线 Data Abort 为 0，GDB 显示异常断点为 0。完整 QEMU 异常日志记录 CPU3 Linux 4,401 次页表翻译、访问标志及权限异常，首个 VD 脉冲后为其中 520 次。因此全核 Data Abort 总数为 4,401。 |

## P6-C 原厂 `ptpip` 诊断收据

历史组装轮 `mc892-p6c-assembled-final` 的诊断对端已连接，保留两路并行 TCP，三个探测均返回 0。命令/事件通道初始化后返回 8 B Pong `08 00 00 00 0e 00 00 00`。`0x1001` 返回 `0x2001` 和 75 B DeviceInfo，`0x9102 → 0x9104 → 0x9103` 均返回 `0x2001`，其中 `0x9104` 返回 32 B 数据。共享块 `0x80005000` 的 IPC 推进由诊断对端补齐，子进程 FD 0–2 接入 `/dev/null`，观测范围为 `DIAG_SHIM`。 [跨核链与收据](re-mc892-ptp-session-findings.md) · [诊断运行器](../qemu/mc892_diag_ptp.py)

## 门禁与证据边界

| 门禁 | 结果 |
| --- | --- |
| `hygiene` | `PASS`，追踪、索引、未追踪及补丁扫描均为 0 密钥命中。 |
| `links` | `PASS`，0 处链接问题。 |
| `registries` | `PASS`，JSON、冻结指纹及 SDK 绑定均通过。 |
| `tests` | `PASS`，34 套，757/757 项通过，0 失败、0 错误、0 跳过。 |

```sh
"$PY" -B research/probes/s1_verify_repo.py --all --json \
    --qemu-build "$BUILD" --board-qemu "$BUILD/obj/qemu-system-arm"
```

`$PY` 取项目 `.venv/bin/python`，`$BUILD` 取统一 QEMU 私有构建目录。独立 worktree 只读复用项目环境中的原厂 ZIP、VariCam 样本和通用 ARM smoke 所用的 QEMU。全仓门禁的 HLE 临时切片随验收器的 `TMPDIR` 放在主机内存文件系统。

| 证据状态 | 适用范围 |
| --- | --- |
| `QEMU_VERIFIED` | 零售 S1–S4、APU0 越过停点、活体 TCB/LPAE、OSD 采帧、DWC3 板级 MMIO/QOM/复位。 |
| `DIAG_SHIM` | P6-C 的原厂 `ptpip` 经诊断传输和对端完成会话探测。 |
| `DISASM_VERIFIED` / `OFFLINE_VERIFIED` | 固件指令、拓扑、映射契约、注册表及隔离回放。 |
| `SIMULATED` | 独立 DWC3 的合成 USB 流量与设备能力选择、软件 DMP 的像素规则。 |
| `UNKNOWN` / `NOT_VERIFIED` | 自然 APU0 事件源、未定 MMIO 页归属、MT6630 原生无线 PTP/IP、真机像素与电气时序。 |
| `NOT_RUN` | 零售 Linux `dwc3.ko` 与 `usbd` 的活体 USB 枚举及原厂 USB 会话，DC-S1 实体机身测试。 |
| `HARDWARE_VERIFIED = 0` | 本阶段真机验证项数为 0。 |
