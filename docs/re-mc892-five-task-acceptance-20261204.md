# 五单补验收与当前进度总账（2026-12-04）

本页补记旧会话遗留的五张 `review` 派单：先按各自 `expectedNotice` 读取交付，再逐单核对实跑数字、阴性对照、交付物哈希和门禁，最后用 `accept` 结单。结单时三棵旧工作树均使用 `mergeStrategy: skip`，因为交付文件已按同哈希并入主树，不能再把 `cb388f5` 旧基线工作树合回 `ed4fbb513`。

主树补验收基线为 `ed4fbb513`，新增本页并刷新两份登记表后工作树有本次文档改动。当前实跑门禁为 **44 套 920/920 PASS**，失败、错误、跳过均为 0；`links` 72 篇 912 条、`hygiene` PASS。最终三连收据在仓外 `build/e2e-logs/mc892-five-task-acceptance-20261204/`：`final-gate-links.json`、`final-gate-hygiene.json`、`final-gate-all.json`；中间轮为 `gate-links-after-doc.json`、`gate-hygiene-after-doc.json`、`gate-all-after-doc.json`，新增文档前的同等门禁为 `gate-links.json`、`gate-hygiene.json`、`gate-all.json`（71 篇 897 条）。第 34 轮历史收据为 `build/e2e-logs/mc892-r34-gate.LE5TMH/gate.json`。

## 1. 五单验收结论

| 任务 ID | 标题 | 验收结论 | 关键数字与对照 | 收据与交付 |
|---|---|---|---|---|
| `6c30e36a-3ce2-4149-8ba2-b6a1b488de16` | 原生首场 192/193 上游来源侦察 | **接受为只读侦察结论**，不是本单实跑 | `changedFiles=0`，本轮未跑 QEMU；定位 GIC 路由/使能链、驱动写序列、板模 `0x7B19xxxx` 缺设备；首个未发生事件是 loader2 `+0xD08 → 0x7B193448=1` 无设备接收；三个判别实验均 `NOT_RUN`，实体 VIN/CSI/ISP 与相位 `UNKNOWN` | 结论在 Relay review 材料；历史运行证据在 `build/e2e-logs/mc892-image-window-sol/`、`mc892-image-start-sol/`、`mc892-q117-pc/`；后续建模见 [VIN 场时序](re-mc892-vin-field-model.md) |
| `d3931185-5e93-4301-9a19-debfa5ed32f4` | APU0 正向环消费与 ready 写入者 | **接受**：诊断模式达成消费，ready 写入者给出实验边界 | 诊断轮正向 `17/1/0 → 64/1/0`，`131A` 写 `7B005FC4=1`，槽 0 四半字 `008F/012A/8EE4/0000` 与 ARM 实发一致；ARM `4C5308` 提交反向消费。只读/主线对照保持 `63/0/0`、`4C52C0` 0 次。四组延迟槽替代证明 `366A` 写 `M[R0]`，`A4E0 2FE4` 时 `7B005FC8 ← 021A` 并触发 `4C5654/56`；自然发布仍属后续工作 | `build/e2e-logs/mc892-apu-forward-20261204/`（8.6 MB）；[正向消费文档](re-mc892-apu-forward-consume.md)；旧工作树 `43 套 912/912 PASS`、APU 专项 27/27 |
| `6cafdcc9-d446-4c36-aae1-43a4b0b09524` | 启动期自检例程与头部比较测绘 | **接受**：四问均有静态/动态证据分层 | 60 秒零售冷启动 CRC32 入口 `0x587938` 执行 3 次，长度 `1024/1024/131068 B`；RTOS 重读 NAND 元数据 1 轮，5 个 `LOAD` 头通过；未发现通用 program 正文完整性扫描；独立整包切片 `631,579,648` 条循环，TCG 312/323/321 ms | `build/e2e-logs/mc892-boot-selfcheck-timing-20261204/`（由 `/tmp/mc892-boot-selfcheck.NYTJlwh1` 固化）；[自检绘时文档](re-mc892-boot-selfcheck-timing.md)；旧工作树 `43 套 912/912 PASS` |
| `1c18e05c-f634-4610-a4d4-47109d16ee6f` | DMP 光栅化原语补全 | **接受**：像素级回放与阴性/基线对照成立 | 电池提示帧非底色 `11,761 → 13,070`；时区提示帧 `84,865 → 91,678`；历史 34,024 对命令、101 个作业，补采源位图后 `skipped_primitives=0`、`failed_jobs=0`；前五批每帧 `2,793,472/2,793,472 B` 与同次 QEMU 运行一致，8/8 张 R5-F 帧一致；DMP 43/43、ASan/UBSan 19/19 | `build/e2e-logs/mc892-dmp-primitives-20261204/`（1.8 GB 全量复制，含 `PERSISTENCE-MANIFEST.json`）；[光栅原语文档](re-mc892-dmp-raster-primitives.md)；同隔离条件基线与改动版 `--all` 均为 6 失败/46 错误/44 跳过，未增加退化 |
| `4078f9f0-9738-4fd1-935d-fa63bc4681fd` | 板模 VIN 场时序设备 | **接受**：A/B/C 三项验收达成 | 默认 30 Hz 60 秒轮 `192/193=406/405`、Q117 1643、Event 43 405、模式 1108、S1–S4 全 `QEMU_VERIFIED`；`vin=off` 回 `1017/FF0D`，两路 IRQ/Q117/Event43 均 0；60 Hz 等长 5 秒窗 `150/150 → 300/299`，qtest `30/30 → 60/60`；VIN 3/3、密钥扫描 0 匹配 | `build/e2e-logs/mc892-vin-field-20261204/`（31 MB）；[VIN 模型文档](re-mc892-vin-field-model.md)；旧工作树 915 项中 912 通过、3 项冻结基线失败，原基线三项复跑通过；主树后续完成基线换代，当前 920/920 PASS |

