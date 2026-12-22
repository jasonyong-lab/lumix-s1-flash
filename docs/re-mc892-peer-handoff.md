# MC892 BIS 对端与原生图像时序交接

2026-12-04，DC-S1 V2.40，主线基准 `aa99bfeddbcf2e570a612f16d25be4d93c38cd12`。主线已经过零售 NAND 冷启动 S1–S4 和原厂 H8 首包三轮对照。首包可以进入 APU0，0 分支会发布反向记录，加入外部图像节拍后原厂 ARM 可以消费该记录。三轮正向消费和 APU0 就绪半字均为 0。后续要接上原厂正向命令发送，验证连续 BIS 往返和原厂就绪发布，并独立定位原生图像首场的外设来源。原厂主菜单及分页仍为 `NOT_VERIFIED`。 [APU0 接收与命令环](re-mc892-apu0-consume.md) · [模式与图像中断](re-mc892-mode-and-apu-dispatch.md) · [菜单实测](re-mc892-battery-unlock-menu.md)

本文的 ARM PC 和地址为十六进制。APU0 PC 及 `M[a]` 为半字地址，数据窗由 ARM 以 `0x7B000000 + 2*a` 访问。原厂 APU0 指令段在升级容器成员内的字节偏移为 `75349504`，段内指令的局部字节偏移为 `2*(PC XOR 3)`。寄存器或引脚的候选含义需要运行或机身测量确认。 [APU0 启动和地址](re-mc892-apu-startup.md) · [保留的取证流程](../AGENTS.md)

## 主线基准

整仓验收为 43 套、912/912，无失败或跳过。独立四核 TCG 冷启动在 15.532 秒内得到 S1–S4 四个 `QEMU_VERIFIED`。这组整机验收覆盖 RTOS、CPU3/Linux、两个根文件系统及双向 ICC。对应收据分别为 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-stream-irq/gate-aa99bfe.json` 和 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-stream-irq/mirror-cold/summary.json`。 [冷启动验收定义](re-mc892-e2e-coldboot.md)

首包三轮从固定 NAND 取实时 SSP0 下载的原厂 H8 ELF，在 H8S 模拟器执行。夹具显式选择槽 5→3，在虚拟时钟暂停时送先导字，在第 7 字恢复时钟。原厂轮询收前 3 字，PL022 四字 RX 阈值使原厂槽 4 收余下 13 字，接收尾字 `0080`。三轮均无客体 RAM 或代码改写。先送 3 字的对照因主循环先在 `319E` 屏蔽中断而错过槽 4，后续 `MIS=4` 时仍未接完整尾包。候选路由和定相是复跑条件，机身槽 3/5 线序仍待测。

| `clock-peer-ring.py` 工况 | 首包前 `7B0068A0` | 正向生产／消费／ready | 反向生产／消费 | 停核点 |
|---|---:|---|---|---|
| `mirror-no-display`，夹具不给外部图像场 | 0 | `17/0/0` | `1/0` | `3140 CE26 0081 C4A6` |
| `mirror-display-after`，首包后 60 组 192/193 | 0 | `63/0/0` | `1/1`，第 3 组场观察到 ARM 消费 | `3140 CE26 0081 C4A6` |
| `mirror-flag1`，先给图像节拍，等原厂 `4C540A` 发布 | 1 | `63/0/0` | `0/0` | `17A5 ED4B 11C2 18B6` |

0 分支在 `12D2/D4/D6/D8` 写四个反向半字，在 `12DB` 提交。真首包记录为 `0000/0000/0000/0000`。主线已覆盖 `3116/3118` 尾字回显和 `311C..3139` 的 `M[7FEC..7FEE] → M[0080/0082/0084]` 三路镜像。该镜像、后续首趟缓存 `M[324C/3252/3258]`、ARM BIS 校验读取的 `M[3246/3248/324A]` 是三个不同的写入目标。图像节拍改变的是 ARM 触发时序。两组首包前标志为 0 的工况都在 `3140`，标志为 1 的采样路径停在 `17A5`。

