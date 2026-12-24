# FLASH.S1P · LUMIX DC-S1 离机闪光数据记录插件

**[![Flash diagnostics](https://github.com/jasonyong-lab/lumix-s1-flash/actions/workflows/flash.yml/badge.svg?branch=main)](https://github.com/jasonyong-lab/lumix-s1-flash/actions/workflows/flash.yml) [![Release](https://img.shields.io/github/v/release/jasonyong-lab/lumix-s1-flash?include_prereleases&label=release)](https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.1.1-beta) ![状态](https://img.shields.io/badge/真机-未验收-orange)**

**它专门做一件事：把 DC-S1 离机闪光时的机内数据记下来。** 一个 20,260 字节的卡端插件在相机里记录，导出一张 `.SFT` 到 SD 卡；电脑上的单文件 `FLASH.html` 负责离线回看、A/B 对照和导出 CSV。最后把原始日志发到 GitHub Issue，供项目定位问题。

> [!IMPORTANT]
> **v0.1.1-beta 是诊断数据记录工具，不是提速或修复补丁。真机尚未验收。** 它不改快门等待、热靴协议、原厂连拍限制或曝光设置，也没有证据表明它能降低曝光延迟、提高实际帧率或减少漏闪。项目最终目标——查明并直接解决 S1 的闪光问题——目前还没有达成；这一步先把可供对照的机内数据记准、导出、收回来。

<p align="center"><b><a href="plugins/flash_s1p/DATA.md">用法 · 导出 · 回传（完整步骤）</a></b> · <a href="plugins/flash_s1p/QUICKSTART.txt">三分钟上手</a> · <a href="plugins/flash_s1p/README.md">完整说明书</a> · <a href="https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.1.1-beta">下载 v0.1.1-beta</a></p>

## 数据流：从哪里记，导到哪里，发到哪里

```text
机内记录（FLASH 页 →「开始或停止记录」）
        │
        │ 机内选「导出到卡」→ 写到 Core 启动盘根目录
        ▼
卡根目录\FLxxxxxx.SFT  （原始记录；不是照片目录 DCIM）
        │
        │ 读卡，手动复制到电脑
        ▼
双击 FLASH.html →「拍摄记录」→「导入 .SFT」→ 回看 / 选 A 对照
        │
        ├─「导出事件 CSV」→ 浏览器默认下载目录的 FLASH-<CRC>.csv
        │
        └─ 回帖附件 → GitHub Issue #1（需要你亲手上传；插件不会自动上传）
```

| 你要的 | 怎么产生 | 去了哪里 |
|---|---|---|
| **原始记录 `.SFT`** | 机内停录后选「导出到卡」，分两次短按 SET 确认 | **相机 SD 卡根目录** `FLxxxxxx.SFT`；然后自己复制到电脑 |
| **事件 CSV** | `FLASH.html` 选中一条记录，点「导出事件 CSV ↓」 | **浏览器默认下载文件夹**，文件名 `FLASH-<CRC>.csv` |
| **给项目的数据** | 在 GitHub Issue 里上传 `.SFT`（多份可打 zip），可再附 CSV / 截图 | **公开的 [Issue #1 实测征集帖](https://github.com/jasonyong-lab/lumix-s1-flash/issues/1)** |

**注意：**「连拍配灯 / 逐档测回电」的三次手测时间、功率 / ISO 建议和「手动降功率」结果只显示在机内；手测数据存在内存，**关机清空，不会写进 `.SFT`**。能导出的是「开始或停止记录」产生的会话：按键事件、JPEG 主图候选 / 预处理 / 小图回调、机内 TK 与 UI 刻度、可选连拍亮度和可选快门事件观察。详见[完整用法与回传模板](plugins/flash_s1p/DATA.md)。

## 具体怎么用：一组数据从记录到发回

### 1　准备

- 适用初代 LUMIX DC-S1（MC892 / V2.40），且测试卡**已经能运行 Lutista+ Core 2.3 或 2.4**。还没有 Lutista+ 时，先只用电脑端 `FLASH.html` 的「三张照片」比亮度，不需要装插件。
- 关机备份整卡。把发行包顶层的 `FLASH.S1P` 和合并后的 `S1_PLUG.LST` 放进卡根目录。用 `FLASH.html` 的「安装检查」核对 `S1_DK.BIN`、原清单和所有 `.S1P`；**只把包里的 `FLASH.S1P` 拷卡，不要把整个 zip 或 `DCIM` 外的包目录塞进卡。**
- 开机进入「设置（扳手）→ 其他 → 在线使用手册」，顶部切到 **FLASH**。先看底部「运行时版本」，第一次只确认菜单、退出和普通单拍正常。安装、槽位和撤回在[说明书](plugins/flash_s1p/README.md)。

### 2　在机内记一组

1. **选「测试标签」**：A = 无引闪器，B = 已确认单触点且 M 档单灯，C = 多触点，D = 全组；不确定就选「未指定」。比较 A/B 时两轮只改引闪这一个条件。
2. **Core 2.4 要物理按键时序：先「快门校准 → 学习或取消」**，回取景后做两次「半按停约半秒 → 全按 → 完全松开」，30 秒内完成。全按会按相机设定真实拍照。Core 2.3 没有这一步，仍可用 JPEG 主图回调计时。
3. 可选：开启「连拍亮度」的「记录时测中心亮度」；可选设「拍摄节奏」提示（默认关闭，不拦快门）。首次建议手动停录，不开自动停录。
4. 选 **「开始或停止记录」** 开始；退出菜单回到取景。
5. 按一次完整的全按三连拍：**全按住下，拍满三张，完全松开**；等处理、写卡和尾部回调结束。一组记录通常是一轮三张，不要混入多次全按或改格式。
6. 回 FLASH 主菜单，再选 **「开始或停止记录」** 停录。进「记录回看」看主图候选数、TK 间隔、亮度、异常提示。`--` 表示缺测 / 同刻度 / 无法计算，不是零。

### 3　从相机导出到卡

1. 停录并确认「记录回看」里有数据；回到 FLASH 主菜单，选 **「导出到卡」**。这是确认动作：**分两次短按 SET**。
2. 保持供电，直到屏幕提示 `FLxxxxxx.SFT` 文件名。插件会写完、关闭、重新打开并逐字节回读核对；完成前不要关机、拔卡或切菜单。
3. **文件在卡根目录**，也就是装有 `S1_DK.BIN` 和插件的 Core 启动盘根目录，形如 `FL1A2B3C.SFT`。不在 `DCIM`、也不在任何插件子目录。一个文件最大 16,468 字节（最多 512 条事件）。
4. 写入失败会提示；保持开机重试，内存记录还在。中断可能留下无效文件，`FLASH.html` 会检查完整性并拒绝坏文件。
5. **不导出就关机，记录会丢。** 导出的原始 `.SFT` 留一份，别改名成 `.jpg` 或别的格式。

### 4　在电脑上查看、导 CSV

1. 关机后取出卡，把卡根目录的 `FLxxxxxx.SFT` 复制到电脑。
2. **双击 `FLASH.html`**（Chrome / Edge / Chromium；离线单文件，不上传）。选「拍摄记录」→「导入 .SFT」，可多选或拖入。查看器会校验格式、长度、事件和 CRC。
3. 选一条记录看全按到首个 JPEG 主图候选的 TK、相邻间隔、亮度 Y 和事件表。要看 B−A：选中带 B 标签的那条，在「对照 A」里选同条件的 A 记录；只有标签、尺寸、格调、键映射、版本等可比时才出差值。
4. 点 **「导出事件 CSV ↓」**：浏览器把 `FLASH-<CRC>.csv` 下载到**本机默认下载目录**（演示数据是 `SIM-FLASH-...csv`）。CSV 是这条 `.SFT` 的事件表；原始 `.SFT` 才是完整记录。这一步也不上传。

![FLASH.html 离线查看器：连拍回看界面，画面为合成演示数据](docs/flash-s1p-viewer.png)

### 5　发到哪里

把**原始 `.SFT` 文件**发到 **[GitHub Issue #1 · 实测征集帖](https://github.com/jasonyong-lab/lumix-s1-flash/issues/1)** 的回复里。A、B 两份都附；文件多就打包成 `.zip` 拖进编辑框。可以再附查看器导出的 CSV 或截图，但不要只发截图，那样别人无法复算。

回帖照这个填：

```text
FLASH.S1P 版本：0.1.1-beta
Core 运行时版本：2.3 / 2.4（FLASH 页底部「运行时版本」）
机身：初代 DC-S1 / 固件 V2.40 / 原厂或 Mod 名称
引闪器：型号 / 固件 / 接触模式及如何确认
灯：型号与尾缀 / 固件 / M 档功率 / 组别 / 单灯或多灯
镜头 / 快门类型和速度 / 光圈 / ISO / 对焦模式 / 连拍档 / 照片格式
记录设置：测试标签 A/B/C/D、是否开连拍亮度、是否校准 / 自动停录
轮次与顺序：例如第 1 轮 A→B；文件 A=FLxxxxxx.SFT、B=FLyyyyyy.SFT
实际观察：拍了几张、逐张亮暗、回电或异常、是否复现
```

**GitHub Issue 是公开的。** 不要上传设备序列号、个人路径、原始人像 / 现场照片、整卡备份、固件、密钥或 EEPROM。`.SFT` 按格式记录的是事件类型、计数、时钟刻度、亮度统计和配置，不含照片像素或设备序列号；打包前仍请确认 zip 里只有你要公开的 `.SFT`（或 CSV）。不愿公开原始日志时可以只描述现象和附截图，但那只能当线索。

**这些数字不能说明什么：** 记录的是机内软件回调与时钟刻度。JPEG 候选不是实际曝光；中心亮度不是漏闪判定；按键起算可能早于曝光。实际首张延迟、曝光间隔、同步和漏闪仍需外部同一时基测量。更细的界面说明、异常提示和边界见 [DATA.md](plugins/flash_s1p/DATA.md) 与[完整说明书](plugins/flash_s1p/README.md)。

## 它其实有两种用途

| 用途 | 怎么做 | 是否需要插件 |
|---|---|---|
| **机内记录 → 导出 → 对照** | 上面 5 步。插件记下按键、JPEG 回调、机内时基、可选亮度与事件观察，导出 `.SFT` 回看。 | 需要兼容的 Lutista+ Core。真机未验收。 |
| **灯的手动回电 / 配灯 / 电脑端三张照片** | 「连拍配灯」用灯的试闪键加 SET 手测三次回电，按最慢一次加 10% 余量给功率 / ISO 试拍建议；或双击 `FLASH.html` 直接比三张 JPEG 的中心亮度。 | 配灯要插件；三张照片不用，也不依赖相机底座。 |

「手动降功率」是 1–3 档的等效亮度换算器；「拍摄节奏」是到点一次的 HUD 提示，默认关闭。它们都是测量 / 辅助，不是对机身闪光行为的修改。

## 站在谁的基座上

| 组件 | 来源 |
|---|---|
| 机内引导 | [qh7574/lumix-s1-devkit](https://github.com/qh7574/lumix-s1-devkit) |
| 卡端 Core 与 SDK API | [Lutista+（qh7574/s1-mod-lutista-plus）](https://github.com/qh7574/s1-mod-lutista-plus) |
| FLASH 插件 | 本仓库的独立槽 4 `.S1P`；没有把改动写进上游，也不含引导器、Core、原厂固件或密钥 |

**同一份、SHA-256 `691341f7…9a6e28` 的 20,260 字节 `FLASH.S1P`，一字未改，在 Lutista+ Core 2.3 与 2.4 的 ARM Core 上通过了装载、菜单、回调、计时、导出和卸载回归：**

- Core **2.3** 兼容模式：手动回电测时、功率 / ISO 换算、配灯、JPEG 回调起算、主图候选间隔、读亮度、回看与导出；没有物理快门校准和按键起算。
- Core **2.4** 完整模式：同一文件直接启用物理快门校准、按键起算、全按到 JPEG、A/B 差值、松开后静默停录与可选快门事件观察。新函数追加在 SDK 表尾，旧 Core 不会解引用追加字段。
- 低于 2.3、不同主版本或缺 API 会拒绝初始化并由 Core 回滚；安装检查遇到未知新 Core 会停止合并。**升级基座不必重编插件**，已实测边界是 2.3 → 2.4；更晚的 2.x 若保持表布局、回调语义、机型地址和槽 4 才可预期继续加载，未发布版本不作保证。

以上兼容结论来自 Unicorn Cortex-A7 仿真，不是真机实测。复跑命令：`python -B plugins/flash_s1p/verify.py --sdk <sdk24> --compat-sdk <sdk23> --web`（或见[开发文档](plugins/flash_s1p/DEVELOPMENT.md)）。本地 Windows 全项通过，GitHub Actions 在 Ubuntu 上跑同一离线回归（不含本机浏览器的 `--web` 部分）。发布脚本 `release.py` 会打 zip、解到干净目录、从包内源码重建并逐字节比较插件。

## 下载与仓库地图

**发行页：[v0.1.1-beta](https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.1.1-beta)** · `FLASH.S1P`（20,260 B，SHA-256 `691341f7ea6b66e0595e71c5dd7176d1427ac051b2e94aa67a02bdcfee9a6e28`）· `FLASH.html` · 完整 zip（插件、查看器、说明、许可、源码、测试、SDK 头文件）· `SHA256SUMS.txt`

- [`plugins/flash_s1p/`](plugins/flash_s1p/) — **本版主角**：C 插件、SFT 解析与导出、离线查看器、测试、构建和发布脚本；[用法 / 导出 / 回传](plugins/flash_s1p/DATA.md) · [完整说明书](plugins/flash_s1p/README.md) · [构建与测试](plugins/flash_s1p/DEVELOPMENT.md) · [快速上手](plugins/flash_s1p/QUICKSTART.txt)
- [`sdk/runtime/mnt_lut_v2/`](sdk/runtime/mnt_lut_v2/) — 早期独立 Stage-2 记录器；与 Lutista+ 的 Stage-2 地址重叠，**不要同机并用**，历史数据与研究保留。
- [`tools/usb_transport/`](tools/usb_transport/) — 外部曝光 / 同步 / 光脉冲时间线、严格 A/B 配对与离线分析。
- [`docs/`](docs/README.md) — 固件容器、MC892 QEMU、插件 ABI、闪光机制与证据边界；[`qemu/`](qemu/) 的板级模型没有光学、快门、热靴或灯态，测试会主动断言这一点。

## 来源与许可

本仓库新增的 FLASH 插件、查看器、测试和脚本采用 **GPL-2.0-only**（见发行包 `COPYING`）。随包 SDK 头文件来自 Lutista+ 指定提交，保留上游 GPL-2.0-or-later 许可与声明；上游 Core、devkit、原厂固件、机身备份和密钥不在包内。既有研究工具沿用各自的 [MIT](LICENSE) / [Luminol MIT](LICENSES/Luminol-MIT.txt) / [GPL-2.0](LICENSES/GPL-2.0.txt) 声明。与 Panasonic、Lumix 或任何闪光灯厂商无官方隶属关系。

有实测、反例、兼容性或用法疑问，统一到 [Issue #1](https://github.com/jasonyong-lab/lumix-s1-flash/issues/1) 或直接提 PR。**请先看边界，再信数字；也请把真机结果带回来。**
