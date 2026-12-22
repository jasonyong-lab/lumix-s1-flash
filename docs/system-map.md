# 初代 DC-S1 系统地图

截至 2026-12-01。以下各行机型均为 **Panasonic DC-S1**。“基础手册”指松下 DC-S1 高级说明书的原始机身功能，地区差异见北美与欧洲模式表，最低数字版本以厂商明示为准。项目保留官方文档描述、桌面观察与机身验收三类记录。

| 状态 | 含义 |
|---|---|
| OFFICIAL | 松下资料明确列出，按资料中的型号和条件使用 |
| OFFLINE_VERIFIED | 已在本机读到真实文件的对应字段或结果 |
| SIMULATED | 用合成输入或明示假设的模型通过验证 |
| QEMU_VERIFIED | 指定程序在具名 QEMU 板型上运行通过 |
| HARDWARE_VERIFIED | 本项目有初代 DC-S1 真机记录，目前 0 项 |
| UNKNOWN | 缺少可核对的来源、字段或适用范围 |
| NOT_RUN | 测试尚未执行，所有 DC-S1 机身操作均在此列 |

## 功能与观测点

| 子系统、固件 | 输入与条件 | 可观察输出 | 证据状态及缺口 |
|---|---|---|---|
| 固件包，2.4 | 原厂 ZIP → MC892 双 UPD 头 → 53 项分区表 | 外部 S1-key.txt 配表内 IV 解密 46/46 个加密段，另有 7/7 个明文段，SHA-256 共 53/53 匹配；反汇编 `program` 定位 CRC32/SHA-256/AES S-box 与 `ecdsa-p256\0`、`usbcharge` 为 STM32L0 @ `0x08000C00` | `OFFLINE_VERIFIED` + `DISASM_VERIFIED`。`[0x220, 0x260)` 语义、签名信任根及实机升级链为 `UNKNOWN`/`NOT_RUN`。[MC892 结构](firmware-container.md) · [升级校验分析](re-mc892-updater-safety.md) · [容器检查器](../inspect_container.py) |
| 处理器与系统，2.4 | 静态解析 dtb/loader/program/postboot/zimage/rootfs1&2 及 21 个协处理器分段，并在 QEMU 执行代码切片 | `loader3` 建 4 张 16 KiB 恒等 L1 表并转 `program +4`（`0x00130004`）；`QEMU 11.1.3` `-M none -cpu cortex-a7` 实跑 `loader3` 建表、`program` CRC32 与 `zimage` 解压 3/3 一致；识别 Lattice `LCMXO2-4000ZE`、`CDNN PVANET-lite`（117/97 层）及 `libicc.so`/`icc0`、`nwa→icc1`、`usbd→icc2` | `OFFLINE_VERIFIED` + `QEMU_VERIFIED`。应用运行期高 VA 别名、`0x7B`/`apu0`/`ipu`/`rc`/`nr`/`hr` ISA 与整机冷启动为 `UNKNOWN`/`NOT_RUN`。[硬件证据](hardware.md) · [启动与 QEMU](re-mc892-qemu-boot.md) · [ABI 与协处理器](re-mc892-abi-coproc.md) · [MC892 注册表](../registry/mc892_v24.json) |
| 照片和视频，基础至 2.4 | 拍摄模式、原厂 Photo Style、制式、镜头与卡，扩展模式另查 SFU2；对照 `program` QID 与 `postboot3` 时限逻辑 | 还原 217 UI QID → 216 格式 → 284 编码行及 Open Gate `0xCF`，定位 18 个未入常规菜单模板的 `400 Mb/s` ALL-I QID、`postboot3 +0x9972`（600/900/1799 秒）时限与 `ACTV\{SERIAL,ACTIVE}.LST`（66/128 B）路径 | `OFFICIAL` + `DISASM_VERIFIED`。隐藏 400M 模式可录性、SFU2 加密算法/逐功能位与实拍输出均为 `UNKNOWN`/`NOT_RUN`。[S1 规格][spec] · [逐模式表](video-modes.md) · [视频与 SFU2 分析](re-mc892-video-sfu2.md) |
| 色彩与监看，1.2 起 + SFU2 | V-Log Photo Style，预设 Vlog_709 或卡根目录的 Rev.1.0 .vlt，最多 8 个字母数字的主名；反汇编 `AVIO_ReadLUTFile` | 最多注册 4 份用于 Monitor/LVF/HDMI 监看。`03_program` `0x43C58E` 接受 `9³` 和 `17³` .vlt 并在 `17³` 时跳过奇坐标只采 729 点（上限 4,032），`postboot3` 用 `\????????.VLT` 掩码；`egl`/`vg` 43 个入口已定位 | 菜单 `OFFICIAL`，解析器 `DISASM_VERIFIED`，35 份样本 `OFFLINE_VERIFIED`，恒等表 `SIMULATED`。显示管线后段及机内自定义 LUT 烘焙能力 `UNKNOWN`。[监看菜单 F-14][lut] · [样本及边界](baseline.md) · [LUT 与 ABI 逆向](re-mc892-abi-coproc.md) |
| RAW 监看，2.0 起 + SFU2 | 打开 HDMI RAW、选择模式、连接兼容外录机 | 机内监看可用固定 Vlog_709，外录 12-bit RAW 期间不能同时卡内录像；`program +0xBAD4D0` 已验证 5888×3312、4128×2176、3536×2656 栅格与 `HDMI_output`/`RawType` 字段 | `OFFICIAL` + `DISASM_VERIFIED`。实际握手、颜色、线序打包与播放 `NOT_RUN`。[输出模式及监看 F-66～69][hdmi] · [视频与 RAW 表](re-mc892-video-sfu2.md) |
| USB 与实时取景，SDK Beta1.00 | Windows 10 64-bit、VS2015，USB 3.0/3.1 直连 PC(Tether)；静态反汇编 `postboot5`/`usbd`/`ptpip`/`psm` | 静态确认 `postboot5` ↔ `usbd`：`04da:2370`→`MNT`（`ff/a0/b0`），`04da:2382`/`2374`→`PTP`（`06/01/01`）；还原 `GetDeviceInfo` 三表及 7 个扩展码（含 `9104`），`ptpip` 监听 TCP 15740 与 8 B Pong | 机型与功能组 `OFFICIAL`，固件协议 `DISASM_VERIFIED`，联机模拟 `SIMULATED`。实机枚举与回包、`psm`/`SDK` 实时联调 `NOT_RUN`。[联机模拟器](../tether_sim.py) · [Linux/IPC/USB 分析](re-mc892-linux-ipc-usb.md) · [SDK][sdk] |
| 设置与存储，基础手册，1.3/1.5 扩展 | Save/Restore Camera Setting 选择卡槽和保存名称，另一台同型号可加载。双卡可选接力、备份、按类型分配 | 卡上 `AD_LUMIX/CAMSET` 存设置，单卡最多 10 份，保存名最多 8 个大写字母/数字。卡槽 1 支持 XQD、1.3 起支持兼容 CFexpress Type B，槽 2 为 SD。AVCHD 不能录到 XQD，双卡还有容量组合条件 | 文件夹、菜单 `OFFICIAL`。配置二进制字段及跨固件兼容性 `UNKNOWN`，导出/恢复 `NOT_RUN`。[设置 p.302][config] · [目录 p.435][files] · [双卡 p.87][cards] · [版本记录][fw] |
| 素材导入及处理，基础手册 / 1.3 起 | PC(Storage) 或读卡器复制素材，机内 RAW Processing 读取静态 RAW | DCIM 中可见 JPG、RW2、HSP、MP4 等，AVCHD 保留目录结构。机内可从 RAW 生成 JPEG，1.3 起可指定目标卡槽 | `OFFICIAL`。有来源的第三方 DC-S1 JPEG 元数据已复核 `OFFLINE_VERIFIED`，合成素材已核对模式卡的成片帧率与音轨脉冲（`SIMULATED`）。机内生成对照 `NOT_RUN`。[模式联动](../inspect_media.py) · [音频测量](../audio_sync.py) · [素材目录][files] · [RAW 处理 p.272][jpeg] · [样片记录](baseline.md) |
| 无线，基础手册 / 1.6 起 | LUMIX Sync 的 Android/iOS 端。Wi-Fi 用于取景、远拍与图像传输，蓝牙低功耗支持快门遥控，设置复制会建立 Wi-Fi | 手机显示取景或获得文件，同型号可恢复设置。1.6 新增 4K MP4 传手机，超过 4 GB 或音频为 LPCM 的文件受限。PC(Tether) 连接时 Wi-Fi/蓝牙不可用 | `OFFICIAL`。LUMIX Lab 兼容表列的是 S1M2 等机型，初代 S1 使用专属 Sync 说明。延迟、持续连接、传输成功率 `NOT_RUN`。[S1 的 Sync 入口][sync] · [4K 例外 F-53][wifi4k] · [设置复制 p.395][syncset] · [Lab 兼容表][lab] |

