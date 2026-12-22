# MC892 V2.40 只读运行时研究 SDK

SDK 在 Linux 宿主机上回放已采集的 QEMU 快照、整数 LUT、USB PTP 事务和视频表。HUD 输出 JSON 或 ASCII，其余插件输出 JSON。所有插件按 `init → tick/render → deinit` 执行。宿主报告中的 `debugger_memory_writes` 和 `guest_code_injected` 恒为 `false`。

本次真实 QEMU 回放从 294 个 TCB 槽重算出 294 个活体、90 个非休眠、25 个 ThreadX ready 和 3 个当前上核任务。事件 99/100 位图为 `0x1/0x7`，任务 001 的保存栈使用量为 424 B，填充前缀估计为 976 B。原快照缺少 tick 字段，输出为 `UNKNOWN`。视频表中 18 个 400M ALL‑I QID 均有格式记录，四张菜单模板的命中为 0/18，12 条独立编码行已匹配，机身实拍为 `NOT_RUN`。

## 执行

在仓库根目录运行。宿主需要 Python 3.10 或更新版本与 Linux 标准库。

```bash
python -B -m sdk.host.runtime --verify-only
python -B -m sdk.host.runtime --verify-only --firmware /path/to/S1___V24.zip

snapshot_dir=/home/user/github-project/lumix/s1/build/e2e-logs/mc892-t1a-causality-check
python -B -m sdk.host.runtime \
  --snapshot "$snapshot_dir/runtime_state.json" \
  --observer-events "$snapshot_dir/events.jsonl" --format ascii

python -B -m sdk.host.runtime --lut /path/to/grid.vlt
python -B -m sdk.host.runtime --ptp /path/to/usb-containers.bin
python -B -m sdk.host.runtime --video
```

JSON 模式可组合四种输入。调度顺序为 HUD、LUT、PTP、视频。单项输入或回调失败会给该插件的 `stage` 和 `error`，其他插件继续回放。退出码 0 表示所选插件均完成，1 表示至少一项失败，2 表示参数或全局指纹校验失败。ASCII 模式用于单独运行 HUD。

`REGISTRY_PINNED` 表示使用经固定摘要校验的固件与注册表标识。传入原厂 ZIP 或 BIN 时，SDK 读取并哈希 BIN 成员的全部字节，成功后标 `VERIFIED_BYTES`。QEMU 的 NAND 摘要属于观察运行。提供 `events.jsonl` 时，桥接器校验 run header 与快照的运行 ID、NAND 摘要、进程和机型等字段一致，且两个只读标志均为 `false`，报告 `MATCHED_OBSERVER_RUN`。

## C ABI、清单和隔离

- [`mc892_sdk.h`](../sdk/include/mc892_sdk.h) 提供 83 个只读 Thumb 参考入口，其中 36 个 EGL、7 个 VG。VA 是静态链接地址，`thumb_pointer = VA | 1`。原生地址属于分段坐标，C 表字段为整数。已闭合的参数和返回值写入签名，未闭合部分标 `UNKNOWN`。`vgDrawPathDataDMP` 的两个浮点参数按位模式走核心寄存器，后四项走栈。
- [`mc892_plugin_abi.h`](../sdk/include/mc892_plugin_abi.h) 提供快照常量、只读任务记录、事件结构和宿主回调契约。描述符头含 `size, major, minor, caps`，后接 `init, tick, render, deinit`。回调借用快照和渲染汇，调用结束即到达借用边界。描述符 ABI 是 1.0，ILP32/LP64 占 32/48 B。四个原型使用 Python 适配同一生命周期。
- [ABI 表](../sdk/registry/abi_v24.json) 记录原生入口、组件和入口 8 B 的摘要。验证器交叉核对两份既有注册表的目标标识、53 条分区记录、12 个组件、图形表顺序与摘要、RTOS 布局、语言和 LUT 常量，并逐行核对 C 表。两份旧注册表覆盖不了的函数签名或顶层封装地址来自 P4-B 补证。旧 RTOS 表中的文件后端地址与 P4-B 顶层封装坐标各自保留。
- [插件清单](../sdk/host/manifest.json) 固定模块 ID、能力位、源码和注册表摘要。宿主仅装载这四个内置原型。每个原型在独立短时进程内接收冻结的字典和元组，使用管道交回有界 JSON。进程使用 15 秒超时、256 MiB 地址空间上限，单份报告上限 2 MiB。插件接口提供记录与渲染汇，隔离范围是内置回放插件的生命周期和故障。

