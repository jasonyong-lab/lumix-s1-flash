# DC-S1 V2.40 正向命令环消费

2026-12-04，MC892，基准 `cb388f5`。固定零售 NAND 的首包与 60 对图像节拍重放得到正向生产／消费／ready `63/0/0`。只在 APU0 代码窗开启两半字诊断后，原厂消费者在 `131A` 提交首条 ARM 命令，首包后为 `17/1/0`，同样的节拍结束后为 `64/1/0`。两个首包轮中，ARM 均用 `4C5308` 把反向消费从 0 写到 1。Ready 候选写入指令 `366A` 与它的地址和值来源已用整机对照隔离，原样首延迟槽 `3668` 的效果仍待实测。

## 只读追踪

ARM PC 使用 Thumb 虚拟地址。APU PC 和 `M[a]` 使用半字地址。共享窗的 ARM 地址为 `7B000000 + 2*a`，原厂 APU 指令在 `apu0_code_i` 内的字节偏移为 `2*(PC XOR 3)`。

| 通道 | 槽基 | 生产 | 消费 | 原厂消费者 |
|---|---|---|---|---|
| ARM → APU0 | `7B005BB8` | `7B005DB8` | `7B005FC4` | APU0 `12ED`，`131A` 提交 |
| APU0 → ARM | `7B005DC0` | `7B005FC0` | `7B005DBC` | ARM `4C5296`，`4C52C0` 进入取槽，`4C5308` 提交 |

- 纯零售冷启动（`cold`）在 SSP0 `E2` 后观察 7 秒，反向环为 `0/0`，正向为 `17/0/0`。指令跟踪未命中 `4C5296` 或 `4C52C0`。APU0 在 `3EB3` 的运行期轮询等待。
- 只给 60 对外部图像节拍（`cold-display`）时，正向为 `63/0/0`，反向为 `0/0`。`4C5296` 和空环返回点 `4C52BC` 各命中 35 次，`4C52C0/4C5308` 均为 0 次。
- 原厂 H8 首包与外部图像节拍轮（`peer-display`）中，ARM `4C52A4` 读取反向消费、`4C52AC` 读取反向生产。`4C52B0/B4` 将两计数掩为低六位，`4C52B8` 比较。`4C52BA` 为 `BNE 4C52C0`，空环时 Z=1，落到 `4C52BC` 返回零。实跑命中 `4C5296` 36 次，其中 35 次走空环返回，1 次走取槽并提交。原厂 APU0 先在 `12DB` 发布 `0000/0000/0000/0000`，第 3 对节拍后观察到 CPU0 `4C5308` 对 `7B005DBC` 写 1。首包后不给节拍（`peer-no-display`）时，反向保持 `1/0`。既有调用跟踪定位了 `2F0C04 → 2F0A06` 路径。[模式与调用证据](re-mc892-mode-and-apu-dispatch.md)
- 同一轮 APU0 经过 `3589 → 30A9`，在 `3140: CE26 0081` 停核，取命令的 `3599 → 2EC8 → 2F02 → 12ED` 尚未执行。正向生产 63、消费 0 时，ARM 的满环分支按 `(prod+1)&63 == cons&63` 保留一槽。这里阻断正向消费的是当前仿真器停核。[首包定相和两环交接](re-mc892-peer-handoff.md)

## 正向消费诊断

首包前暂停 QEMU，核对并写回 APU 物理代码窗 `7B026286/7B026284`，把 `3140/3141` 的 `CE26/0081` 改为 `A700/3190`。这两处临时写入属于 `DIAG_FORWARD`。跳转到 `30A9` 原厂尾声后，`3195` 返回 `358D`，原厂 `3599` 调用分派器，`2F02` 进入 `12ED`。夹具保持 ARM 代码、原厂 `12ED`、数据窗中的两环和计数原样。诊断跳过 `30A9` 末段的采样与状态更新，后续原厂分派停在 `2F46: C72F C162`。

| 实跑节点 | 原始数据 |
|---|---|
| CPU0 `4C4E6E/7A/84/8E` | 槽 0 四半字为 `008F/012A/8EE4/0000` |
| CPU0 `4C4EA2` | `7B005DB8` 写 1，发布槽 0 |
| APU0 `1311/1318/1320/1325` | 四个输出半字依次为 `008F/012A/8EE4/0000` |
| APU0 `131A` | `off=5fc4 size=4 value=00000001 known=ffffffff`，正向消费提交 |
| CPU0 `4C5308` | `off=5dbc size=4 value=00000001`，反向消费独立提交 |

首包前实读 `17/0/0`，首包后 `17/1/0`。发生正向提交后，ARM 又发布到 64，仍只保留 63 个未消费项。当前结果覆盖一条真实 ARM 命令的队列交付，后续分派和 SSP2 命令回传待复核。诊断开关在收据脚本内，QEMU C 模型和仓内测试源码沿用基准。

## Ready 写入与触发