给定帧大小、卡速和容量后，桌面预算可计算连拍排空时间与录像上限。生成标定图可测逐行偏斜、焦点排序、去挤压比例和序列间隔。两项输入均为 `SIMULATED`，机身测量为 `NOT_RUN`。[拍摄预算](../capture_budget.py) · [标定分析](../calib_analysis.py)

## 各版本对拍摄工作流的影响

全表为 DC-S1 的 `OFFICIAL` 更新记录。下列“激活”均指该机已经通过 DMW-SFU2 激活。既有激活在 2.0、2.1 无需重复购买。只有 2.4 下载包是本项目的本地固件样本。[官方更新历史][fw] · [激活步骤][activate]

| 固件 / 日期 | 原厂新增、变化或修正 | 条件和观测点 |
|---|---|---|
| 基础手册 | 普通视频包含 4K 60p 8-bit 4:2:0 150 Mb/s，4K HLG HEVC 30p/24p 10-bit 72 Mb/s。高速拍摄分开标注采集率和存储率 | 北美原始表，4K/60p 固定 APS-C。6K PHOTO 抽帧与后来的 6K MOV 是不同菜单。[视频 pp.233–239][basevideo] · [高速 p.247][hfr] |
| 1.1 / 2019-04-23 | 改进连拍曝光及闪光同步精度 | 用受控连拍序列或同步测试图复核。[发布记录][fw] |
| 1.2 / 2019-07-09 | 加入 Activate，扩展 MOV、V-Log、View Assist/Read LUT、波形、10-bit 电平及 XLR 音频。另有防抖和 AF 改进 | 激活后 4K30/25/24p 4:2:2 10-bit 内录。4K60/50p 有 8-bit 内录及 4:2:2 10-bit HDMI 等选择。后者输出时不能卡内录像。50/25p 有地区条件。[版本表][fw] · [HDMI F-12][yuv] |
| 1.3 / 2019-11-19 | CFexpress Type B、Profoto 发射器适配、视频持续 AF、高速视频 P/A/S/M 手动曝光、RAW 转 JPEG 可选卡槽 | 附件须匹配型号，卡和输出文件可查。[发布记录][fw] |
| 1.4 / 2020-01-28 | 改进 V-Log 拍摄闪烁 | V-Log 仍需激活。[发布记录][fw] |
| 1.5 / 2020-04-08 | 扩充 ProGrade CFexpress 兼容性，NTSC 地区 S1 也可选 50p/25p | 需切换相应制式，MOV 扩展仍需激活。[更新说明 F-40 起][pal] |
| 1.6 / 2020-11-24 | 加入头部识别、改善 V-Log AF，新增录像红框、SS/Gain 与 4K 手机传输 | Wi-Fi 文件类型、音频及大小限制见 F-53。[发布记录][fw] · [传输条件][wifi4k] |
| 1.7 / 2020-12-22 | 修复触摸 AF 失焦和部分场景 120 fps LVF 下的失焦/闪烁 | 120 fps 是取景器设置。[发布记录][fw] |
| 2.0 / 2021-04-06 | 激活后增加 6K/5.9K/5.4K、C4K、4K 10-bit 高帧率、变形宽银幕 MOV、HDMI 12-bit RAW 和时间码。另增双原生 ISO 设置及视频方向信息 | 6K 等内录单次 15 分钟。NINJA V 的原厂验证起点为 AtomOS 10.63。码率、画幅及 29分59秒限制逐行见表。[逐模式表](video-modes.md) · [外录 F-66][hdmi] · [发布记录][fw] |
| 2.1 / 2021-07-13 | 激活后新增向 Blackmagic Video Assist 12G HDR 输出 RAW。另增 L.ClassicNeo、L.Monochrome S 与指定 DJI 云台支持 | 文档列出 5/7 英寸 12G HDR 和录机固件 3.4.3 起。实际模式取决于录机版本。[外录 F-81][braw] · [发布记录][fw] |
| 2.2 / 2022-07-25 | 改善该外录链路所录 BRAW 在 DaVinci Resolve Studio 中的白平衡调整准确度 | 需要对应 BRAW 素材。[发布记录][fw] |
| 2.3 / 2024-01-16 | 改进 L 卡口微距镜头通信兼容性 | 涉及镜头及通信标准。[发布记录][fw] |
| 2.4 / 2025-01-23 | 新增松下伸缩镜头提示并改善稳定性 | 版本发布日期可核对，提示显示及稳定性实机验收待执行。[发布记录][fw] · [2.4 文件基线](baseline.md) |

