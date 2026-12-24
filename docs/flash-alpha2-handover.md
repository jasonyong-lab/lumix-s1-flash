# Alpha 2 离线开发交接断点

日期：2026-12-23。起点提交：`89180ee`。本断点只覆盖主机分析、ARM 回调和离线仿真，未连接真实相机，未部署 resident，未产生可信实机闪光时序结论。

## 本轮完成

- 严格 A/B/C/D 配对：测试者、设备、采集批次、条件和完整固定控制域隔离；默认配对行为保留。
- 独立分段指标：`full_to_exposure`、`gap_12`、`gap_23`、`actual_fps`，附加完整三帧子集和逐指标缺测原因。
- S1FT v2：容量丢弃、停止期丢弃、驱动模式变化；主机兼容 v1。
- CDU 诊断：真机预遍形状不再被 stride 误杀；低于 4 MP 的回调默认不作测量帧；面板显示 `SMALL JPG`。
- 时序健壮性：`flat_clock`、未知事件默认阻断、重复 mode 事件去重、`DRAIN` 可见、`MODE CHANGE` 由模式事件覆盖。
- 主机读取：`jpg_diag` 先校验本地构建哈希与运行中 resident，再使用新 `g_v2` 偏移；Site C 独立计数。
- 外部分析：完成 44 个 LUMIX 相关仓库的本地参考抽取；Issue #1 无回复。
- 帧身份贯穿：新增 `frame_identity.trace_frames`，每帧绑定一次全按的 capture→JPEG→release 身份；缺回调保持未测，回调不造帧，duplicate 只记重试，尾随回调不迁移到下一次按下；`analyze` 以加法字段 `frames`/`frame_identity` 暴露。
- 时基注入：新增 `timebase.FixedRate`/`Frozen`/`Drift` 可替换 tick 源端口与 `sampler(source, clock)`，以确定性 host 时钟注入固定频率、冻结、漂移、回绕和高频混叠；标定不稳定时只报 ticks（`timebase_unverified`），稳定时才用 ms。
- 松下机制对比：`docs/flash-mechanism-comparison.md` 从参考库 Luminol（S5）真实源码抽取连拍 `wait_vds`（59.94 Hz VD）、`shot_start/end` busy-wait 拆分、SP804 时基、`flash.c` 四闪光模块与键/CDU ABI，与本项目 `flash_trace`/`flash_sim`/`capture_budget`/`timebase` 逐项对比；每条标 [事实/推断/未知] 与可迁移性，只给离线假设，不含 S1 实机数据。
- VD 网格假设评分：新增 `gap_grid.py`，对毫秒制 `cdu_gaps` 输出最近整数 VD 倍数、残差、逐间隔状态和整体分类；`analyze` 增加 `cdu_gap_grid` 加法字段，CLI 增加 `--vd-ms`/`--grid-tolerance-ms`。12 项测试覆盖精确、吸附、不对齐、混合、空输入、非法值、单 gap 不足和半 VD 容差保护。结果仅为 S5 59.94 Hz 假设评分，不是 S1 实测量。
- QEMU 板级全链路：新增 `qemu/test_flash_trace_board.py`，把 `stage2_v2.bin` 装入 `mc892` 机器（TCG + gdbstub），直接调用真实 Thumb 入口跑 S1FT 会话/停止/导出状态机；5 项通过。此前只有 Unicorn 版本，使用替代内存图，不涉及板级 RAM 与复位路径。

## 修改文件

- `tools/usb_transport/flash_timeline.py`
- `tools/usb_transport/flash_trace.py`
- `tools/usb_transport/frame_identity.py`
- `tools/usb_transport/gap_grid.py`
- `tools/usb_transport/timebase.py`
- `tools/usb_transport/s1_hw_deploy.py`
- `tools/usb_transport/tests/test_flash_timeline.py`
- `tools/usb_transport/tests/test_flash_trace.py`
- `tools/usb_transport/tests/test_flash_examples.py`
- `tools/usb_transport/tests/test_flash_policy_properties.py`
- `tools/usb_transport/tests/test_flash_frame_identity.py`
- `tools/usb_transport/tests/test_flash_timebase.py`
- `tools/usb_transport/tests/test_flash_budget_counterexamples.py`
- `tools/usb_transport/tests/test_flash_gap_grid.py`
- `.github/workflows/flash.yml`
- `examples/flash/abcd.json`
- `examples/flash/replay.c`
- `sdk/runtime/mnt_lut_v2/flash_trace.c`
- `sdk/runtime/mnt_lut_v2/flash_trace.h`
- `sdk/runtime/mnt_lut_v2/flash_panel.c`
- `sdk/runtime/mnt_lut_v2/lut_v2.c`
- `sdk/runtime/mnt_lut_v2/lut_v2.h`
- `README.md`
- `docs/flash-alpha2.md`
- `docs/flash-diagnostics.md`
- `docs/flash-offline-research.md`
- `docs/flash-mechanism-comparison.md`
- `docs/flash-qemu-win-build.md`
- `qemu/build_qemu_mc892_win.sh`
- `qemu/test_flash_trace_board.py`
- `docs/flash-alpha2-handover.md`

## 验证结果