原厂 `3F9B` 在冷启动把 `2FE4` 写到 `M[020C]`，`365C` 将它装入 R0。静态路径上，`35A7` 加载 `M[4863]`，`35AB` 检查零值，`35AD` 在 CC1 为真时进 `364B`。`364D` 给 R8 装入 `021A`，`3657` 调用 `664C`，`3664` 安排调用 `3852`。原厂第二延迟槽 `366A 1200` 写 `R16 = R8[15:0]` 到 `M[R0]`，其中 R0 与 R16 取第一延迟槽执行后的值。ARM 对 `7B005FC8` 用 `4C5650` 读半字，`4C5652` 判零，非零才经 `4C5654/56` 置锁存。APU 在 `3866..3869` 检查共享字 bit0。[先前的同形指令证据](re-mc892-apu0-consume.md#就绪半字与延迟写入)

四轮均经诊断在 `31B5` 选择 `364B`，保持 `366A` 原样。三组替代均为单条 2 半字指令，从而保留两条延迟槽的次序。

| 第一延迟槽 `3668` | `366A` 实跑写址和值 | ARM 实际分支 |
|---|---|---|
| 原样 `D5C6 0040` | 停在 `3668`，挂起目标 `3852`、尚余 2 槽，R0=`2FE4`、R2=`1`、R16=`021A`，ready=`0000` | `4C565A`，无锁存 |
| `A4E0 2FE4`，重装 R0 | `7B005FC8 ← 021A` | `4C5654/56`，锁存 |
| `A4E0 2FE5`，R0 加一字址对照 | `7B005FCA ← 021A`，ready 维持 `0000` | `4C565A`，无锁存 |
| `A4E8 5A01`，改 R8 | `7B005FC8 ← 5A01` | `4C5654/56`，锁存 |

`021A` 写入实际 ready 时，APU 的 `3869` 仍跳到 `38F5`。写 `5A01` 时，原厂在另一分路执行了 `3879/387B`。四轮正向消费均为 0，正向消费诊断的 ready 也为 0。

要判定原厂自然发布，在可单步原样 `D5C6` 的目标上，先确认未经强制分流时 `35AD` 是否随 `M[4863]=0` 进入 `364B`。在 `3668` 前后采集 R0、R2、R8、CC，以及 `M[2FE4..2FE6]`，紧接着记录 `366A` 实际写地址、位宽和数值，并对齐 ARM `4C5650/52`。R0 保持 `2FE4` 时，预期实际 ready 收到该步之后 R8 的低半字；R0 变为 `2FE5` 时，写入应移到邻字。同步监视所有覆盖 `7B005FC8` 的 16/32 位写，包括静态另一候选 `18E4`，并在 `18E2` 前后记录 R1、R8。这能判定首个写方及指令效果。当前实测落点对应隔离入口和表内替代条件。`3668/366A` 的指令段字节偏移分别为 `6CD6/6CD2`。

## 复跑与收据

收据目录为本次工作树的 `build/e2e-logs/mc892-apu-forward-20261204/`。各轮保留 `events.jsonl`、`apu.log`、`qemu.stderr`，首包轮另有 `h8.trace`。`verified.json` 从原始轨迹复算两环计数、提交顺序和 ready 对照。QEMU 复用 `mc892-stock-combined`，SHA-256 为 `c35bd1114d6fc22ab632c103fd767d09048979b2341e2d35016adb8b1b5b0232`。运行前后 NAND SHA-256 均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。首包轮采用相同的槽 5/3 候选接线与前 7 字定相，实体接线仍待测。

从工作树根目录执行，下列命令生成独立复跑目录。

```sh
lumix_root=/home/user/github-project/lumix/s1
py="$lumix_root/.venv/bin/python"
receipt="$PWD/build/e2e-logs/mc892-apu-forward-20261204"
fresh=$(mktemp -d /tmp/mc892-forward.XXXXXX)
export PYTHONPATH="$PWD"
"$py" -B "$receipt/trace-forward.py" "$fresh/cold" --cold-only
"$py" -B "$receipt/trace-forward.py" "$fresh/cold-display" --cold-only --display-after 60
"$py" -B "$receipt/trace-forward.py" "$fresh/peer-no-display"
"$py" -B "$receipt/trace-forward.py" "$fresh/peer-display" --display-after 60
"$py" -B "$receipt/trace-forward.py" "$fresh/diagnostic-forward" --display-after 60 --diagnostic-forward
for variant in original-slot hold-address plus-one change-value; do
  "$py" -B "$receipt/trace-forward.py" "$fresh/ready-$variant" --display-after 60 --diagnostic-ready "$variant"
done
"$py" -B "$receipt/verify-traces.py" "$fresh"
```

门禁使用项目 Python，显式指向上述同一 QEMU 构建。

```sh
qemu_build="$lumix_root/build/mc892-stock-combined"
"$py" -B research/probes/s1_verify_repo.py --all --json --qemu-build "$qemu_build" \
  --board-qemu "$qemu_build/obj/qemu-system-arm"
```

本工作树预置的 `firmware` 是符号链接，Git 的忽略检查要求真实目录。门禁从工作树的隔离副本执行，向该副本只读挂载原厂 `firmware` 目录。`gate.json` 显示卫生、链接、注册表和 43 套测试全部通过，912/912，零跳过。APU 消费专项为 27/27。两个 `*-socket-error` 目录保留最初 Unix socket 路径过长的失败记录，成功轮使用目录文件描述符连接短路径。
