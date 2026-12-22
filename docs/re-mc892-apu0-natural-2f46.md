# MC892 V2.40 APU0 自然路径：越过 3154 后的 64/1 与 2F46 边界

**零诊断写入的零售冷启动里，APU0 已从 `3154` 推进到 `2F46`，正向环从 `63/0` 变成 `64/1`，原厂消费者在 `131A` 提交第一条命令。** ready 半字 `0x7B005FC8` 仍未自然写入：新停点 `2F46 C72F C162` 出现在 `366A` 之前，因此 `366A` 与 ARM `4C5654/56` 锁存在本轮均为 `NOT_RUN`。

同一零售 NAND（前后 SHA-256 均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`）、默认 `vin=on`、原厂 H8 的 16 字 SSP2 首包与 60 对外部图像节拍，三轮对照：

| 轮次 | 正向生产／消费／ready | `313F/3144/3152` 长字写入 | `131A` 提交 | APU0 停点 |
|---|---|---:|---:|---|
| 未修模型 | `63/0/0000` | 3 | 0 | `3154 C0A6 70A0`，挂起 `313D`、余 1 槽 |
| 越过 3154 | `63/0/0000` | 9 | 0 | `315C ED83 B982 7FEF` |
| 越过 315C/318E | `64/1/0000` | 9 | 1（`7B005FC4 = 1`；后继控制轮为 5.541241680 s，原轮 5.524962524 s 已无收据） | `2F46 C72F C162`（后继控制轮 5.541270662 s；原轮 5.524995972 s 无收据） |

[APU0 正向消费](re-mc892-apu-forward-consume.md) · [原厂命令环](re-mc892-apu0-consume.md) · [启动自检覆盖测绘](re-mc892-boot-selfcheck-coverage.md) · [总交接](../HANDOVER.md)

## 1. 本轮补进模型的语义

| PC | 逻辑字 | 语义与依据 | 证据等级 |
|---|---|---|---|
| `3154` | `C0A6 70A0` | `314E` 第二延迟槽：R6 字址 `+2`（长字游标前移）。依据是同形的 `43F5/440E/45E4` 三处"先读首长字、再用 `70A0` 取后续长字"，以及 `314A` 的三趟循环。R1、谓词、模式寄存器与 SRAM 在该步保值 | `DISASM_VERIFIED` + C/Python 差分 |
| `315C` | `ED83 B982 7FEF` | 接收尾字：写 R2。`B982` 与既有 `B980/B988` 同族 | 差分 |
| `3162` | `4C60` | 校验累加器 R18 低半字清零 | 差分 |
| `3165` | `A00E FFFF` | `D4F6` 后两条指令累计 15 字 | 差分 |
| `316A` | `C716 1012` | 累加器 R10 写入 | 差分 |
| `316E` | `CF8F 1FC2` | 掩码取位：`R9 = R2 & 0x7F`（两个执行器都是 `bit_and(v, (b>>6)&255)`；此前本页写成「折叠 16 位和的两字节」，与代码不符，已更正） | 差分 |
| `3170/3171/3172` | `20F2`、`987F`、`C166 1D28` | 取低 7 位并与接收尾字比较，给 `3174` 提供相等谓词 | 差分 |
| `318E` | `A554 7FEF` | `318D` 清 R8 后释放接收尾字；写宽仍按相邻高半字一致时取半字 | 差分 |

`research/probes/s1_coproc_re.py` 与 `qemu/mc892_apu0.c` 两执行器同步，新增 `test_retail_bis_sample_copy_delay_cursor`、`test_retail_bis_receive_checksum_differential` 等用例；APU 消费 29 项、ISA 80 项、启动观察器 67 项，合计 **176 项通过、零跳过**。

## 2. 隔离判别（四组 C/Python 一致）

| 入口 | 输入 | 观测 |
|---|---|---|
| `313D` | 槽 4 数据 `7FE3/7FE4/7FE5` 三组不同起点 | 分别复制 9/6/3 组三列长字，未写单元与两侧哨兵 `CAFEDEAD` 保值；停在 `3156` |
| `3154` | R6 初值 `324C/4100/4170/4252` | 每趟 R1 `+3`、R6 `+2`，两次回边后第三趟顺序落下 |
| `3162..3174` | 尾字 `0080`、`23A9`、`23A8` | 前两组折叠值相等走 `318D`；第三组写 `M[0276]=M[0208]=1` 并停在错误通知段 `3181` |

## 3. 仍未验证

| 位置 | 状态 |
|---|---|
| `2F46 C72F C162` | 现模型停核（未知操作码）。六组差分把 R2 输入扫过 −2/−1/0/1/2，两个执行器都在该指令停核；比较方向、位宽与谓词写入 `UNVERIFIED`，需要独立 ISA 依据或机身单步 |
| `3668 D5C6 0040` | 原样第一延迟槽，模型仍停核；`366A 1200` 的半字写入与延迟槽顺序已在隔离夹具核对（R0=`2FE4` → `M[2FE4]=021A`，邻址 R0=`2FE5` → `5A01`） |
| 自然 ready 锁存（`0x7B005FC8` 非零 + ARM `4C5654/56`） | `NOT_RUN`；先决条件是越过 `2F46` |
| 机身单步 | `NOT_RUN`（`HARDWARE_VERIFIED = 0`） |

## 4. 复跑

```sh
py=/home/user/github-project/lumix/s1/.venv/bin/python
receipt=/home/user/.dsh/codex-relay/worktrees/923693fa-954e-4336-bc9f-d0d266a8e627/.evidence/logs/20261204T0340-e2
export PYTHONPATH="$PWD"
JOBS=8 sh qemu/build_qemu_mc892.sh --incremental "$PWD/.evidence/qemu-src" "$PWD/.evidence/build"
"$py" -B "$receipt/trace-natural.py" /tmp/e2-fixed --qemu "$PWD/.evidence/build/obj/qemu-system-arm" --display-after 60
"$py" -B "$receipt/probe-slot4-copy.py" "$PWD/.evidence/build/obj/qemu-system-arm" /tmp/e2-slot4
"$py" -B "$receipt/probe-dispatch.py" "$PWD/.evidence/build/obj/qemu-system-arm"
MC892_BOARD_QEMU="$PWD/.evidence/build/obj/qemu-system-arm" MC892_QEMU_BUILD="$PWD/.evidence/build" \
  "$py" -B -m unittest -v test_re_apu_consume test_re_coproc_isa qemu.test_boot_observer
```

**收据（已固化到仓外持久目录）** `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-apu0-2f46/`：`receipt-2f46-control.md`（未修模型 `64/1/0000`、停 `2F46`、ARM `4C5654/56` 各 0 次的控制轮）、`control-summary.json`、`receipt-candidates.md` 与 `candidate-differential.json`（两个 `2F46` 候选的 27 组差分）。本页数字取自这些文件；主树合并后由主控重跑全仓门禁裁决。注：本轮最早那一轮的原始 `.evidence`（含 `verification.json`、逐步 `apu.log`）随产出它的工作树在结单时被清理，无法再读取；上面四份是从后继任务工作树复制的等价控制/候选收据，覆盖同一批数字。