五单均已 `accept` 为 `done`。三棵工作树单的 `mergeStatus=skipped`，主树不重复合并。所有作为验收依据的收据与五篇文档快照已在结单前固化到仓外 `build/e2e-logs/`，避免旧工作树清理造成第四次证据丢失。

## 2. 门禁与合并状态

- 主树 `ed4fbb513` 已包含五单交付：`qemu/mc892_vin.c/.h`、`qemu/test_vin_field.py`、`qemu/mc892_osd_gpu.c/.h`、`qemu/test_osd_sd_input.py`，以及四篇新文档；逐文件哈希与对应工作树一致。
- 本次复跑顺序为 `links → hygiene → --all`，全部 PASS。新增本页后按铁律重跑 `research/probes/s1_re_index.py build-catalog --out registry/mc892_mmio_catalog.json` 与 `research/probes/s1_mmio_classify.py > registry/mc892_unmodeled_top15.json`；两份派生登记表内容未产生额外 Git 改动。最终 `gate-all-after-doc.json` 记录 44 套 920 项，失败/错误/跳过 0，links 72 篇 912 条。
- 旧工作树报告中出现的 `FAIL` 不作为代码退化：DMP 的失败/错误/跳过与同条件基线逐套一致，VIN 的 3 项失败来自新增 MMIO 设备后的冻结注册表/冷启动轨迹基线；主树已按三步换代处理。
- 读单中的 APU0 消费、VIN 60 Hz 长跑、DMP 诊断回放、自检独立整包扫描均明确带诊断条件或 `UNKNOWN` 边界，不与零诊断写零售冷启动混写。

## 3. 当前判据总账（补验收后）