```sh
python -B tools/usb_transport/flash_timeline.py --paired examples/flash/abcd.json
python -B tools/usb_transport/flash_timeline.py --paired --strict examples/flash/abcd.json
python -B -m pytest -p no:cacheprovider tools/usb_transport/tests/test_flash_timeline.py \
  tools/usb_transport/tests/test_flash_trace.py tools/usb_transport/tests/test_flash_examples.py
python -B ..\00-交接\alpha2_probe.py --strict
```

本轮结果：

- 指定验收套件：344 passed，26 subtests passed（QEMU 板级扩展合计 60 passed）。
- `alpha2_probe.py --strict`：`Unmet targets: 0`。
- ARM：`text=29232`，`data=0`，`bss=108960`，`stage2_v2.bin` 大小 29236 B（`.rodata` 对齐填充 4 B）。
- SHA-256：`146ce852833e4714aa9537f8875722d8038fa3d7370d9136ae2c29416be8364a`。
- 2026-12-23 夜间增量：`test_flash_policy_properties.py` 18 项、`frame_identity.py` + 12 项、`timebase.py` + 8 项、`test_flash_budget_counterexamples.py` 8 项、`gap_grid.py` + `test_flash_gap_grid.py` 12 项；均已加入 CI 门禁清单。
- 夜间早期日志曾只检查默认 PATH，误报本机缺 `make`/`arm-none-eabi-gcc`/`qemu-system-arm`。ARM 工具链实际位于 `D:/lumixs1/.build-tools/arm13`，本轮已重新执行完整 ARM 构建。QEMU 已从官方 QEMU 8.2.2 源码构建为 Windows `mc892` 模型，`-M help` 与 TCP qtest 实测通过；构建入口见 `docs/flash-qemu-win-build.md`。完整原厂冷启动仍受明文固件/密钥缺失限制，QEMU 全链路注入未执行。
- replay 示例、S1FT v1 解码、v2 解码、预遍反例、缩略图、溢出、停止竞争、模式事件均已进入正式测试。
- 严格分组对数值类型规范化；不同控制域使用同一 `pair_id` 时分别成为独立组，不会交叉配对或误报重复组别。

完整回归命令和最终构建哈希以本轮交付报告为准；文档改动后需再次运行全仓门禁。

## 已验证与未验证

已验证：

- 主机严格配对算法、缺帧原因和 v1/v2 解码。
- ARM 回调在 Unicorn 中的按键透传、CDU 分类、溢出、停止竞争和模式事件。
- ARM 构建预算与主机/固件字节兼容。

未验证：

- 任何真实快门延迟、曝光间隔、出光完整性、同步沿或限速函数。
- 新 S1FT v2 resident 在真实机身上的加载、缓存一致性、USB 停止/导出和面板读数。
- tick 频率、DVFS 影响、跨 USB 模式连续性和真实 CDU 尺寸分布。
- `g_v2` 构建校验在真实旧 build 混用时的提示路径。

## TRACE 开关对照

单独执行 `python -B tools/usb_transport/flash_timeline.py --trace-effect examples/flash/trace-effect.json`。合成示例的首张、1→2、2→3 外部曝光差分别为 +2、+3、−1 ms。实际采集使用独立文件和真实外部参考，禁止将示例改标为实测。按同一参与者、设备、批次、条件、闪光组别和 pair_id 各采一轮，run_id 唯一，trace_enabled 分别为 false 和 true，保持同一固件、同一测量装置和严格控制项。交替先后顺序，保留失败轮次和负差值。

输出 on_minus_off_ms 为开启减关闭。缺失曝光只使依赖它的指标为 null。检查 excluded、issues_off 和 issues_on，单对差值不能证明扰动可以忽略。该模式不读取 JPEG 时间作为曝光。

S1FT v2 写者在登记后复核会话，未通过时只撤销登记。通过后若在取时期间遇到停止则计入 dropped_stop。面板遇到丢弃或零跨度时隐藏时间，分别显示 DROPPED 或 CLOCK。主机 frames 中 jpeg_tick 仅保留候选标记，invalid_reasons 非空时不计入 measured 或 complete。

## 下一阶段优先级

1. 在机主明确授权后，用已有 A/B 采集窗口做 TRACE 关闭/启用对照，先测记录器自身扰动。
2. 以 MF、机械快门、固定低功率、A/B 交替开始实机矩阵；保留失败和反向样本。
3. 核对同一会话的机内面板、S1FT 导出和外部曝光/同步时间线是否一致。
4. 确认 tick 源和真实 CDU 预遍/预览/缩略图分布，再决定是否引入额外事件源。
5. 只有候选等待可重复解释外部差值且记录器扰动已排除，才评审任何时序修改；默认关闭、可恢复。
6. 继续离线 QEMU 全链路和纯策略属性测试，不把 S5 地址或策略直接移植到 S1。

## 下一次接手

先读 [Alpha 2 开发计划](flash-alpha2.md)、[诊断手册](flash-diagnostics.md)、[离线研究边界](flash-offline-research.md)。运行严格探针和 host 全套，确认 `Unmet targets: 0`。没有新实机数据时，只推进离线可证伪任务；不得把回调当曝光，不得根据合成数据调整快门时序。
