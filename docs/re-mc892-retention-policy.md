# MC892 仓库与运行收据保留策略

Git 长期保存源码和文档。小型结构化证据随复跑说明归档，原始运行输出按轮次清理。大小上限按未压缩字节计算，1 MiB = 1,048,576 B。

| 类别 | 上限 | 位置与内容 |
| --- | --- | --- |
| 源码 | 单文件 2 MiB | 现有源码、测试与构建配置目录。版本化的 `registry/`、`sdk/registry/` JSON 属于源码输入和派生索引，同样执行此上限。 |
| 文档 | 单文件 2 MiB | 根目录与 `docs/`。正文记录结论、证据级别、条件、观察值和复跑步骤。汇总表优先用 Markdown。 |
| 小型结构化证据 | 单文件 512 KiB，每轮合计 2 MiB，每项结论最多 5 MiB | 结论所需的小型 `run.json`、`matrix.json`、`SHA256SUMS`、`*.patch` 和报告 Markdown。短摘要可纳入 `docs/`，独立收据归档在仓外 `build/e2e-logs/<任务>/<轮次>/`。`.evidence/` 供本地交接。 |
| 大日志与原始采集 | 入库与结单后保留均为 0 B。运行前设单轮上限，默认 1 GiB 落盘，达到上限收束采集并记明截断 | 日志只写 `/tmp` 或仓外、结单前删除。包括 `native.log`、QMP JSONL、逐事件 TSV、压缩副本、原始帧与内存转储。运行生成的卡镜像、NAND 变体、编译物和缓存走同一临时生命周期。 |

## 忽略规则与复算输入

- `registry/mc892_loader3_i2c_delta.tsv` 是 [Loader3 冷启动复算](re-mc892-e2e-coldboot.md) 引用的 47 行版本化输入，通过单路径例外保留。新增确有用途的 TSV 时，先记录用途、调用方和大小，再为具体文件添加例外。
- `registry/*.json` 和 `sdk/registry/*.json` 保持可跟踪，规则只匹配逐事件输出常用的 `*.jsonl`。文档 Markdown 表随正文保留。小型证据 JSON 允许存储聚合字段，逐事件数组改用计数、地址范围、错误码和关键检查点。
- 全部 `.evidence/` 保持忽略。确需版本化的结论和说明放到 `docs/`，源补丁放项目采用的源码或补丁位置。固件、密钥与本地 `firmware` 软链继续留在 Git 索引之外。

## 结单

1. 收据写明提交、输入和构建标识、命令、运行条件、退出状态、关键观察及分母。失败、截断和未执行轮次各自留状态。摘要可附原始文件的大小与摘要值，标明原件清理后的复核边界。
2. 删除前从原始记录核对摘要，记录仍可重算的字段。计数与对照可以从摘要核算时写清输入。逐事件顺序、逐像素回放等依赖原始数据的结论，注明需要重新采集，并区分新运行与历史运行。
3. 主控核对清单路径、大小及运行状态，处理原始记录与生成物，复核工作树、收据目录与剩余容量。校验清单应明确区分仍保存的文件与仅保留指纹的历史文件。

交付前执行 `git ls-files -i -c --exclude-standard`，输出应为空，并运行 `python -B research/probes/s1_verify_repo.py --json links` 与 `python -B research/probes/s1_verify_repo.py --json hygiene`。

## 2026-12-04 实测瘦身

| 范围 | 清理前 | 清理后 | 目录占用减少 |
| --- | ---: | ---: | ---: |
| 仓库 `.git`（换入核验时点） | 3,023,511,552 B | 2,486,272 B | 3,021,025,280 B |
| 仓外 `build/e2e-logs` | 27,887,755,264 B | 1,411,608,576 B | 26,476,146,688 B |

换入后 `git fsck --full` 退出 0，`git status --porcelain` 输出为空，`git ls-files | wc -l` 前后均为 238。换入前后 HEAD 均为 `80c9bac7fb4f0228748ee18ccc5e440fced91edc`。过滤范围内的分支提交没有变化，临时克隆已丢弃原共享仓的快照引用，GC 回收了不可达对象和临时包。

换入前后，`qemu/mc892_apu0.c` 的 SHA-256 为 `5cc23ee59f5b1c29143b5e465e4f1cba6ba4f31616651e72c94d318e3407ef77`，`research/probes/s1_verify_repo.py` 为 `b0845c76eeee1eadbe864561d70c94c422445f62fe548477a5bb82acf8e3960f`。本文件在追加本节前的 SHA-256 保持为 `a54822e3536b0da0dbddecc8b5bb41ffc31ac81da574a74338c362a4c4f828a2`。

仓外删除 7,517 个文件，涉及 135 个收据目录。136 份重建校验清单均通过 `sha256sum -c`，包括 1 个嵌套收据。26 份删前清单复制自原有清单，另 110 份按现存文件生成。各单的 `SLIM.md` 记录原大小、删除类别及复核边界。执行清单和逐单对照分别为工作区 `build/backup/receipt-delete-plan.tsv` 和 `build/backup/receipt-slim-before-after.tsv`。

工作区 `build/backup/pre-slim-20261204.bundle` 与 `build/backup/pre-slim-80c9bac.bundle` 均通过 `git bundle verify`，优先使用后者回滚。旧 Git 目录保留在 `build/mc892-slim-old.git`，临时克隆的工作树副本保留在 `/tmp/mc892-slim`。工作区外的 9 个验收副本按清单跳过，目录继续保留。

## 夹具保留规则与断链审计

1. **软链与目标同生共死。** 保留软链时保留其文件或目录目标，逐级解析多级软链。删除目标时在同一清单中列出并同时删除指向它的软链。清理前后均以 `find "$S/build/e2e-logs" -xtype l` 核对，逐条记录目标路径及可核对的字节数。
2. **测试夹具白名单。** 将 `mc892-t4a1c-run/osd-233-probe/**` 和任何 `*.py` 直接引用的 `build/e2e-logs/...` 路径写入禁止删除清单，同时涵盖软链目标和测试读取的伴随文件。删除前从仓库根运行 `grep -RIn --include='*.py' --exclude-dir=.venv --exclude-dir=.git -E 'build/e2e-logs|e2e-logs' .`，再按候选文件名及相对路径核对拆分字符串、路径常量与派生输入。以 `test -e` 核验每个输入。`qemu/fixtures/` 中经完整摘要校验的压缩回放夹具随源码版本化。

工作区 `build/backup/fixture-audit.tsv` 保存修复前的 6 处 Python 直接引用、7 处派生引用及 20 条断链。字节数取现存文件的 `stat` 或删前清单，缺少记录时填“未知”。真实门禁受 T4-A1c 命令软链和同目录首、尾两张帧影响。重建恢复了 5 批、10 路、34,024 对真实命令，逐路字节与历史采集相符，两张帧的整文件 SHA-256 与瘦身前相同。原 JSON 的逐路时间戳等元数据缺失，重建文件使用独立的 SHA-256。来历及校验见收据目录的 `FIXTURE-NOTE.md`。

断链数由 20 降至 19。其余包括 3 条 T3A 历史日志索引及 16 条 QEMU 构建或外部 SDK 链接，均无本次门禁的夹具读取。SDK 的 T1a 历史状态及事件文件在审计时缺失，其测试入口有既定的离线夹具。动态观察器目录是执行时创建的输出。
