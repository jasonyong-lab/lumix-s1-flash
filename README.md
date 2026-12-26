# FLASH.S1P · LUMIX DC-S1 离机闪光数据记录插件

**[![Flash diagnostics](https://github.com/jasonyong-lab/lumix-s1-flash/actions/workflows/flash.yml/badge.svg?branch=main)](https://github.com/jasonyong-lab/lumix-s1-flash/actions/workflows/flash.yml) [![Release](https://img.shields.io/github/v/release/jasonyong-lab/lumix-s1-flash?include_prereleases&label=release)](https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.2.0-beta) ![状态](https://img.shields.io/badge/真机-未验收-orange)**

**它专门做一件事：把 DC-S1 离机闪光时的机内数据记下来。** 一个 20,260 字节的卡端插件在相机里记录，导出一张 `.SFT` 到 SD 卡。**0.2.0-beta 起，相机可开 Wi-Fi，用浏览器把原始日志经 HTTPS 上传到项目采集服务器；也可以继续拔卡，用单文件 `FLASH.html` 离线回看、A/B 对照、导出 CSV，再回传到 GitHub Issue。**

> [!IMPORTANT]
> **v0.2.0-beta 是诊断数据记录工具，不是提速或修复补丁。真机尚未验收。** 它不改快门等待、热靴协议、原厂连拍限制或曝光设置，也没有证据表明它能降低曝光延迟、提高实际帧率或减少漏闪。项目最终目标——查明并直接解决 S1 的闪光问题——目前还没有达成；这一步先把可供对照的机内数据记准、导出、收回来。

<p align="center"><b><a href="plugins/flash_s1p/DATA.md">用法 · 导出 · 回传（完整步骤）</a></b> · <a href="plugins/flash_s1p/QUICKSTART.txt">三分钟上手</a> · <a href="plugins/flash_s1p/README.md">完整说明书</a> · <a href="https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.2.0-beta">下载 v0.2.0-beta</a></p>

## review2 复核版与后端取数

[下载复核版和分析工具](https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.2.0-beta.2) · [后端导出说明](collector/AGENT-EXPORT.md)

首次测试请使用独立卡的 **01-Offline**，通过后再试 **02-WiFi**。复核版不默认加载 BACKUP、UNLOCK、LUT 或 TOOLS。两份包只适用于已有兼容引导的初代 DC-S1 V2.40，不能作为机内升级固件刷入。请从电脑使用对应的 CHECK.html 核对卡文件。Wi-Fi 通用包不预填域名，不含授权码，必须配套替换 REMOTE.S1P 与 S1_WEB.ELF。旧六插件发行仍保留，BACKUP 可能在启动时自动导出机身校准数据。尚未完成真机验收。

## 数据流：从哪里记，导到哪里，发到哪里

```text
机内记录（FLASH 页 →「开始或停止记录」）
        │
        │ 机内选「导出到卡」→ 写到 Core 启动盘根目录
        ▼
卡根目录\FLxxxxxx.SFT  （原始记录；不是照片目录 DCIM）
        │
        ├─ 无线（0.2.0-beta）：相机 REMOTE 网页服务 → 浏览器打开 /flash
        │      → 同源读取 → 本地校验 SFT1/长度/CRC32 → 用户勾选同意并点击上传
        │      → HTTPS POST → 项目采集服务器（校验、SHA-256 幂等去重、保存）
        │
        └─ 离线：读卡复制到电脑 → 双击 FLASH.html →「拍摄记录」→「导入 .SFT」
               → 回看 / A-B 对照 /「导出事件 CSV」→ 回帖附件到 GitHub Issue #1
```

| 你要的 | 怎么产生 | 去了哪里 |
|---|---|---|
| **原始记录 `.SFT`** | 机内停录后选「导出到卡」，分两次短按 SET 确认 | **相机 SD 卡根目录** `FLxxxxxx.SFT`；不自动删除 |
| **给项目的数据（无线）** | 打开 `http://<相机IP>:8080/flash`，校验后勾选同意并点「上传所选记录」 | **项目采集服务器的私有数据目录**；只保存通过校验的原始 `.SFT`（≤16,468 B）及你填的可选元数据 |
| **给项目的数据（离线）** | 在 GitHub Issue 里上传 `.SFT`（多份可打 zip），可再附 CSV / 截图 | **公开的 [Issue #1 实测征集帖](https://github.com/jasonyong-lab/lumix-s1-flash/issues/1)** |
| **事件 CSV** | `FLASH.html` 选中一条记录，点「导出事件 CSV ↓」 | **浏览器默认下载文件夹**，文件名 `FLASH-<CRC>.csv` |

**注意：**「连拍配灯 / 逐档测回电」的三次手测时间、功率 / ISO 建议和「手动降功率」结果只显示在机内；手测数据存在内存，**关机清空，不会写进 `.SFT`**。能导出的是「开始或停止记录」产生的会话：按键事件、JPEG 主图候选 / 预处理 / 小图回调、机内 TK 与 UI 刻度、可选连拍亮度和可选快门事件观察。详见[完整用法与回传模板](plugins/flash_s1p/DATA.md)。

## 具体怎么用：一组数据从记录到发回

### 1　准备

- 适用初代 LUMIX DC-S1（MC892 / V2.40），且测试卡已能运行 **Lutista+ Core 2.5**。本版按最新 fork main（上游 `447233b`）重建、验证；仍须真机验收。还没有 Lutista+ 时，可先用电脑端 `FLASH.html` 的「三张照片」比亮度，不需要装插件。
- 关机备份整卡。**0.2.0-beta 的 FLASH 固定使用槽 5（`0x00EA0000`）**：上游 Core 2.5 的 LUT / UNLOCK / TOOLS / REMOTE / BACKUP 占槽 0–4。旧的 0.1.1-beta 在槽 4，**不要把它和 0.2.0-beta 同时写进清单，也不要在 Core 2.5 上安装旧槽 4 版**。可整个使用本发行页提供的 `FLASH-WiFi` 基础包，或只把 `FLASH.S1P` 加到你的兼容基座并核对清单。
- 用 `FLASH.html` 的「安装检查」核对 `S1_DK.BIN`、原清单和所有 `.S1P`。只把 `FLASH.S1P`、以及需要更新的 `S1_WEB.ELF` 拷贝到卡根目录，不要把整个 zip 塞进卡里。安装、槽位和撤回见[说明书](plugins/flash_s1p/README.md)。
- 开机进入「设置（扳手）→ 其他 → **Lutista+ 设置**」（加载后由原厂“在线使用手册”自动更名；旧 v2.5.1 包仍显示旧名），顶部切到 **FLASH**。先看底部「运行时版本」，第一次只确认菜单、退出和普通单拍正常。

### 2　在机内记一组

1. **选「测试标签」**：A = 无引闪器，B = 已确认单触点且 M 档单灯，C = 多触点，D = 全组；不确定就选「未指定」。比较 A/B 时两轮只改引闪这一个条件。**标签由你选，插件不检测热靴。**
2. **先「快门校准 → 学习或取消」**：回取景后做两次「半按停约半秒 → 全按 → 完全松开」，30 秒内完成。全按会按相机设定真实拍照。未校准时仍能记录 JPEG 回调，但首张计时、物理起算、自动停录和可选观察不可用。
3. 可选：开启「连拍亮度」的「记录时测中心亮度」；可选设「拍摄节奏」提示（默认关闭，不拦快门）。首次建议手动停录，不开自动停录。
4. 选 **「开始或停止记录」** 开始；退出菜单回到取景。
5. 按一次完整的全按三连拍：**全按住下，拍满三张，完全松开**；等处理、写卡和尾部回调结束。一组记录通常是一轮三张，不要混入多次全按或改格式。
6. 回 FLASH 主菜单，再选 **「开始或停止记录」** 停录。进「记录回看」看主图候选数、TK 间隔、亮度、异常提示。`--` 表示缺测 / 同刻度 / 无法计算，不是零。

### 3　从相机导出到卡

1. 停录并确认「记录回看」里有数据；回到 FLASH 主菜单，选 **「导出到卡」**。这是确认动作：**分两次短按 SET**。
2. 保持供电，直到屏幕提示 `FLxxxxxx.SFT` 文件名。插件会写完、关闭、重新打开并逐字节回读核对；完成前不要关机、拔卡或切菜单。
3. **文件在卡根目录**，也就是装有 `S1_DK.BIN` 和插件的 Core 启动盘根目录，形如 `FL1A2B3C.SFT`。不在 `DCIM`、也不在任何插件子目录。一个文件最大 16,468 字节（最多 512 条事件）。
4. 写入失败会提示；保持开机重试，内存记录还在。中断可能留下无效文件，`FLASH.html` 和无线页都会检查完整性并拒绝坏文件。
5. **不导出就关机，记录会丢。** 导出的原始 `.SFT` 留一份，别改名成 `.jpg` 或别的格式。

### 4　无线回传（0.2.0-beta 新增，不需要拔卡）

1. 相机用最新兼容基座的 `REMOTE` 打开 Wi-Fi（AP 或连接有互联网的路由/热点）。原厂菜单先开启**蓝牙功能**（无需配对手机），关闭飞行模式；Wi-Fi 名称/密码/连接方式以你的 Lutista+ 版本为准。**AP 模式只有本地网络、本身不能访问互联网**；手机/电脑需另行可达采集服务器，不保证所有手机都能同时用蜂窝。最稳妥是相机和电脑/手机都连到同一有互联网的热点/路由，并使用 REMOTE 的 STA 模式。
2. 在浏览器打开 `http://<相机IP>:8080/flash`（REMOTE 首页顶栏也有 **FLASH** 入口）。页面只列启动卡根目录的 `FLxxxxxx.SFT` 普通文件，不显示/上传照片。首次打开连接设置：填 **HTTPS 采集服务器地址**和项目发给你的 **上传授权码**；授权码是只写令牌，仅放当前标签页的 `sessionStorage`，关标签即清除，不要使用管理员/邮箱/服务器密码。构建时可设 `S1_FLASH_COLLECTOR_URL` 作为默认服务器；未设置的包首次需要手填。
3. 页面自动读取并校验每条候选（SFT1 版本/表长、文件长度、CRC32、flags/options 范围）。**默认不选任何文件、不同意、不上传**。勾选一个或多个绿色通过项，填写可选的灯/引闪器/功率/ISO/匿名代号/备注，再勾选「我同意将选中的机内记录上传到项目采集服务器用于分析」，点「上传所选记录」。
4. 上传是浏览器到采集服务器的 **HTTPS POST**；正文只有原始 `.SFT` 字节，可选元数据在 `X-Flash-Meta`；授权码只在 `Authorization: Bearer` 头，不进 URL。成功后页面显示回执 id / SHA-256；相同文件重复上传由服务器幂等去重。**不会自动上传、自动重试或删除卡上文件**；失败可手动重试，刷新可重新读取。
5. 采集服务器是仓库内 `collector/`：必须由项目部署在 HTTPS 反代后并配置上传令牌；它独立校验 SFT1+CRC、限制 16,468 字节、内容寻址保存、SQLite 去重。部署/备份/轮换/隐私见 [collector/README.md](collector/README.md)。**当前仓库没有写死或部署任何真实域名/密钥**；未配置地址时无线页不会发送。

> **安全边界（请读）**：上游 `S1_WEB.ELF` 在相机上只提供原始 HTTP，局域网内能主动篡改流量的攻击者可能改页面并窃取该页输入的写令牌或伪造一次上传。相机端 HTTPS 不是本版能提供的；仅在可信 Wi-Fi 使用，优先 STA 到自己的受信路由。上传码仅是低权限写能力（不能读别人的数据/不能管理服务器），用后可在服务器轮换；不要复用重要凭据。采集服务器必须公网 HTTPS，页面拒绝非本机 HTTP 目标；服务端只绑定回环并交 Caddy/nginx 终止 TLS。详见 [collector/README.md](collector/README.md) 和 [无线架构说明](docs/flash-wifi-upload.md)。

### 5　离线查看、导 CSV、公开回传

1. 关机后取出卡，把卡根目录的 `FLxxxxxx.SFT` 复制到电脑；**双击 `FLASH.html`**（Chrome / Edge / Chromium；离线单文件，不上传）。选「拍摄记录」→「导入 .SFT」，可多选或拖入。
2. 选一条记录看全按到首个 JPEG 主图候选的 TK、相邻间隔、亮度 Y 和事件表。要看 B−A：选中带 B 标签的那条，在「对照 A」里选同条件的 A 记录；只有标签、尺寸、格调、键映射、版本等可比时才出差值。
3. 点 **「导出事件 CSV ↓」**：浏览器把 `FLASH-<CRC>.csv` 下载到**本机默认下载目录**。CSV 是事件表；原始 `.SFT` 才是完整记录。这一步不上传。
4. 也可把**原始 `.SFT`** 发到 **[GitHub Issue #1 · 实测征集帖](https://github.com/jasonyong-lab/lumix-s1-flash/issues/1)** 的回复里。A、B 两份都附；文件多就打 zip。不要只发截图。回帖请填写：

```text
FLASH.S1P 版本：0.2.0-beta
Core 运行时版本：2.5（FLASH 页底部「运行时版本」）
机身：初代 DC-S1 / 固件 V2.40 / 原厂或 Mod 名称
引闪器：型号 / 固件 / 接触模式及如何确认
灯：型号与尾缀 / 固件 / M 档功率 / 组别 / 单灯或多灯
镜头 / 快门类型和速度 / 光圈 / ISO / 对焦模式 / 连拍档 / 照片格式
记录设置：测试标签 A/B/C/D、是否开连拍亮度、是否校准 / 自动停录
轮次与顺序：例如第 1 轮 A→B；文件 A=FLxxxxxx.SFT、B=FLyyyyyy.SFT
实际观察：拍了几张、逐张亮暗、回电或异常、是否复现
```

**GitHub Issue 是公开的。** 不要上传设备序列号、个人路径、原始人像 / 现场照片、整卡备份、固件、密钥或 EEPROM。`.SFT` 按格式记录事件类型、计数、时钟刻度、亮度统计和配置，不含照片像素或设备序列号；打包前仍请确认 zip 里只有你要公开的 `.SFT`（或 CSV）。不愿公开原始日志时可只用项目提供的 HTTPS 采集服务回传，并先读[数据用途/保留说明](collector/README.md)。

**这些数字不能说明什么：** 记录的是机内软件回调与时钟刻度。JPEG 候选不是实际曝光；中心亮度不是漏闪判定；按键起算可能早于曝光。实际首张延迟、曝光间隔、同步和漏闪仍需外部同一时基测量。更细的界面说明、异常提示和边界见 [DATA.md](plugins/flash_s1p/DATA.md) 与[完整说明书](plugins/flash_s1p/README.md)。

## 它其实有两种用途

| 用途 | 怎么做 | 是否需要插件 |
|---|---|---|
| **机内记录 → 导出 → 无线/离线对照** | 上面步骤。插件记下按键、JPEG 回调、机内时基、可选亮度与事件观察，导出 `.SFT` 后回看/上传。 | 需要兼容的 Lutista+ Core。真机未验收。 |
| **灯的手动回电 / 配灯 / 电脑端三张照片** | 「连拍配灯」用灯的试闪键加 SET 手测三次回电，按最慢一次加 10% 余量给功率 / ISO 试拍建议；或双击 `FLASH.html` 直接比三张 JPEG 的中心亮度。 | 配灯要插件；三张照片不用，也不依赖相机底座。 |

「手动降功率」是 1–3 档的等效亮度换算器；「拍摄节奏」是到点一次的 HUD 提示，默认关闭。它们都是测量 / 辅助，不是对机身闪光行为的修改。

## 站在谁的基座上

| 组件 | 来源 |
|---|---|
| 机内引导 | [qh7574/lumix-s1-devkit](https://github.com/qh7574/lumix-s1-devkit) |
| 卡端 Core 与 SDK API | [Lutista+（qh7574/s1-mod-lutista-plus）](https://github.com/qh7574/s1-mod-lutista-plus) 的上游 main `447233b`；我们的 [Wi-Fi fork](https://github.com/jasonyong-lab/s1-mod-lutista-plus) 在其上新增 `/flash` 采集页（`S1_WEB.ELF`），不改 Core/REMOTE RPC |
| FLASH 插件 | 本仓库独立槽 5 `.S1P`（20,260 B，SHA-256 `92b42159d18cfad4ad585882fc5d7065b24a3f5d7d6ba07b9b26d60734e287c6`） |
| 采集服务器 | 本仓库 `collector/`，Python 3.12 标准库，零第三方依赖；需要自行提供 HTTPS 域名和上传令牌 |

**同一份 SHA-256 `92b42159…e287c6` 的 `FLASH.S1P` 在真实上游 Core 2.5 源码 + 五个上游插件（LUT/UNLOCK/TOOLS/REMOTE/BACKUP）的 Unicorn Cortex-A7 环境通过：**

- **19 项 ARM 集成测试**：装载、菜单、快门、回调、计时、亮度、A/B、导出、卸载等原 17 项全部保留；新增真实六插件共存测试（`plugins_loaded=6, plugins_failed=0`、六个 UI 页标题依次为 `LUT/UNLOCK/TOOLS/REMOTE/BACKUP/FLASH`、无 `SLOT_BUSY`、卸载后句柄/活动表为 0）及 stock DRAM 分配器模型测试。Core 2.5 的 2 MiB heap 走 Pool 3 cached（DMA `0x86100000`→VA `0x06100000`），KV bounce 与 BACKUP 16 KiB/32 KiB 走 Pool 1 uncached（DMA `0x96100000`/`0x96102000`→VA `0x16100000` 起），模型核对池选择/128 B 对齐/MMU/释放复用；上游插件可选零售固件指纹 hook 在本环境走关闭路径，不代表这些插件的硬件功能验收。
- **2 项升级对照**：同一份 FLASH 在真实 Core 2.4 旧树与 Core 2.5 都完成校准、按键、记录、回看、导出 7 个事件、回滚；运行时 ABI 分别为 `(2<<16)|4` 与 `(2<<16)|5`。
- **11 项 Node 查看器测试 + 5 个无头 Chrome 视口**：安装检查只接受已验证 Core 标记（2.3/2.4/2.5 预检）、插件 ABI≤2.5 且不超过 Core runtime、强制 FLASH 槽 5、对旧 v0.1.1 槽 4 版和未知版本 fail closed。2.3 仅保留旧前缀/结构识别，不再是本版的承诺组合。

以上兼容结论来自隔离离线仿真，不是真机实测。复跑：`python -B plugins/flash_s1p/verify.py --sdk <fork主树> --compat-sdk <旧2.4树> --web`（详见[开发文档](plugins/flash_s1p/DEVELOPMENT.md)）。发行脚本会把包解到干净目录，从包内源码重建并逐字节比较。**真机、实际 Wi-Fi 链路、实机 `/flash` 和真实 HTTPS 域名仍需验收。**

## 下载与仓库地图

**发行页：[v0.2.0-beta](https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.2.0-beta)** · `FLASH.S1P`（20,260 B，SHA-256 `92b42159d18cfad4ad585882fc5d7065b24a3f5d7d6ba07b9b26d60734e287c6`）· `FLASH.html` · `FLASH-WiFi` 基础包（含嵌入 `/flash` 的 `S1_WEB.ELF`、Core 2.5 与上游插件）· 完整 zip（插件、查看器、说明、许可、源码、测试、SDK 头文件）· `SHA256SUMS.txt`

- [`plugins/flash_s1p/`](plugins/flash_s1p/) — FLASH 插件、SFT 解析/导出、离线查看器、测试、构建和发布脚本；[用法 / 导出 / 回传](plugins/flash_s1p/DATA.md) · [完整说明书](plugins/flash_s1p/README.md) · [构建与测试](plugins/flash_s1p/DEVELOPMENT.md) · [快速上手](plugins/flash_s1p/QUICKSTART.txt)
- [`collector/`](collector/) — 私密采集服务器、严格校验、SHA-256 去重、SQLite、限速、TLS 反代示例、安全部署与运维说明
- [`docs/flash-wifi-upload.md`](docs/flash-wifi-upload.md) — 无线采集架构、威胁模型、API 契约与验收矩阵
- [`tools/usb_transport/`](tools/usb_transport/) — 外部曝光 / 同步 / 光脉冲时间线、严格 A/B 配对与离线分析
- [`docs/`](docs/README.md) — 固件容器、MC892 QEMU、插件 ABI、闪光机制与证据边界；[`qemu/`](qemu/) 的板级模型没有光学、快门、热靴或灯态，测试会主动断言这一点

## 来源与许可

本仓库新增的 FLASH 插件、查看器、采集端、测试和脚本采用 **GPL-2.0-only**（见发行包 `COPYING`）。随包 SDK 头文件来自 Lutista+ 上游 GPL-2.0-or-later 项目，保留许可与声明；上游 Core、devkit、原厂固件、机身备份和密钥不在插件 zip 内。Wi-Fi fork 的改动同样遵循上游 GPL。既有研究工具沿用各自的 [MIT](LICENSE) / [Luminol MIT](LICENSES/Luminol-MIT.txt) / [GPL-2.0](LICENSES/GPL-2.0.txt) 声明。与 Panasonic、Lumix 或任何闪光灯厂商无官方隶属关系。

有实测、反例、兼容性或用法疑问，统一到 [Issue #1](https://github.com/jasonyong-lab/lumix-s1-flash/issues/1) 或直接提 PR。**请先看边界，再信数字；也请把真机结果带回来。**
