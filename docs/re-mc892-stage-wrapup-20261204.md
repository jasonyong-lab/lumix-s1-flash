# MC892 R37–R39 阶段收尾交接（2026-12-04）

仓库：`/home/user/github-project/lumix/s1/lumix-s1`。本页是阶段收尾交接，供下一会话直接接手；先看 [总交接](../HANDOVER.md) 顶部、[派单台账](re-mc892-dispatch-handoff-20261204.md) 六之七至六之九、[五单补验收总账](re-mc892-five-task-acceptance-20261204.md)。收据根：`/home/user/github-project/lumix/s1/build/e2e-logs/`。

## 1. 权威状态（本阶段收尾时）

- HEAD：`d6f4caf`（R40 复核口径；以 `git log -1` 为准）。
- 当前 HEAD 门禁：**44 套 920/920 PASS**，0 失败/错误/跳过，links 74 篇 924 条，hygiene PASS。最终收据：`mc892-five-task-acceptance-20261204/r39-wrapup-final-post-commit-gate-all.json`（HEAD `d6f4caf`）；R40 复跑收据为同目录 `r40-round1-gate-all.json`。
- 目标：保持 active；A1–A4 未全部达成，不能 `update_goal complete`。
- 当前 Relay：所有 R37–R39 write 单均 terminal；R38 A4 `d2165bdf` 与 R39 SSP2 `ea0cab56` 已 `accept + skip`，R38 APU ready `d934d1a5` 证据固化后 `cancel`，无在飞 write 单。
- 不再新派 R40：用户要求完成当前阶段、写文档和下一会话 `/goal` 提示词；下一会话按 `/goal` 固定循环恢复 2–4 单并行，优先处理 R39 留下的 `2F46 C72F C162` / `C72F/EDB` 语义与零刺激 ready 锁存。

## 2. 判据总账

| 判据 | 状态 | 当前证据边界 |
|---|---|---|
| B1 补丁行为差异 | ✅ | `build/b1/b1-differential.json`、`qemu/table_diff.py`；装载范围内真正阴性对照 `NOT_RUN` |
| B2 CRC 覆盖与失败分支 | ✅ | `mc892-b2-selfcheck-coverage/`、`mc892-boot-selfcheck-timing-20261204/`；区内 6 点、区外 5 点，第三段不等分支实跑命中；被拦是 `push` 编码改动，不是 `udf` |
| B3 写回路径 | ✅ | `docs/re-mc892-writeback-paths.md`；真机/物理介质 `NOT_RUN`，器件和工装条件 `UNKNOWN` |
| A5 门禁 | ✅ | 当前 HEAD 44 套 920/920；0 失败/错误/跳过 |
| A1 自然场 | ⛔/部分 | 自然 192/193、Q117、Event43、模式 1108、S1–S4 已 `QEMU_VERIFIED`；R37 零刺激轮两次 `0x001E`，R38 五轮为 2/1/2/2/2（两次只出现在 VIN 开轮），R39 板内夹具轮 VIN 开/关 2/1 次（三路零值 + APU ready 超时）；无错误正常 UI 主循环仍 `UNVERIFIED` |
| A2 主菜单帧/翻页 | ⛔ | `40A4D4=0`，重启提示画面；MENU/SET 与翻页键验收 `NOT_RUN`；DELETE 路线已否证 |
| A3 JPEG/RAW 落卡 | ⛔ | 零刺激 JPEG 生产、CDU/JPU 写、CMD24/25、变化扇区、新增 SOI 全 0；独立 CMD24 512 B 读回一致；原生快门→编码→落卡 `NOT_RUN` |
| A4 外设原生触发 | ⚠️/部分达成 | **USB 原生枚举已达成**：`usbcharge-runtime=on`+带线+VIN 开时零诊断写枚举 `04da:2370`（ICC2 6 帧、EP0 43 阶段、DWC3 63 事件，R43 已合入 `5294437`）；personality=MNT，`OpenSession` 仍 `NOT_RUN`；无线零刺激无 `0x5005/0`、无 SDIO 访存、无扫描回包，触发来源 `UNKNOWN` |
| 真机 | `NOT_RUN` | `HARDWARE_VERIFIED = 0` |

## 3. 已固化收据与结论

