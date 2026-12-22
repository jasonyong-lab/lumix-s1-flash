# MC892 V2.40 运行时插件

**`QEMU_VERIFIED`。** 两枚 Thumb-2 插件在从零售 NAND 启动的 Cortex-A7 客体中执行并返回。HUD 在 `0x08CBE800` 上改变 16,880/698,368 个可见像素，再由客体代码逐字节恢复。LUT 探针核对了 18/18 个 400 Mb/s ALL-Intra 画质槽。三次插件调用均命中返回断点，Data Abort 和 Prefetch Abort 各为 0/3。NAND 在启动前、每次加载前后及 QEMU 退出后使用同一 SHA-256。加载机制标注 `QEMU_RAM_LOADER` / `DIAG_SHIM`。 `HARDWARE_VERIFIED = 0`。

## 构建与调用

```sh
P=/home/user/github-project/lumix/s1/.venv/bin/python
NAND=/home/user/github-project/lumix/s1/build/e2e-logs/nand.img
RUN=/tmp/mc892-runtime-repeat
"$P" -B -m sdk.runtime.build_plugin sdk/runtime/plugins/live_hud_overlay.c --out "$RUN/plugins"
"$P" -B -m sdk.runtime.build_plugin sdk/runtime/plugins/live_lut_probe.c --out "$RUN/plugins"
"$P" -B -m sdk.runtime.demo --out "$RUN/live"
```

`demo` 启动指定的 MC892 QEMU 8.2.2 私有构建，默认以固定 `-bios` 零售 NAND 冷启动。它通过板模的 LCD/VD 接口提供显示定时，等待 DMP 目标与活跃层对应，然后依次执行 HUD 和 LUT 探针。抓帧和遥测写入输出目录，程序退出时回收自己启动的 QEMU。

已有实例需暴露两个本机 Unix socket，使用 `-qmp unix:qmp.sock,server=on,wait=off` 和 `-gdb unix:gdb.sock,server=on,wait=off`。在独占调试连接、显示层就绪且 CPU0 可暂停在 SVC 或 SYS 模式时执行下列命令。加载器对照两个 socket 的 Linux 对端 PID、QOM 板型和进程 `-bios` 路径，再用只读文件句柄核对 NAND。

```sh
"$P" -B -m sdk.runtime.qemu_loader "$RUN/plugins/live_hud_overlay.mc892p" \
    --qmp /path/to/qmp.sock --gdb /path/to/gdb.sock --nand "$NAND" \
    --out "$RUN/hud" --capture
```

默认在同一暂停窗口内绘制、抓帧、切换恢复。`--keep-hud` 让 QEMU 恢复时保留已绘的像素，后续原厂重绘可以覆盖这些像素。`DRAW`、`RESTORE` 和 `TOGGLE` 共用该暂停窗口的 RAM 备份。加载器面向本机调试实例和使用者信任的插件，C ABI 的 `caps` 用于选择板级预检和参数。

## 文件格式和 SDK

`arm-none-eabi-gcc` 以 freestanding、Cortex-A7、Thumb-2、AAPCS32 soft-float、`-fPIC` 和 `-nostdlib` 编译。`arm-none-eabi-ld` 在 VMA `0` 与 `0x20001000` 分别链接同一对象，验证无未定义符号和残留重定位，并逐字节比较 `objcopy` 提取的平坦映像。绝对内部指针造成的不同字节会拒绝构建。正常产物包含 `.mc892p`、ELF、map 及各自 SHA-256 的 JSON。ELF 的入口最低位为 1，映像中入口位于 48 B 头之后。

| 头字段 | ABI 1 约定 |
| --- | --- |
| `magic`、`abi_version`、`firmware_id` | 8 B `MC892PLG`、LE16 `1`、12 B `MC892_V240` 加零填充。其余字段见 C 定义 |
| `image_size`、`entry_offset`、`bss_size` | 映像含头且最多 16 KiB。入口偏移相对头起点，最低位标记 Thumb。BSS 独立清零，最多 16 KiB。映像结束点按 16 B 对齐 |
| `caps` | 位 0 为 HUD，位 1 为 LUT，位 3 为视频 |
| `result_struct`、`result_size` | `MRT1`、784 B。最多保留近期 32 条记录，记录含序号、类型及四个 LE32 值 |

插件声明 `MC892_RT_PLUGIN(caps)` 和 `mc892_plugin_entry(context, result)`。`r0/r1` 分别传 36 B 上下文与结果缓冲地址，`r0` 返回状态码。客体写入结果后以标记提交，宿主对照返回码和环中序号。头文件复用 ABI 里的 tick、TCB、能力位和 V2.40 函数表，提供有界像素指针、TCB 身份核对及 `AVIO_ReadLUTFile`、`eglSwapBuffers` 的类型化 Thumb 入口。原厂调用仍依赖各自的执行上下文。[运行时 C ABI](../sdk/runtime/mc892_rt_plugin.h) · [已有 V2.40 SDK](../sdk/include/mc892_sdk.h)

## 暂存 RAM 与退出条件

