# MC892 PTP/IP 会话阶段实证（P6-C）

| 验证项 | 状态与边界 |
|---|---|
| A 轮 `a-dispatch`，无诊断对端 | **QEMU_VERIFIED**。在 `DIAG_SHIM` 宿主传输下，原厂会话请求从 CPU3 Linux 到达 CPU2 RTOS。事件 `0x39` 的业务回调计数为 0，宿主在 12 秒窗口内未收到 `InitCommandAck`。 |
| B 轮 `b-handshake-05`，启用诊断对端 | **DIAG_SHIM**。原厂 `ptpip` 配合诊断对端，两次完成命令通道和事件通道初始化，并返回精确的 8 B Pong。两轮摘要的 `mode` 均为 `DIAG_SHIM`，`diagnostic_peer` 分别为 `false` 和 `true`。 |
| P6-C 组装轮 `mc892-p6c-assembled-final` | **DIAG_SHIM**。同一次 QEMU 运行中，Pong、`0x1001` 与 `0x9102 → 0x9104 → 0x9103` 三项宿主探测均返回 0。 |
| 零 shim 原生无线 PTP/IP | **NOT_VERIFIED**。 |
| DC-S1 实机 USB、无线联机和物理串口 | **NOT_RUN**。 |

启动背景与复跑命令见[USBCHARGE 串口与 PTP/IP 联调](re-mc892-usbcharge-ptp-sim.md)。下文 A、B 的行号分别从 `a-dispatch-events.jsonl`、`b-handshake-05-events.jsonl` 第一行起算，结论以事件日志、两轮摘要和 B 轮 `b-handshake-05-probe.stdout` 为据。

## A 轮原厂跨核链路与 12 秒超时

`event_u32` 按日志顺序列前五个 32 位字。首字 `0x39` 是事件号，`+0x04` 是控制字，`+0x10` 是子类型。表按消息流向排列，发送返回的采样可以晚于下游接收。

| 调用点 | 启动回执 `0x39/0x0a` | 会话请求 `0x39/0x0c` |
|---|---|---|
| CPU3 `ptpip` → `psm` | `psm` 的首条相关记录已是控制字 `1` 的启动回执（A31）。 | 宿主在流 1 发出 64 B `InitCommandRequest`。`ptpip` 在 `0x118d8` 记录 Unix FD `4` 发送返回 `488`，事件头为 `[0x39, 0x0, 0x0, 0x0, 0x0c]`（A47–48、A53）。 |
| CPU3 `psm` 分流 | `0x3aee4`（`source_fd=17`）→ `0x3b0c8`（`start_reply`），事件头为 `[0x39, 0x1, 0x0, 0x0, 0x0a]`（A31–32）。 | `0x3aee4`（`source_fd=17`）→ `0x3afe4`（`source_fd=17`，`fdtable_index_15=17`，`nwa_slot=[11, 0, 0]`，转发 FD `11`），此时 `+0x08=0`（A49–50）。 |
| CPU3 `psm` → `nwa` | `psm` 在 `0x2daa8` 向 FD `11` 发送，`0x2daac` 返回 `488`。`nwa` 在 `0x11c7c` 从 FD `13` 收到 488 B，事件头保持原值（A33–34、A36）。 | 同一发送点和 FD，返回 `488`。`nwa` 在 `0x11c7c` 从 FD `13` 收到 488 B。从 `psm` 发送采样起，事件头为 `[0x39, 0x0, 0x1, 0x0, 0x0c]`（A51–52、A54）。 |
| CPU3 `nwa` → ICSM → ICC | `0x11368` 拷贝至下述 ICSM 块。`0x124f8` 在 FD `3` 写 ICC 通知，`dst_channel=0x8001`，`0x124fc` 返回 `20`（A35、A37–38）。 | 同一 ICSM 块、写入点、FD 和目的通道。`0x124fc` 返回 `20`（A55–56、A60）。 |
| CPU2 RTOS：ICC 接收 → ICSM 分发 | `0x6b482a` 收到相同描述符，`0x21abbe` 分发至 `0x0029607d`。事件头保留 `+0x04=1`、子类型 `0x0a`（A39–40）。 | 同一接收点和分发入口，事件头保留 `+0x08=1`、子类型 `0x0c`（A57–58）。 |
| CPU2 RTOS：业务回调查找 | `0x296802` 的 `r0_signed=57`（`0x39`），`callback_count=0`（A41）。 | `0x296802` 的 `r0_signed=57`（`0x39`），`callback_count=0`，本次分发无业务回调可调用（A59）。 |

