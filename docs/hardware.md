# ARM 测试环境与 DC-S1 硬件证据

本页的通用 ARM 对照记录于 2026-12-01。后续 S1 专用 `-M mc892` 已在零 shim 零售启动中通过 S1–S4。物理板卡与机身仍待实测。 [当前验收与复跑](re-mc892-reproduce.md)

## 通用 ARM 程序的实测

`QEMU_VERIFIED`，2026-12-01，主机 Arch Linux x86-64。在 `s1/tools/qemu/` 解出 Arch 的预编译 ARM 系统模拟器，复用主机已有共享库、QEMU common 与 GNU ARM binutils 2.47.20260726。包版本 `11.1.3-1`，可执行文件报告 QEMU 11.1.3。包 SHA-256 `ff7561ca24fd670aae0310b2f65246e040cd7cf63d946b31ee77ead3d9bce209` 与 pacman 仓库元数据相同。[Arch 软件包][arch] · [项目内安装脚本](../qemu/install-arch.sh)

输入是本项目 [serial.S](../qemu/serial.S)。测试入口使用 `virt-11.1`、单核 `cortex-a15`、128 MiB、TCG，将自编 ARM ELF 装入 RAM。按这次导出的设备树，首个 PL011 位于 `0x09000000`，窗口为 `0x1000`。程序通过 UART 写出一行固定标记，通过 A32 semihosting SYS_EXIT 正常退出，宿主同时检查完整串口字节和进程状态。默认时限 5 秒。输入仅为自编客体，构建临时文件位于 `s1/build/`。[运行器](../qemu/smoke.py) · [QEMU virt][virt] · [Arm semihosting][semi]

| 运行 | 实际可观察结果 | 状态 |
|---|---|---|
| 正常 ELF | 串口 `S1LAB_ARM_VIRT_OK` 加换行，退出 0 | QEMU_VERIFIED |
| 强制 0.000001 秒超时 | 标准错误 `QEMU timeout after 1e-06 s`，宿主终止并等待子进程，退出 124 | QEMU_VERIFIED（宿主超时路径） |
| `loader3` L1 建表切片 | QEMU 11.1.3 `-M none -cpu cortex-a7` 生成 4 张 16 KiB 恒等 Section 页表（16,384 字），与 Python 逐字节一致 | QEMU_VERIFIED |
| `program` 原厂 CRC32 切片 | Thumb `0x587938` 计算完整 90,225,664 B UPD 载荷得 `48830b6a`（另有空串/基准向量共 4/4 一致） | QEMU_VERIFIED |
| `zimage` 自解压切片 | 原厂 ARM 解压器输出完整 5,187,520 B Linux 3.18.18 内核，SHA-256 与 Python 一致 | QEMU_VERIFIED |
| 初代 DC-S1 原厂固件板级仿真 | 本页使用 `virt-11.1` 与 `none`。原厂整机冷启动由独立的 S1 专用 `-M mc892` 验收。 [零售启动](re-mc892-e2e-coldboot.md) | 本轮 `NOT_RUN` |

更多 `loader1/2/3`、`0x116` 启动窗口、`CPU3` `zboot` 唤醒邮箱（`0x80008000`）与 `Luminol/qemu/pvc03v.c` 板级差异详见 [MC892 启动链与 QEMU HLE](re-mc892-qemu-boot.md) · [HLE 运行器](../qemu/s1_hle_runner.py)。

## 板级证据

表中 S1 栏对应初代 DC-S1 的手册、更新说明或 MC892 V2.4 实际设备树。S5 栏是 Luminol 对 DC-S5 2.90 的模型和作者描述，材料固定在 `626d3726`。Luminol 将机器实现、QEMU 集成、输入/截图辅助和回归测试分开，L2 测部件，L3 测该 S5 模型的启动和显示。本轮未运行 S5 模型。Luminol 模型说明（`Luminol/qemu/README.md`） · [目录与测试对照](luminol.md)

