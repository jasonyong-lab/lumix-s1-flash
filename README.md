# LUMIX S1 离机闪光研究

**[手上有初代 S1？来帮忙拍两组三连拍 →](https://github.com/jasonyong-lab/lumix-s1-flash/issues/1)**

已经装过 S1 Mod 的朋友，直接用你现在的版本就行。原厂固件也欢迎。拍一面墙，取下引闪器拍一组，装上再拍一组，回帖告诉我们实际拍了几张、哪几张亮了。两组没差别也很有用。

我平时用初代 S1 拍 Cosplay，灯放在机外，手动定功率。拍甩头发、转身这种动作，最在意两件事。按下去能不能赶上想要的那一瞬间？按住拍三张，后两张能不能跟上，灯有没有每张都亮？

这就是我想改 S1 闪光体验的原因。第一步先把时间量清楚。首张慢、连拍变慢、灯没跟上，拍出来都可能是错过了动作，但要改的地方差得很远。

**目前是诊断版 v0.1.0-alpha.1。** 目标机型为初代 Panasonic DC-S1（MC892，固件 V2.40）。新增功能通过了电脑测试和 ARM 仿真，还没上机验证。现在没有可直接刷入的升级包，也没有改动快门时序或解除连拍限制。

## 最想先弄清楚的一个问题

同一台 S1，手动对焦、机械快门，其他设置不动。第一轮取下引闪器，第二轮装上神牛 X3Pro O，确认单触点，离机灯用 M 档低功率。每轮按住快门拍三张。

**装上引闪器以后，第一张真的更晚曝光了吗？第二、三张之间又差了多少？**

我这边主要用 20–60 mm 和 V860II-S、N、C。你手上的灯或引闪器不同也欢迎来对照。灯组设成 M 只说明功率由你控制，不能据此判断热靴是不是单触点。没确认就写“不确定”。

普通对照结果直接放在[实测汇总帖](https://github.com/jasonyong-lab/lumix-s1-flash/issues/1)里，方便大家互相对照。如果某个设置一开就能稳定复现问题，欢迎[单独开个 Issue](https://github.com/jasonyong-lab/lumix-s1-flash/issues/new?template=flash-report.md)，我们可以在里面跟进复测。

## 现在能测到什么

| 你想知道的事 | 从哪里看 |
|---|---|
| 全按之后，机身多久开始处理 JPEG？ | 运行时的 SYS 菜单可以录一轮，回看全按到首个候选 JPEG 回调的时间，以及后面两段回调间隔。默认单位是计时器刻度（ticks）。 |
| 快门到底晚了多少，三张实际拍了多久？ | 需要独立记录全按和真实曝光时刻，再交给分析工具计算。只看 JPEG 回调推不出真实帧率。 |
| 灯是晚亮了，还是根本没亮？ | 如果同时记录了同步信号和各盏灯的光脉冲，就能分开算延迟和漏闪率。没测到的灯不会直接算成漏闪。 |

[机内操作与实拍方法](docs/flash-diagnostics.md) · [参与开发](CONTRIBUTING.md) · [原项目的 LUT、菜单和运行时](BASELINE.md)

## 没有相机也可以试试

在仓库根目录用 Python 3.12 运行。分析命令只依赖标准库。

```sh
python tools/usb_transport/flash_timeline.py examples/flash/abcd.json
python tools/usb_transport/flash_timeline.py --paired examples/flash/abcd.json
```

这里用的是[模拟数据](examples/flash/abcd.json)。第一条命令逐张看，第二条命令把同一轮的设置两两对照。

拿 A 和 B 举例，A 没装引闪器，第一张在全按后 40 ms 曝光。B 用单触点，第一张在 50 ms 曝光。报告里 `groups[0].contrasts["B-A"].delta_ms.full_to_exposure.median` 就是 10。这个数只用来核对算法，不能当成 S1 的实测延迟。

想看代码可以从 [C 回放示例](examples/flash/replay.c) 读起，再看[机内记录器](sdk/runtime/mnt_lut_v2/flash_trace.c)、[菜单回看](sdk/runtime/mnt_lut_v2/flash_panel.c)和[时间线分析](tools/usb_transport/flash_timeline.py)。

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
