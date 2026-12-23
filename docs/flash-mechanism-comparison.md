# 松下相机机制对比：S5（Luminol）与本项目 S1 记录器/模型

日期：2026-12-23。适用 DC-S1（MC892，V2.40）离线阶段。本文只做**机制层面对比**，不移植 S5 地址，不把 S5 实测数值当成 S1 结论。所有"事实"均指向参考库真实源文件行；凡未读到源码的推断一律标注，不得当作实测。

参考库位置：`D:/lumixs1/references/github/LumiMod__Luminol`（S5 MC801 V2.90，ABI v3）。本项目实现均在 `s1-flash-release` 仓库内。

## 分级约定

- **[事实]**：能在参考库源码或本项目源码中按 `文件:行` 直接核对。
- **[推断]**：基于同族 SoC/同厂商软件的合理推测，S1 上未确认。
- **[未知]**：未读取到可核对源码或未取得实机数据。

可迁移性三档：**方法可借鉴**（思想/量纲/划分方式）｜**数值不可复用**（S5 地址、表值、毫秒数）｜**未知**。

## 对比总表

| # | 机制 | S5（Luminol）事实 | 本项目 S1 现状 | 差异 | 可迁移性 | 级别 |
|---|---|---|---|---|---|---|
| 1 | 连拍帧间等待的量纲 | `wait_vds` 以 59.94 Hz VD 为单位（1 VD≈16.683 ms），由 `0x064A847C→BL 0x064A7FFA` 读取工厂表 `0x063188EC..0x06318912`：`0x06318900`(机械/EFC,Afs/MF)=1 VD；`0x06318901`(E快门)=4 VD→9 VD=150.2 ms；`0x0631890E`(AFC)=0 VD（`plugins/burst.c:4-16`） | 记录器事后以 ms/ticks 输出 `cdu_gaps`、`full_to_first_cdu`；无"VD 量化等待"这一原生量纲（`tools/usb_transport/flash_trace.py:242-245`） | S5 把限速表达为**机内整数 VD**；本项目只看到主机侧回调间隔 | 方法可借鉴（VD 量化视角）；数值不可复用 | 事实 |
| 2 | 快门类型对帧间等待的影响 | 同一 Burst-H 下，E 快门 `wait_vds=4` 被人为节流到约 6.67 fps，机械/EFC 为 1 VD 接近物理极限；电子快门可覆盖 `4→0/1/2` VD（`plugins/burst.c:8-13`） | `flash_sim` 用 `shutter` 枚举区分 `electronic` 直接判不闪/超同步（`flash_sim.py:19-24`），不建模"快门类型改变帧间等待" | 本项目把快门当作闪光可行性开关，S5 显示它还改变连拍节流 | 方法可借鉴（把快门类型纳入等待来源） | 事实 |
| 3 | 等待来源拆分（busy vs wait） | `shot_start`/`shot_end` 两个 hook（`0x064A7428`/`0x064A64D6`，`plugins/burst.c:38-41`），`dt_busy_us=burst_delta_us(prev_start→本帧)` 累计 `sum_busy_us/busy_cnt`，日志输出 `avg_busy`、`ms busy`（`plugins/burst_inc/s5_burst_logic.h:305-320,382-420`）——**机身内部**的忙/等拆分 | 本项目 `pre_encode_work`（CDU 回调 work）与 `full_to_first_cdu` 是**主机侧软件标记**拆分；`exposure_lag`/`sync_lag` 恒为 `None`（`flash_trace.py:244-245`） | S5 能拆机身内部忙/等；本项目只拆"全按→首个 CDU"与"CDU 间隔"，未拆机身内部 AF/光圈/快门/同步 | 方法可借鉴（busy/wait 两段法）；S5 地址不可复用 | 事实 |
| 4 | 连拍会话分段判据 | `burst_on_wait_vd` 仅当 `BURST_SESSION_GAP_MS=3000` 内且 `mode/is_eshut/is_afc/is_burst_h/shutter_type/orig_vd/used_vd` 全匹配才续会话，否则开新会话（`s5_burst_logic.h:18-23,192-217`） | 分析器按 `profile`、`session`、`mode/drive` 变化分段并去重 `mode_changes`，多段即报 `mode_or_drive_changed`（`flash_trace.py:151-158,230-239`） | 判据维度不同：S5 用 7 元参数签名 + 3 s 间隔；本项目用 mode/drive + profile/session | 方法可借鉴（控制域签名分段思想已一致） | 事实 |
| 5 | 时基 | 1.6875 MHz SP804 下计数器，经 `0x067076D4(1)` 读取（`plugins/burst.c:47`）；SP804 容差 `BURST_SP804_TOL_US=20000` µs（`s5_burst_logic.h:23`） | `timebase.py` 提供可替换 tick 源 `FixedRate/Frozen/Drift`+`sampler`；标定不稳定回落 raw ticks 并置 `timebase_unverified`（`flash_trace.py:134-138`） | S5 已确认真实 tick 频率；本项目仅有可承载任意频率的**端口**，真实 tick 未确认 | 方法可借鉴（SP804 类时基 + 容差）；频率数值未知，不可复用 | 事实+推断 |
| 6 | 闪光策略集成方式 | `flash.c` 在固件内 hook 修改机身时序：TTL 延迟优化（Adaptive≈19-35 ms / Safe-Single≈45-59 ms / Stock-Opt≈80-95 ms，`plugins/flash.c:5-7`）、帧率策略 60/120 fps（`:8-11`）、MF 机械 H 连拍 3.55→≈6.66 fps（`:12-14`），均改 NAND 外 hook_bl | 本项目 `flash_sim` 是**纯主机策略模型**，建模电子快门/超同步/recycling 阻断与 GN/EV（`flash_sim.py:16-41`），不改固件、不 hook；定位是"先测记录、再评审是否改时序"（`docs/flash-offline-research.md:88`） | S5=直接 patch 机身；本项目=先测量再评审 | 数值不可复用（S5 毫秒数是 S5 实测）；仅可作 S1 未来 A/B 的对照假设 | 事实 |

