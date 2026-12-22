# 仓库离线验收工具

在仓库根目录执行。工具默认审计脚本所在的 checkout，普通 checkout 和独立 worktree 的用法相同。总控只使用 Python 标准库、Git 及仓库已有的测试和 SDK 自检。

```sh
base=/home/user/github-project/lumix/s1
py="$base/.venv/bin/python"
build="$base/build/mc892-stock-combined"

"$py" -B research/probes/s1_verify_repo.py hygiene --json
"$py" -B research/probes/s1_verify_repo.py links --json
"$py" -B research/probes/s1_verify_repo.py registries --json
"$py" -B research/probes/s1_verify_repo.py tests --dry-run
"$py" -B research/probes/s1_verify_repo.py tests --suite 'qemu.*' --suite sdk/tests \
    --qemu-build "$build" --board-qemu "$build/obj/qemu-system-arm"
"$py" -B research/probes/s1_verify_repo.py --all --json \
    --qemu-build "$build" --board-qemu "$build/obj/qemu-system-arm"
```

| 命令 | 行为 |
| --- | --- |
| `hygiene` | 检查工作区和暂存区的 diff 空白错误、固件忽略规则、敏感文件索引和 Luminol 固定 HEAD 与干净状态。扫描追踪文件、与工作区内容不同的索引 blob、非忽略的未追踪文件、暂存及未暂存补丁的增删两侧。工作区是否干净另列为 `main_status_porcelain_empty`，便于合入前检查候选改动。 |
| `links` | 巡检根目录 Markdown 和 `docs/` 下递归发现的 Markdown。检查内联链接、图片、引用定义和 HTML 链接属性。站内标题用 GitHub 的大小写、Unicode、标点及重复编号规则，支持 ATX、Setext 和自定义 HTML 锚点。跳过围栏代码、缩进代码、行内代码和 HTML 注释。绝对个人路径和临时目录只报告文档位置与类别。普通文字和命令示例里的路径以及外部 URL 属于巡检范围之外。 |
| `registries` | 解析两个注册表目录的 JSON，拒绝重复键和非有限数字。检查 53 个分区的编号及唯一名称、294 个静态任务与两个运行快照的 TCB 覆盖、43 个 EGL/VG 入口的名称和地址绑定。调用 SDK 的 `verify()` 检查冻结指纹、ABI 与 C 表绑定。 |
| `tests` | 每个顶层 `test_*.py` 和 `qemu/test_*.py` 各作一套，`sdk/tests` 按 T4-C 口径合为一套。每套使用当前解释器运行 `python -B -m unittest`，汇总通过、失败、错误、跳过、预期失败、意外成功及耗时。失败与错误计数沿用 unittest 事件口径，一项测试可以产生多个子测试失败。 |
| `--all` | 按上表顺序执行四项，保留每一项的结果。可组合 `--dry-run`，此时前三项照常检查，测试只做发现。 |

- `--json` 可放在子命令前或后。单项直接输出对应报告，`--all` 按子命令嵌套输出。卫生报告沿用 T4-C 的 `tracked_files`、`tracked_scan`、`diff_scan`、`git_check_ignore` 等字段。测试报告沿用 `suites`、`suite_count` 和 `totals`，每套同时提供 `elapsed_s` 和 T4-C 的 `seconds`。
- `hygiene --key-file PATH` 覆盖外部密钥位置。默认读取项目的外部 S1 密钥文件，可接受含单一 32 位十六进制字段的文本或 16 字节二进制。扫描原始字节、大小写 hex、UTF-16LE/BE hex、标准及 URL-safe Base64（含省略填充形式）、紧凑十进制数组和 `0xNN` 数组，并派生首尾各 8 字节的表示。命中只含文件名、首行和编码类别。含密钥的报告字段会脱敏，子进程原始输出留在内存里。未找到文件时扫描标记 `SKIPPED_NO_KEY_FILE`。
- `hygiene --luminol PATH` 覆盖只读参考 checkout。默认位置为项目环境下的 `Luminol`，固定 HEAD 为 `626d3726b6c11e99c771e5d3a40b7c74633e6ce0`。
- `tests --suite PATTERN` 可重复，接受完整套件名或 shell glob，建议加引号。任一选择器无匹配时停止派发并列出该选择器。`--dry-run` 只列套件和命令，JSON 的 `totals` 为 `null`。
- `tests --qemu-build PATH` 和 `--board-qemu PATH` 分别设置 `MC892_QEMU_BUILD` 和 `MC892_BOARD_QEMU`，省略时继承环境。T4-C 复跑继续使用旧测试需要的只读样本布局。外部固件在主仓的 `firmware/S1___V24.zip`，独立 worktree 的部分既有测试仍要求交接记录中的只读挂载。 [T4-C 验收与复跑](../HANDOVER.md#5-一键复跑验收命令)

## 退出码

| 退出码 | 含义 |
| --- | --- |
| `0` | 所选检查通过，或测试发现成功且请求了 dry-run。 |
| `1` | 至少一项检查失败或未完成，例如死链、密钥文件缺失、套件未匹配、测试失败、跳过或零项执行。 |
| `2` | CLI 用法错误，或工具遇到无法完成该检查的执行错误。组合模式仍保留其他项的结果。 |

## Phase 6 历史链接问题

2026-12-03 在 Phase 6 的独立 worktree 检查时，卫生检查通过，密钥扫描零命中，Luminol HEAD 与干净状态符合预期。7 份 JSON 与分区、TCB、EGL/VG 和 SDK 自检均通过。链接检查发现 24 处仓外目标在该 worktree 中缺失、1 处绝对个人路径，以及 0 处失效标题锚点。

| 文档定位 | 发现 |
| --- | --- |
| `PERFORMANCE_GOALS.md:5`、`docs/baseline.md:5` | 2 处。仓外逆向技能的 `SKILL.md` 和 `scripts/inventory.py`。 |
| `docs/firmware-container.md:93`、`docs/hardware.md:43` | 2 处。Luminol 的 `qemu/pvc03v.c` 和 `qemu/README.md`。 |
| `docs/luminol.md:7,11,12,13,14` | 5 行共 6 处。Luminol 的 `qemu/pvc03v.c`、`plugins/v_patch.c`、`tools/s5_dev.py`、`sdk/src/s5_devlink.c`、`tools/test_pvc03v_fullchain.py` 和 `plugins/neontst.c`。 |
| `docs/luminol.md:17–30` | 14 处。仓外 Luminol 引用定义 `readme`、`features`、`registry`、`sdkgen`、`core`、`abi`、`deploy`、`list`、`kv`、`mock`、`bake`、`lut`、`testing` 和 `luttest`。 |
| `docs/re-mc892-coproc-isa.md:35` | 1 处。绝对个人路径形式的 S5 架构文档链接。 |

`aa99bfe` 的四项门禁均通过，56 篇文档内核验 651 条链接。当前构建、固件与仓外依赖的路径见 [复跑手册](re-mc892-reproduce.md)。

锚点规则参照 GitHub 文档。 [GitHub Markdown 章节链接](https://docs.github.com/en/get-started/writing-on-github/getting-started-with-writing-and-formatting-on-github/basic-writing-and-formatting-syntax#section-links)