| 观察对象 | 地址与判据 |
|---|---|
| ARM→APU 正向环 | 生产 `7B005DB8`，消费 `7B005FC4`。ARM `4C4E6E/7A/84/8E` 写四半字、`4C4EA2` 发布。64 槽留一槽，`63/0` 已满。 |
| APU→ARM 反向环 | 槽基 `7B005DC0`，生产 `7B005FC0`，消费 `7B005DBC`。槽为四个 LE16 字 `tag/s0/s1/s2`。`4C52C0` 起读取，`4C5308` 提交消费。 |
| 共享校验与本地缓存 | ARM `3BAA8E → 4C57F6` 读 `7B00648C/6490/6494`，原厂 `17B0` 是该共享三路的写入点。本地 `026CFAF0/F2/F4` 由 `003BAB6C` 写，沿反向 `0x23` 分派而来。 |
| Ready | ARM `4C5650` 读取 `7B005FC8`，对应 `M[2FE4]`。候选写方 `366A 1200` 位于 `3664` 调用的第二延迟槽，第一槽 `3668 D5C6 0040` 对地址寄存器和数据的影响、该入口自然可达性均待验证。 |

汇总和原始指令、SPI、写入日志在 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-stream-irq/verified-reply-mirror.json` 及 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-stream-irq/{mirror-no-display,mirror-display-after,mirror-flag1}/{events.jsonl,apu.log,qemu.stderr,h8.trace}`。已验证基线 QEMU 摘要为 `c35bd1114d6fc22ab632c103fd767d09048979b2341e2d35016adb8b1b5b0232`，NAND 摘要为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`，运行前后一致。实际下载 H8 ELF 摘要为 `c55b12f5421dcd8e3203e419cebbcbfc2f6b898eca0f6a28d71adfa1790cb23d`，JSON 的 `start.h8_sha256` 对应 H8S 模拟器可执行文件。

## 私有进展与停点

| 进展与环境 | 实测 | 仍待验证 |
|---|---|---|
| 0 分支 `CE26`，私有提交 `68485f229795d278e6e868dad2ea35482308f58d` | 独立提交链在 `d0a9777` 分出，C/Python 增加 `3140/3146 CE26 0081/0141`，计算 R1+2 和 R1+5。槽址隔离夹具定向覆写 APU RAM 代码和目标标记，并给槽 4 送原始或标记数据。原始 `8000/0000/0000` 与两组标记从 `M[7FE3/7FE6/7FE9]` 复制到 `M[324C/3252/3258]`。`313F/3144/3152` 各实写一笔长字，反向生产为 1，ready 为 0。该私有提交验证 118 项回归。 | 停在 `3154 C0A6 70A0`，为 `314E` 第二延迟槽，挂起目标 `313D`、余 1 槽。继续恢复指针和循环语义，再回固定 NAND 原厂代码。收据 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-reply-copy-sol-20261204/observed.json`。 |
| 1 分支 `ED4B`，私有宿主补丁，底座 `8368b39` | 保留外部图像场和槽 5/3，运行原厂完整首包。样本 `M[0554]=0`，系数 `M[1E32]=00000DF3`。零样本限定诊断把 R14 从 `01C2` 改成 0，原厂 `17B0` 随后向 `M[3246]` 写 LE32 的 0。正向仍为 `63/0/0`。 | 停在 `17C0 C488 E00E`，R3=`3360`、R14=0、CC0=0，为 `17B8` 的第二延迟槽。非零输入下的取数宽度、符号和谓词副作用待区分。收据 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-cdc7-sol/ed4b/README.md`，同目录 `flag1-live/{apu.log,events.jsonl,qemu.stderr}`。 |
| 原厂 H8 `0x23`，私有逐字桥 | ARM 实际发布 `0023/0000/0000/0000`。夹具把它转为第 4–7 字，前 15 字的 16 位和写入第 16 字。原厂 H8 首轮返回 `7FFF/7FFF/7FFF/23FC`，APU 发布 `0023/7FFF/7FFF/7FFF`，下一组外部节拍令 ARM 消费并更新本地三路。 | 三路是上电哨兵。暖机桥收到并发布 `0023/2E30/EC60/7FFF`，追加 8 组节拍未见 ARM 消费。桥上 QEMU 侧 APU 发出的 16 字均为零，正向消费和 ready 保持为 0。收据 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-h8-next-packet-sol-20261204/receipt.md`。 |

### SSP2 私有 TX16 与旧存档

