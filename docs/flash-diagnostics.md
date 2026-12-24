# 单触点 M 档快门与连拍诊断

原厂固件和旧版 Mod 的对照流程见[实测汇总帖](https://github.com/jasonyong-lab/lumix-s1-flash/issues/1)。SYS → TRACE 仅适用于包含闪光记录器的构建。

目标组合为 DC-S1、X3Pro O、离机 V860II-S/N/C，常用 20–60 mm。灯组手动定功率和热靴单触点是两个独立条件。相机菜单里的模式只给样本加标签，不会识别或改变引闪器设置。没核对单触点时将 JSON 的 `single_contact_state` 记为 `unknown`，该轮保留在分组统计，跳过严格配对。

## 机内采集与回看

前提是本版运行时已在机内运行，UI 和 JPEG 回调均已启用。机内流程不写卡。不要依据 Alpha 直接覆盖或刷写原厂固件。

1. 取景界面短按右键打开快调栏，按 SET 进面板。左键退到分类，选 SYS，再按 SET。前两行仍是累计烘焙和卸载，诊断从第三行开始。
2. 在 NEXT MODE 按 SET 循环选组。默认 B。选 TRACE，确认显示 START 后按 SET。显示 STOP 表示正在录制。按半快门收起面板。
3. 一轮只全按一次，按住拍三张后松开，等相机处理完再进 SYS。选 TRACE 按 SET 停止。看到 REVIEW 时再按 SET 读取已停止的记录。
4. 记下组别、状态、KEY-JPG TK 和 GAPS TK。前者是全按事件到首个有效测量帧候选回调的 tick 数，后者为两段间隔。低于 4 MP 的回调默认不参与测量；拍单张时没有间隔。只有标定稳定且匹配构建时才可换算毫秒。
5. 再按 TRACE 会复查原记录。要开始下一轮，在 NEXT MODE 切换组别，重复同组可循环一圈。TRACE 显示 REPLACE? 后按 SET 才覆盖旧记录。菜单只有一轮 RAM，关机、卸载或主机启动新会话前先抄录或导出。主机启动命令不经过菜单确认，录制期间不要并用两种控制方式。

| 状态 | 处理 |
|---|---|
| JPG / RAW JPG | 都是软件回调。RAW JPG 表示未烘焙时无法排除全部预处理，和照片文件格式无关 |
| SMALL JPG | 回调存在但低于 4 MP 测量门槛，或只有预览/缩略图。不会生成 KEY-JPG 有效数值；需要时用主机显式 `--size` 指定已确认尺寸 |
| NO HOOK / NO JPG | 缺少事件源或本轮没有合适回调。面板不会自动安装事件源 |
| CHECK KEY / KEY ORDER / MODE CHANGE | 全按、释放不完整或模式/驱动变化。保持同一驱动模式，单次按住重测 |
| CHECK N / EXTRA JPG / RETRY / TIED JPG / CHECK JPG | 数量、顺序、重复缓冲区或时间分辨率存疑。详情保留在原始事件中 |
| DRAIN / REVIEW / BUSY | DRAIN 表示停止后仍有在途 writer，等待其结束；之后再显示 REVIEW。不要在拍摄过程中反复切换 |
| OVERFLOW / CLOCK / INVALID / LUT CHANGE | 本轮不用作时序结论。缩短录制，保持 LUT 状态固定。v2 文件另报容量丢弃次数 |

### 可选的主机导出

已有传输连接且同一 RAM 会话仍然存活时，使用 `s1_hw_deploy.py` 的 `flash-trace` 子命令。非默认构建用 `flash-trace --build <目录> status`。空闲时的 `clock` 返回标定 JSON，停止后用 `stop --out <新文件.s1ft>` 导出。工具先校验本地构建清单与运行中 resident，再使用匹配的 `g_v2` 布局；拒绝不稳定快照、旧布局和文件覆盖。能否在本机切换 USB 模式后保留记录仍待实测。第一次测试请先抄下机内结果。

```sh
python tools/usb_transport/flash_trace.py --events captures/round1.s1ft
python tools/usb_transport/flash_trace.py --allow-unknown captures/round1.s1ft
```

若有同次构建的标定，另传 `--calibration captures/clock.json --expected-build-id <采集构建的bin文件SHA256>`。S1FT v2 记录容量丢弃、停止竞争丢弃和驱动模式变化；v1 文件仍可解码。导出时会同时校验头部与整包的双读一致性。缺乏标定时保留 ticks。不要把软件回调填入 `exposure`、`sync` 或灯亮时间。

默认只有尺寸不小于 4 MP 的最大回调候选可用于 KEY-JPG/GAPS。若已确认相机的非默认输出尺寸，使用 `--size WIDTH HEIGHT`；`--min-area` 只改变自动推断门槛。未知事件标签默认保留记录但不产出测量值；仅在误报已排除时使用 `--allow-unknown` 复核。

传入 `--hz` 时，毫秒制 `cdu_gaps` 会附带 `cdu_gap_grid`：计算每个间隔相对 S5 59.94 Hz VD（默认 16.683 ms）的最近整数倍与残差，分类为 `on_grid`/`near_grid`/`off_grid`/`mixed`。单个 gap 只返回 `insufficient_gaps`；容差必须小于半个 VD，避免所有间隔都“命中”。用 `--vd-ms` 和 `--grid-tolerance-ms` 可检验其他假设。该字段只是假设评分，不是 S1 实测，也不能据此认定机身限速。

## 对照拍摄

先固定机位、镜头焦距、机械快门、曝光参数、连拍档、照片格式、光圈、LUT 和卡。先 MF 单灯低功率，再分别换预对焦 AF-S、直接全按、AF-C 和三灯。三种尾缀分别记录，实拍前抄下引闪器及各灯固件版本。每种条件先交替跑 A/B，等灯回电后重复，每轮交换拍摄顺序。只有引闪器支持且设置已核实时才补 C/D。

| 组 | 实际设置 | profile | single_contact_state | send_mode |
|---|---|---|---|---|
| A | 机身无引闪器，无闪光 | none | absent | off |
| B | 单触点，M，One-Shoot | single-m | single | one-shoot |
| C | 多触点，M，One-Shoot | multi-m | multi | one-shoot |
| D | 多触点，M，All-Shoot | all-m | multi | all-shoot |

以 [abcd.json](../examples/flash/abcd.json) 为模板。每次全按分配唯一的 `run_id`。同一条件用同一 `condition_id`，把机身设置、灯尾缀、无线模式之外的固定条件写清。相邻对照轮共享 `pair_id`，每组每轮最多一次。实拍用 `synthetic: false`，不能与示例混合。不同测量设备用不同 `clock` 名称，只有已确认等速且有对应同步点时才提供 `clock_anchors`。例如 `[{"from":"cam","to":"scope","from_t":100,"to_t":5}]` 只校正偏移，不能校正漂移。

开拍前先校验计划，避免拍完才发现这一轮无法配对：

```sh
python tools/usb_transport/flash_plan.py captures/plan.json
python tools/usb_transport/flash_plan.py --json captures/plan.json
```

阻断项包括 `run_id` 缺失或重复、缺少 `synthetic` 声明、合成数据混入实拍、`meta` 里缺 `participant_id`/`device_id`/`batch_id`、arm 与其应有设置不符、同一 `pair_id` 内重复同一 arm、同一 pair 内控制项漂移、有 `clock_anchors` 却没有 `clock`。警告项（不阻断，但会削弱数字的可读性）包括控制项留空、只有单帧因而没有间隔、帧号不连续。退出码非零表示存在阻断项。

时间戳用同一外部时基记录全按、真实曝光、同步参考和各灯主闪。没有可靠曝光参考就填 null，快门声和 JPEG 都不能替代它。帧号从 1 起，保留失败帧。灯状态分为 lit、missed、unmeasured 和 disabled。漏闪率分母只有确认亮和确认漏的样本。预闪单独标记为 preflash。曝光帧率仅在三次连续、可比较且严格递增的真实曝光下计算，为 2 除以首末曝光相隔秒数。

## 指标解释与判定规则

Alpha 2 默认配对保留旧口径；运行对照统计时应使用 `--paired --strict`，按测试者、设备、批次和完整条件隔离。严格模式对缺少必要字段或控制不一致的轮次不计算差值，并在 `excluded`/`missing_reasons` 中给出原因。

先检查 `issues`、`caveats`、`excluded` 和缺测。分组的 `arms` 是描述统计。配对的 `contrasts` 先对每次全按取首张延迟和该次各间隔的中位数，再逐轮相减，最后按毫秒汇总中位数、P95 和有效数。没有配对号不自动推断。同步到灯亮的配对要求对应灯每帧有效，失败仍进入漏闪统计。超过基线波动且可重复才值得继续调查。

| 观测 | 下一步 |
|---|---|
| B−A 首张曝光延迟增大，曝光间隔稳定 | 检查全按到首张曝光之间的等待，换 MF 与预对焦复测，先排除对焦差异 |
| B−A 的真实曝光间隔持续增大 | 检查机身下一张受理条件，固定照片格式与存储条件。对照无闪时的基线波动 |
| 曝光正常，只有 JPEG 间隔增加 | 追踪编码、预处理和缓冲区周转。该现象不能证明机身限制了拍摄帧率 |
| 同步间隔稳定，但灯亮变晚或漏闪 | 按灯分开检查回电、无线链路与分组发送，低功率复测。D−C 只在其余条件固定时可解释 |

本版未采集真实曝光或同步沿，也未确认限速函数和退出条件。没有真实外部参考时，保持结论为待验证。
