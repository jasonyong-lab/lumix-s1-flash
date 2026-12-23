# LUMIX DC-S1 离机闪光时序诊断

本项目在初代 Panasonic DC-S1 的 RAM 运行时中记录快门按键和 JPEG 处理事件，配合外部曝光、同步及光脉冲测量，定位离机引闪时的首张延迟、连拍间隔变化和漏闪。

**v0.1.0-alpha.2（开发中）** 面向 MC892 V2.40。新增严格配对、分段曝光统计、逐指标缺帧原因和 S1FT v2 诊断字段；主机、ARM 回调和离线仿真已通过回归。新增诊断功能尚未完成实机验证。本版本不修改快门时序、热靴协议、回电等待或连拍上限，不提供可刷写的固件包。

[实测数据征集 #1](https://github.com/jasonyong-lab/lumix-s1-flash/issues/1) · [采集与分析](docs/flash-diagnostics.md) · [下一阶段开发计划](docs/flash-alpha2.md) · [离线研究边界](docs/flash-offline-research.md) · [Windows QEMU 构建](docs/flash-qemu-win-build.md) · [Codex 验收清单](docs/codex-acceptance.md) · [贡献指南](CONTRIBUTING.md)

## 验证目标

优先验证单触点、M 档定功率条件下的机身行为。基准组合为神牛 X3Pro O、离机 V860II-S / N / C 和 LUMIX S 20–60 mm。各灯型独立测试。其他器材的结果单独分组。

| 观测项 | 所需数据 | 输出 |
|---|---|---|
| 机内处理时序 | 按键事件、驱动模式变化、JPEG 编码入口回调 | 全按至首个候选回调的时间、相邻回调间隔、模式变化；默认单位为 ticks |
| 首张曝光延迟和连拍速度 | 可比较的全按与实际曝光时间戳 | 首张延迟、两段曝光间隔、三帧平均帧率、逐指标缺测原因 |
| 离机闪光响应 | 机身同步参考、各灯主闪光脉冲 | 同步至主闪延迟、逐灯漏闪率、三帧出光完整性 |

JPEG 回调可能包含预处理、重试或预览图。默认不把低于 4 MP 的回调当作测量帧；显式指定尺寸时才允许非默认分辨率。灯组使用 M 档也不代表热靴已切换为单触点。

## 实机测试

原厂固件和已有 S1 Mod 均可参与基础对照，无需更新。在固定机位、手动对焦和机械快门条件下，对比取下引闪器与安装引闪器的三连拍。记录实际照片数和每张的亮暗。请将同一设备的成对结果提交到[实测汇总帖](https://github.com/jasonyong-lab/lumix-s1-flash/issues/1)。稳定可复现的异常可[单独提交](https://github.com/jasonyong-lab/lumix-s1-flash/issues/new?template=flash-report.md)。

## 离线分析

在仓库根目录使用 Python 3.12 运行。分析工具仅依赖标准库。

```sh
python tools/usb_transport/flash_timeline.py examples/flash/abcd.json
python tools/usb_transport/flash_timeline.py --paired examples/flash/abcd.json
python tools/usb_transport/flash_timeline.py --paired --strict examples/flash/abcd.json
```

[示例输入](examples/flash/abcd.json)使用合成数据。默认配对保留 Alpha 1 的历史口径；`--strict` 会按测试者、设备、采集批次、条件和固定控制域隔开样本，并分别输出 `full_to_exposure`、`gap_12`、`gap_23` 与 `actual_fps`。缺第二帧时不得跨帧计算相邻间隔，缺第三帧时仍保留首张和第一段有效间隔；未测项保持 `null`，不会补零。示例中的首个 B−A 首张差值为 10 ms，仅用于验证算法。传入 `--hz` 时，毫秒制 `cdu_gaps` 附带 `cdu_gap_grid`，仅检验 S5 的 59.94 Hz VD 假设（默认 VD=1000/59.94 ms、容差 1 ms），不是 S1 实测结论。

## 模块索引

- [事件记录器](sdk/runtime/mnt_lut_v2/flash_trace.c)与[机内回看](sdk/runtime/mnt_lut_v2/flash_panel.c)
- [S1FT 解码与时钟标定](tools/usb_transport/flash_trace.py)和[外部时间线分析](tools/usb_transport/flash_timeline.py)
- [主机回放示例](examples/flash/replay.c)与[原项目功能记录](BASELINE.md)
- [Alpha 2 交接断点](docs/flash-alpha2-handover.md)

## 构建和验证

需要 GNU Make、原生 GCC、Arm GNU Toolchain 13.3.Rel1 的 `arm-none-eabi-*` 工具及 Python。Windows 可用 MinGW 的 `mingw32-make` 代替 `make`，并确保 `gcc` 和 `cc` 均在 PATH 中。

```sh
python -m pip install pytest unicorn==2.1.4
make -C sdk/runtime/mnt_lut_v2 -j4
python -m pytest -q tools/usb_transport/tests tools/ui_engine/test_s1_ui.py
```

只跑离线对照和录制器回放时，可以跳过 ARM 构建及 Unicorn，保留原生 GCC 和 pytest。

```sh
python -m pytest -q tools/usb_transport/tests/test_flash_timeline.py tools/usb_transport/tests/test_flash_examples.py
```

运行时产物在 `sdk/runtime/mnt_lut_v2/build/`。构建清单包含本机路径，换目录后应在新目录重建。此仓库不包含可直接刷入的固件、任何设备备份或密钥。部分历史研究测试依赖自备的原厂资料，未纳入本版闪光回归。

## 来源与许可

项目基于 DC-S1 运行时，并参考 [LumiMod/Luminol](https://github.com/LumiMod/Luminol) 的 DC-S5 工作。感谢原作者和所有测试者。除独立标注的文件外，本发布版本采用 [MIT](LICENSE)。保留 [Luminol 的 MIT 许可和署名](LICENSES/Luminol-MIT.txt)，Copyright (c) 2026 LumiMod。带有 GPL-2.0-or-later 标识的 QEMU 文件继续适用其[原许可](LICENSES/GPL-2.0.txt)。相机及灯具品牌属于各自权利人。
