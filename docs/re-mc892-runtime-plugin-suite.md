# DC-S1 V2.40 QEMU 运行时插件套件

**`QEMU_VERIFIED`**。四枚 Thumb-2 插件在同一次零售 NAND 冷启动中完成 6/6 次调用。新 HUD 改变 8,175/698,368 个可见像素，来宾逐字节恢复原帧。四能力审计的 21/21 条记录与暂停时的 RAM 独立核对一致。整次 QEMU 异常日志中，RTOS 的 CPU0–2 共 0 次 Data Abort 和 0 次 Prefetch Abort。NAND 前后 SHA-256 一致，原厂 RTOS 恢复后 tick 从 4,062 增至 4,243。

当前 `sdk/runtime/plugin_suite.py` 的默认执行入口固定使用 Phase 6 的 QEMU SHA-256 `794a7f1ea5e5b648fb108e34b5a4259002247728a2e803c3e185e517b36038f1`。Phase 7 使用自己的构建摘要独立复验，收据位于 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-phase7-final-signoff/runtime-suite-final/telemetry.json`。 [Phase 7 验收](re-mc892-phase7-signoff.md) · [当前复跑](re-mc892-reproduce.md)

## 现场观测

| 项目 | 本次零售 QEMU 读出 |
| --- | --- |
| 成像 HUD | 活跃 DMP 扫描层 6，帧缓冲 `0x08CBE800`，1024×682 RGBA，步幅 6,400 B。2.39:1 构图区域为 `(0, 127, 1024, 428)`。徽标显示模式 944、tick 4,062、QEMU 电池 ADC 模拟输入 848、`uiTSK239` 的保存 SP 距栈底 16,040 B。徽标使用十六进制。 |
| 警示线与亮度 | Cortex-A7 在绘制前以 8 像素步长读取合成 OSD 的 RGB，使用整数亮度 `(54R + 183G + 19B + 128) >> 8`。阈值 180 命中 291/11,008 个样本，画出 7 个稀疏斑马标记。 |
| 400 Mb/s ALL-I | 现有探针通过 18/18 条格式与编码链。新审计读取 RAM 中 18/18 条 UI 属性、源 QID 212、选中 QID 54、时钟选择 0、模式字节 11 和子状态 22。所选 NTSC 模板匹配 0/18 个 400M QID。 |
| 录制预算与热保护 | 录制上下文、计算秒数、生效秒数、预算和累计 tick 均为 0，反映待机快照。独立的 `NOTIFY_OVERHEAT` 记录及名称与原厂摘要一致，录制额度槽和属性记录在各次调用前后保持相同。 |
| LUT | `AVIO_ReadLUTFile` 的 Thumb 入口为 `0x0056C58F`。4/4 个目标指针等于原厂槽地址，4/4 个槽头为零，8/8 个 bank 描述符为空。来宾读取槽头前核对固定地址，描述符指针只作为报告数据。 |
| DMP / EGL | 原厂回调槽 `0x04795DB8` 为零，EGL display/surface 字均为零，扫描待处理字为 2。取证保留 EGL 与 DMP 的 Thumb 入口、原厂队列字、扫描层及光栅统计。 |

**`QEMU_RAM_LOADER`**。HUD 核对原厂 pre-swap 入口及 RAM 槽，选择同时出现在 DMP 渲染目标与活跃扫描层的缓冲区。在同一暂停窗口执行来宾绘制、QMP 抓帧和来宾回滚。两枚 HUD 都恢复了原始可见字节，加载器复核四核寄存器和 128 KiB 暂存 RAM。该启动画面的原厂 pre-swap 回调执行为 `NOT_RUN`，画面证据来自活跃 DMP 扫描缓冲区。16:9 和 4:3 的几何以及最密斑马图案经 Cortex-A7 测试覆盖。

**`DISASM_VERIFIED`**。在内存核验原厂 UPD 头、成员 SHA-256、6 个 ARM 组件和 28/28 个 Thumb 入口前 8 B 的摘要。冷启动等待 postboot3 的 6 个录制入口写入 RAM，再读取 28/28 个现场入口并匹配离线摘要。四枚插件的平坦映像、ELF 和 map 逐项核对 SHA-256，构建器在两个 VMA 复核 Thumb 入口和位置无关性。入口契约与 LUT bank 网格依据上游注册表。 [钩子取证](re-mc892-plugin-hooks.md) · [运行时 ABI](re-mc892-runtime-plugins.md) · [注册表](../sdk/registry/hooks_v24.json)

**`HARDWARE_VERIFIED = 0`**。本次未启动编码、VLT 解析、LUT 上传、高温或低电停录、升级器及机身测试。热保护优先级为 `NOT_RUN`。模拟 ADC 是板模型输入，栈徽标使用 `uiTSK239` 保存的 SP。亮度统计取自合成 OSD。

## 构建、核验和运行

在仓库根目录执行。运行命令使用指定 Phase 6 QEMU 的已核验二进制与固定零售 NAND，启动独占的本机 Unix QMP 和 GDB 套接字，结束时回收 QEMU。为每次取证指定一个空目录。

```sh
py=/home/user/github-project/lumix/s1/.venv/bin/python
"$py" -B -m sdk.runtime.plugin_suite build --out /tmp/mc892-p7c2-build
"$py" -B -m sdk.runtime.plugin_suite verify --plugins /tmp/mc892-p7c2-build
"$py" -B -m sdk.runtime.plugin_suite run --out /tmp/mc892-p7c2-repeat \
    --aspect 2.39:1 --zebra-threshold 180
"$py" -B -m unittest discover -s sdk/tests -v
```

`--aspect` 接受 `2.39:1`、`16:9` 和 `4:3`。提供 `--zebra-threshold` 后，来宾统计 0–255 阈值以上的样本并绘制稀疏标记。省略时只绘制构图线和状态徽标。原厂包和密钥路径可通过 `--firmware` 与 `--key-file` 指定。解密组件停留在进程内存。板模型通过只读 `-bios` 输入加载零售 NAND，宿主检查文件身份和 SHA-256。

## 回执

最终回执位于 `/tmp/mc892-p7c2-run/final/`。两枚 HUD 各保留 `before.png`、`after.png` 和 `restored.png`。四能力审计在 `live_cap_audit/entry.mrt1` 写出 784 B 的小端 ABI 1 结果，其中 21 个 24 B 事件各含序号、类型和四个字段。所有调用的二进制结果及摘要、解码字段、四核异常分布与 93 个受保护范围的摘要可从 `telemetry.json` 核对。

原始异常记录为 `exceptions.log`，静态摘要为 `firmware-verification.json`，NAND 回执为 `nand-sha256.json`。NAND SHA-256 为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。四枚插件运行前后逐项核对热属性、录制预算、EGL 回调槽以及选定的电源与升级器入口指令，并复核 QEMU 电池和电源开关输入。测试包含 NAND-free Cortex-A7 夹具和独立的零售启动。 [套件 CLI](../sdk/runtime/plugin_suite.py) · [成像 HUD](../sdk/runtime/plugins/live_frame_hud.c) · [四能力审计](../sdk/runtime/plugins/live_cap_audit.c) · [测试](../sdk/tests/test_runtime_suite.py)