原厂 APU `421A..4220` 从 `M[7FC0]` 连续向 `7F042008` 预装 16 笔半字，在 `422C → 7F081C04` 回高后才可能有第一个外部时钟。`4220/422C` 对应指令段局部字节偏移 `8446/845E`。在接收方，H8 `15AC..15F0` 等高→低→高，两种握手中断对照均为零字。`1662..166C` 在第 8 字后等反馈回低，阻断这一回低恰好只有 8 字。`16EC..170C` 对前 15 字求和并比较 MISO 第 16 字，失败时 `1710` 写 `9B68=1`，随后在 `1D6A..1D6E` 等 `FF414100.bit3`。独立缺校验对照已发首包应答才置错，观察一次应答无法判别下一包的握手是否成立。

基于 `e6abccf` 导出的私有对照在 APU 发送窗预置 `0x23` 请求，保留原厂 `4220/422C`，夹具提供槽 3 和回低。八字 TX 把 `5110..511F` 截为前 8 字再发零，真实 H8 读到尾字 0 后进恢复。十六字 TX 逐字返回，真实 H8 在 `1706` 读到 `0023`，继续发第二组 16 字，第二组主机输入为独立零帧。RX 容量 8、四字阈值、溢出与复位均保留，另外六个 PL022 仍为八字。原厂路径要求足够的有序发送驻留，实体控制器各级存储分配和 TX 阈值待实测。原始收据 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-ssp2-tx16-sol-20261204/receipt.md`。

迁移兼容版增加 SSP2 的 TX16 子段，在父加载后仅对缺子段的旧流展开八字环。旧基准、第一版 TX16 和修订版读取同一份真实 QMP VMStream `cefdad2745755a69ee47e3f143f5068c1b7f1d1d7f064a3871b05260e22918fe`。旧→旧和旧→修订版都发出 `5104 5105 5106 5107`，旧→第一版 TX16 发 4 个零。修订版自迁移及第一版→修订版均恢复 `7200..720F`。非零尾字的私有存档恢复后，原厂 H8 同样在 `1706` 读 `0023`，实际发送下一组。既有回归 61/61。修订版摘要 `379344407fc740437844ff27ae0d43acb515102d4f18a4ac68d8ab7285cf6f2b`。迁移运行只覆盖 qtest 外设状态，未启动 NAND，整机运行中迁移和私有流降级待测。最终补丁及收据留在 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-ssp2-tx16-sol-20261204/{experimental-model.diff,migration-receipt.md,migration-verified/receipt.json,verified-compatible/receipt.json,regressions-compatible.log}`。主线比较继续使用八字基准。

## 第一场图像中断与模式门

面板时序和图像时序由不同外设交付。主线 LCD 在 `485242` 配置后模拟 196 和 232/233。196 与 232 可完成 AVIO 参数回调 `579532`，令模式由 944 进 1017。外部图像时序的 192 启动 Q117，请求被 `uiTSK060` 消费后等 Event 43。193 在 `2D0366` 经 `3A0160` 唤醒它。仅送 192 的 120 场对照只有一条 Q117 消费，保持 `1017/FF0D`。192→193 配对使原厂经 `33B59E → 33B850 → 2BD432 → 4BC8CA` 提交 `1108/FFFF`。配对回执和原生图像源的证据分别记录。 [面板和 AVIO](re-mc892-osd-sd-input.md) · [Q117、Event 43 与配对模式](re-mc892-mode-and-apu-dispatch.md)

