# MC892 V2.40 图像采集场时序

板模在原厂完成 VIN 使能和场配置后，通过 GIC SPI 160、161 向 CPU0 提供 INTID 192、193。`-M mc892` 默认开启模型，每秒计划 30 对边沿。`-M mc892,vin-hz=60` 将周期减半。`-M mc892,vin=off` 保留原 RAM 映射，供同一构建做阴性对照。两个属性在创建机器时选择。

## 寄存器

地址均为物理地址。VIN 以优先级 1 覆盖 loader2 RAM 的局部字窗，支持自然对齐的小端 1、2、4 字节访问。复位将各字窗清零。表中的地址范围均含首尾字节。

| 字窗或字地址 | 返回值 | 固件依据与模型行为 |
|---|---|---|
| `7B193400–7B19344B` | 最近写入的字节，复位后为 0 | loader2 `+0xD08` 写 `3448=1`，完整 32 位值参与使能。`3DFA56` 清 `343C`，仅保留清零写。`2F9Dxx/2F9Exx` 提供 `3408/3410/3444` 的串行启动、发送和轮询依据，以及 `3430` 的控制写。冷启动未进入该序列。`3400/3404` 的作用为 `UNKNOWN`，按字宽锁存读回。 |
| `7B196800`、`7B196914`、`7B196950–7B196957`、`7B196960–7B19699B`、`7B1969A0–7B1969A7`、`7B1969BC–7B1969C3`、`7B196C88` | 最近写入的字节，复位后为 0 | `61E3A0`、`557A44/4C`、`3CD47E–3CD4E6` 实写配置。`3938C2/4`、`3C77E0/E6` 的静态写点补齐同组 `6974/69A0/69A4`。各字参与硬件时序的位义为 `UNKNOWN`。 |
| `7B197020` | 最近写入的字节，复位后为 0 | 冷启动 `2F48A2` 写 `01050107`。模型记录是否已经发生写入。字段编码和场率关系为 `UNKNOWN`。 |
| `7B197800` | 复位为 0。若写入则读回锁存值 | 192 ISR 在 `2A1100/2A1102` 取 bit13，`3DE72A` 存入 `026C90F2`。取值 0 对应原注入对照的零状态缓存。bit13 位义为 `UNKNOWN`。 |
| `7B1977FC` | 复位为 0。若写入则读回锁存值 | 192 ISR 在 `2A110A/2A110C` 取 bit13，`3DE728` 存入 `026C90F0`。bit13 位义为 `UNKNOWN`。 |
| `7B197954` | 复位为 0。若写入则读回锁存值 | `2A1116/2A111A` 取低 16 位，`3DE740` 存入 `026C90FA`。量纲为 `UNKNOWN`。 |
| `7B197950` | 复位为 0。若写入则读回锁存值 | `2A111E/2A1120` 取低 16 位，`3DE73E` 存入 `026C90F8`。量纲为 `UNKNOWN`。 |
| `7B19794C` | 复位为 0。若写入则读回锁存值 | `2A112A–2A1142` 取 bit8/12/0/4，`3DE736/38/3A/3C` 依次存入 `026C90F4/F6/FC/FE`。四个位义为 `UNKNOWN`。 |
| `7B1976AC` | 复位为 0。若写入则读回锁存值 | `2A1148/2A114A` 取 bit0，`3DE74A` 存入 `026C9108`。bit0 位义为 `UNKNOWN`。 |
| `7B19B008` | 复位为 0。若写入则读回锁存值 | `56298E/562C74` 可配置，`582A5A` 清零。193 ISR 在 `29D786` 读取，随后调用会覆盖 R0 的 `63AE5C`。模型以此 32 位读操作结束待服务的场，独立于所返回的数据。实体读副作用为 `UNKNOWN`。 |

