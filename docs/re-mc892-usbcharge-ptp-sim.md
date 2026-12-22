# MC892 USBCHARGE 串口与 PTP/IP 联调

| 验证项 | 结果 |
|---|---|
| 零售 RTOS ↔ 虚拟 STM32，PL011 ch2 | **QEMU_VERIFIED**。同一零 shim 冷启动通过 S1–S4。`zero-02` 收到 702 个原厂 RTOS 请求，累计接收 2,824 B，模拟器完成发送 5,176 B。S4 后继续采集 25.76 秒。 |
| 宿主 ↔ 原厂 Linux `ptpip:15740` | **DIAG_SHIM**。P6-C 组装轮同时打通 8 B Pong、GetDeviceInfo（`0x1001 → 0x2001`，75 B）和扩展会话（`0x9102 → 0x9104 → 0x9103`，均返回 `0x2001`）。 |
| 零 shim 原生无线 PTP/IP | **NOT_VERIFIED**。 |
| DC-S1 实机 USB、无线联机、8E1 物理线速 | **NOT_RUN**。 |

零 shim USBCHARGE 和早期 DIAG_SHIM 的子目录及日志位于 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-t4a2b-run/`，使用 `build/mc892-qemu-t4a2b/obj/qemu-system-arm` 的 QEMU 8.2.2 私有构建。原厂 NAND 以 `-bios` 挂载，运行前后 SHA-256 均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。

## 零 shim USBCHARGE

板模将第 3 个 `-serial` 接至 `serial_hd(2)`，PL011 基址 `0x7F052000`。原厂发送和接收入口是 `program+0x1A5116/+0x1A533C`。`zero-02` 的 CPU0 在 `0x002d5154` 对数据寄存器写半字 2,824 次，在 `0x002d5456` 读半字 5,176 次，分别等于模拟器的 `wire_totals.rx_bytes` 和 `completed_tx_bytes`。第一组 PL011 配置写入 `LCRH=0x76`，对应 8 位、偶校验、1 停止位和 FIFO。Unix chardev 承载字节。见 `zero-02/{actual-argv.json,uart-mmio.tsv,native-trace.log}` 和 `zero-02-usbcharge.jsonl`。[原厂主机与 STM32 反汇编](re-mc892-coproc-isa.md#主机-pl011-与-stm32-串行协议)

| 原厂 RTOS 请求操作码 | 次数 | 请求 → 模拟应答 |
|---|---:|---:|
| `03` | 1 | 4 → 5 B |
| `0C` | 1 | 4 → 7 B |
| `0F`、`10` | 各 1 | 各 4 → 1 B |
| `00`、`14` | 341、340 | 分别 4 → 10 B、4 → 5 B |
| `20`–`23` | 各 1 | 各 8 → 1 B |
| `15`、`16`、`17`、`19`、`1A`、`1F` | 1、3、1、5、1、2 | 各 4 B 请求，依次应答 3、1、2、1、1、17 B |

`zero-02/events.jsonl` 和 `summary.json` 标识同一 QEMU PID `874395`，S1–S4 均通过，`/mnt/rfs2` 只读挂载返回 `0`。清除观测器断点后，S4 后窗口内有 499 个请求，`00` 249 次，`14` 250 次。冷启动未发送模拟 STM32 的主动通知。`zero-01` 也通过 S1–S4，其后窗口被遗留断点提前截断至约 0.62 秒。

版本命令 `03` 回复 `03 00 02 00 00`，`0C` 回复操作码及 `--status` 指定的六字节状态，默认全零。`0F` 和 `10` 回显，其他常规回复保留原厂长度并以合成占位补零。未知请求应答 `FE 00 00 00`。`--control-stdin` 接受 `30`、`31`、`32` 通知及一个值字节，如 `30 a5`，每次等待一次同操作码的 4 B 确认。`41 00×7` 只记录升级开始和次数。JSONL 按请求记录操作码和长度，断开时另记套接字实际接收和已完整发送字节数及残留待拼数据。主动通知的宿主回环测试使用合成字节。

## DIAG_SHIM 早期传输联调

只读 MMIO 审计在 `zero-02` 四核的整个 41.08 秒运行中观察到 ch1 `0x7F051000` 的访问次数为 0。原厂 DT 中 ch1 为 `disabled`，零售 Linux 无 PL011 驱动。`DIAG_SHIM` 通过客体 `/dev/mem` 轮询 ch1，宿主使用第 2 路 `-serial` 的 Unix chardev，并只在 IPv4 loopback 接受宿主客户端。[内核驱动盘点与诊断路线](re-mc892-linux-ipc-usb.md#wave-4-宿主机到客体的-ptpip-桥)

在 CPU3 原厂 zImage 入口 `0x83C00000` 暂停，以 `r2=0x83FFF000` 定位原厂 DTB。诊断运行仅在 RAM 的 DTB 加入 `/chosen/linux,initrd-start` 和 `linux,initrd-end`，在 `0x83000000` 放入外置 `newc`。`diag-04-detail` 的归档为 9,096 B。两处写后逐字节读回。随后观察到 `populate_rootfs@0xC049B080` 和内核日志 `Unpacking initramfs...`。诊断 `/init` 只读挂载 `/dev/mtdblock0`，切换根后 `exec /sbin/init`。`/proc/1/exe` 证实实际 PID 1。转发子进程保留在 RAM，启用 `lo`，每条流独立连接 `127.0.0.1:15740`。[Linux 3.18 根挂载接续](https://github.com/torvalds/linux/blob/v3.18/init/do_mounts.c#L550-L559)

| 运行 | 实测停点 |
|---|---|
| `diag-01-natural`，PID `878287` | 诊断转发器、原厂 PID 1、`psm` Unix socket 和 `ptpip` 可执行文件均已就绪。DT 交接后 30 秒 `15740` 仍未监听。宿主探测时，来宾 `connect` 返回 `ECONNREFUSED`（111）。 |
| `diag-04-detail`，PID `883039` | 开启 `--start-retail-ptpip`，在原厂可执行文件出现且端口仍未监听时用原厂库路径启动。来宾 `listen` 返回 0，宿主经 ch1 送达 64 B `InitCommandRequest`。12 秒内无 `InitCommandAck`。随后流 2、3 同时报告 TCP 连接成功，核对该阶段的应用数据发送为 0 B。 |
| `diag-05-direct`，PID `884262` | 直接运行控制器复测，原厂端口监听、12 秒命令初始化超时、两条 TCP 流同时连通。 |

原厂 `psm` 在 ELF VA `0x3aee4` 读取事件 `+0x10`。当 `+0x10=0x0a` 且 `+0x04=0`，沿 `0x3b06c`、`0x3b148` 进入条件 `fork`，子分支 `0x3b1b8` `execl("/usr/pvc/bin/ptpip", ...)`。诊断直接启动后实际观测到的是 `+0x10=0x0a`、`+0x04=1` 的回执，执行至 `0x3b0c8`。

原厂 `ptpip` 的 `0x16bf0` 处理命令初始化，`0x16d60` 通过身份字段校验，`0x118d8` 证实向 `psm` 发送 488 B，消息 `+0x10=0x0c`、`+0x04=0`。`psm` 到 `0x3af7c` 时检查返回 0，之后在 `0x3afe4` 将事件交给转发函数，目标 FD 为 11。审计窗口里 `ptpip` 进入 `0x11914` 等待 Unix 应答，未观察到 `0x11918` 的返回。证据见 `diag-04-detail/{events.jsonl,uart-mmio.tsv,probe.stderr,guest-printk.log}`。这三次早期运行均未取得 Pong。诊断轮的来宾应用端使用原厂 SquashFS 内的 `ptpip`。

串口复用帧由 `D4`、类型、流号、LE16 负载长度及负载组成。两个活动流独立缓存，流号 0 承载诊断状态。宿主按 PTP/IP 帧验证指令后再送入 UART。命令通道只放行 `1001` 和 `9102`–`9104`，拒绝写操作和客户端数据阶段。`9102` 会话参数使用 `0x00010001`，`9103` 关闭会话。`9104` 的 PTP/IP 数据体为 32 B，重组为 USB 容器后为 44 B。[原厂 PTP/IP 与命令反汇编](re-mc892-linux-ipc-usb.md#无线-ptpip)

## P6-C 组装轮

只读收据目录为 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-p6c-assembled-final/`。`summary.json` 记录 `mode=DIAG_SHIM`、`diagnostic_peer=true`、两条并发 TCP 流及三项探测成功。`events.jsonl` 第 1 行的运行前 NAND SHA-256 与 `summary.json` 的运行后值一致，均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。