暂存区为 `[0x17FE0000, 0x18000000)`，位于板模低 DRAM 末端，在原厂域 2 缓存窗口 `0x16100000` 上界之外。加载器逐次确认全区为零，且四核的暂停 PC/SP 均未落入该区或同 RAM 后端的 `0x97FE0000` 别名，随后保存并最终回写原字节。该租用仅用于这次暂停。[QEMU 板模](../qemu/mc892_board.c) · [RTOS 地址域与 MMU](re-mc892-rtos-abi.md)

| 运行区 | 起点或区间 |
| --- | --- |
| 平坦映像与 BSS，合计上限 32 KiB | `0x17FE0000` |
| 上下文、结果环、Thumb 返回断点 | `0x17FE8000`、`0x17FE8040`、`0x17FE8800` |
| HUD 像素备份 | `[0x17FE9000, 0x17FFD000)` |
| 256 B 栈哨兵及栈顶 | `0x17FFD000`、`0x17FFFFF0` |

实测 CPU0 为 Secure SVC。`SCTLR=0x00C5187D`、`TTBR0=0x00120000`、`TTBR1=0`、`TTBCR=0`、`DACR=0xFFFFFFFF`。物理 `0x001205FC` 的 L1 描述符 `0x17F11C02` 将此区恒等映射在 1 MiB section 内，故此映射在 L1 终止。属性为 `AP=3`、域 0 manager、`XN=0`、`PXN=0`、`TEX/C/B=1/0/0`（Normal non-cacheable）。QMP 独立复核区间两端。短描述符解析覆盖 L1 section 和 L2 coarse 页，应用 AP、访问标志、域、XN/PXN 与 SCTLR 的执行限制。加载前同样检查插件将访问的 TCB、状态、表和显存区间。

QMP 暂停全核，GDB 将 CPU0 的 PC、SP、LR 和 CPSR 置为 Thumb 调用现场，在原寄存器 bank 内屏蔽 A/I/F。仅 CPU0 执行插件。硬件断点捕获预期返回 PC 及异常向量。正常退出核对 SP、模式、CP15 和故障寄存器，恢复 CPU0 核心寄存器，再逐核复核 `r0`–`r15` 与 CPSR，并复核 CPU0 的 34 个 VFP 寄存器及全部 128 KiB 暂存 RAM。异常或超时后保留暂停状态供诊断。隔离测试覆盖 Data Abort 向量、可见寄存器恢复和 RAM 回滚。

## 零售 QEMU 实测

本轮证据目录为 `/tmp/mc892-p7c1-run/verified/`。`telemetry.json` 包含两次加载的映像摘要、CP15 和地址翻译、逐条结果、画面摘要及恢复结果。`nand-sha256.json` 记录原始 NAND 在冷启动前和 QEMU 退出后的校验。

| 观测 | 结果 |
| --- | --- |
| 零售输入 | QEMU SHA-256 `794a7f1ea5e5b648fb108e34b5a4259002247728a2e803c3e185e517b36038f1`。NAND 前后 SHA-256 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414` |
| DMP 与抓帧 | 层型 6，PA0/PA1 同为 `0x08CBE800`，1024×682 RGBA，步幅 6400 B。采样时 40/101 个已配对作业进入光栅化，共 797,577 次像素写入。另一已观测缓冲 `0x09411800` 也可通过活跃层和 DMP 目标经预检选中 |
| HUD | `hud/before.png` 显示原厂时区提示。`hud/after.png` 增加 tick、活体和就绪槽数、模式、状态灯及四角框。现场读取 tick 684，294/294 活体，3/294 ThreadX ready，119/294 厂商活跃，模式 944，状态字 `0x00000F00` |
| 切换恢复 | `hud/restored.png` 与 `hud/before.png` 相同。紧排 RGBA 的恢复前基线与恢复结果的 SHA-256 均为 `321d3d03dfe5dbee9c59a3d528c5b04c77b82ed0999ffba4f8846266767d35ef` |
| LUT 与模式 | 读取 `AVIO_ReadLUTFile` Thumb 入口 `0x0056C58F`，半字 `E92D 4FF0`，以及 `0x026CE0FC` 的 4 个槽指针。对 18/18 个 QID 核对分派槽、运行期 UI 行、格式数据和两套时钟的编码数据。解析器调用和实体机录制为 `NOT_RUN` |
| 返回与恢复 | 入口 PC `0x17FE0030`，返回停点 `0x17FE8800`。三次调用均以状态 0 返回。两次加载结束后均恢复运行，后续采样 tick 从 724 增至 1075。此轮在 RTOS 首帧阶段运行插件，CPU3 两次后续样本 PC 均为 `0x3A0` |

完整 S1–S4 的冷启动和 Linux 根挂载证据见同构建的 [Phase 6 验收](re-mc892-phase6-signoff.md#零-shim-零售收据)。400M 各行的静态坐标见 [视频表](re-mc892-video-sfu2.md#all-intra-与-hdmi-raw)。

隔离回归在同型号 QEMU 上使用无 NAND 的最小页表与合成 RTOS、显存和视频表夹具。测试覆盖真实编译和重建一致性、格式拒绝、L1/L2 验证、NAND 守卫、环边界、两枚插件执行、恢复和异常路径。[运行时测试](../sdk/tests/test_runtime_arm.py)