| 原厂首场之前的对照 | 已定位的边界 |
|---|---|
| 固定 NAND，无外部 192/193 | `2151B0/2151C2` 注册 CPU0 的 `29D754/29D77E`，`223DC2/223DC8` 完成使能。原厂 `2F48A2` 写 `7B197020=01050107`。两路确认和 ISR 均为零，`7B19B008=0`。常见停止为 `1017/FF0D/1001`。 |
| 正常电量 `0x350` 与低电量 `0x270`，`d0a9777` | 两轮 loader2 `+0xD08` 均在关 MMU 时写 `7B193448=1`，同样写 `7B196xxx` 配置和 `7B197020`。正常轮的 `3DFA56` 清 `7B19343C`，`3DFA6A` 写 `026D6FD4=1`，随后 `33A412 → 2D1EE0 → 2D1EFA` 写普通 RTOS RAM 请求 `026D1068=1`。低电量轮该请求为零，模式 `0x05BB`，两轮 192/193 均为零。 |
| 原厂页表与板模回读 | RTOS 的 `7B100000..7B1FFFFF` 恒等映射为 Device，`TEX/C/B=2/0/0`，相邻 SRAM 也可用 Device 属性。当前 TCG 将相关写入解析为 RAM 或 loader2-body。局部图像串行控件 `7B193408/410/444` 有写入、启动和轮询的静态依据，两轮均未触发这条指令序列。 |
| 上电、UART、SSP3 与恢复路径 | 六轮都确认 INTID 42 十次且执行九项上电回调，192/193、两个 ISR、ARM 对 `7B19B008` 的配置写均为零。私有 `044A` 保留回复令 `044B` 读出 `20/E7/F7`，`026D1838` 末值由 `00100000` 变 `0010F700`，仍无场。`026E6B38/3C` 两配置门实读 1，`2F9D50/2F9F32` 未跑，仍须追非空描述符的来源。`2FB8B2/2FB8E8` 的 `1→0` 和 `582A5A` 清零均在第一场后的恢复或服务路径。 |

原始证据和脚本在 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-image-native-sol/fixture-cold-readback/{image.tsv,events.jsonl}`、`/home/user/github-project/lumix/s1/build/e2e-logs/mc892-image-window-sol/{verified.json,cold.py,mmu/snapshot.json,producers/snapshot.json,mmu-readonly.py,producers-readonly.py}`、`/home/user/github-project/lumix/s1/build/e2e-logs/mc892-image-start-sol/{verified.json,cold.py,cold-wire.py,cold-diag.py,cold-gates.py,verify.py}`。复看时先按 `verified.json` 选择运行 `argv` 和二进制摘要。首场脚本以脚本目录下的工况名建立新目录，复跑使用独立副本并保留相对插件路径。

完整 UI 判据还须越过重启门。受控快门和外部图像节拍对照中，原厂曾因 APU／ARM 两处三路均为零生成 `BIS GYRO R`，错误 `0x28000080`，对话框 `0x001E`。另有诊断从时区页进入时钟编辑及零售拍摄 HUD，按键也由 Q274 解码。末态仍可进入 `0x001E`。因此分别记录首场、模式提交、时区／时钟／拍摄 HUD 和菜单分页画面，同时记录 APU ready 与重启标志。 [BIS 错误生成路径](re-mc892-mode-and-apu-dispatch.md#快门完成后的-intid-192193-连续场) · [原厂时区、时钟和菜单分流](re-mc892-battery-unlock-menu.md#原厂时区设置页复验)

## 接手顺序

1. **固定主线对照。** 重用三轮原始日志，或用下方命令在新目录复跑。核对 H8 SSP0 三段、前 7 字定相、自然槽 4、尾字 `0080` 和两环计数。保持先送 3 字的反例。候选 GPIO 路由维持显式标签，保存槽 3/5 向量、`7F085004/5008/500C` 确认、`7F081C04/1C30` 与数据时钟的相对顺序。实体采集从 SSP0 `E2` 起同步记录三根 BIS 请求、反馈及 SSP0/SSP2 CS、CLK、MOSI、MISO。 [焊盘绑定与时序](re-mc892-apu0-consume.md#bis-启动中断的焊盘与响应顺序)
2. **沿两条 APU0 分支各取一个新停点。** 0 分支先在独立 C/Python 夹具重放 `68485f2` 的原始和交错标记，保持 `3154` 前挂起状态。用不同的指针、谓词和周围哨兵验证第二延迟槽，之后再用原样 NAND 复查三笔写入和循环。1 分支先复核 `17A5` 输入、R14 和 `17B0` 的真实零写，再用样本 `00008001` 及系数 `00000DF3`、`FFFFF20D` 做判别。第一组的低 32 位长字乘积／有符号低半字乘积为 `06F98DF3/F9068DF3`。第二组的长字／有符号低半字／无符号低半字为 `F906720D/06F9720D/7907720D`。同时核对寄存器和谓词，零样本私有补丁维持诊断标签。
3. **闭合原厂发送和应答。** 先捕获 ARM 实发 `0023` 的槽号、正向消费首次增长和原厂 `3072 → M[7FC3]=0023`，再在同一条运行记录中对齐 `30A1 → M[7FCF]`、`4220` 第 16 笔 DR 写、线上第 16 个 MISO 和 H8 `1706`。保留八字模型、丢第 16 字及阻断第 8 字后回低的对照。使用私有 TX16 时从带旧流修订的版本开始，单独报告非零返回、反向 ARM 消费、`17B0` 共享三路写入。Ready 以写方、数据值及 ARM `4C5650` 实读为准，分别核对 `3668/366A` 和首次消费。
4. **独立复核原生首场。** 从正常／低电量和 SSP3 保留值对照中锁定首个分歧，采集 `3DFA56` 周围最后一笔使能、传感器时钟或第一笔有效帧数据、192/193 GIC 确认的同一时间轴。让只读追踪覆盖描述符与 `7B193408/410/444` 的真正访问。首场的验收为撤除外部 192/193 输入后仍见两 ISR、Q117 与 Event 43 的原厂链。继续核对模式 1108、ready 未超时、无 `0x001E`，并抓取一组实体 MENU/SET 打开主菜单及分页导航的原厂画面。

## 复跑入口

基准代码在 `aa99bfe` 的 checkout 根目录执行。以下入口的运行结果写到仓外，新输出与旧回执一并保留。运行前对照上文摘要，私有脚本对已有目录和固定二进制路径有约束。

```sh
lumix_root=/home/user/github-project/lumix/s1
logs="$lumix_root/build/e2e-logs"
py="$lumix_root/.venv/bin/python"
qemu_build="$lumix_root/build/mc892-stock-combined"
out=$(mktemp -d /tmp/mc892-peer-handoff.XXXXXX)
export PYTHONPATH="$PWD"

