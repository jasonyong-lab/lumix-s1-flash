# 初代 DC-S1 性能路线图

目标是让 DC-S1 的拍摄规格、色彩和可用动态范围尽可能充分，并把缺少的工作流工具做出来。以原厂固件为现场基线。当前没有 DC-S1 机身，机内运行、录制稳定性和动态范围实测均为 `NOT_RUN`。

离线阶段使用 leanrea skill（`.dsh/skills/leanrea/SKILL.md`） 的只读分析和证据记录方法。新增依赖、工具和构建产物放在小写 `s1/` 目录内。保留原厂固件样本及其 SHA-256，使用本地副本做文件分析。保留机身温控和原厂更新验证。当前交付范围是离线工具、公开格式与官方联机接口。

## 目标与验收

| 方向 | 原厂基线 | 项目要实现或验证 |
|---|---|---|
| 拍摄规格 | DC-S1 2.4 沿用 2.0 引入的 DMW-SFU2 扩展能力。官方列出 5952×3968 6K 24p、10-bit 4:2:0、200 Mb/s 内录，并提供 5.9K 等模式和兼容录机的 HDMI RAW 输出。 | 建立逐模式规格表，包含画幅、分辨率、帧率、采样率、位深、码率、记录位置和激活条件。未来用实拍文件及其元数据检查实际规格，用持续录制和回放结果评价可用性。 |
| LUT | 官方提供 V-Log View Assist 和 LUT 读取能力。 | 已用 35 份官方样本验证 VLT 检查器，完成 CUBE 转换、批量检查与色卡预览。验收用已知样本校验色彩空间、网格、插值、端点和截断，拿到机身后验证加载与监看表现。 |
| 动态范围 | 松下对 V-Log 宣传为 14+ 档。实际可用范围取决于模式、曝光、ISO、编码及测量门槛。 | 先用生成样本验证波形、剪裁和噪声测量工具，复用可追溯的 DC-S1 素材做初步比较。未来用同场景、同曝光条件的阶梯卡对比 V-Log 内录和 HDMI RAW，记录高光剪裁、阴影信噪比、使用的门槛及基准 ISO。LUT 的显示效果与原始素材测得的动态范围分别报告。 |
| 监看与联机补足 | 松下 LUMIX SDK 列有 DC-S1 的 USB 联机能力。 | 优先实现离线可测的波形、假色、LUT 预览、画幅线和录像文件检查。未来再用官方接口验证实时取景及录制控制。 |