| 目录 | 内容 |
|---|---|
| `mc892-goal-r35-isa/` | ISA 差分 93 文件；三轮 C/Python 8/8；控制 2F46、候选 2F48；`C72F/EDB` 仍 `UNVERIFIED` |
| `mc892-goal-r35-usb/` | USB 六组配对；默认零注入门控 `FF/0/03` 不枚举，`0007` 诊断轮才 `FF/0/02` 枚举 MNT；`OpenSession NOT_RUN` |
| `mc892-goal-r36-a1-baseline/`、`mc892-goal-r36-a1-baseline.json` | 当前 HEAD 零刺激观察器 S1–S4，43.406 s，NAND 前后一致；VIN 原生跟踪 192/193=390/389、Q117=1557、Event43=389、模式 1108 |
| `mc892-goal-r37-a1-ui/` | 65 项校验；uiTSK024 消息循环但 60 s 末重启画面，两次 `0x001E`，`40A4D4=0`；176/176 与 920/920 PASS |
| `mc892-goal-r37-a3-shutter/` | 225 项校验；12 轮固定 NAND；零刺激未使能 INTID 412，JPEG/CMD/SOI 全 0；诊断只证明 FPC ISR 与机械快门初始化可触发 |
| `mc892-goal-r37-a4-wireless/` | 143 项校验；零刺激无 `0x5005/0`、无 SDIO 访存、无扫描回包；双门控/扫描诊断不计原生证据 |
| `mc892-goal-r38-ready/` | 113 文件、59 MB、109 项 SHA256SUMS；五轮 APU 全停 `3EB3`，`0x001E` 2/1/2/2/2；SSP2 配置后无运行期数据帧、反向环生产计数恒 0；`M[0210]` 未置 1 |
| `mc892-goal-r38-a4/` | 218 文件、33 MB、216 项 SHA256SUMS；十组 USB/无线工况；严格零刺激 5004/2=1/0，5005/0=0，SDIO/USB ICC2/DWC3=0；冷插线仅达 `FF/0/03`；选择器写入并复制 1；PTP 值 3 与无线非零请求来源 `UNKNOWN` |
| `mc892-goal-r39-ssp2/` | 134 文件、95 MB、132 项 SHA256SUMS 复核通过；七轮 60 s 零注入冷启动。四个无夹具对照 SSP2 帧/邮箱置 1/反向发布均 0，APU 停 `3EB3`；三个板内夹具轮收齐 16 字，`424F` 将 `M[0210]` 0→1，`12DB` 将反向生产 0→1，VIN 开 ARM 消费 1 项、VIN 关消费 0 项。夹具轮仍停 `2F46`，`0x001E` VIN 开/关 2/1，ready/锁存/`40A4D4` 均 0 |

## 4. R39 验收结论与下一阶段动作

- 单号 `ea0cab56-8e11-4773-9e22-994559d6e302` 已按 `expectedNotice` review 后 `accept + skip`；实验板模未合入主树。
- R39 是中间突破，不是 A1 达标：它证明板内 BIS 首包夹具可让原厂微码收齐 SSP2 首帧、写 `M[0210]` 并发布反向环；也给出四个无夹具对照的全零阴性证据。夹具接线与定时是板模假设，实体 GPIO/时序 `UNKNOWN`，不能当原厂零售启动证据。
- 残留阻塞：夹具轮停 `2F46 C72F C162`，`C72F/EDB` 谓词、宽度和保存/恢复副作用仍 `UNVERIFIED`；`0x001E` 未消失；`7B005FC8` 运行期非零写、ARM `4C5654/56` 锁存、`40A4D4` 菜单处理器均 0；ready 发布与正常菜单 `NOT_RUN` / `UNVERIFIED`。
- **R40 订正（停点性质）**：R39 与 R35 的原始 `qemu.stderr` 显示两处停点均为 `APU0 HALT ... reason=unmodeled instruction`——`2F46` 的 detail 是 `c72f`，候选轮 `2F48` 的 detail 是 `edb0`。主树 `qemu/mc892_apu0.c` 无 `case 0xc72f`；`case 0xedb0` 只接受 `(b & 0xffe0) ∈ {0x7180,0x7580,0x7980,0x7d80}`，停点字节 `0x4988` 给出 `0x4980`。因此这是**解码缺口**，不是"谓词不满足的自然停点"；`C72F` 语义裁决同时影响同族 5 个位点。
- 下一阶段优先：取得 `C72F/EDB` 的独立原厂 ISA 证据；把 SSP2 首帧从板内夹具变成零刺激零售自然事件；再验证 `0x001E` 降到 0、ready 锁存和菜单处理器正向命中。不要把显式 QMP/寄存器/IRQ/按键写、`0007`、冷插线或扫描 shim 计入原生证据。
- 工作树隔离 `--all` 若因密钥/Luminol 失败，必须以主树当前 HEAD 的全仓门禁替代；主树门禁连续绿，不受隔离树 hygiene 影响。

## 5. 工程铁律与硬规则

1. 新增 `.py`/`.md` 后重跑：`research/probes/s1_re_index.py build-catalog --out registry/mc892_mmio_catalog.json` 与 `research/probes/s1_mmio_classify.py > registry/mc892_unmodeled_top15.json`；否则 `test_re_index` / `test_re_mmio_classify` 失败。
2. 改 `qemu/*.c` 必须重编：`sh qemu/build_qemu_mc892.sh --incremental /home/user/github-project/lumix/s1/build/mc892-phase7-source /home/user/github-project/lumix/s1/build/mc892-stock-combined`。
3. 新增 MMIO 设备按冻结轨迹三部分换代：末尾追加 `cold_trace_rows` → 同步 `row_count` / `tsv_sha256` → 历史重建改 `rows[:prior['rows']]`。
4. 密钥只在内存使用，禁止打印、落盘、入 git、进命令行参数。
5. 工作树证据必须在 `cancel`/`accept` 前复制到仓外持久化目录；部分交付优先 `accept + mergeStrategy: skip`。
6. 每轮先读 `git log -1`、`git status`、上次门禁收据、`relay_inspect`，再收单/合并/派单；合并后跑 `links → hygiene → --all`。
7. 不得用“基本完成”“差不多”；未验证写 `UNVERIFIED`，未运行写 `NOT_RUN`，未知写 `UNKNOWN`。

## 6. 给下一会话的可复制 `/goal` 提示词

见 [next-goal-prompt.md](next-goal-prompt.md)。该文件完整包含目标、判据、固定循环、派单规则、已确立事实、工程铁律、停止条件和第一轮动作；直接复制为下一会话的 `/goal` 内容即可。
