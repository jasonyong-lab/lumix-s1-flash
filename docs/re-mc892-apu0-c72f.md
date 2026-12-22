# 12-04-04_APU0同族比较取证

**QEMU_VERIFIED**。原厂 V2.40 NAND 冷启动由 `2F46 C72F C162` 前移到 `2F48 EDB0 4988 FFF3`。无符号和有符号的全字 ≤ 模型都跑到同一停点，但对冷启动的 `R2=FFFFFFFE` 分别写 P0=0 和 P0=1。两轮正向终态均为 `64/1/0000`。候选仍需独立确认，`366A` 及 ARM 就绪锁存为 **NOT_RUN**。

## C7xx 同族位域矩阵

**DISASM_VERIFIED**。原厂分段 `apu0_code_i` 位于 ZIP 内 BIN `+0x47DBE00`，分段 SHA-256 为 `14320a9f0d89a641788055d6bdbdc2a944561f96219ba02fa6e6b9cb99a6ea99`。PC 为逻辑半字地址，段内偏移为 `2 × (PC XOR 3)`。选择字的四列覆盖 16 位。XOR 以 `2F46` 为对照。四个循环及 `3ED4` 的直接后继都以 `D7EE 1020` 在 P0=1 时跳转，延迟槽数为 0。表内新比较关系及 `2F46` 谓词保存路径是静态推断，标 **UNVERIFIED**。

| PC / 段内偏移 | head / selector | b[15:14] | b[13:8] 立即数 | b[7:5] | b[4:0] 源 | cc / 比较关系 | P0=1 目标 / P0=0 顺落 | head / selector XOR |
| --- | --- | ---: | ---: | ---: | --- | --- | --- | --- |
| `40C8 / +8196` | `C72F C560` | `11` | 5 | `011` | `00000` R0 | P0 / 候选 ≤5 | `40CA → 40BE / 40CE` | `0000 / 0402` |
| `410F / +8218` | `C72F C660` | `11` | 6 | `011` | `00000` R0 | P0 / 候选 ≤6 | `4111 → 40E4 / 4115` | `0000 / 0702` |
| `4189 / +8314` | `C72F C160` | `11` | 1 | `011` | `00000` R0 | P0 / 候选 ≤1 | `418B → 417F / 418F` | `0000 / 0002` |
| `41CE / +839A` | `C72F C260` | `11` | 2 | `011` | `00000` R0 | P0 / 候选 ≤2 | `41D0 → 41A3 / 41D4` | `0000 / 0302` |
| `3ED4 / +7DAE` | `C70F 8163` | `10` | 1 | `011` | `00011` R3 | P0 / 全字 ≠1，符号无关 | `3ED6 → 3EB3 / 3EDA` | `0020 / 4001` |
| `2F46 / +5E8A` | `C72F C162` | `11` | 1 | `011` | `00010` R2 | P0 / 候选全字 ≤1 | 经保存和恢复，`2F57 → 2FE1 / 2F5B` | `0000 / 0000` |

四处循环头之后都出现 `447F 9001 40FF C267 4FE0 C74E 0400`。既有模型中 `9001` 递增 R8，`C267 4FE0` 从帧槽取半字，`C74E 0400` 零扩展 R0 低 16 位。四例可支持递增计数上界与 P0，计数在正数范围内，有符号和无符号全字比较给出同样回边。与 `4189` 相比，目标编码只改变 b.bit1，也就是 R0→R2。与 `3ED4` 相比分别改变 h.bit5、b.bit14 和源寄存器的 b.bit0。现有不等语义见 [启动指令取证](re-mc892-apu-startup.md)。

**UNVERIFIED**。两个首选候选是 `P0 = uint32(R2) <= 1` 与 `P0 = int32(R2) <= 1`。依据与剩余边界如下。

- `66E8 C72F 8060` 从长字计数 `M[4ACC]` 判断是否跳过递减。原厂分段初值为 0，未跳转时 `66F2/66F4` 执行递减和长字回写。这支持包含零的上界，跨到 b.bit14=1 后仍为 ≤ 是同族推断。四处短循环单独不能区分 < 和 ≤。
- `5B75 C74E 4C00` 先取 R1 低 16 位，`5B77 C72F E061` 与 32 作比较，分为“写原值”或“写 32”。这支持上界比较。若按 16 位有符号比较，提取结果 `8000..FFFF` 会落入写原值一侧，违背此处饱和解释。另有 `20F4 C72F C172` 显式选 R18 低半字别名，`2F46` 则取 `CC26 8088` 写出的全字 R2。原厂显式截断和寄存器别名支持用源的自然宽度，16 位无符号仍需宽度边界观测作最终排除。
- `2F44` 先减 2，配合无符号 ≤1 是筛出原字段 2 或 3 的常见范围检查，所以工作树候选用无符号全字。当前实跑在消费该条件前停核。b.bit14 独立作用和谓词保存格式仍待确认。

## 八组 C/Python 差分