| 宿主收据 | 实测返回 |
|---|---|
| `probe.stdout` | 8 B Pong `08 00 00 00 0e 00 00 00`。 |
| `device-info.stdout` | `0x1001 → 0x2001`，75 B 数据集，slot 0 的 USB Data 容器为 87 B。 |
| `extensions.stdout` | `0x9102 → 0x2001`，参数 `[65537, 0, 0, 0, 0]`；`0x9104 → 0x2001`，32 B 数据集、44 B USB Data 容器；`0x9103 → 0x2001`。 |

诊断对端以 `PEER_EVENT` 转发 488 B IPC，以 `PEER_BUFFER` 转发共享槽内容。512 B 共享块以 `0x80005000` 为基址，slot 0（偏移 0–255）存放 Data，slot 1（256–383）存放 Response，slot 2（384–511）存放 Command。`0x13` 完成链路同步后，对端用 subtype 7（`Recv_Req`）投递 slot 2。来宾先回传 32 B Command，再发 `0x0d`。对端核对已放行的操作码、事务号和参数。有数据的操作先写 slot 0 并发 subtype 4（`Send_Data`），等 `0x15`（`status=1`）才写 slot 1 并发 subtype 3（`Send_Res`）。开关扩展会话直接发 `Send_Res`。会话仍连通时，`0x0e` 触发重新投递 `Recv_Req`。

