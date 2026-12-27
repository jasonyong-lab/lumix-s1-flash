# FLASH.S1P · LUMIX DC-S1 离机闪光数据记录插件

beta.7 修复　请暂停安装 beta.5 和 beta.6。卡写入异常时旧版连续刷新共享设置，可能导致其他插件设置丢失。新版开关独立存入 FLAUTO.CFG，写完回读。旧版升级后首次须重新按 SET 开启。“关闭未保存”表示本次已停、重启仍可能恢复，按 SET 重试。仍失败请换卡或在关机后保留原文件排查。

v0.2.0-beta.7 机内入口　FLASH 第一行开关自动采集。「手动记录」下有快门校准、测试标签、开始或停止记录、停止并存卡、记录回看、导出和两秒停录。「拍摄工具」下有拍摄节奏、连拍配灯、手动降功率、连拍亮度和运行时版本。下文按功能名简称。

**[![Flash diagnostics](https://github.com/jasonyong-lab/lumix-s1-flash/actions/workflows/flash.yml/badge.svg?branch=main)](https://github.com/jasonyong-lab/lumix-s1-flash/actions/workflows/flash.yml) [![Release](https://img.shields.io/github/v/release/jasonyong-lab/lumix-s1-flash?include_prereleases&label=release)](https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.2.0-beta.7) ![状态](https://img.shields.io/badge/真机-未验收-orange)**

FLASH 在相机里记录离机闪光测试中的按键、JPEG 回调、时钟和可选亮度统计。可用相机直传、网页上传或离线分析。上传内容不含照片和视频。

> [!IMPORTANT]
> **v0.2.0-beta 是诊断数据记录工具，不是提速或修复补丁。真机尚未验收。** 它不改快门等待、热靴协议、原厂连拍限制或曝光设置，也没有证据表明它能降低曝光延迟、提高实际帧率或减少漏闪。项目最终目标——查明并直接解决 S1 的闪光问题——目前还没有达成；这一步先把可供对照的机内数据记准、导出、收回来。

<p align="center"><b><a href="plugins/flash_s1p/DATA.md">用法 · 导出 · 回传（完整步骤）</a></b> · <a href="plugins/flash_s1p/QUICKSTART.txt">三分钟上手</a> · <a href="plugins/flash_s1p/README.md">完整说明书</a> · <a href="https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.2.0-beta.7">下载 v0.2.0-beta.7</a></p>

## 已装原作者 Lutista+ v2.5.2

**[下载 FLASH 加装包，解压到卡根目录](https://github.com/jasonyong-lab/lumix-s1-flash/releases/download/v0.2.0-beta.7/FLASH-LutistaPlus-2.5.2.zip)**　仅供初代 DC-S1 V2.40、已正常运行[原作者默认五插件](https://github.com/qh7574/s1-mod-lutista-plus/releases/tag/v2.5.2)的卡。实验版，尚未真机验收。

1. 等写卡结束，完全关机，备份原卡和 `S1_PLUG.LST`。在电脑解压，把 `FLASH.S1P` 和 `S1_PLUG.LST` 复制到卡根目录，和 `S1_DK.BIN` 放在一起。仅原版默认列表可直接覆盖。无需刷机。
2. 开机到 **设置 → 其他 → Lutista+ 设置 → FLASH**。首次用机身 **SET** 打开 **自动闪光采集并存卡**，以后同卡开机自动采集。按 SET 关闭也会记住。
3. 正常拍 JPEG。最后一张后等约 5 秒，确认 FLASH 中的 “本次自动存卡”组数增加、写卡灯熄灭再关机。成功不弹窗。记录可能包含未闪光的拍摄，保存在卡根目录的 `FLxxxxxx.SFT`。

**自己改过插件列表**　保留自己的列表，确认槽 5 空闲，只复制 `FLASH.S1P`，在原列表末尾另起一行写 `FLASH.S1P`，只写一次。默认列表包含 BACKUP，缺少备份时可能触发原插件自动备份。卸载时先关闭采集，关机后恢复原列表并移走 FLASH.S1P。

**卡上没有 S1_DK.BIN 或还没看到 Lutista+ 菜单？** 如果只装了兼容机内引导，先用 [01 独立包](https://github.com/jasonyong-lab/lumix-s1-flash/releases/download/v0.2.0-beta.7/FLASH-01-Offline-review7.zip)，将其中 `sd_card` 里的文件复制到空白测试卡根目录。原厂未安装引导的相机无法直接运行。

**加装包保留原版遥控功能，只做本地采集。** 需要自动上传请用下方独立 03 测试卡。请勿把含明文上传码的 `FLASH.UPL` 放到原版遥控卡或网页卡。

## 相机联网直传 · v0.2.0-beta.7

[下载测试包和后端分析工具](https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.2.0-beta.7) · [无线使用与限制](docs/flash-wifi-upload.md) · [从后端导出](collector/AGENT-EXPORT.md)

仅适用于已有兼容引导的初代 DC-S1 / MC892 V2.40。**这是卡端实验包，尚未真机验收，严禁作为机内升级固件刷入。** 保留原卡。先在独立测试卡上用 **01-Offline** 检查启动、菜单、快门和导出。其余两包按需选一种，完全关机后整套更换，勿混搭旧文件。

| 需要 | 选择 | 日常操作 |
|---|---|---|
| 相机连上外部 Wi-Fi 后自行回传 | **03-Direct** | 在 REMOTE 打开“联网并上传闪光记录”。原卡文件保留 |
| 手选文件，补充灯具或引闪器信息 | 02-WiFi | 在可信网络用浏览器打开相机的 `/flash`，同意后上传 |
| 只在本机收集 | 01-Offline | 从卡根目录取出 SFT，用 FLASH.html 查看 |

**03 首次使用**　把 `sd_card` 中的文件放到测试卡根目录。从电脑打开解压后的 `CHECK.html`，验证通过后阅读范围，输入专用只写上传码并同意，保存 `FLASH.UPL` 到同一张卡。服务器已预填为 `https://xn--29s59y3n6a.site/flash`。上传码以明文保存在这张卡上，请勿分享整卡。在相机开启蓝牙，进入 REMOTE 设置可上网的路由器或手机热点。

**首次开启采集**　在 FLASH 打开“自动闪光采集并存卡”，正常拍照即可，无需手动开始或停止。松开快门后约 5 秒没有新事件，会自动存卡并继续等待下一组。联网开关开启期间，符合条件的已有和新增 SFT 都会自动发送，无需打开手机网页。可先移走不想分享的记录。关闭该开关停止后续传输。要撤销本卡设置，完全关机后移除 `FLASH.UPL`。

首次默认关闭。机身按 SET 开关后等“正在保存设置”消失，同卡重启保留选择。开启时会记录所有符合条件的 JPEG 主图事件，无法判断闪光灯是否实际触发。只在测试期间开启，建议使用普通 JPEG。每组最多 512 条事件，超量会标记溢出，写卡期间可能漏记。成功不弹窗，等 FLASH 中 “本次自动存卡”组数增加且写卡灯熄灭再关机。看到“等待存卡”或“存卡中”时请勿关机。关闭采集会尝试保存最后一组，写卡失败会暂停采集并保留内存记录，请关机前关闭自动采集并重试导出。“设置未保存”表示设置未存妥，重启请复核开关。

01、02、03 三个独立包均不默认加载 BACKUP、UNLOCK、LUT 或 TOOLS。旧六插件包可能在开机时自动备份机身校准信息。

## 数据流：从哪里记，导到哪里，发到哪里

```text
机内记录（FLASH 页 → 自动闪光采集并存卡，或手动记录）
        │
        │ 自动存卡，或手动停止后导出
        ▼
卡根目录\FLxxxxxx.SFT  （原始记录；不是照片目录 DCIM）
        │
        ├─ 03-Direct → 外部 Wi-Fi → 相机 HTTPS 直传 → 项目采集服务器
        ├─ 02-WiFi → 相机 REMOTE 网页服务 → 浏览器打开 /flash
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

## 手动模式的记录与回传

### 1　准备

- 适用初代 LUMIX DC-S1（MC892 / V2.40）和 Lutista+ Core 2.5。没有兼容引导时，可以先用电脑端 `FLASH.html` 的“三张照片”比较亮度。
- 关机备份整卡。FLASH 固定使用槽 5。切勿混装旧槽 4 版，联网包的 `REMOTE.S1P` 与 `S1_WEB.ELF` 必须匹配。
- 按对应的 `CHECK.html` 验卡。`FLASH.html` 的通用安装检查仅供辅助。安装、槽位和撤回见[说明书](plugins/flash_s1p/README.md)。
- 开机进入「设置（扳手）→ 其他 → **Lutista+ 设置**」（加载后由原厂“在线使用手册”自动更名；旧 v2.5.1 包仍显示旧名），顶部切到 **FLASH**。先看「拍摄工具 → 运行时版本」，第一次只确认菜单、退出和普通单拍正常。

### 2　在机内记一组

1. **选「测试标签」**：A = 无引闪器，B = 已确认单触点且 M 档单灯，C = 多触点，D = 全组；不确定就选「未指定」。比较 A/B 时两轮只改引闪这一个条件。**标签由你选，插件不检测热靴。**
2. **先「快门校准 → 学习或取消」**：回取景后做两次「半按停约半秒 → 全按 → 完全松开」，30 秒内完成。全按会按相机设定真实拍照。未校准时仍能记录 JPEG 回调，但首张计时、物理起算、自动停录和可选观察不可用。
3. 可选：开启「连拍亮度」的「记录时测中心亮度」；可选设「拍摄节奏」提示（默认关闭，不拦快门）。首次建议手动停录，不开自动停录。
4. 选 **「开始或停止记录」** 开始；退出菜单回到取景。
5. 按一次完整的全按三连拍：**全按住下，拍满三张，完全松开**；等处理、写卡和尾部回调结束。一组记录通常是一轮三张，不要混入多次全按或改格式。
6. 回 FLASH 主菜单，再选 **「开始或停止记录」** 停录。进「记录回看」看主图候选数、TK 间隔、亮度、异常提示。`--` 表示缺测 / 同刻度 / 无法计算，不是零。

### 3　从相机导出到卡

1. 拍摄后松开快门，等写卡结束，选 **停止并存卡**。若要先回看，可以照常停录，再选“导出到卡”并分两次短按 SET。
2. 保持供电，直到屏幕提示 `FLxxxxxx.SFT` 文件名。插件会写完、关闭、重新打开并逐字节回读核对；完成前不要关机、拔卡或切菜单。
3. **文件在卡根目录**，也就是装有 `S1_DK.BIN` 和插件的 Core 启动盘根目录，形如 `FL1A2B3C.SFT`。不在 `DCIM`、也不在任何插件子目录。一个文件最大 16,468 字节（最多 512 条事件）。
4. 写入失败会提示；保持开机重试，内存记录还在。中断可能留下无效文件，`FLASH.html` 和无线页都会检查完整性并拒绝坏文件。
5. **不导出就关机，记录会丢。** 导出的原始 `.SFT` 留一份，别改名成 `.jpg` 或别的格式。

### 4　网页回传（02-WiFi）

1. 相机用最新兼容基座的 `REMOTE` 打开 Wi-Fi（AP 或连接有互联网的路由/热点）。原厂菜单先开启**蓝牙功能**（无需配对手机），关闭飞行模式；Wi-Fi 名称/密码/连接方式以你的 Lutista+ 版本为准。**AP 模式只有本地网络、本身不能访问互联网**；手机/电脑需另行可达采集服务器，不保证所有手机都能同时用蜂窝。最稳妥是相机和电脑/手机都连到同一有互联网的热点/路由，并使用 REMOTE 的 STA 模式。
2. 浏览器打开 `http://<相机IP>:8080/flash`，核对预填项目地址以及 `/flash` 路径，再输入只写上传码。当前标签页按完整采集地址保存授权，改地址需重新输入。不要用其他账号的密码。
3. 页面自动读取并校验每条候选（SFT1 版本/表长、文件长度、CRC32、flags/options 范围）。**默认不选任何文件、不同意、不上传**。勾选一个或多个绿色通过项，填写可选的灯/引闪器/功率/ISO/匿名代号/备注，再勾选「我同意将选中的机内记录上传到项目采集服务器用于分析」，点「上传所选记录」。
4. 上传是浏览器到采集服务器的 **HTTPS POST**；正文只有原始 `.SFT` 字节，可选元数据在 `X-Flash-Meta`；授权码只在 `Authorization: Bearer` 头，不进 URL。成功后页面显示回执 id / SHA-256；相同文件重复上传由服务器幂等去重。**不会自动上传、自动重试或删除卡上文件**；失败可手动重试，刷新可重新读取。
5. 采集服务器是仓库内 `collector/`：必须由项目部署在 HTTPS 反代后并配置上传令牌；它独立校验 SFT1+CRC、限制 16,468 字节、内容寻址保存、SQLite 去重。部署/备份/轮换/隐私见 [collector/README.md](collector/README.md)。**当前仓库没有写死或部署任何真实域名/密钥**；未配置地址时无线页不会发送。

> **安全边界（请读）**：上游 `S1_WEB.ELF` 在相机上只提供原始 HTTP，局域网内能主动篡改流量的攻击者可能改页面并窃取该页输入的写令牌或伪造一次上传。02 网页版没有机内 HTTPS 服务；仅在可信 Wi-Fi 使用，优先 STA 到自己的受信路由。上传码仅是低权限写能力（不能读别人的数据/不能管理服务器），用后可在服务器轮换；不要复用重要凭据。采集服务器必须公网 HTTPS，页面拒绝非本机 HTTP 目标；服务端只绑定回环并交 Caddy/nginx 终止 TLS。详见 [collector/README.md](collector/README.md) 和 [无线架构说明](docs/flash-wifi-upload.md)。

### 5　离线查看、导 CSV、公开回传

1. 关机后取出卡，把卡根目录的 `FLxxxxxx.SFT` 复制到电脑；**双击 `FLASH.html`**（Chrome / Edge / Chromium；离线单文件，不上传）。选「拍摄记录」→「导入 .SFT」，可多选或拖入。
2. 选一条记录看全按到首个 JPEG 主图候选的 TK、相邻间隔、亮度 Y 和事件表。要看 B−A：选中带 B 标签的那条，在「对照 A」里选同条件的 A 记录；只有标签、尺寸、格调、键映射、版本等可比时才出差值。
3. 点 **「导出事件 CSV ↓」**：浏览器把 `FLASH-<CRC>.csv` 下载到**本机默认下载目录**。CSV 是事件表；原始 `.SFT` 才是完整记录。这一步不上传。
4. 也可把**原始 `.SFT`** 发到 **[GitHub Issue #1 · 实测征集帖](https://github.com/jasonyong-lab/lumix-s1-flash/issues/1)** 的回复里。A、B 两份都附；文件多就打 zip。不要只发截图。回帖请填写：

```text
FLASH.S1P 版本：0.2.0-beta
Core 运行时版本：2.5（FLASH → 拍摄工具 → 运行时版本）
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
| 卡端 Core 与 SDK API | 源自 [Lutista+](https://github.com/qh7574/s1-mod-lutista-plus)。[本次 Wi-Fi fork](https://github.com/jasonyong-lab/s1-mod-lutista-plus/tree/781571ecd0fdc99e905a7120b216e7cd4536f03c) 保留 Core，网页与直传使用分开的 REMOTE 和 ELF |
| FLASH 插件 | 槽 5，23,484 B，SHA-256 `e97cf99d14878f5712c73727db7ad59860d3bbf5a14762a7f6e7b4ed7fccb628` |
| 采集服务器 | `collector/` 使用 Python 3.12 标准库，公开包已预填项目地址，仍需有效的专用上传码 |

**本次在 Unicorn Cortex-A7、浏览器和本地 HTTPS 环境中验证了以下行为。**

- 30 项 ARM 集成测试覆盖装载、菜单、快门透传、回调、亮度、A/B、停止并存卡、卸载和六插件共存。直传另测两侧 ARM 程序、读卡范围、证书、授权、回执、断网、取消和导出分析。
- **2 项升级对照**：同一份 FLASH 在真实 Core 2.4 旧树与 Core 2.5 都完成校准、按键、记录、回看、导出 7 个事件、回滚；运行时 ABI 分别为 `(2<<16)|4` 与 `(2<<16)|5`。
- **11 项 Node 查看器测试 + 5 个无头 Chrome 视口**：安装检查只接受已验证 Core 标记（2.3/2.4/2.5 预检）、插件 ABI≤2.5 且不超过 Core runtime、强制 FLASH 槽 5、对旧 v0.1.1 槽 4 版和未知版本 fail closed。2.3 仅保留旧前缀/结构识别，不再是本版的承诺组合。

以上兼容结论来自隔离离线仿真，不是真机实测。复跑：`python -B plugins/flash_s1p/verify.py --sdk <fork主树> --compat-sdk <旧2.4树> --web`（详见[开发文档](plugins/flash_s1p/DEVELOPMENT.md)）。发行脚本会把包解到干净目录，从包内源码重建并逐字节比较。**真机、实际 Wi-Fi 链路、实机 `/flash` 和真实 HTTPS 域名仍需验收。**

## 下载与仓库地图

**[下载 v0.2.0-beta.7](https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.2.0-beta.7)**，包含 v2.5.2 加装包、三份独立测试卡包、后端分析工具和 SHA-256 清单。

- [`plugins/flash_s1p/`](plugins/flash_s1p/) — FLASH 插件、SFT 解析/导出、离线查看器、测试、构建和发布脚本；[用法 / 导出 / 回传](plugins/flash_s1p/DATA.md) · [完整说明书](plugins/flash_s1p/README.md) · [构建与测试](plugins/flash_s1p/DEVELOPMENT.md) · [快速上手](plugins/flash_s1p/QUICKSTART.txt)
- [`collector/`](collector/) — 私密采集服务器、严格校验、SHA-256 去重、SQLite、限速、TLS 反代示例、安全部署与运维说明
- [`docs/flash-wifi-upload.md`](docs/flash-wifi-upload.md) — 无线采集架构、威胁模型、API 契约与验收矩阵
- [`tools/usb_transport/`](tools/usb_transport/) — 外部曝光 / 同步 / 光脉冲时间线、严格 A/B 配对与离线分析
- [`docs/`](docs/README.md) — 固件容器、MC892 QEMU、插件 ABI、闪光机制与证据边界；[`qemu/`](qemu/) 的板级模型没有光学、快门、热靴或灯态，测试会主动断言这一点

## 来源与许可

本仓库新增的 FLASH 插件、查看器、采集端、测试和脚本采用 **GPL-2.0-only**（见发行包 `COPYING`）。随包 SDK 头文件来自 Lutista+ 上游 GPL-2.0-or-later 项目，保留许可与声明；上游 Core、devkit、原厂固件、机身备份和密钥不在插件 zip 内。Wi-Fi fork 的改动同样遵循上游 GPL。既有研究工具沿用各自的 [MIT](LICENSE) / [Luminol MIT](LICENSES/Luminol-MIT.txt) / [GPL-2.0](LICENSES/GPL-2.0.txt) 声明。与 Panasonic、Lumix 或任何闪光灯厂商无官方隶属关系。

有实测、反例、兼容性或用法疑问，统一到 [Issue #1](https://github.com/jasonyong-lab/lumix-s1-flash/issues/1) 或直接提 PR。**请先看边界，再信数字；也请把真机结果带回来。**