"$py" -B research/probes/s1_verify_repo.py --all --json --qemu-build "$qemu_build" \
  --board-qemu "$qemu_build/obj/qemu-system-arm" > "$out/gate.json"
"$py" -B qemu/observe_mc892_boot.py --qemu "$qemu_build/obj/qemu-system-arm" \
  --nand "$logs/nand.img" --out "$out/cold" --collect-runtime-state
"$py" -B "$logs/mc892-stream-irq/clock-peer-ring.py" "$out/mirror-no-display"
"$py" -B "$logs/mc892-stream-irq/clock-peer-ring.py" "$out/mirror-display-after" --display-after 60
"$py" -B "$logs/mc892-stream-irq/clock-peer-ring.py" "$out/mirror-flag1" --flag-one
```

- `68485f2` 隔离复制用 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-reply-copy-sol-20261204/observe.py`，调用形式为 `python3 -B observe.py <该提交的 QEMU> <空目录>`，`PYTHONPATH` 指向该提交 checkout。原二进制路径和摘要见同目录 `qemu.sha256`。私有 ED4B 用 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-cdc7-sol/clock-peer-flag-ed4b.py`，参数为 `<新目录> --flag-one`，按其 README 设基线模块路径。
- 私有桥以 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-h8-next-packet-sol-20261204/receipt.md` 的 `run.py`、`--checksum-control` 和 `clock-replay-request.py … --consume` 为入口。复跑前保留夹具使用的 H8 和两个数字传感器模型版本。
- 私有 TX16 从 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-ssp2-tx16-sol-20261204` 调用 `python3 -B probe.py <新目录>`。同目录 `migration-probe.py <新目录> --old-image migration-bug/old.vmstate` 复查同一旧流，`--expect-bug` 对应第一版负对照。旧流、修订版二进制、完整测试命令及摘要均列于 `migration-receipt.md`。
- 源码入口为 [APU0 C 模型](../qemu/mc892_apu0.c)、[Python 执行器](../research/probes/s1_coproc_re.py)、[SSP0 镜像导出](../qemu/mc892_bis_image.py)、[BIS 板模](../qemu/mc892_bis.c)、[板级布线](../qemu/mc892_board.c) 和 [显示板模](../qemu/mc892_osd_gpu.c)。最小既有回归组为 [APU 消费](../research/probes/test_re_apu_consume.py)、[模式](../research/probes/test_re_mode_apu.py) 和 [板级外设](../research/probes/test_re_soc_qemu.py) 的 `QemuPeripherals`。