显式启动的原厂 `ptpip` 子进程在 `execve` 前将 FD 0–2 接到 `/dev/null`，避免 IPC socket 占用 FD 1 后被 `printf()` 写入。原厂 `ptpip` 处理网络帧，数据集由诊断对端构造。启动、各操作的事件行号和证据边界见[会话阶段实证](re-mc892-ptp-session-findings.md)。

## 复跑

在独立工作树根目录运行，`--out` 每次选取任务专属目录内的新子目录。外置归档使用本机 `arm-none-eabi-gcc` 和 `fdtput`。

~~~sh
base=/home/user/github-project/lumix/s1
py="$base/.venv/bin/python"
run="$base/build/e2e-logs/mc892-t4a2b-run"
board="$base/build/mc892-qemu-t4a2b/obj/qemu-system-arm"
assembled_board="$base/build/mc892-clean-final/obj/qemu-system-arm"
nand="$base/build/e2e-logs/nand.img"
export TMPDIR="$run"

"$py" -B "$run/observe-usb-full.py" --qemu "$board" --nand "$nand" \
  --out "$run/zero-repeat" --audit "$run/uart-audit.so" --post-seconds 25

"$py" -B -m qemu.mc892_diag_ptp --qemu "$board" --nand "$nand" \
  --out "$run/diag-repeat-natural" --seconds 30

"$py" -B -m qemu.mc892_diag_ptp --qemu "$board" --nand "$nand" \
  --out "$run/diag-repeat-explicit" --seconds 35 --start-retail-ptpip

"$py" -B -m qemu.mc892_diag_ptp --qemu "$assembled_board" --nand "$nand" \
  --out "$run/diag-repeat-assembled" --seconds 35 --start-retail-ptpip --diagnostic-peer

"$py" -B "$run/diag-runtime-audit.py" --qemu "$board" --nand "$nand" \
  --out "$run/diag-repeat-audit" --uart-audit "$run/ptpip-audit.so" \
  --seconds 35 --start-retail-ptpip
~~~

诊断控制器自动调用 `qemu.mc892_ptp_bridge --probe-only`。收到精确 Pong 后，以独立会话运行 `--device-info-only`。启用诊断对端时还运行 `--extensions-only`，三项探测全部成功才返回 0。启动阶段、主客体回执和失败位置写到本轮目录。只验证协议时可在宿主本地运行 `qemu.mc892_ptp_bridge --mock --port 0`，再将 mock 公布的端口交给另一进程的 `--probe-only`。mock 的回包属于合成回归。

~~~sh
"$py" -B -m unittest -v qemu.test_ptp_peer qemu.test_usbcharge_ptp
git diff --check
~~~

纯 Python 测试覆盖 IPC 与共享槽编解码、对端状态机、串口复用、只读过滤及本地 socket 上的中继联动。44 项通过，0 跳过。