零状态的依据是历史配对对照在 RAM 零初值下走通 Q117、Event 43 和模式提交。上表的缓存地址来自 `first-frame.dis` 和 `register-semantics.dis`。无场的正常电量对照实读 `7B19B008=0`。对照目录位于 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-image-window-sol/`、`mc892-image-start-sol/` 和 `mc892-q117-pc/`。 [上电与首场证据](re-mc892-peer-handoff.md) · [ISR 与历史配对](re-mc892-mode-and-apu-dispatch.md)

## 时序

1. `7B193448` 的完整字为 `1` 且 `7B197020` 已写入，启动虚拟时钟定时器。顺序可交换。第一条 192 在一个名义场周期后发出，193 在其后半周期发出。30/60 Hz 的半周期分别为 16,666,666/8,333,333 ns。
2. 每次 GPIO 脉冲为 `0→1→0`，GIC 路由、边沿配置、屏蔽与确认均由原厂驱动处理。192 进入 `29D754`，经 `2D00F8` 推动 Q117。193 进入 `29D77E`，在 `2D0366` 走 Event 43 通知。
3. 一对边沿最多保留一个待服务结束事件。如果下一场到期时 193 ISR 尚未读取 `7B19B008`，本轮合并新场，只重新发出 193，并在一个周期后再检查。首轮自由运行的 GIC 跟踪显示，最后一次 193 已完成 EOI，随后两路 GPIO 仍持续发边沿，只有 192 被确认。这符合 GIC 同优先级时优先较低 INTID 的行为。合并模型为 RTOS 留出服务 193 的机会，实收频率取决于固件服务时间。
4. `7B193448` 写为其它值时停表。再次写 1 从 192 重新开始。复位同时清除定时器、场状态、配置标记与 IRQ 电平，需两项写入后再次起场。

### UNKNOWN

- 实体采集链的锁定时刻、192/193 的精确相位和场率编码。
- `7B193400/3404/343C` 的实体用途、串行区控制与状态位细节，以及 `7B196xxx` 配置字段的位义。
- 六个采样状态字的物理意义与非零取值。板模提供零初值和写入锁存，未产生像素、帧 DMA、串行传输完成位或传感器数据。
- `7B19B008` 的实体读副作用和实际积压策略。目前以已观察到的 ISR 读取作为模型消费点。

## 复跑与收据

原版 `observe_mc892_boot.py --seconds 60` 在满足 S4 后可提前返回。本轮实跑在 43.724 秒返回，S1–S4 全部为 `QEMU_VERIFIED`。带轨迹的三组复用同一观察器和固定零售 NAND，补齐 60 秒观测。`run_retail.py` 附加原生 GIC trace 和 PC 插件，以 QMP 读取模式及门控普通 RAM。三组均由板模供场，外部 IRQ 注入和快门输入次数均为 0。`events.jsonl` 给出同进程启动证据，`pc.tsv` 给出指令计数，`native-trace.log` 给出 CPU0 GIC 确认。零售 NAND 的 SHA-256 前后均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。

| 60 秒冷启动工况 | 192 / 193 确认 | Q117 消费 / Event 43 路径 | 模式 / 门控 / 确认字 | 整机阶段 |
|---|---:|---:|---|---|
| A 默认 30 Hz | 406 / 405 | 1643 / 405 | `1108/FFFF/1003` | S1–S4 全部 `QEMU_VERIFIED` |
| B `vin=off` | 0 / 0 | 0 / 0 | `1017/FF0D/1001` | S1–S4 全部 `QEMU_VERIFIED` |
| C `vin-hz=60` | 486 / 485 | 1744 / 485 | `1108/FFFF/1003` | S1/S2 `QEMU_VERIFIED`，S3/S4 在 60 秒内 `NOT_VERIFIED` |

两轮 120 秒零售 NAND 对照只启用 GIC 确认 trace，每 5 秒读取计数。对每轮取两路较小计数最大的 5 秒窗，同值时取第一个。30 Hz 在 45.001–50.002 秒确认 150/150 次，60 Hz 在 75.003–80.003 秒确认 300/299 次，倍率 2.00/1.99。起机阶段占用不同，60 秒带观察器的累计确认倍率为 1.20/1.20。两轮长跑结束均进入模式 1467，最终 30 秒均无新增确认。独立 qtest 在相同的 999,999,960 ns 虚拟窗口，逐次读 CPU0 GIC IAR 并 EOI，实测 30/30 对 60/60。

收据根目录为工作树的 `build/e2e-logs/mc892-vin-field-20261204/`。

| 检查 | 目录内路径 |
|---|---|
| 默认原版观察器 | `observer-final/summary.json` |
| A、B、C 冷启动 | `final-30/vin-receipt.json`、`final-off/vin-receipt.json`、`final-60/vin-receipt.json` |
| C 零售 5 秒计数窗 | `steady-30/rate.json`、`steady-60/rate.json`，各自 `gic.log` 含原始确认 |
| C 虚拟时钟 | `qtest-rate.json`、`check_virtual_rate.py` |
| 全仓门禁 | `gate.json`、`gate-failures.log`、`baseline-targeted.log`、`audit-delta.json` |

`research/probes/s1_verify_repo.py --all` 汇总为 `FAIL`。44 套共运行 915 项，912 通过、3 失败、0 跳过。卫生、链接、注册表结构检查均通过，密钥扫描匹配为 0。两项快照复建 `test_re_index`、`test_re_mmio_classify` 由于板模和 VIN 源码指纹更新与已冻结的 JSON 不同。`test_re_soc_qemu` 的冷 DMA 跟踪新增 loader2 `0xD08 → 0x7B193448` 的 MMIO 写与对应 `0xD0A` 的分块，缺失旧记录数为 0，program 内容验收仍通过。原基线 `cb388f5` 上这三项复跑均通过。更新冻结快照需要扩大本次改动范围。

复跑时从工作树根目录执行，`logs` 指向收据目录，`build` 指向私有 QEMU 构建。输出需为仓外新目录。

```sh
python -B qemu/observe_mc892_boot.py --seconds 60 \
  --qemu "$build/obj/qemu-system-arm" --nand "$nand" --out "$out/observer"

for case in default off hz60; do
  case "$case" in
    default) machine=mc892 ;;
    off) machine=mc892,vin=off ;;
    hz60) machine=mc892,vin-hz=60 ;;
  esac
  PYTHONPATH="$PWD" python -B "$logs/run_retail.py" --seconds 60 \
    --machine "$machine" --qemu "$build/obj/qemu-system-arm" \
    --nand "$nand" --out "$out/$case"
done

for hz in 30 60; do
  PYTHONPATH="$PWD" python -B "$logs/run_rate.py" "$build/obj/qemu-system-arm" \
    "$nand" "$out/rate-$hz" "$hz" --seconds 120
done

python -B research/probes/s1_verify_repo.py --all --json --qemu-build "$build" \
  --board-qemu "$build/obj/qemu-system-arm"
```

QTest 覆盖双条件起场、相序、结束事件积压、停表、复位、局部覆盖范围和机器属性校验。 [QTest 入口](../qemu/test_vin_field.py)