[DC-S1 官方固件功能表](https://av.jpn.support.panasonic.com/support/global/cs/dsc/download/ff/dl/s1.html) · [DMW-SFU2 官方功能说明](https://na.panasonic.com/news/panasonic-lumix-to-release-the-upgrade-software-key-dmw-sfu2) · [LUMIX SDK](https://av.jpn.support.panasonic.com/support/global/cs/soft/tool/sdk.html)

## 执行顺序

以下为起始安排，各项当前进展见下方带日期的性能清单。

1. 补齐 DC-S1 2.4 官方拍摄规格表，先把现有上限和条件查实。
2. 以松下官方 LUT 样本验证现有 VLT 检查器，再决定支持哪些转换和预览。
3. 用生成样本跑通剪裁、波形和噪声测量。取得有完整元数据的 DC-S1 素材后，再给出机型相关结论。
4. 有机身后用原厂配置建立实测基线。新增功能逐项同基线比较，记录性能增益、录制稳定性和兼容性。每项结果写明素材、条件与复查方法。

## 2026-12-01 性能清单与首个验收实验

机型均指初代 DC-S1，文档依据为 `OFFICIAL`。含最低版本或附件条件的能力逐行注明。本轮最新交接、204 项测试全量复跑与 5 路只读逆向报告见 [交接总览](HANDOVER.md)、[使用说明](README.md) 和 [样本基线](docs/baseline.md)。下表最后一列的真机验收全部为 `NOT_RUN`。

| 方向与原厂基线 | 机会、依赖和代价 | 离线或现成素材的首个实验 | 拿到机身后的验收 |
|---|---|---|---|
| 视频规格。基础 4K/FHD，1.2 和 2.0 增加激活模式 | 按读出区域、帧率、色度、位深和介质选择。高帧率的裁切与时长有代价 | **离线/反汇编可验证**。已交付模式卡，并反汇编定位 `MC892` 217 个 UI QID、Open Gate `0xCF` 及 18 个未入菜单模板的 `400 Mb/s` ALL-I QID（实机可录性 `NOT_RUN`）。[逐模式表](docs/video-modes.md) · [视频与 SFU2 逆向](docs/re-mc892-video-sfu2.md) | 保存同焦距画面和原始录像，比对视角、帧率、码率、单次时长 |
| HDMI 与素材。1.2 激活可外输 4K60/50 4:2:2 10-bit，2.0/2.1 激活可外录 RAW | 监看、内录和录机的输出各自记录。RAW 依赖录机与硬盘 | `SIMULATED` + `DISASM_VERIFIED`。合成 MOV 已检验视频、色彩、音轨、时间码；`program +0xBAD4D0` 已核对 5888×3312 / 4128×2176 / 3536×2656 外录栅格与 `HDMI_output`/`RawType` 字段。[媒体检查器](inspect_media.py) · [视频与 RAW 表](docs/re-mc892-video-sfu2.md) · [RAW 条件][hdmi] | 用 NINJA V 或 Video Assist 12G HDR 记录同设置素材，复核文件和相机同步录制限制 |
| 动态范围。1.2 + SFU2 的 V-Log 厂商标称 14+ 档 | 固定镜头、照明、曝光、ISO 和噪声门槛。需要线性化数据及阶梯曝光标定 | **离线可验证**。合成 12-bit 阶梯、黑位 64、白位 4095，SNR≥2，得到 8 EV 中心跨度。**现成素材**仅对有 EXIF 的 JPEG 检查显示码值。[激活说明][act] · [分析器](image_analysis.py) | 用同场景阶梯卡对比 V-Log 内录与 HDMI RAW，保留原片、传递曲线、过曝点和逐阶 SNR |
| 曝光与双原生 ISO。2.0 新增 AUTO/LOW/HIGH | 普通配置 LOW 可设 100–800，HIGH 可设 640–51200。V-Log/HLG 等有单独范围。1.2 V-Log 常规最低 ISO640，扩展可到 ISO320。可设区间与基准 ISO 分开登记 | **离线/现成素材**。已生成波形、RGB 直方图、斑马与假色，并在 `postboot1` 与 `osdover` 定位显示标签及 `AVIO_SetWfm` 调用；传感器真实剪裁另测。[双原生 F-74～75][iso] · [V-Log F-13][vlog] | 相同灰阶按 ISO 与模式做曝光包围，记录黑位、剪裁、噪声变化和元数据 |
| LUT、色彩、白平衡。1.2 + SFU2 监看 LUT，2.2 改善外录 BRAW 白平衡 | 17³ VLT 可离线检查、查点及对照色卡。机内 `AVIO_ReadLUTFile` 会在加载 17³ 时降采样至 729 点且受限于 4,032 截断 | **离线/反汇编可验证**。35 个官方 LUT 及 CUBE 导出经 FFmpeg 复核；`program +0x43C58E` 反汇编证实 `9³`/`17³` 解析、偶数采样与 `\????????.VLT` 掩码，43 个 `EGL`/`VG` 入口已收录。[LUT 基线](docs/baseline.md) · [ABI 与 LUT 逆向](docs/re-mc892-abi-coproc.md) | 灰卡/色卡锁定白平衡，分别保存内录、普通 HDMI 监看、RAW 及屏幕样张 |
| 画质、噪声和细节。基础 RAW/JPEG，Photo Style 可调 | 需要原图、固定 ROI、焦距和锐化设置。JPEG 降噪会改变噪声与锐度 | **离线/现成素材**。ROI 可固定裁切。下一步用同一斜边、灰块和细纹图比较边缘响应、色边、摩尔纹和块效应。运动拖影另用移动边缘。[原厂规格][spec] · [ROI 工具](image_analysis.py) | 三脚架、同曝光同焦平面，统一显影批量对照 RAW/JPEG 及各编码 |
| 滚动快门与防抖。初代具机身防抖，1.2 更新指定条件下的防抖性能 | 估计行读出时间需要已知移动速度或标定频率。固定画面才能分开抖动和裁切 | `SIMULATED`。给定 18 ms 读出时间的竖线序列回收 18.001 ms，全局快门对照回收 0 ms。[标定分析](calib_analysis.py) · [1.2 发布说明][fw] | 同焦距/镜头，分辨率和帧率逐项比较，记录机身、镜头及电子防抖开关 |
| AF / MF 辅助。基础 AFS/AFC/MF、点选区域与峰值，1.6 增强识别 | 选择固定 ROI，用梯度曲线、峰值图与焦点变化时间衡量清晰度。镜头驱动、光线会影响拉焦 | `SIMULATED`。固定 ROI 的 Tenengrad 分数在 7 帧中选中索引 3，与无模糊帧一致。[焦点序列分析](calib_analysis.py) · [基础 AF 规格][spec] · [1.6 记录][fw] | 同镜头、起止距离及目标速度，比较拉焦时间、重复性、跟焦与连拍命中率 |
| 闪光与引闪。机械 / 电子前帘支持闪光，全电子关闭。P/A 普通同步最高 1/250 s，S/M 可到 1/320 s 且 GN 降低 | 已交付手动直闪模拟。ISO100 的 GN、功率、距离、光圈及回电时间由用户输入。1/320 的减弱量未知时输出空值。TTL、FP/HSS、引闪器另按具体灯具与机身组合记录 | **离线可验证**。测试可触发、超同步、电子快门、回电边界与 1/320。机身支持前/后帘，无线模式固定前帘，原厂列出兼容的无线灯具。1.3 加入指定 Profoto 发射器。[快门 p.170][shutter] · [闪光 pp.218–228][flash] · [附件 FP 模式][fp] | 分别测手动 GN、TTL、FP/HSS、前后帘、无线距离和实测回电。用灰卡/移动点光源比较画面 |
| 连拍、缓存与卡。基础 H 档 AFS/MF 9 fps，AFC 机械/前帘 6 fps、全电子 5 fps。1.3 起兼容 CFexpress B | RAW、JPEG 和 RAW+JPEG 各自记录文件大小。手册测试条件下至少 90 RAW、999 JPEG、70 RAW+JPEG。存储卡实写带宽会改变持续速率 | `SIMULATED`。设 10 fps、10 MB/帧、30 MB 缓存、50 MB/s 写速，8 张中 5 张全速，末尾排空 0.6 s。[连拍预算](capture_budget.py) · [连拍 p.127][burst] · [介质更新][fw] | 同卡同设置拍到降速并等待写灯熄灭，再分别更换 SD、XQD、CFexpress |
| 长录制、电源与温度。2.0 激活的高分辨率可有 15 分钟时限，分段另随介质而变 | 容量预算按实际总码率、剩余容量换算，电源预算需要可用 Wh 与负载 W，录时还受温度与单次时限影响 | `SIMULATED` + `DISASM_VERIFIED`。6K 模式卡得 1.5 GB 净荷，计音频及 2% 封装估算为 1,541,750,400 B；`postboot3 +0x9972` 已定位 600s、900s（6K 系列）与 1799s（高速 50/60p）阈值分支。[录像预算](capture_budget.py) · [时长指令证据](docs/re-mc892-video-sfu2.md) · [分段与电池 F-10][power] · [时限 F-58][limits] | 记录环境温度、供电方式、分段、掉帧、保护停止和恢复。保留原厂温控与电源保护 |
| 音频与时间码。麦克风/耳机接口，1.2 + SFU2 的 MOV 可搭配 DMW-XLR1 选 96 kHz/24 bit 等，2.0 激活增加时间码 | 元数据可检测采样率、位深、声道、起始时间码。削波、底噪和同步需解码样本 | `SIMULATED`。合成 MOV 可读时间码，48 kHz 双声道 WAV 的右声道比左声道晚 25 ms，左/右分别有 2/0 个削波样本。[音频同步](audio_sync.py) · [XLR F-17][xlr] · [时间码 F-71][tc] | 用同一拍板和持续音测模拟输入、电平、长时间声画漂移与多机偏差 |
| 延时、包围与合成。基础定时、曝光/对焦包围、高分辨率模式 | 序列预算取决于间隔、张数、曝光和写入时间。不同合成任务需要配准或运动剔除 | `SIMULATED`。6 帧间隔 2 s，实读首末曝光起点差 10 s，缺帧和时间戳差异均为零。[序列检查](calib_analysis.py) · [间隔 p.146 起][interval] · [包围 p.155][bracket] | 复核机身实际间隔和长曝光约束，再对照 HDR、焦点堆栈、星轨素材 |
| 镜头与画幅。基础 FULL/APS-C/逐像素，部分模式固定裁切，2.0 提供去挤压显示 | 标注区域和画幅线可改善构图。精确视角依赖有效读出宽度、焦距、镜头校正及电子防抖 | **离线可验证**。模式卡已列读出区域、画幅及受限模式。合成 4:3 圆靶经 1.5× 水平去挤压，外接框由 138×208 变为 208×208。[标定图](calib_analysis.py) · [读出区域][area] · [去挤压 F-65][desqueeze] | 同距离拍格线标靶，记录镜头、转接件、焦距、对焦距离及边缘视角 |
| 联机、自动化和工作流。松下 Windows SDK Beta1.00 列出 DC-S1，Sync 提供手机远控 | 工作流可按连接、取景、停止、断开建测试。真实回包格式须取自官方接口文档或实机 | `SIMULATED` + `DISASM_VERIFIED`。正常与掉线流程覆盖首帧超时；静态已确认 `04da:2370`（MNT）与 `04da:2382`（PTP）、7 个扩展 PTP 码与 TCP 15740 `ptpip`，实机回包仍 `NOT_RUN`。[联机模拟器](tether_sim.py) · [Linux/IPC/USB 逆向](docs/re-mc892-linux-ipc-usb.md) · [SDK][sdk] · [系统地图](docs/system-map.md) | 先做 USB 枚举、型号/固件交叉检查、连续取景。随后核对快门、参数读回和文件归档 |

## 复查桌面结果

README 分组列出从样本准备到 204 项全量回归的可执行命令。设置 `work`、`py`、`build` 后，以下命令复查真实固件、5 路只读逆向工具与模拟工作流；实机录制、热停与硬件协议回包仍为 `NOT_RUN`。[完整命令与交接](README.md) · [交接总览](HANDOVER.md) · [分项运行记录](evidence/run-20261201.json)

```sh
"$py" -B inspect_container.py firmware/S1___V24.zip --key-file "$work/../S1/S1-key.txt" > "$build/container.json"
"$py" -B research/probes/s1_updater_map.py --key-file "$work/../S1/S1-key.txt" > "$build/updater-map.json"
"$py" -B research/probes/s1_video_tables.py --key-file "$work/../S1/S1-key.txt" > "$build/video-tables.json"
"$py" -B qemu/s1_hle_runner.py verify --timeout 30 --key-file "$work/../S1/S1-key.txt" > "$build/hle-verify.json"
"$py" -B research/probes/s1_rootfs_inspector.py --key-file "$work/../S1/S1-key.txt" summary > "$build/rootfs-summary.json"
"$py" -B research/probes/s1_abi_probe.py --key-file "$work/../S1/S1-key.txt"
"$py" inspect_media.py "$build/slow-fhd.mp4" --s1-mode slow-fhd180 --s1-fps 180 --s1-area FULL缩窄 --s1-tb exact
"$py" audio_sync.py analyze "$build/pulse.wav" --video-flash-ms 100 --simulated
"$py" capture_budget.py record --s1-mode mov-6k --firmware 2.4 --sfu2 --s1-fps 24 --duration-s 60 --card-free-gb 128 --battery-wh 72 --power-w 12
"$py" calib_analysis.py sequence check "$build/sequence.json"
"$py" tether_sim.py --scenario disconnect-reconnect
```

MC892 固件按分区与三段原生 QEMU 执行核验为 `OFFLINE_VERIFIED` / `QEMU_VERIFIED`；完整启动、RTOS 运行与实机性能仍为 `NOT_RUN`。[容器实测](docs/firmware-container.md) · [交接总览](HANDOVER.md)

[fw]: https://av.jpn.support.panasonic.com/support/global/cs/dsc/download/ff/dl/s1.html
[act]: https://av.jpn.support.panasonic.com/support/global/cs/dsc/download/ff/enhance/s1/index.html
[spec]: https://help.na.panasonic.com/answers/features-and-specifications-lumix-s-series-model-dc-s1/
[sdk]: https://av.jpn.support.panasonic.com/support/global/cs/soft/tool/sdk.html
[fp]: https://help.na.panasonic.com/wp-content/uploads/2023/02/DMWFL580L_VQT5F44v1_ENG_FRE.pdf#page=10
[hdmi]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=586
[iso]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=594
[vlog]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=533
[shutter]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=170
[flash]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=222
[burst]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=127
[power]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=530
[limits]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=578
[xlr]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=537
[tc]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=591
[interval]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=146
[bracket]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=155
[area]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=238
[desqueeze]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=585