**SIMULATED**。两候选各 8/8。隔离夹具在无客体 OS 的 QEMU qtest 中设置 R2、相反的初始 P0 及 P1/P2 哨兵，执行原厂 `2F46` 后停在 `2F48`。比对 CPU 快照、代码与 SRAM 摘要，并确认指令保留 R2、P1=1 和 P2=0。夹具的入口设置只用于差分，整机运行保持原厂代码。

| R2 | 无符号全字 ≤1 | 有符号全字 ≤1 |
| --- | ---: | ---: |
| `FFFFFFFE` | 0 | 1 |
| `00000000` | 1 | 1 |
| `00000001` | 1 | 1 |
| `00000002` | 0 | 0 |
| `00010001` | 0 | 0 |
| `0000FFFF` | 0 | 0 |
| `7FFFFFFF` | 0 | 0 |
| `80000000` | 0 | 1 |

**NOT_RUN**。独立判别只需观测原厂执行完 `2F46`、尚未进入 `2F48` 时的 P0。自然输入 `FFFFFFFE` 即可区分两个首选候选。追加 `1` 核对是否含等号，追加 `00010001` 核对是否截断。若可读原厂谓词保存槽，也可在确认位布局后用同一结果读取槽值。收据内的 `signed-experiment.patch` 和两组差分复现了两种预测，提供后续独立观测的判定表。

## 原厂 NAND 冷启动与回归

**QEMU_VERIFIED**。相同 NAND、默认 `vin=on`、原厂 H8 16 字 SSP2 首包和 60 对外部图像节拍，零诊断客体代码或 RAM 写入。NAND 前后 SHA-256 均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。三轮均见 `131A` 向 `7B005FC4` 写 1 一次，均记录 1,609 笔 APU0 SRAM 写入。首次命令消费前的轮询次数随主机调度变化。加入比较后，从分派边 `2F1B → 2F39` 到停核的退役数由 5 增至 6。

| 模型 | 最终 prod/cons/ready | 停点（虚拟秒） | P0 停核值 | ARM `4C5650/52` TB 记录 | `366A` 写入 / ARM `4C5654/56` TB 记录 |
| --- | --- | --- | ---: | --- | --- |
| 原版 `b6e38bbb` | `64/1/0000` | `2F46 C72F C162`（5.598540631） | 1（旧值） | 105 / 105 | 0 / 0 / 0 |
| 无符号候选 | `64/1/0000` | `2F48 EDB0 4988 FFF3`（5.514296652） | 0 | 122 / 122 | 0 / 0 / 0 |
| 有符号候选 | `64/1/0000` | `2F48 EDB0 4988 FFF3`（5.502405748） | 1 | 92 / 92 | 0 / 0 / 0 |

**NOT_RUN**。三轮均无覆盖 `7B005FC8` 的微码写入，`366A` 写值与 ARM `4C5654/56` 锁存取值未产生。下一停点是 `2F48` 谓词保存，原样执行路径本轮未走到 `CC26 01C7`。

| 三套回归 | 原版 | 无符号候选 |
| --- | ---: | ---: |
| `test_re_apu_consume` | 29/29 | 30/30 |
| `test_re_coproc_isa` | 80/80 | 80/80 |
| `qemu.test_boot_observer` | 67/67 | 67/67 |
| 合计，零失败、错误和跳过 | 176/176 | 177/177 |

## 复跑与交接

从工作树根执行。变量 `receipt` 指向已保存的收据目录，`qemu-unmodified` 为同一纯净构建在改代码前保存的二进制。试验签名不同的有符号替代可在独立副本应用 `signed-experiment.patch` 后执行相同增量构建、差分测试和冷启动命令。

```sh
py=/home/user/github-project/lumix/s1/.venv/bin/python
receipt=/tmp/mc892-c72f-20261204T0444
export PYTHONPATH="$PWD"
CC=/usr/bin/gcc-15 CXX=/usr/bin/g++-15 JOBS=8 sh qemu/build_qemu_mc892.sh --incremental "$PWD/.evidence/qemu-src" "$PWD/.evidence/build"
export MC892_QEMU_BUILD="$PWD/.evidence/build"
export MC892_BOARD_QEMU="$MC892_QEMU_BUILD/obj/qemu-system-arm"
"$py" -B "$receipt/family.py"
"$py" -B -m unittest -v test_re_apu_consume test_re_coproc_isa qemu.test_boot_observer
"$py" -B "$receipt/trace-natural.py" "$receipt/recheck-control" --qemu "$PWD/.evidence/qemu-unmodified" --display-after 60
"$py" -B "$receipt/trace-natural.py" "$receipt/recheck-candidate" --qemu "$MC892_BOARD_QEMU" --display-after 60
"$py" -B "$receipt/summarize.py" "$receipt/recheck-control" "$receipt/recheck-candidate"
```

收据包含 `family.json`、`cold-boot.json`、三轮原始日志、差分及回归日志、两份模型补丁和 `git-status.txt`。沙盒对项目仓外 `build/e2e-logs` 为只读，Antigravity 需从暂存目录复制到 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-c72f-20261204T0444/` 并校验 `SHA256SUMS` 后结单。