两次 ICC 写入与 CPU2 接收的 `notification` 均为 `01 00 00 00 00 50 00 80 00 02 00 00 00 00 00 20 00 00 00 00`（A37、A39、A56–57）。其中小端地址为 ICSM `0x80005000`，块长为 `0x200`（512 B），Unix 消息长为 488 B。ICC 写入对应来宾设备 `/dev/icc1`，本轮 JSONL 在写入点记录 FD `3`，未记录设备的 `open` 调用。两次分发的 `callback_ptr` 均为 `7d 60 29 00`，两次回调查找的 `callback_words` 均为 `0a 00 00 00`。`0x0029607d` 是分发入口，业务回调数量由 `callback_count` 给出。

宿主探测配置为 `--timeout 12`，自 `InitCommandRequest` 至关闭流 1 约 11.995 秒，期间无入向 PTP/IP 数据，探测返回 `1`（A44、A47、A61–62）。启动回执 `0x0a` 在该宿主探测前已经过 CPU2 分发（A41→A44）。会话请求 `0x0c` 到达 CPU2 后未观察到原厂 Unix 回执或 `InitCommandAck`。随后流 2、3 的 TCP 连接同时成立，`ptpip_payload_bytes=0`（A63–69）。

## B 轮诊断对端握手与 Pong

诊断对端记录了 `pa=0x80005000`、`bytes=512` 及 `diagnostic_peer_connected=1`（B29–37）。它为原厂 `ptpip` 提供事件回执，本节的握手结果均处于 **DIAG_SHIM** 边界。

| 顺序 | 探测实测记录 |
|---|---|
| 启动与预唤醒 | 对端收到 `0x0a`（`control=1`），注入 `0x09`、`0x00`（均 `control=0`），`ptpip` 分别在 `0x1260c` 收到两条 488 B 事件。对端随后记录 `0x09` 回执。流 1 用于 TCP 预唤醒，`ptpip_payload_bytes=0`，期间 `0x11` 的 `control=0→1` 回执走 Unix FD `5`，随后流 1 由来宾关闭（`errno=104`），并记录 `0x00` 回执（B38–64）。 |
| 命令通道初始化 | 宿主在流 2 发送 `InitCommandRequest`（类型 `1`，64 B）。`ptpip` 经 Unix FD `5` 发送 488 B `0x39/0x0c`（`control=0`），诊断对端回送同子类型（`control=1`），另注入 `0x39/0x02`（`control=0`）。`ptpip` 在 `0x11918` 收到 `0x0c` 回执，在 `0x1260c` 收到 `0x02`，`0x133ac` 记录 `ptpip_status=1`，对端随后收到 `0x02` 回执。宿主收到 64 B `InitCommandAck`（类型 `2`，`connection_id=1`）（B65–84）。 |
| 事件通道初始化 | 宿主在流 3 发送 `InitEventRequest`（类型 `3`，12 B），`ptpip` 到达 `0x16e1c`。宿主收到 8 B `InitEventAck`，字节为 `08 00 00 00 04 00 00 00`（B85–91）。 |
| `0x39/0x13` 同步与 Pong | 流 3 发送 Ping（类型 `13`，8 B）。`ptpip` 在 `0x118d8` 经 Unix FD `5` 发送 488 B `0x39/0x13`（`control=0`），诊断对端回送 `control=1`，`ptpip` 在 `0x11918` 收到 488 B 回执。随后观测到 `receive_ping@0x17b50`、`send_pong@0x18368`，宿主在流 3 收到精确的 8 B Pong `08 00 00 00 0e 00 00 00`。探测返回 `0`（B92–106）。 |

两次握手的 64 B `InitCommandAck` 字节一致（B83、B123）。其前三个小端字依次为长度 `0x40`、类型 `0x02`、连接号 `0x01`。

```text
40 00 00 00 02 00 00 00 01 00 00 00 4d 43 38 39
32 2d 50 54 50 2d 44 49 41 47 21 21 4d 00 43 00
38 00 39 00 32 00 20 00 44 00 49 00 41 00 47 00
5f 00 53 00 48 00 49 00 4d 00 00 00 00 00 01 00
```

`b-handshake-05-probe.stdout` 同时确认 `connection_id=1`、`init_command_ack_bytes=64` 及上述两组 8 B 回包。`b-handshake-05-summary.json` 记录 `pong=true`、`get_device_info=false`、`extensions=false`。

