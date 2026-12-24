# Alpha 2 离线研究与证据边界

日期：2026-12-23。适用 DC-S1（MC892，V2.40）。本文只记录未接相机可完成的研究、实验和结论，不把外部项目、合成样本或仿真结果当成 S1 实机证据。

## 目标回顾

P0 依次为：降低闪光状态下首张快门响应延迟；定位连拍限速条件；提高连续拍摄的实际出光完整性。P1 为降低拍摄间隔抖动、区分 AF/光圈/快门/同步/JPEG 的等待来源、改善多灯离机一致性。P2 为 TTL、HSS 和兼容性研究。每个候选原因必须同时保留支持证据、反例、测量误差和未排除解释。

## 外部资料调研

工作区外参考库按公开仓库浅克隆，不并入本仓库，也不复制原厂镜像、密钥、EEPROM 或个人日志。检索覆盖 LUMIX 固件定制、S1/S5 逆向、QEMU、插件运行时、PTP 与闪光时序。选中 51 个仓库，成功取得 44 个；7 个因 GitHub 连接中断或工作树恢复失败未完成。失败清单保留在工作区外 `clone_manifest.json`。

| 项目 | 许可 | 对本项目的价值 | 不可直接复用 |
|---|---|---|---|
| [LumiMod/Luminol](https://github.com/LumiMod/Luminol) | MIT | 插件生命周期、hook_bl、QEMU 时序注入、SP804 时间基、连拍和闪光策略分离 | S5 地址、ABI v3 和硬件行为 |
| [qh7574/lumix-s1-devkit](https://github.com/qh7574/lumix-s1-devkit) | GPL-2.0-or-later | DC-S1 QEMU、Stage-1/2、S1P 插件、卡启动与 Safe-Updater 结构 | 需自有固件/密钥，GPL 传染边界；本机已从源码构建可运行的 Windows `mc892` QEMU（8.2.2，`-M help` 与 TCP qtest 通过），但完整原厂冷启动仍缺明文固件/密钥 |
| [frxncyyy/nova](https://github.com/frxncyyy/nova) | MIT + Commons Clause | SD 卡 RAM 加载、PC 模拟器、真固件回归、故障自动跳过 | GX80 SoC/地址，Commons Clause 限制销售 |
| [iampaulc/open-camera-firmware](https://github.com/iampaulc/open-camera-firmware) | MIT | UPD 容器解析、分区/加载地址、只读取证流程 | DC-S1 encMode=3 代码区仍需密钥，不能据容器结构定位闪光函数 |
| [Siegfried82/lumix-s1m2-research](https://github.com/Siegfried82/lumix-s1m2-research) | 无许可证 | 证据分级、DEAD_ENDS、复现与未恢复范围记录 | S1M2 机型；无许可证，代码不可复用 |
| [yikeshuuu/lumix-gen1-fw-key-guide](https://github.com/yikeshuuu/lumix-gen1-fw-key-guide) | MIT | 初代 S1 容器、服务模式只读通道、运行期明文定位与验证判据 | 不含密钥/镜像；访问服务模式需机主单独授权 |
| [ocf-archive/lumix-dc-s1-firmware-tools](https://github.com/ocf-archive/lumix-dc-s1-firmware-tools) | 无许可证 | 确认 DC-S1 V2.40 为 53 分区、encMode=3、ECDSA P-256，代码分区只读 | 无程序明文反编译，不提供异物地址 |
| [hesperus-project/hesperus-emulator](https://github.com/hesperus-project/hesperus-emulator) | GPL-3.0-or-later | 虚拟时钟、事件 Scheduler、快门引脚建模方法 | AArch64/S9，架构不同 |
| [Lucas-Qh-Lai/lumix-s5-all-in-one](https://github.com/Lucas-Qh-Lai/lumix-s5-all-in-one) | MIT | 与 Luminol 同地址的独立实现，可交叉核对 S5 连拍状态 | S5 地址，项目自述存在混刷风险 |

## 事实、推断与未知

事实：

- DC-S1 V2.40 的程序组件受 **5 轮 AES-128-CBC（第 5 轮无 MixColumns，非标准 AES）** 和 ECDSA P-256 保护。
- **2026-12-24 更正**：使用官方邮件提供的 S1 KEY，`inspect_container.py --key-file` 对 `S1___V24.bin` 报 `verified_entries: 53`、`skipped_entries: 0`。此前"公开工具不能离线产出程序明文"的结论已作废。
- 此前被视为"已按已知函数字节核对为密文"的 `ocf-archive/lumix-dc-s1-firmware-tools/decrypted_partitions/*.bin`，实测**是容器原样的字节切片**：`S1___V24.bin[97792:101888]` 与 `03_program.bin[:4096]` 逐字节相同。该目录名属误名，不能作为"密文已确认"的证据。
- 64 B ECDSA P-256 签名位于 `[0x220,0x260)`，**只覆盖头部镜像**（`data[:0x40] == data[0x2A0:0x2E0]`），不覆盖任何组件明文。
- Luminol 的连拍、闪光和 TTL 结论来自 S5，不能仅凭同族 SoC 迁移到 S1。
- 本仓库现有记录器只读按键与 CDU 回调，不读取真实曝光、同步沿或灯亮脉冲。
- 截至 2026-12-22，Issue #1 没有社区回复或可分析轮次。

推断：

- S1 可能同样存在可用的 27 MHz SP804 类时基，但地址、分频、DVFS 和回放状态均未确认。
- Luminol 的 `wait_vd`、shot start/end 和热靴状态结构在 S1 上应有对应实现，但不能复用 S5 数值。
- S1 的 CDU 预遍、预览和缩略图可通过尺寸、stride、bitstream 和扩展标记组合分类；需要真机状态分布验证。
- **闪光相关字符串不在 `program`，而在 `postboot5`**（实测）：`FLASH[IN] : %d` @明文偏移 `0x26c44`、`menu_item_id_flash*` 11 条 @`0x33628` 起、`backlight_strobe` @`0x9bc44`。`program` 只含 1 处 `KEY_SHUTTER_HALF/FULL` 与 `KEY_EXPOSE`。此前在 `program` 内搜 `flash` 零命中，是方向错误而非功能不存在。
- `postboot5` 以 `LOAD` 起头，头部 `w0=w3=0x552f70c`、`w4=0x1c986d4`；但字符串字面量指针投票的最高分落在 `0x1be4d00` 附近，两者不一致。**运行基址尚未确定。**

未知：

- 首张延迟发生在全按受理、AF/光圈准备、快门、闪光发送还是 JPEG 前处理。
- 连拍限速由曝光间隔、写入背压、JPEG 队列或热靴状态中的哪一项触发。
- 记录器在多核、缓存和停止竞争下的真实开销与快照一致性。
- 单触点是否被机身识别为独立模式，以及其固定等待的退出条件。
- `postboot5` 的运行基址，以及 `FLASH[IN]` 的调用点与热靴状态字地址（基址未定，无法反查 literal pool）。
- 64 B 签名的信任根与精确覆盖范围（仅测出"头镜像一致"这一必要条件）。
- 热靴单触点与多触点对应的状态字取值。

## 已执行的离线实验

1. 严格 A/B/C/D 配对：按测试者、设备、批次、条件和完整控制域隔离，输出 `gap_12`、`gap_23`、`actual_fps`；缺帧按指标独立判定。
2. S1FT v2：保留 v1 解码；新增容量丢弃、停止竞争丢弃和驱动模式变化事件。
3. CDU 分类：真机 6000×1120/38400 预遍不再误报 geometry；低于 4 MP 的回调不自动充当测量帧。
4. 时间语义：零跨度标为 `flat_clock`；未知事件保留记录但默认阻断测量，可用显式开关复核。
5. 面板与导出：`SMALL JPG`、`DRAIN`、`MODE CHANGE` 与主机状态分开；Site C 使用独立计数。
6. 数据完整性：v2 replay、溢出截断、停止竞争、模式事件、缩略图、短 CDU 参数均有回归。
7. 静态预算：`g_v2` 读取增加构建哈希校验，防止旧 resident 用新偏移静默误读。
8. 纯策略属性测试：`flash_sim.simulate` 与 `capture_budget.burst` 的不变量在 480 组闪光组合和多种队列参数上通过；只证明合成决策模型自洽，不证明实机行为。
9. 帧身份贯穿：`frame_identity.trace_frames` 对每张帧只认一次全按，回调数量不等于曝光数；行为用 12 项测试固定（缺回调未测、回调不造帧、duplicate 只记重试、尾随回调不迁移、press 前回调无归属、多帧不虚增）。仍属软件标记语义，不代表真实曝光。
10. 时基冻结/漂移注入：`timebase` 提供可替换 tick 源（`FixedRate`/`Frozen`/`Drift`/`sampler`），以确定性 host 时钟注入固定频率、冻结、漂移、回绕和高频混叠；标定不稳定时分析器只报 ticks（`timebase_unverified`），稳定时才用 ms。属合成端口自洽，不代表实机 tick 频率或 DVFS。8 项测试通过。
11. capture_budget/flash_sim 反例：用具体成对数字证明单一"每秒张数"指标会误导——快卡 burst 报 50 张全速，但 flash 回电 2s 在 5s 窗口最多 3 次出光；慢卡把 `steady_fps` 压到 0.4 而闪光每 0.1s 仍 `fires`；`duration=1s` 只拍 4 张却仍留 182MB pending、9.1s drain；`reduced` 320 GN 缺标定 `fires=True` 却无曝光数；近过曝/远欠曝都 `fires`；recycle 尖点 2.0 通过、1.999 阻断。8 项反例测试通过，区分存储背压、物理闪光与机身窗口，仍属合成模型。
14. QEMU 板级全链路（2026-12-24 完成）：`qemu/test_flash_trace_board.py` 把链接好的 `stage2_v2.bin` 装进 `mc892` 机器（TCG + gdbstub，不使用 Unicorn 的替代内存图），直接调用真实 Thumb 入口 `ft_init`/`ft_control`/`key_filter_hook_c`/`cdu_hook_a_c`，让 S1FT 会话、停止与导出状态机跑在板级模型自己的 RAM 和复位路径上。5 项通过：BIN 原样落在链接地址且 `.bss` 缓冲零填充；START→按键/CDU→STOP 产生可导出 burst；STOP 后事件不增长且重新 START 递增会话；`dropped_stop` 只标记不截断；未知事件标签阻断毫秒制。仅为状态机与内存布局在板级模型上的一致性，模型没有快门、热靴、闪光回电或传感器。
15. 板级时钟可换性检查（2026-12-24 完成）：`qemu/test_vin_recorder_clock.py` 断言 `mc892` 模型里**两个时钟不同源**——VIN 场中断排在 `QEMU_CLOCK_VIRTUAL`（qtest `clock_step` 推进），而记录器读的是 `MC892_TICK_VA` 这个 guest RAM 字，模型从不写它。因此 QEMU 里的 burst 间隔只能反映注入的 tick，不能当毫秒测量：模型不合成 tick、`ft_port_tick` 是 12 字节的单纯 load、无标定时 `analyze` 不给 `ms`。同时固定了 `allow_unknown` 的真实语义：它放行测量但**不删除** issue，操作者仍能看到数字的依据。5 项通过。
16. 模型闪光能力缺失守卫（2026-12-24 完成）：`qemu/test_mc892_flash_absence.py` 把「这个模型不能证明闪光」写成可执行断言——设备源码里不存在 X-sync、热靴、出光、回电、灯态等概念（按整词匹配，避免 `ttl` 命中 `LITTLE_ENDIAN`、`strobe` 命中 BIS 选通这类幻影）；`analyze` 报告里没有可被误读为闪光结论的字段；刚起板的模型只有注入的 tick 字，没有第二个承载热靴或灯态的字。若将来有人加桥接，这三项会失败，迫使结论重新推导而不是静默升级。
17. 采集前计划校验（2026-12-24 完成）：新增 `tools/usb_transport/flash_plan.py`，在**开拍前**判定一份采集计划能否产生可用结论，而 `analyze_run` 只在事后拒收坏数据。阻断项：空计划、缺/重复 `run_id`、缺 `synthetic` 声明、合成数据混入实拍、作用域键缺失、arm 与其应有设置不符（A=absent/off、B=single/one-shoot、C=multi/one-shoot、D=multi/all-shoot）、同一 pair 内重复同一 arm、pair 内控制项漂移、`pair_id` 无 `condition_id`、有 `clock_anchors` 却无 `clock`。警告项：控制项未设、单帧 run（不可能有 gap）、帧号不连续。22 项测试；CLI 对 `examples/flash/abcd.json` 正确报 `BLOCK synthetic_in_real_plan x4`。
18. 官方 KEY 真实解密（2026-12-24 完成）：用官方邮件提供的 S1 KEY 解 `S1___V24.bin`，53/53 分区 SHA-256 全通过，得 90,220,544 B 真明文。实测修正项：① 加密为 5 轮 AES 变体（第 5 轮无 MixColumns），非标准 AES；② `ocf-archive/decrypted_partitions` 是容器切片而非解密产物；③ 闪光字符串在 `postboot5` 而非 `program`；④ 64 B ECDSA 签名只覆盖头部镜像。产物含原厂代码，只落 `.tmp`，不入仓库。
19. Lutista+ 底座评估（2026-12-24 完成）：克隆 `qh7574/s1-mod-lutista-plus`（GPL-2.0，已可刷入实机）。它把本项目缺的接口都做成了 ABI：`S1_KEY_ID_SHUTTER_HALF/FULL`、`0x005E00E0` 编码器前回调 + `S1PhotoSlice.phys_step`（`>1` 即速率控制预遍，不必再靠面积阈值猜）、`ui_register_lv_hud`、`s1_kv`、77.16 Hz 原厂验证时基、`dram_sleep`(`0x00384BC4`) 关机全量卸载。**硬冲突**：它的 Stage-2 占 `0x00E00000..0x00E40000` 全 256 KiB，本项目 `stage2_v2` 基址 `0x00E040AC`、bss 到 `0x00E38000`，两者重叠；hook 目标也不同。同机不能并存，本项目须改写为 `.S1P` 插件而非独立 Stage-2。

这些结果只证明主机算法、ARM 回调和仿真链路正确，不证明真实快门延迟、闪光同步或连拍限速。

## 下一批可执行的离线实验

优先级从高到低：

1. 在已有 MC892 QEMU 中注入半按、全按和 CDU 回调，走完整 S1FT→分析器链路，验证 trace 会话、停止和导出状态机，而不是只调用 Unicorn 函数。（2026-12-24 完成，见下方已执行实验第 14 项：`qemu/test_flash_trace_board.py`，5 项通过。）
2. 纯策略属性测试（2026-12-23 完成）：把 `flash_sim` 的闪光决策与 `capture_budget` 的整帧队列抽象为纯函数，验证 ready 必触发、阻断必不触发、电子快门/超同步/回电不足永不触发、`reduced` GN 缺标定只返回 None、数值全有或全无、功率/ISO 单调、光圈/距离反向单调、队列不超容量且不越过请求时长、不虚构帧。18 项通过。
3. 帧身份贯穿（2026-12-23 完成）：`frame_identity.trace_frames` 把每个实际帧绑定到一次全按，链路为 capture→JPEG 回调→release；缺回调保持未测，回调不造帧、duplicate 只记重试、尾随回调不迁移到下一次按下；`flash_trace.analyze` 以加法字段 `frames`/`frame_identity` 暴露，不改变既有指标。12 项测试通过。
4. 时基冻结/漂移注入（2026-12-23 完成）：`timebase.FixedRate`/`Frozen`/`Drift` 构成可替换 tick 源端口，`sampler(source, clock)` 把端口适配给 `flash_trace.calibrate`；以确定性注入检验固定频率（1000 与 32768 Hz 估计成比例）、冻结（`tick_not_advancing`）、漂移（超容差即不稳定）、回绕（半周期内回绕仍稳定）、高频混叠（判 `tick_ambiguous_or_non_monotonic`）；标定不稳定时 `analyze` 回落 raw ticks 并置 `timebase_unverified`，绝不虚构频率。8 项测试通过。
5. capture_budget/flash_sim 反例（2026-12-23 完成）：用 `capture_budget.py` 与 `flash_sim.py` 的成对具体数字暴露单一指标的误导性——快卡 burst 全速 50 张 vs 闪光回电 2s 在 5s 窗口最多 3 次出光；慢卡 `steady_fps=0.4` 但闪光每 0.1s `fires`；`duration=1s` 只拍 4 张仍有 182MB pending/9.1s drain；`buffer_filled` 仅标存储到顶；reduced 320 GN 缺标定 `fires=True` 但曝光数 None；近过曝/远欠曝皆 `fires`；recycle 尖点 2.0 通过、1.999 阻断。8 项反例测试通过，区分存储背压、物理闪光与机身等待。
12. 其他松下项目机制对比：从参考库 Luminol（S5 MC801 V2.90）真实源码抽取连拍 `wait_vds`（59.94 Hz VD 量化）、`shot_start/end` 的 busy/wait 拆分、1.6875 MHz SP804 时基、`flash.c` 四闪光模块与键/CDU ABI，与本项目 S1 的 `flash_trace`/`flash_sim`/`capture_budget`/`timebase` 逐项对比，逐条标 [事实/推断/未知] 与可迁移性，写入 `docs/flash-mechanism-comparison.md`。属机制对比与离线假设，不含任何 S1 实机数据。
13. VD 网格假设评分：`gap_grid.score` 对毫秒制 `cdu_gaps` 计算最近 59.94 Hz VD（1000/59.94 ms）整数倍、残差和精确命中/容差吸附/偏离分类；`analyze` 增加 `cdu_gap_grid` 加法字段，CLI 暴露 `--vd-ms` 与 `--grid-tolerance-ms`。12 项测试覆盖精确、吸附、偏离、混合、空输入、非法值、单 gap 不足和半 VD 容差保护；仅是 S5 机制假设评分，不是 S1 实测量，也不能证明连拍限速。
6. 在获得机主明确授权后，才进行服务模式只读 RAM 取证、S1 热靴结构定位或 resident A/B 部署。

## 安全与仓库边界

不纳入原厂镜像、密钥、EEPROM、个人备份、未脱敏日志、设备序列号或现场照片。外部项目只作为工作区外参考，不复制其代码进入本仓库，除非许可证和隔离边界另行评审。任何真机连接、部署、刷写或 GitHub 发布均需相应授权。