## 值得 S1 借鉴的可证伪离线假设

以下仅为**离线假设**，用于设计将来的实机 A/B，不代表 S1 实机结论：

1. **H1（VD 量化）**：若 S1 连拍帧间间隔聚簇在 16.68 ms 的整数倍附近 [事实来源：S5 `burst.c:5` 的 VD=16.683 ms]，则限速更可能是机内 VD 计数而非纯物理。离线评分器 `gap_grid.score` 已实现：默认 VD=1000/59.94 ms、容差 1 ms，输出每个 gap 的最近倍数、残差和 `on_grid`/`near_grid`/`off_grid`/`mixed`；单个 gap 返回 `insufficient_gaps`，容差不得达到半个 VD。`flash_trace --hz` 的毫秒结果增加 `cdu_gap_grid` 加法字段，CLI 可用 `--vd-ms` 与 `--grid-tolerance-ms` 复核不同假设。12 项测试覆盖精确命中、容差吸附、不对齐、混合、空输入、非法值及两种防假阳性边界。该结果只是假设评分，不是 S1 实测，也不构成快门时序结论。
2. **H2（快门类型改变等待）**：机械 vs 电子快门下同一连拍档 `gap_23` 存在系统性差异 [事实来源：S5 `burst.c:8-13`]。可证伪方式：A/B 仅切换快门类型，控制其余全固定。
3. **H3（busy/wait 拆分必要性）**：现有 `full_to_first_cdu` 与 `cdu_gaps` 不足以定位首个延迟发生在 AF/光圈/快门/同步/JPEG 哪一段 [事实来源：S1 `flash_trace.py:245` 三者为 None]。需引入类似 S5 shot_start/end 的双时间戳分段——但 S1 的对应 hook 地址未知，属[未知]。

以上三条均**未在 S1 实机执行**，本机无相机、无真实采集数据。

## 未抽取/未知（诚实清单）

- S1 的 SP804 类时基真实频率、分频、DVFS 影响：`docs/flash-offline-research.md:36` 仅列为推断（27 MHz 类），未确认。
- S1 的 shot_start/end、wait_vds 表、热靴状态结构是否存在对应实现：**未知**，本节未读取到 S1 侧任何对应源码。
- `s5_photo_cdu.h`（956 行）只读头部 40 行，其 8 槽 LRU/双通道锁/DAG 序列化细节未与 S1 的 CDU 回调分类（`flash_trace.py:167-199`）逐字段对齐，标为**未知**，不在此臆断等价。
- `s5_key_abi.h`（423 行）只读头部，按键 ABI 字段未与 S1 的 84 字节按键包（`tests/test_flash_trace.py:93-104`）逐字段核对，标为**未知**。

## 边界声明

本文所有 S5 内容为真实源码引用，S1 内容为本地软件模型现状；两者之间的"对应/差异"是分析结论，**不构成 S1 实机证据**。不得据本文调整 S1 快门时序，不得移植 S5 地址或数值。任何真机连接/部署/刷写仍需机主明确授权。