## 拿到机身后的首批验收

| 顺序 / 状态 | 输入 | 成功与失败怎样记录 |
|---|---|---|
| 1 · NOT_RUN | 初代机身、数据线、直连 USB、PC(Tether) | 保存枚举设备描述、系统/驱动版本、连接方式。期望新设备出现，失败留空列表、系统错误和线材条件。 |
| 2 · NOT_RUN | 机身 Version Disp.、激活列表、官方 Tether/SDK | 记录完整型号、机身/镜头版本、激活状态，与软件可读字段核对。软件未提供的字段记 UNKNOWN，使用菜单证据。 |
| 3 · NOT_RUN | 官方工具启动取景，再请求 SDK 取景、停止和断线重连 | 保存一帧和连续帧数、尺寸、主机时间戳、返回码。连续帧变化、正常停止及重连恢复分别验收。 |
| 4 · NOT_RUN | 固定镜头和曝光，读回参数、拍单张、选择卡/PC 保存 | 比较设置与读回值、文件目的地和 EXIF。记录超时、缺图、镜头不支持等具体结果。 |
| 5 · NOT_RUN | 依固件与激活状态，测试 VLT、同型号设置导出、模式录像、手机传输 | 保留原始设置、录前/录后元数据与预期对照，记录菜单拒绝、格式错误或输出差异。 |

硬件组件与通用模拟器分别见 [硬件证据表](hardware.md)。离线、公开素材和实机的性能验收顺序见 [性能清单](../PERFORMANCE_GOALS.md)。

[fw]: https://av.jpn.support.panasonic.com/support/global/cs/dsc/download/ff/dl/s1.html
[spec]: https://help.na.panasonic.com/answers/features-and-specifications-lumix-s-series-model-dc-s1/
[activate]: https://av.jpn.support.panasonic.com/support/global/cs/dsc/download/ff/enhance/s1/index.html
[sdk]: https://av.jpn.support.panasonic.com/support/global/cs/soft/tool/sdk.html
[sync]: https://av.jpn.support.panasonic.com/support/global/cs/soft/lumix_sync/en/DC-S1R_S1.html?modelnm01=S1R_S1
[lab]: https://www.panasonic.com/global/consumer/lumix/lumix-lab.html
[lut]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=534
[config]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=302
[files]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=435
[cards]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=87
[jpeg]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=272
[tether]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=438
[syncset]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=395
[wifi4k]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=573
[basevideo]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=233
[hfr]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=247
[yuv]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=532
[pal]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=560
[hdmi]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=586
[braw]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=601