| 判据 | 状态 | 当前结论 |
|---|---|---|
| B1 补丁行为差异 | ✅ | CRC32 表项 1 bit 差分、前后输出与装载范围对照已有收据；真正阴性对照仍 `NOT_RUN`，口径已收紧 |
| B2 CRC 覆盖与失败分支 | ✅ | 区内 6 点、区外 5 点，唯一拦启动的是 CRC 例程入口 `push` 编码改动；不是 `udf` |
| B3 落地路径 | ✅ | 物理烧写/升级器/运行时注入逐条评估，工程判断与实测分开，未知项 `UNKNOWN`/`NOT_RUN` |
| A5 全仓门禁 | ✅ | 当前主树 44 套 920/920，0 失败/错误/跳过 |
| A1 自然场进入 UI 主循环 | ⛔ | 192/193 自然产生与模式 1108 已达成，但仍有 `0x001E` 双来源；`2F48 EDB0 4988 FFF3` 是带 H8 首包和 60 对场节拍的候选模型停点，不是主树零刺激自然停点；`366A → 0x7B005FC8 → 4C5654/56` 仍 0 次、真实语义 `UNVERIFIED` |
| A2 主菜单帧与翻页 | ⛔ | DELETE 路线已否证；主菜单帧仍 `NOT_RUN`，排在 A1 之后 |
| A3 快门→JPEG 落卡 | ⛔ | 夹具和卡写通路可用，但 CDU/JPU、CMD24/25、扇区变化、JPEG SOI 在自然轮仍为 0；排在 A1 之后 |
| A4 外设原生触发 | ⚠️ 部分 | 早轮转述的“USB 原生枚举达成”已收紧：R35 可校验结论为默认零注入轮不枚举，显式 `0007` 诊断轮才枚举到 MNT `04da:2370`；PTP `OpenSession` 未达成。R37 无线零刺激无 `0x5005/0`、无 SDIO 访存、无扫描回包；JPEG 通道自然完成仍待验收 |
| 真机/物理介质 | `NOT_RUN` | `HARDWARE_VERIFIED = 0`；物理烧写链路、器件门、机身时序均为 `UNKNOWN` 或 `NOT_RUN` |

**总体：B 组与 A5 达标，A1–A4 未完成，目标未结束。** 下一步不是把 `2F48` 当已定自然停点，而是先用独立 ISA 依据裁决 `C7xx`/`EDB0/EDB1` 候选，并在零刺激、零诊断写零售轮里重新确认停点；随后才谈 `366A` 自然写 `0x7B005FC8` 并被 ARM `4C5654/56` 锁存、解除 `0x001E`。

## 4. 交接给下一班

1. 先读本页与 [总交接](../HANDOVER.md) 顶部，不要按旧段落里"四单在飞"或"在 worktree 中"的表态找任务；本批五单已结单，当前 Relay 列表无在飞任务。
2. 用 `build/e2e-logs/mc892-five-task-acceptance-20261204/final-gate-all.json` 对齐最终门禁；四篇旧技术文档中的工作树/`tmp` 收据路径应读作历史路径，等价数据已固化到本页第 1 节的仓外目录。
3. 五篇交付文档快照在 `build/e2e-logs/mc892-five-task-acceptance-20261204/docs/`。原始技术文档保持不改动，以保证其收据内 `document_sha256` 仍可验证。A3 快门落卡原始收据已补固化到 `build/e2e-logs/mc892-a3-capture-card-20261204/`；旧 USB/DELETE 逐轮细节只能按转述引用。
4. 下一轮若继续，不要重跑 DELETE 路线，也不要把 `C72F` 的两个未裁决候选合入主树；先处理 `2F48` 谓词栈保存/恢复对的独立 ISA 依据和自然路径 ready 锁存。
5. 结单前继续遵守硬规则：所有要引用的收据和未跟踪新文档，必须先复制到仓外 `build/e2e-logs/<name>/`；部分交付用 `accept + mergeStrategy: skip`，不用 `cancel`。

[派单台账](re-mc892-dispatch-handoff-20261204.md) · [文档索引](README.md) · [第 34 轮 APU0 C72F 取证](re-mc892-apu0-c72f.md) · [无线请求门控](re-mc892-wifi-native-coldboot.md)
