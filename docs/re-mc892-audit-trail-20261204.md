# 12-04-19_微码审查追踪

## ① 一句话结论

R56 的两条原厂链均排除 `EDB0 4988` 的 4/8 字节整块写候选，R57/R60 开轮应降为已作废前提下的历史观测，R62 的双语料计数复算一致且 `2FB0 C14E 4E68` 是已建模指令族内的选择字缺口，A1 验收仍待外部裁决。

复核基线为 `ba63444f58027c8f0b294f02c56e99be9fbed187`。原厂字节来自按目录 SHA-256 验证的明文，解码和候选步进在内存中完成。既有 QEMU 记录按原始收据回读，本轮未运行 QEMU 或真机。下文的 `A` 指归档根 `/home/user/github-project/lumix/s1/build/e2e-logs/`，`W` 指 `/home/user/.dsh/codex-relay/worktrees/`。本轮逐项输出在审查工作树的 `.evidence/final/`。

## ② 逐项复核

| 编号 | 复核项 | 判定 | 证据（路径、命令、数字） | 需要改什么 |
| --- | --- | --- | --- | --- |
| A1a | `5F64 → 5F7E → 5F82 → 5F86` | 一致 | 原厂相邻半字槽 `M[7D5A]/M[7D59]`。首槽为 1、次槽分别为 0/1。只写低半字，两案均恢复 `R25/P0=1/1`，执行延迟槽后到 `5F9F`。整块写 4/8 B，四案均恢复 `0/0`，到 `5F8C`。见 §A 与 `r56-stack.txt`。 | 排除会覆盖高槽的整块写。 |
| A1b | `6CCA → 6D2A` 和恢复值 | 一致 | `52E7` 保存旧 R7，局部槽 `M[7EE3]` 紧挨保存区 `M[7EE4]`。`6CDF` 写局部槽后，`6D2A 5607` 在 2 B、4 B、8 B 整块写案中恢复值分别为 `00007EE4/00000000/00000000`。4 B 只使能低半字恢复 `00007EE4`。 | 发布口径用「有效写入限于半字」，物理总线宽仍为 `UNVERIFIED`。 |
| A2 | R57/R60 的 `EDB0=4 B` 前提 | 不一致 | `A/mc892-goal-r57-assume/r57-apu0-assumption.patch:92–104`、`A/mc892-goal-r60-formset/r60-apu0-assumption.patch:123–135` 均以 `store_data(i, addr, 4, bit_and(c->pred[0], constant(1)))` 整块写。两期四个开启轮在 `2F53` 都读到重叠后形成的 `00010000`，P0 仍取低位 0。报告和台账的降级范围见 §③。 | 废止此前提用于原厂语义推断。保留旧模型的数值与失败工况。 |
| A3 | 枚举 `216/324` 的分母与筛选 | 一致 | R56 本地 Relay 收据 `87d93598-b0ef-4e9f-86c6-99910b48fbb7`，以及下方笛卡尔积复算。3 个写宽中淘汰 4/8 B 两档，216/324 被排除，108/324 通过本项局部过滤。 | 将 108 标为尚存组合数。单独注明宽总线低半字使能未列进原矩阵。 |
| B4 | R62 分区、摘要、两处扫描命中和文件坐标 | 一致 | `W/83ece468-c6e2-4353-a5fe-6fd63d9d2ab5/.evidence/final/r62-s5-corpus/{identity.json,instances.tsv,first64.tsv}`。S5 明文摘要 48/48，S1 53/53。S5 `program @0x17E00`，长 `0xFE7000`，SHA-256 `fc496d62a91f6e9b1b84807183bb805bc546c9105d2938546b58a66ad9d132fe`，命中 `+0x7AD918/+0x7DD918`。抽查 5/5，扩核 128/128 首字表行和 141/141 实例表行。 | 标明 `file_coordinate` 为 BIN 分区布局坐标。对应操作码需先解密所在分区。 |
| B5 | 六组 S1/S5 同数 | 一致 | 独立逐逻辑 PC 扫描得 `C72F C162` 1/1，`EDB0 4988` 12/12，`EDB0 49B9` 15/15，`EDB1 3188` 1/1，`CC26 01C7` 3/3，`CC27 0107` 2/2。所有 PC 集合与 `instances.tsv` 一致。见 §B。 | 数字保留，分母限于每机型选定的 64 KiB APU0 内部代码。 |
| B6a | `CE27 868A` 2/0、`ED4B 11C2` 1/0 | 一致 | S1 `2F71/2FAC` 命中 `CE27 868A`，S5 同源 `338E/33C9` 为 `CE27 864A`。S1 `17A5` 命中 `ED4B 11C2`，S5 同一切片连 `ED4B` 头字也是 0 次。 | 写出完整匹配字样和语料范围，保留 S5 同源变体及 `ED4B` 的宽度未知。 |
| B6b | `C14E` 27/43 和「第 8 缺口」 | 不一致 | 27/43 是精确首半字计数，数值一致。C 守卫允许 `4060/4260/4460/4660`，命中 10/28。Python 在 S1 `426B C14E 4660` 正常退役，`2FB0 C14E 4E68` 返回 `UNKNOWN_OPERANDS`。S5 `33CD` 也有 `C14E 4E68`。见 [C 守卫](../qemu/mc892_apu0.c#L798) 和 [Python ISA 表](../research/probes/s1_coproc_re.py#L464)。 | 记录「已建模族内的 `4E68` 选择字缺口」。R60 确实观察到此配置停核，固定序号和独立新指令族的说法撤销。 |
| C7a | 台账默认关闭的口径 | 不一致 | [台账](re-mc892-dispatch-handoff-20261204.md) 第 149 行仅在 R55 的否定订正中出现「默认零影响」。第 128 行仍将 R57 的有限指标相同写成「无副作用」，每个 VIN 配对有 6/1609 写值不同，绝对时刻也不同。第 113 行的 R60「逐项一致」实为每 VIN 38 个选定字段，例如 VIN 开 `4C5650` 轮询为 494/491/496。 | 第 149 行保留有限结论。第 128、113 行分别列对照范围、写值差异和非锁步时序差异。 |
| C7b | 台账仍以 5/8 为总缺口数 | 不一致 | 台账第 204–214 行为 R52 前的五项清单，第 159 行已记 `≥6`，第 128 行称「第七」，第 103、113 行称「第 8」。第 113 行另称两种 `CE27` 完全等价，历史读址却为 `0x7B005424/0x7B00540A`。 | 按历史工况记录 PC 和完整选择字，移除 7/8 的固定序号。候选共同结果限定为同停点、退役/写入数和零读回。 |
| C7c | 台账 `2FB0` 的停核归属 | 一致 | 台账第 105–113 行将 `2FB0` 列在两个开启轮，两个关闭轮为 `2F46`。无「主树自然停点」表述。R60 开轮的 `cold/*/qemu.stderr` 均报 `reason=unmodeled instruction detail=c14e raw=c14e,4e68,d7ee,1020`。 | 第 103、110–113 行明确注明「R60 候选配置的模型停核」，并指向第 109 行的关闭轮。 |
| C7d | 台账仍称仓内无 S5 固件、离线不可再缩减 | 不一致 | 台账第 115、143 行已经过时。R56 排除 216 个候选组合，R62 已取得并验证 MC801 V2.90；同源 `864A` 还对 `CE27` 的未舍入字节位移提供反例。 | 写明第二份语料已到位、仓内可继续收紧，原厂唯一语义和 A1 验收仍依赖独立观测。 |
| C8 | HANDOVER 顶部 A1 状态和 R56 进展 | 不一致 | [HANDOVER.md](../HANDOVER.md) 第 3、5、7–10 行仍是 R52 时点，缺 R56 局部排除和 R62 同源约束。第 7 行最终验收 `blocked-on-external` 与局部有进展兼容。 | 顶部同时列「离线裁决有进展」与「唯一语义、ready 锁存和 A1 验收仍待外部观测」。 |
| D9a | R54 已校验 80/80 | 一致 | 在 `A/mc892-goal-r54-a3-harness/` 逐项校验 `SHA256SUMS`，80/80；目录共 274 文件，清单只覆盖其中 80 项。 | 保留 80/80 分母，勿扩写成全目录散列验证。 |
| D9b | R57 发布目录的报告和全量清单 | 证据不足 | `A/mc892-goal-r57-assume/` 有 131 个文件，缺 `REPORT.md`、根 `SHA256SUMS`。同一任务会话历史记录归档时 139/139，原工作树已清理。以 R60 的 `baseline-r57/SHA256SUMS` 校验 R57 发布件 5/5，副本 5/5，本轮无完整原清单。 | 恢复报告和 139 项原清单，明确留存 5/5 与历史 139/139 的出处。 |
| D9c | R60 发布件是否与最终归档一致 | 不一致 | `A/mc892-goal-r60-formset/` 无根 `SHA256SUMS`。`W/c0467c48-3356-4363-a032-ec29c3db3347/.evidence/final/ARCHIVE_SHA256SUMS` 全量 77,366/77,366，`r60-formset/` 子树 72/72；用子树清单校验发布目录得 57/72 匹配、7 项不同、8 项缺失。两份矩阵的四轮停点与验收结果相同。 | 发布目录标注版本并同步最终收据，差异见下方。 |
| D9d | R62 发布清单 | 不一致 | `A/mc892-goal-r62-s5-corpus/` 空，发布处清单记「缺」。原工作树的 `.evidence/r62-s5-corpus/` 和 `.evidence/final/r62-s5-corpus/` 各有清单且均为 15/15。 | 从已校验的最终收据固化发布目录，保留其清单。 |

### A · R56 原字、候选回归和矩阵

`M[n]` 是 APU 半字地址，ARM 字节坐标为 `0x7B000000 + 2*n`。指令字读法为 `LE16(code_i, 2*(PC XOR 3))`。S1 `apu0_code_i` 起于解密后 BIN 布局的 `0x47DBE00`，SHA-256 为 `14320a9f0d89a641788055d6bdbdc2a944561f96219ba02fa6e6b9cb99a6ea99`。证据分两层，原厂字节与槽位置支持静态约束，候选值与分支结果来自本轮 Python 执行器。

- **第一条链**。`5F64 EDB0 4988 FE76` 保存到 `R7−0x18A=M[7D5A]`（`0x7B00FAB4`）。`5F7E EDB0 4988 FE75` 后写 `R7−0x18B=M[7D59]`（`0x7B00FAB2`）。`5F82 EDB0 49B9 FE76` 紧接着读回高槽，`5F86 D7EE 5020 0000 0015` 消费 P0，延迟槽在 `5F8A`。整块写从低槽起会清高槽低半字，次槽无论取 0 或 1 都产生同一覆盖。低槽起的观察字节在 2 B 案为 `00|01 00 01 00 C0 C1`，4 B 案为 `00|01 00 00 00 00 00`。
- **第二条链**。`6CCA/6CCB/6CCC` 原字为 `52E7 / 08F6 / A8F6 FFFF`，按现有 push/move/add 模型保存 R7、设帧并下移栈顶一半字。`6CDF EDB0 4988 FFFF` 写 `M[R7−1]`；同槽读回见 `6D1A EDB0 49B9 FFFF`。返回序列 `6D27 A8F6 0001 → 6D29 6210 → 6D2A 5607` 释放局部槽并在延迟槽弹回 R7。4 B 写覆盖所保存 R7 的低半字，8 B 写再向后覆盖。此处夹具分段执行序言、局部写和尾声，未跨调用执行中间整段。
- **运行口径**。用项目 venv 的 `python -B -` 加载 `inspect_container.load/decoder` 和 `APU0Emulator(..., p7d=True)`，原样取指。未扩展执行器在 `5F64` 报 `UNKNOWN_OPERANDS`。第一条从 `5F63` 连续步进，`R7=7EE4, R2=1`，令 R9 分别为 1/0 以取得第二保存的 P0=0/1。只在进程内补 `EDB0 4988/49B9`、`EDB1 3189 0000` 的候选语义、`CC26 8607`、`0BC0` 和 `C706 13DE` 的同族分派。第二条起始 `R7=7EE4, R22=7EE6`，在 `6CDF` 置 P0=1，返回地址用夹具值，复跑锚点见下。8 B 写以两个相邻 4 B 内存提交模拟。4 B 低半字使能案只更新低半字。这个对照不测物理事务。
- **裁决范围**。作废的是会覆盖相邻活槽的 4/8 B 整块写。已有 `EDB0 7Dxx` 等其他形式的 4 B 读写不受此结论覆盖。对 `49B9` 的物理读宽、GPR 高半字副作用也保留待裁决。

| `4988` 写案 | `5F82` 高槽读回、P0；次槽取 0/1 | `5F8A` 后 PC | `6CDF` 后从 `M[7EE3]` 起 8 B | `6D2A` 后 R7 |
| --- | --- | --- | --- | --- |
| 2 B | `1/1`，两轮一致 | `5F9F` | `01 00 E4 7E 00 00 A6 A7` | `00007EE4` |
| 4 B 整块写 | `0/0`，两轮一致 | `5F8C` | `01 00 00 00 00 00 A6 A7` | `00000000` |
| 8 B 整块写 | `0/0`，两轮一致 | `5F8C` | `01 00 00 00 00 00 00 00` | `00000000` |
| 4 B 低半字使能，低半字读回 | `1/1`，两轮一致 | `5F9F` | `01 00 E4 7E 00 00 A6 A7` | `00007EE4` |

在工作树根用 `python -B -` 执行下段，复跑 `6D2A` 恢复值。`arm_write` 只改执行器私有 RAM，用于施加 `6CDF` 的候选写效果。前后两段用原厂指令步进。

```python
from pathlib import Path
import inspect_container as upd
from s1_coproc_re import APU0Emulator, APU0Word

root = Path('/home/user/github-project/lumix')
raw, _ = upd.load(root / 's1/lumix-s1/firmware/S1___V24.zip')
segments = []
with upd.decoder(upd.read_key(root / 'S1/S1-key.txt')) as decode:
    for row in (0xF24, 0xE6C):  # apu0_code_i, apu0_data_i
        _, offset, size, _, flag, digest, iv = upd.ENTRY.unpack_from(raw, row)
        assert flag == 3
        start = upd.BASE + offset
        plain = decode(iv, raw[start:start + size])
        assert upd.sha256(plain) == digest.hex()
        segments.append(plain)
del raw

for width, enabled, expected in ((2, 2, 0x7EE4), (4, 4, 0), (8, 8, 0), (4, 2, 0x7EE4)):
    cpu = APU0Emulator(*segments, p7d=True)
    cpu.state.put(7, APU0Word(0x7EE4))
    cpu.state.put(22, APU0Word(0x7EE6))
    cpu.state.lr = APU0Word(0x1234)
    cpu.state.pc = 0x6CCA
    for pc in (0x6CCA, 0x6CCB, 0x6CCC):
        assert cpu.pc == pc and cpu.step() is None
    assert tuple(cpu.fetch(pc) for pc in range(0x6CDF, 0x6CE2)) == (0xEDB0, 0x4988, 0xFFFF)
    offset = 2 * (cpu.state.get(7).require('frame') - 1)
    assert offset == 2 * cpu.state.get(22).require('stack')
    cpu.arm_write(offset, min(enabled, 4), 1)
    if enabled == 8:
        cpu.arm_write(offset + 4, 4, 0)
    cpu.state.pc = 0x6D27
    for pc in (0x6D27, 0x6D29, 0x6D2A):
        assert cpu.pc == pc and cpu.step() is None
    actual = cpu.state.get(7).require('restored R7')
    assert actual == expected
    print(f'{width} B, {enabled} B enabled -> {actual:08X}')
```

324 是 R56 的冻结候选空间。六个轴依次为含等号比较、整块写宽、EDB1 目标谓词、CC26 结果宽、CC27 结果宽、ED4B 乘法。CC27 两档是该轮外推。下列代码复算排除数及分支分布，乘法仅以三档索引计数。以 R56 所用的自然采样输入 `R2=FFFFFFFE`，在候选模型中原比较 P0 为 0 时走 `2F5B`，为 1 时走 `2FE1`。

```python
from collections import Counter
from itertools import product

comparisons = {"u32_le": 0xFFFFFFFE <= 1, "s32_le": -2 <= 1, "u16_le": 0xFFFE <= 1}
forms = list(product(comparisons, (2, 4, 8), (0, 1, 6), (16, 32), (16, 32), range(3)))
survivors = [row for row in forms if row[1] == 2]  # 两条原厂栈槽约束淘汰整块写 4/8 B
branches = Counter("2FE1" if comparisons[row[0]] else "2F5B" for row in survivors)
assert (len(forms), len(forms) - len(survivors), len(survivors)) == (324, 216, 108)
assert branches == {"2F5B": 72, "2FE1": 36}
```

### B · R62 明文回读与计数边界

固件输入为 `/home/user/github-project/lumix/源码/S5/firmware/S5___V29.bin` 和 `/home/user/github-project/lumix/s1/lumix-s1/firmware/S1___V24.zip` 的唯一 BIN 成员。分别重算 CRC32 `8E73AAC0/48830B6A`，R62 的 SHA-256 与目录分区数均匹配。S5 通过向量和入口双签名定位两处，第一处由 ARM 描述符常量 `06549434/38/3C` 绑定到 `7B020000/06A2D918/06A3D918`，因此切片 BIN 坐标为 `0x17E00+0x7AD918=0x7C5718`。第二处 `06A5D918` 绑定到 `7B060000`，不计入 APU0 样本。

| 来自 instances.tsv | file_coordinate | 原片分区解密后，按逻辑顺序取每半字的 2 B | 同坐标原始密文首 2 B |
| --- | --- | --- | --- |
| S1 `2F46 C72F C162` | `0x47E1C8A` | `2F C7 / 62 C1` | `8F 81` |
| S1 `2F4F EDB0 4988` | `0x47E1C98` | `B0 ED / 88 49` | `F9 60` |
| S1 `2FB0 C14E 4E68` | `0x47E1D66` | `4E C1 / 68 4E` | `8D 1F` |
| S5 `3369 EDB1 3188` | `0x7CBDEC` | `B1 ED / 88 31` | `45 1C` |
| S5 `33CD C14E 4E68` | `0x7CBEB4` | `4E C1 / 68 4E` | `F6 85` |

独立程序从每个原厂 BIN 的明文切片读 `0x8000` 个逻辑半字。每个逻辑 PC 起点单独比对精确模式，重复出现按各自 PC 计一次。同一头字只有匹配指定下一半字才计入双半字模式。R62 的 `EDB0/EDB1` 模式没有限制第三半字。扫描纳入跨 8 B 存储块的命中，也保留扫表固有的操作数或数据误命中可能。用于复算的最小表达式为：

```python
from struct import unpack_from

# code 为验证分区摘要后内存切出的 64 KiB APU0 代码。
words = tuple(unpack_from("<H", code, 2 * (pc ^ 3))[0] for pc in range(0x8000))
needle = tuple(int(word, 16) for word in pattern.split())  # 例如 "EDB0 4988"
positions = [pc for pc in range(len(words) - len(needle) + 1)
             if words[pc:pc + len(needle)] == needle]
```

跨块计数按所匹配模式的跨度统计，`C14E` 另按其完整两半字跨度统计。在 S1/S5 中，`C72F C162` 跨块 0/1、`EDB0 4988` 3/3、`EDB0 49B9` 5/7、`EDB1 3188` 0/0、`CC26 01C7` 2/0、`CC27 0107` 1/1、`CE27 868A` 0/0、`C14E` 两半字跨度 8/7、`ED4B 11C2` 0/0。只数头字会得到 `EDB0` 613/621、`CE27` 20/20，不能代替精确选择字计数。

`2FAE C4A7 9008 → 2FB0 C14E 4E68 → 2FB2 D7EE 1020 0000 0018` 的边界在原字和 R60 退役记录中相符。S5 `33CB/33CD/33CF` 重复该后继结构。原树 `C14E` 两半字的完整形式按 `b & 0xF9FF == 0x4060` 选位测零，`4E68 & F9FF = 4868` 被拒绝。原树 `426B C14E 4660` 的 Python 逐步对照在 R0=0/8 时分别给 P0=1/0，并到 `426D`。因此 `C14E` 是已建模两半字指令的首半字；`C14E 4E68` 完整形式仍是 selector 缺口，掩码字段和谓词副作用尚未裁决。27/43 是头字出现数，不能作缺口数。

### D · 归档差异与校验方法

从清单所在目录运行 `sha256sum -c --quiet SHA256SUMS`。R60 在其原工作树的 `.evidence/final` 运行 `sha256sum -c --quiet ARCHIVE_SHA256SUMS`，再去掉 `./r60-formset/` 前缀，按同样的文件 SHA-256 对照发布目录。R60 发布件与终版中 7 项内容不同：

- `REPORT.md`、`default-all.json`、`matrix.json`、`run-default-all.sh`、`summarize.py`、`test-env/sitecustomize.py`、`test-env/__pycache__/sitecustomize.cpython-314.pyc`。

发布处缺 8 项：

- `default-all-attempt2.json`、`firmware-ignore.txt`、`focused-recovery.log`、`long-path-recovery.log`、`observation-repro-check.log`、`stock-forms.py`、`test-env-attempt1.py`、`test-env-attempt2.py`。

R57 原归档的历史核验和报告文字可在 `/home/user/.codex/sessions/2026/12/04/rollout-2026-12-04T18-23-04-01a24094-2aff-7fe3-a900-5acd7374ac48.jsonl` 第 407、423、479、502、510 行核对。第 407 行包含报告写入文本，第 502 行记录 `sha256sum -c --quiet` 退出 0 和清单 139 项。R56 的文本收据可用 Python `sqlite3.connect("file:/home/user/.dsh/codex-relay/tasks.sqlite?mode=ro", uri=True)` 按上述任务 ID 取 `tasks.body` 的 `result.evidence`。本报告引用的 R57/R60 停核指标已分别从发布目录的 `matrix.json` 与各轮 `cold/<组>/qemu.stderr` 对照。

## ③ 必须降级或重述的已发布结论

- **R57 `REPORT.md` 的「候选语义」及「停点、矛盾与判定」**。报告原文已记录「4 字节是亲测可越过的候选宽度之一」及两笔写重叠。现应更新为「4 字节整块写已被 R56 针对 `4988` 的原厂栈槽约束排除，`2FAC CE27 868A` 是该旧候选的历史停核」。两开启轮 3405 retired / 1611 writes，VIN 开/关 `0x001E=2/1`，ready 非零写、锁存和 `40A4D4` 均为 0，仍可作为该配置的负结果。
- **R60 `REPORT.md` 第 5–7、15–20、33–60、64 行**。继承同一已排除的 4 B 写，开轮记录该旧配置内从 `2FAC` 到 `2FB0` 的推进。对 R57 开轮多 2 条，对关闭对照多 21 条。字地址案和字节地址案分别只在 VIN 开/关各跑一次，`2FAE` 读不同地址但都读零，R6 也不同。保留 0/4、同停点及 3407/1611 的历史观测，撤回台账中的「行为完全等价」及其语义外推。默认关闭的 38 个对照字段可单独引用。
- **台账六之二十三第 119–128 行**。把「判定（不降级）」「开关实现无副作用」「第七个缺口」改为旧候选边界与有限指标。第 124 行应拆开 `baseline-vin-on` 与 `disabled-vin-on` 的三路零采样/ready 超时时刻，分别是虚拟秒 `11.376865/27.766786`、`10.766211/24.465155`。
- **台账六之二十四第 103–115 行**。标题和结论改为 `C14E 4E68` selector 拒绝；删去序号、「完全等价」和「逐层补 form 不可收敛」。R56 证明本地还能排除模型，R62 的第二份语料已到位。R62 `REPORT.md` 开头「仍留下 2/4/8 B」可重述为该轮双语料比对本身未辨宽度，并引用 R56 的整块写排除及仍存的字节使能解释。
- **台账第 204–214 行与交接第 3–10 行**。五项留作旧轮盘点，避免扩写为 A1 达标的完备清单。交接需写入两条原厂约束、当前 selector 缺口，以及外部依赖的具体边界。

## ④ 仍无法裁决、必须等外部证据

- 原厂 ISS、正式 ISA 说明或真机逐指令只读跟踪，采 `2F46` 退役前后 R2 与 P0–P7，优先取 `FFFFFFFE/1/00010001` 的判别输入。覆盖 `2F48/2F4C/2F4F/2F53/2F57/2F5B/2FE1` 时记录 R7/R8/R25 与访存字节使能，以区分 `EDB0` 物理读写宽和 `EDB1` 谓词去向。
- 对 `CC26/CC27` 记录全宽源寄存器与高位可区分的结果；对 `CE27 868A/864A`、`C14E 4E68` 记录落址、非零读值、R6/R8/R16 与 P0–P7。R62 支持进一步收紧 `CE27` 字段解释，半字偏移和字节除 2 向下取整仍需区分。对 `ED4B 11C2` 需实测非零且能区分符号和宽度的读值、R14 与后续共享写。
- A1 验收需符合原厂约束的零注入、零诊断写冷启动记录。核对 `35AD/366A`、`7B005FC8` 运行期非零写、ARM `4C5654/56` 锁存、`0x001E=0` 与 `40A4D4` 命中，并保留 VIN 阴性对照。此轮复核未执行该验收。
- R57 全量归档核验需主控提供原始 `REPORT.md` 和 139 项 `SHA256SUMS`，同时提供清单对应的同版本文件。发布缺件和版本差异由主控据原工作树最终归档处理。

## ⑤ 建议的台账修订条款

1. **新增 R56 条款**。R56 在原厂 S1 V2.40 两条栈槽链上排除了 `EDB0 4988` 的 4/8 B 整块写候选。只更新低半字可保住活槽及旧 R7。原 324 组中 216 组因覆盖被排除，108 组仍符合本次局部约束。物理事务宽度及 `49B9` 的读取、副作用继续标为 `UNVERIFIED`。
2. **替换六之二十三第 119–128 行**。R57 对候选矩阵四轮另有两轮旧版基线。默认关与同 VIN 基线的停点、退役、写数和 `0x001E` 来源一致，实时轮每配对有 6 笔 APU 写值不同。开启轮以已被 R56 排除的 EDB0 整块写模型跑到 `2FAC CE27 868A`，VIN 开/关 `0x001E=2/1`，ready 非零写、ARM 锁存和 `40A4D4` 均为 0。以历史候选负结果引用。
3. **替换六之二十四第 103–115 行**。R60 两个旧候选各在一个 VIN 工况停于 `2FB0 C14E 4E68`，退役 3407、写 1611，读址分别为 `0x7B005424/0x7B00540A` 且均返回 0。这里是 `C14E` 已建模族中 `4E68` 被模型守卫拒绝。默认关两轮停于 `2F46`，与基线按 VIN 各 38 个字段一致，非锁步时序和轮询次数有差异。R60 仍为 0/4。
4. **修订六之二十二第 143 行，并增 R62 条款**。S5 MC801 V2.90 的 48 个分区已核验，APU0 代码由 `06A2D918` 的搬运源绑定。S1/S5 的 `CE27 868A=2/0`，S5 同源为 `864A`；`ED4B 11C2=1/0`；`C14E=27/43` 按首半字计，`C14E 4E68` 两边各一。第二份语料已支持收紧候选，仍需独立执行观测。
5. **标注第 204–214 行、保留第 149 行**。五项为六之十七写入时的已定位形式。后续增量按 `PC + 完整编码 + 配置` 登记。R53 的默认行为记为不注键、不抓帧，固定时钟五项指标未退化，宿主计数写入照实列明。
6. **替换 HANDOVER 顶部 A1 状态段**。A1 离线裁决有进展，R56 已排除两档整块写，R62 已验证第二份 APU0 语料。原厂唯一语义和 A1 通过仍 `blocked-on-external`。继续以同类自然路径的 PC、寄存器、谓词与访存使能作裁决，ready 发布、锁存和正常主循环按独立零刺激验收记录判定。
7. **补收据状态**。R54 清单 80/80。R57 原始 139 项清单及相应文件待补齐，当前交叉清单 5/5。R60 最终归档全量校验通过，发布副本有 7 项不同、8 项缺失。R62 原工作树最终清单 15/15，预置发布目录为空。收据发布须以对应版本的清单为准。