| 组件 | 初代 DC-S1 的证据和未知项 | 对照来源 |
|---|---|---|
| SoC | 松下称 S1 的图像引擎为 Venus Engine（OFFICIAL）。MC892 的 DTB 根 compatible 为 panasonic,pvc03v，无 model。SoC 料号、芯片修订及完整片上设备表为 `UNKNOWN`。[松下发布资料](https://news.panasonic.com/jp/press/jn190214-1) · [固件基线](baseline.md) | `pvc03v` 是作者为 **S5** 定义的 QEMU 板型。S5 模型（`Luminol/qemu/README.md`） |
| CPU | DTB 只列 cpu@3，arm,cortex-a7、LPAE。物理总核数、各核分工与硬件复位入口为 `UNKNOWN` | S5 模型为四核 Cortex-A7，本轮通用板使用单核 Cortex-A15。S5 模型（`Luminol/qemu/README.md`） · [本轮运行器](../qemu/smoke.py) |
| 启动介质 | 更新容器有 53 项，Linux 启动参数指定 /dev/mtdblock0。物理启动介质类型、容量及分区映射为 `UNKNOWN`。公开更新包可由卡提供。[S1 更新页][fw] | S5 模型使用 132 MiB NAND 镜像。S5 模型（`Luminol/qemu/README.md`） |
| 内存 | DTB 声明 0x82000000 起 32 MiB、0x1f0000000 起 128 MiB。整机物理 DRAM 总量为 `UNKNOWN` | 128 MiB 是本次 virt 的显式参数。[本轮运行器](../qemu/smoke.py) |
| 定时器 | DTB 声明 SP804，0x7f02a000，27 MHz，IRQ 24/25 | S5 模型文档列出 SP804。S5 模型（`Luminol/qemu/README.md`） |
| 中断 | DTB 声明 Cortex-A7 GIC，reg 起点 0x70001000、0x70002000。表中各设备 IRQ 见[分区与设备树](firmware-container.md) | GICv2 来自 S5 模型。S5 模型（`Luminol/qemu/README.md`） |
| 拍摄存储 | S1 槽 1 XQD / 兼容 CFexpress B（1.3 起）、槽 2 SD，菜单支持双卡策略 `OFFICIAL`。DTB 的三个 SDHCI 节点中仅第三口启用。各槽与控制器的连接为 `UNKNOWN`，持续写速测试为 `NOT_RUN` | [S1 规格][spec] · [版本记录][fw] |
| 显示 | S1 有 OLED LVF、后屏、HDMI 监看 `OFFICIAL`。显示控制器及帧缓冲布局 `UNKNOWN` | S5 模型的 960×640 界面与软件显示单元只属于 S5。[S1 规格][spec] · S5 模型（`Luminol/qemu/README.md`） |
| 按键 | S1 的摇杆、拨盘、Fn 键及菜单操作 `OFFICIAL`。键矩阵、GPIO/ADC 接线 `UNKNOWN` | ADC/GPIO 键矩阵出自 S5 模型。[S1 手册][manual] · S5 模型（`Luminol/qemu/README.md`） |
| 传感器 | S1 35.6×23.8 mm 全画幅 CMOS、有效 24.2 MP `OFFICIAL`。芯片料号、逐行时序 `UNKNOWN` | [S1 规格][spec] |
| 图像处理 | S1 可以输出 RW2/JPEG、机内 RAW 转 JPEG、对 V-Log 应用监看 LUT `OFFICIAL`。ISP 寄存器、管线顺序、各阶段精度 `UNKNOWN` | [S1 RAW 处理][raw] · [S1 LUT][lut] |

上述 Linux 设备树为 `OFFLINE_VERIFIED`，另列 PL011、DWC3 与四通道 PCIe。树中没有 NAND、XQD 或显示节点。S5 模型里的 NAND、DMP GPU、syscon/GPIO 仍仅作对照。S1 的 `program` 与 `postboot1` 分别含 ThreadX 和 FreeRTOS 文本，内核版本为 Linux 3.18.18。机上 RTOS 分工为 `UNKNOWN`。样本通过外部 S1 密钥核验 46/46 个加密段。[MC892 全部设备与启动分段](firmware-container.md) · [容器检查器](../inspect_container.py)

[arch]: https://archlinux.org/packages/extra/x86_64/qemu-system-arm/
[virt]: https://www.qemu.org/docs/master/system/arm/virt.html
[semi]: https://github.com/ARM-software/abi-aa/blob/main/semihosting/semihosting.rst
[fw]: https://av.jpn.support.panasonic.com/support/global/cs/dsc/download/ff/dl/s1.html
[spec]: https://help.na.panasonic.com/answers/features-and-specifications-lumix-s-series-model-dc-s1/
[manual]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf
[raw]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=272
[lut]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=534
