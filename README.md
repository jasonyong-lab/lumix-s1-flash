# FLASH.S1P · 把 LUMIX S1 的离机闪光拆成数字

**[![Flash diagnostics](https://github.com/jasonyong-lab/lumix-s1-flash/actions/workflows/flash.yml/badge.svg?branch=main)](https://github.com/jasonyong-lab/lumix-s1-flash/actions/workflows/flash.yml) [![Release](https://img.shields.io/github/v/release/jasonyong-lab/lumix-s1-flash?include_prereleases&label=release)](https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.1.1-beta) ![状态](https://img.shields.io/badge/真机-未验收-orange)**

**回电、连拍亮度、机内时序——一个 20,260 字节的卡端插件，外加一个单文件离线查看器。**

给初代 LUMIX DC-S1（MC892 / V2.40）。它跑在 [qh7574](https://github.com/qh7574) 的 [lumix-s1-devkit](https://github.com/qh7574/lumix-s1-devkit) 机内引导与 [Lutista+](https://github.com/qh7574/s1-mod-lutista-plus) Core 之上。不抢快门、不改热靴、不替你按灯；它把 S1 离机闪光里最难看清的三件事变成可测、可对照、可导出的数字。

![FLASH.html 离线查看器：连拍回看界面，画面为合成演示数据](docs/flash-s1p-viewer.png)

<p align="center"><b><a href="https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.1.1-beta">下载 v0.1.1-beta</a></b> · <a href="plugins/flash_s1p/QUICKSTART.txt">三分钟上手</a> · <a href="plugins/flash_s1p/README.md">完整说明书</a> · <a href="plugins/flash_s1p/DEVELOPMENT.md">构建与测试</a></p>

## 离机闪光，不该只剩「好像有一张没闪」

装上引闪器后，第一张是不是慢了？连拍是卡在灯回电，还是卡在机身？三张里有一张暗，是漏闪、回电不足，还是画面本来就有明暗变化？全按之后，机身什么时候才把 JPEG 主图交出来？

FLASH.S1P 不替这些现象下结论。它把判断需要的原始量交到你手里：

| 黑盒 | 机内怎么做 | 你得到什么 |
|---|---|---|
| **灯的回电** | 「连拍配灯」按你的目标帧率、当前 M 档灯功率和 ISO，逐档用灯自己的试闪键加相机 SET 做三次回电计时。取最慢一次加 10% 余量、补齐到 50 ms，在测得住的功率档里找变动最小的方案。 | 每档三条计时；建议试拍的功率 / ISO 组合，或诚实的 `NEED TEST` / `TOO SLOW`。另有「手动降功率」做 1–3 档的等效亮度换算。 |
| **连拍的亮度** | 可选开启「连拍亮度」。只对通过 SDK 验证的、单片连续未缓存的主图候选读中央 8 × 8 个 Y 样点；记录均值、接近暗端和亮端的点数，以及关闭 / 有效 / 缓存 / 布局 / 范围状态。 | 三张连续照片的机内亮度对比。只看均值和异常点，不把 Y 值差硬说成 EV 或漏闪。 |
| **机内时序** | 2.4 完整模式下校准物理快门，记录按键起点、「全按 → 首个 JPEG 主图候选」、相邻候选间隔、A/B 差值；可选做最多约 5 秒的机械快门事件观察。2.3 兼容模式先用 JPEG 回调起算。 | 逐段 TK 读数、带完整校验的 `FLxxxxxx.SFT` 日志，以及「拍摄节奏」的一次到期 HUD 提示（默认关闭，到点不拦快门）。 |

**电脑端不用装任何东西。** 双击 `FLASH.html`，可以直接选同机位的三张 JPEG 做「三张照片」亮度对照，也可以导入 `.SFT` 做 A/B 回看、事件筛选和 CSV 导出。查看器完全在浏览器内运行，不上传文件；「安装检查」还会在动卡之前核对 `S1_DK.BIN`、`S1_PLUG.LST`、插件摘要和槽位冲突。

## 谁的地基，以及为什么基座更新后它还能用

这不是另一个一体式固件。FLASH 是一份独立的槽 4 `.S1P` 插件，**没有把自身改动写进上游**：

- **机内引导**：[qh7574/lumix-s1-devkit](https://github.com/qh7574/lumix-s1-devkit)。
- **卡端 Core 与 SDK API**：[qh7574/s1-mod-lutista-plus](https://github.com/qh7574/s1-mod-lutista-plus)（Lutista+）。感谢作者把按键、照片回调、UI、调度、KV 和真实时基做成了可用的 ABI。
- **升级基座，不用重编插件。** 同一份 **20,260 字节的 `FLASH.S1P`（SHA-256 `691341f7…9a6e28`）**，一字未改，分别跑过 Lutista+ Core **2.3** 与 **2.4** 的 ARM Core：

| 运行时 | 同一份 `FLASH.S1P` 表现 |
|---|---|
| **Core 2.3 兼容模式** | 手动回电测时、功率与 ISO 换算、配灯、JPEG 回调起算、主图候选间隔、读亮度、回看和导出照常工作；只有 JPEG 数据，没有物理快门校准与按键起算。 |
| **Core 2.4 完整模式** | 同一文件直接启用物理快门校准、按键起算、全按到 JPEG、A/B 差值、松开后静默停录与可选快门事件观察。2.4 的新接口加在 SDK 表尾。 |
| 更低、不同主版本或缺 API | 拒绝初始化，由 Core 回滚；安装检查遇到未知的新 Core 会停止合并。 |

插件先读 SDK 版本和结构长度，只使用旧表里已经存在的函数；2.3 下不会去碰 2.4 的追加字段，缺的功能给出「需 Core 2.4」而不是乱用指针。因此从 2.3 升到 2.4 时保留插件文件即可。**未来版本若保持同一套表布局、回调语义、机型地址和槽 4，就可以继续加载；未发布的版本不作保证。** 声称当前版本可以稳定套用，是因为上面两个确切的上游提交各跑了一整套 ARM 集成和升级回归，不是因为「接口应该差不多」。

> [!IMPORTANT]
> **0.1.1-beta 只通过了离线与仿真验证，真机尚未验收。** 上面的 2.3 → 2.4 结论来自 Unicorn Cortex-A7 中运行原样编译的上游 Core 与真实待发布 `.S1P` 的硬证据；不是相机实测。仓库没有连接或刷写任何相机。没有证据表明本插件能缩短机身曝光延迟、提高实际连拍帧率或减少漏闪；它也不改快门等待、热靴协议、原厂连拍限制或相机曝光设置。提示基于计时，拍照前请看实际灯态。首次真机试用请先做无插件 / 插件空闲 / 记录开启的对照，并先读[完整说明书](plugins/flash_s1p/README.md)。

## 下载与上手

**发行页：[v0.1.1-beta](https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.1.1-beta)**

| 资产 | 用途 |
|---|---|
| `FLASH.S1P-0.1.1-beta.zip` | **完整包（47 个成员）**：插件、独立离线查看器、快速上手、完整说明书、许可、源码、测试、上游 SDK 头文件。解压后从包内源码还能重建逐字节相同的插件。 |
| `FLASH.S1P` | 只拷卡用的 20,260 字节插件本体，固定槽 4，Thumb 入口 `0x00E90001`。 |
| `FLASH.html` | 单文件离线查看器与安装检查器；可脱离插件先在电脑上使用。 |
| `SHA256SUMS.txt` | 上述三件资产的 SHA-256。 |

```text
691341f7ea6b66e0595e71c5dd7176d1427ac051b2e94aa67a02bdcfee9a6e28  FLASH.S1P
```

**只在电脑上用（无需刷机）**：下载并双击 `FLASH.html` →「三张照片」→ 选同一机位、同参数的三张 JPEG；或「拍摄记录 → 查看模拟数据」先熟悉 A/B 回看。演示数据均已标为模拟，和真实文件分开。

**装到已有 Lutista+ 的测试机**：先关机、备份整个测试卡，打开 `FLASH.html` 的「安装检查」，同时选卡根目录的 `S1_DK.BIN`、`S1_PLUG.LST` 和所有 `.S1P`；把合并清单保存为无 `.txt` 后缀的 `S1_PLUG.LST`，再与包顶层的 `FLASH.S1P` 放进卡根目录。不要把整个包丢进卡里，也不要把 `.S1P` 当固件更新。开机后从「设置（扳手）→ 其他 → 在线使用手册」进入 **FLASH** 页。撤回时恢复原清单并移走新增插件。每一步、每条异常提示和每个功能的使用边界都在[完整说明书](plugins/flash_s1p/README.md)中。

## 验证到什么程度

| 层面 | 状态 |
|---|---|
| 原生 C 引擎 | 边界、回绕、非法按键、丢事件、6,144 组功率选择、9,851 个舍入用例、64 × 512 并发行，全部通过。 |
| ARM Core 集成 | **17 项**：用上游源码构建的 Core 与待发布的真实 `FLASH.S1P` 同跑，覆盖装载、菜单、按键、快门、JPEG 亮度、A/B、导出、失败回滚、损坏与冲突。 |
| 基座升级 | **2 项**：同一 SHA-256 的插件在 Core 2.3 与 2.4 下分别导出 3 / 7 条事件、通过回看校验；另用只加长表尾的合成 ABI 证明可以向前兼容地忽略未知扩展。 |
| 查看器与安装检查 | Node 8 项 + 跨版本 1 项；无头 Chrome 在 1360×1140、1250×775、1230×875、1180×860、400×915 五个视口通过，含窄屏、JPEG、清单合并与独立临时浏览器配置。 |
| 一键复跑 | `python -B verify.py --sdk <sdk24> --compat-sdk <sdk23> --web`。本地 Windows 全项通过；GitHub Actions 在 Ubuntu 上复跑同一离线回归（不含需要本机浏览器的 `--web` 部分，见页首状态徽章）。 |
| **真机** | **未验收。** 无可声称的提速、帧率、漏闪改善或长期稳定性数据。 |

发布脚本 `release.py` 会重跑全部门禁，再组装查看器、打 zip、把 zip 解到干净目录，用包内源码独立重建并逐字节比较 `FLASH.S1P`。复跑方法、ABI、SFT1 格式和只读地址依据见[开发文档](plugins/flash_s1p/DEVELOPMENT.md)。更早的 Alpha 2 研究、单触点 M 档诊断方法、固件取证与证据边界仍在[诊断文档](docs/flash-diagnostics.md)、[离线研究笔记](docs/flash-offline-research.md)和[仓库交接](HANDOVER.md)中。

## 仓库地图

| 路径 | 内容 |
|---|---|
| [`plugins/flash_s1p/`](plugins/flash_s1p/) | **本版主角**：C 插件、SFT 解析与导出、离线查看器、测试、构建和发布脚本。 |
| [`sdk/runtime/mnt_lut_v2/`](sdk/runtime/mnt_lut_v2/) | 早期独立 Stage-2 记录器。它与 Lutista+ 的 Stage-2 地址重叠，**不要同机并用**；历史数据与研究仍保留。 |
| [`tools/usb_transport/`](tools/usb_transport/) | 外部曝光 / 同步 / 光脉冲时间线、严格 A/B 配对与离线分析。 |
| [`docs/`](docs/README.md) | 固件容器、MC892 QEMU、插件 ABI、闪光机制与证据边界。 |
| [`qemu/`](qemu/) | MC892 板级模型和板级回归；模型没有光学、快门、热靴或灯态，测试会主动断言这一点，免得把模型输出误当闪光结论。 |

## 来源与许可

本仓库新增的 FLASH 插件、查看器、测试和脚本采用 **GPL-2.0-only**（见发行包 `COPYING`）。随包 SDK 头文件来自 Lutista+ 指定提交，保留上游 GPL-2.0-or-later 许可与声明；上游 Core、devkit、原厂固件、机身备份和密钥**不在**包内。仓库既有的独立研究工具沿用各自的 [MIT](LICENSE) / [Luminol MIT](LICENSES/Luminol-MIT.txt) / [GPL-2.0](LICENSES/GPL-2.0.txt) 声明。与 Panasonic、Lumix 或任何闪光灯厂商无官方隶属关系。

有实测、反例或兼容性报告？欢迎在 [Issue #1](https://github.com/jasonyong-lab/lumix-s1-flash/issues/1) 按设备与固件版本提交对照轮次，或直接提 PR。**请先看边界，再信数字；也请把真机结果带回来。**