## B 轮历史停点

| 阶段 | 实测与状态 |
|---|---|
| GetDeviceInfo（`0x1001`） | **NOT_VERIFIED**。`device-info` 在新流 4、5 再次取得 `InitCommandAck`、`InitEventAck` 和 Pong（B107–145）。宿主随后在命令流 4 发出类型 `6`、长度 18 B 的 `0x1001`，`transaction=0`。约 12.012 秒后关闭两条流，探测返回 `1`。窗口内无操作响应，来宾操作处理状态待查（B146–150）。 |
| 后续扩展探测 | **NOT_VERIFIED**。流 6 的 TCP 连接已建立，随后发出 64 B `InitCommandRequest`。约 12.000 秒内无 `InitCommandAck`，探测返回 `1`，本轮未发送 `0x9102`–`0x9104`（B151–157）。 |

## P6-C 组装轮操作实证

收据位于 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-p6c-assembled-final/`。以下行号从该目录的 `events.jsonl` 第一行起算。QEMU PID 为 `238612`。运行前哈希（第 1 行 `nand_sha256`）与运行后哈希（`summary.json` 的 `nand_sha256_after`）同为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。

| 探测 | 宿主收据 | 事件行 |
|---|---|---|
| Pong | `probe.stdout` 记录 64 B `InitCommandAck`、8 B `InitEventAck` 和精确的 8 B Pong `08 00 00 00 0e 00 00 00`。 | 62–91，探测返回 0。 |
| GetDeviceInfo | `device-info.stdout` 记录 `0x1001 → 0x2001`，75 B 数据集。 | 120–154，slot 0 写入 87 B，探测返回 0。 |
| 打开扩展会话 | `extensions.stdout` 记录 `0x9102 → 0x2001`，响应参数 `[65537, 0, 0, 0, 0]`。 | 183–206，直接写 slot 1 并发 `Send_Res`。 |
| 读取扩展信息 | 同一文件记录 `0x9104 → 0x2001`，32 B 数据集、44 B USB Data 容器。 | 200–240，slot 0 写入 44 B，数据完成后写 slot 1。 |
| 关闭扩展会话 | 同一文件记录 `0x9103 → 0x2001`。 | 234–263，直接发 `Send_Res`，扩展探测返回 0。 |

共享块登记在第 31 行，基址 `0x80005000`、长度 512 B。组装后的 `Relay` 用 `PEER_EVENT` 双向传输 488 B IPC，`PEER_BUFFER` 从来宾读取 Command 并向来宾送入 Data 和 Response。槽位取自组装实现。

| 槽位 | 共享块偏移 | 容器与流向 |
|---|---|---|
| 0 | 0–255 | USB Data，诊断对端 → `ptpip`。 |
| 1 | 256–383 | USB Response，诊断对端 → `ptpip`。 |
| 2 | 384–511 | 32 B USB Command，`ptpip` → 诊断对端。 |

1. 启动通知 `0x0a` 触发 subtype 9 和 0。原厂 `ptpip` 用 `0x0c` 请求会话，对端确认并发 subtype 2。随后 `0x13` 同步触发 subtype 7（`Recv_Req`），将 slot 2 的 128 B 区域交给 `ptpip`（第 38–90 行）。
2. `ptpip` 回传 slot 2 的 32 B 命令，随后发 `0x0d`。`0x1001` 的对应记录为第 122–126 行。对端核对容器与宿主已准入请求后，将 Data 写入 slot 0 并发 subtype 4（`Send_Data`）。
3. `0x1001` 在第 130 行发 `Send_Data`，第 138 行收 `0x15`，第 141、143 行才写 slot 1 并发 subtype 3（`Send_Res`）。`0x9104` 的对应顺序为第 216、224、227、229 行。实现等 `ptpip_data_send_comp` 的 `status=1` 才推进，此字段由纯 Python 回放断言。收到 `0x0e` 时，仍连接的通道重投 `Recv_Req`，见第 203–206、237–240 行。

组装代码在显式启动原厂 `ptpip` 的子进程中把 FD 0–2 接到 `/dev/null`，使 IPC socket 避开 FD 1，防止标准输出写入 IPC。事件解码忽略 IPC 头 `+0x0c` 的未初始化字，仍校验 488 B 长度、事件号 `0x39` 和控制字 0/1。上述回包的网络路径经过原厂 `ptpip`，会话回执和数据集由诊断对端提供。