## 四类回放

### HUD

兼容既有 `runtime_state.json` 根对象及其中的 `snapshots[]`。每个样本从 `threadx.tasks` 校验 ID、TCB 地址、槽索引、签名和记录 ID。输出分别统计活体、非休眠、ThreadX ready 和当前上核。关键任务为 001、059、102、103、226、288、291，并附事件 99/100。

后续快照可在样本内提供 `"tick":{"address":40803928,"status":"read","value":0}` 形式的观测，`address` 取 `0x026E9E58` 的十进制值 `40803928`。连续样本按 32 位模差计算，`0xFFFFFFFE → 3` 的差为 5。缺样、倒序或模差达到半周时，相关差值标 `UNKNOWN`。tick 频率保持 `UNKNOWN`。

保存 SP、当前 SP 与填充高水线分开统计。填充高水线要求观察到有效填充前缀、栈界限成立且估计值覆盖已观测的 SP 用量。坏索引、冲突行与不可靠填充由各自状态反映。001 等待标记还需落在已验证的保存栈窗口内。

### LUT

接受 `LUT_3D_SIZE 9` 或 `LUT_3D_SIZE 17` 的整数 VLT 子集，也接受含 `size` 和 `samples` 的 JSON。逐行是有符号 32 位 RGB 三元组，坐标顺序为 x 最快、z 最慢。17³ 输入只保留 x、y、z 全偶的位置，得到 729 点。每通道取 `min(value, 4032)`。9³ 输入直接保留 729 点。

17³ 的误差基准为同样执行上限裁剪的 4,913 点全表。宿主把 9³ 用三线性插值还原到相同坐标，逐通道计算最大绝对误差和 RMSE。比较使用宿主插值，机内插值、位打包与成像结果保持 `UNKNOWN`。

| 合成样板 | RGB 最大绝对误差 | RGB RMSE |
| --- | --- | --- |
| 恒等，三轴各乘 252 | 0 / 0 / 0 | 0 / 0 / 0 |
| 非线性，x²、2y²、3z² | 1 / 2 / 3 | 0.686 / 1.372 / 2.058 |
| 4,184 个含奇坐标点突变 | 4032 / 1000 / 500 | 3720.857 / 922.832 / 461.416 |

### PTP

输入是按录制顺序拼接的完整 USB PTP 容器。每个事务依次包含 command、可选 data、response。解码器校验 12 B 头、长度、容器类型、操作码、参数槽、事务号和各数据集边界。解析 `1001`、`1014/1015`、`9102..9104` 与 `9801/9802/9803/9805`。类型不明的独立属性值保留长度和有限的十六进制前缀。会话码仅呈现已有记录。

[postboot5 静态证据](../sdk/registry/ptp_v24.json) 给出七个已通告扩展码的 case 和处理函数。`9804` 的比较值是 `0x100`，落入 `postboot5+0x76D9A` 的默认分支，回包码为 `0x2005`。回放器只接受已记录的无数据默认拒绝事务并标 `REJECTED_WRITE_OPCODE`。带数据阶段的 `9804`、其他写操作码和未允许的操作码均拒绝。实机 PTP 保留 `NOT_RUN`。

### 视频

[视频表读出](../sdk/registry/video_v24.json) 绑定原厂 `program`、`postboot1`、`postboot3` 和 `rootfs1` 摘要，保留与 400M ALL‑I 及 HDMI RAW 相关的原始偏移、格式槽、编码选择号、编码行、菜单模板和显示资源。插件逐项连接 QID、格式与编码行，重算四张菜单模板成员资格，并独立统计遥控菜单中 400M 画质值为 0/56。

HDMI RAW 汇总把 5888×3312、4128×2176、3536×2656 的 12 条标称帧率标签与宽高数值表匹配。诊断字段为 `+0x24` 和 `+0x28`。从 QID 到线上的像素与打包方式保持 `UNKNOWN`，机身菜单、内录实拍和 HDMI 录机协商保持 `NOT_RUN`。

## 回归

```bash
/home/user/github-project/lumix/s1/.venv/bin/python -B -m unittest discover -s sdk/tests -v
```

测试覆盖 C11 宿主 GCC 和 ARM Thumb 语法、注册表与清单指纹失配、有界生命周期和只读来源校验，以及四类插件的离线夹具。指定的真实 QEMU 文件存在时，测试额外确认其 TCB、事件与等待记录及快照文件 SHA‑256 前后一致。离线环境可用系统 Python 执行同一命令，测试会走独立合成夹具。
