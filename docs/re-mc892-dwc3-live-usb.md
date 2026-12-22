# MC892 虚拟 USB 主机与零售枚举

`-M mc892` 已能经 QMP 完成 DWC3 主机连接、复位、控制传输和批量传输。零售 V2.40 冷启动 S1–S4、RTOS 识别 USB 插线和 `usbd` 等待 ICC2 均有 `QEMU_VERIFIED` 收据。补入诊断 ICC2 帧后，原厂 Linux 3.18.18 的 `dwc3.ko` 注册 UDC，原厂 `usbd` 通过 `/tmp/ptp` 在 HS 和 SS 均枚举为 `04da:2382`。正确投递 ICC2 命令 6 后，HS 和 SS 的 16 B `OpenSession` 请求均完成 bulk OUT，证据为 `DIAG_SHIM`。原生枚举与 PTP 应答等待原厂模式放行。

## 插线输入与 RTOS 模式门控

`QEMU_VERIFIED` 使用板模的 `host-link` 即可在 UDC 尚未运行时驱动 `0x7C30AC9C.bit18`。HS 与 SS 在此处使用同一检测位，`disconnect` 清位，USB 总线复位保持插线状态。读回保留同一字的其他位，也支持读取包含该位的字节和半字。原厂 `0x2E2C04` 读取寄存器，连续两次高样本由 `0x2E2C60…2E2C88` 设置 `[0x026D1835].bit1`。板模将此位与虚拟线缆关联，实机电气测量为 `NOT_RUN`。

| 原厂路径 | `DISASM_VERIFIED` 的条件 |
| --- | --- |
| ARM `0x2EA3FC` 查询 USBCHARGE `0x01` | 插线位有效后向 PL011 ch2 发送 4 B 查询。`0x2E9DCE` 接收 `01` 和两字节数据，将数据按大端写入 `0x026D9EDC`。虚拟 USBCHARGE 可通过 `--link-status 0007` 显式复现该分支，默认回复 `01 00 00`。 |
| STM32 `0x080072F8` 构造 `0x01` 的两字节数据 | 第二个数据字节 bit0/1 来自 `0x50000C00` 的 13/14 号输入，bit2 来自 `0x20003DBA`。`00 07` 是测试使用的输入组合，与实机 USB-C 电气状态的对应为 `UNKNOWN`。 |
| ARM `0x2EA432…2EA440` 更新按键任务采样 | 第二个数据字节低 3 位为 7 时清 `[0x026D1835].bit0`。`0x2E2CF0` 将该位放入采样记录 `+0x0F`，`0x2E1C80…2E1C88` 取反并写入 Q274 `+0x30[9:8]`。CPU2 在 `0x402626` 比对新旧状态，状态 0→1 进入 `0x402628`。 |
| CPU2 `0x4026DA → 0x3FE63C → 0x4BBAD2` | 此门要求 `[0x026D222C]=0xFF` 且 `[0x026D2228]` 为 0 或 1。观察到 `FF/2`，`0x3FE644` 的 `r0=1` 跳到返回 0 的分支，`0x4026DE` 的 `r0=0`。后续 `0x523C20 → 0x00FFAD5C → 0x01C4D87C` 的 `USB_Connect_Ex` 未命中。 |

模式 1017 的正常提交路径在 `0x4BC8BC` 清零 `[0x026D2228]`，随后 `0x4BC8CA` 写入模式 1108。USB 检测已进入这一启动流程的守卫，模式 944 和模式 1017 的当前运行都仍停在守卫处。 [模式 1017 提交路径](re-mc892-mode-and-apu-dispatch.md#模式-1017)

三轮使用同一零售 NAND、QEMU SHA-256 `a0dca47c186aea081aea190507c0df6144525243f95a48f5960af39772cb566e` 和相同串口 `01 00 07` 配置。22 秒分别提交 HS、SS 和空操作，50 秒采样末态。调试器读取 RAM 和寄存器并设外部断点，qtest 只读线缆位。NAND 前后 SHA-256 均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。

| 轮次 | 插线位 | `0x01` 查询 | `[0x026D1835]` 与 Q274 | 末态 |
| --- | --- | ---: | --- | --- |
| `model-detached` | 0 | 0 | `0x01`，Q274 状态 0 | 模式 944，DWC3 停止 |
| `model-hs` | 1 | 28 | `0x02`，Q274 新值 1、旧值 0 | 模式 944，DWC3 停止 |
| `model-ss` | 1 | 28 | `0x02`，Q274 新值 1、旧值 0 | 模式 944，DWC3 停止 |

三轮均进入 CPU3 `usbd 0x197C4` 的 ICC2 读，`LR=0x19850`、`r0=3`。采样 ICC 通道掩码为 CPU2 `0x02`、CPU3 `0x06`，DWC3 事件环地址与记录数均为零。单独的 `model-hs-gated` 用相同二进制捕获了 USB 调用链内的 `0x3FE644` 与 `0x4026DE`。之前的模式 1017 对照用自动 VD 构建和 qtest 寄存器写入，仅列为诊断硬件输入。相同 `01 00 07` 仍抵达 `0x4026DE`，返回 0。收据位于 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-stock-usb/`。

DWC3 和 USBCHARGE 回归共 55/55 通过。板级用例验证 HS/SS 插拔、UDC 启动前的检测位、窄读、其他位和整机复位。串口单测验证 `0x01` 的分片和合并请求，以及 `0x15` 读回。原生 UDC 注册、HS/SS 枚举和 USB PTP 会话仍待运行。

## 零垫片观测

- `boot-final/summary.json` 的运行 ID 为 `1051e334-fe50-43e4-aec4-6207155a1847`。17.773 秒收齐 S1 资源读取、S2 CPU3 邮箱和 SGI2、S3 两份根文件系统、S4 双向 ICC1/ICSM。`/mnt/rfs2` 挂载返回 0。
- `natural-final/events.jsonl` 用同一二进制启动，HS 主机在 0.062 秒附接。CPU3 在 16.631 秒执行 `usbdevstart`，16.776 秒执行 `./usbd`，16.914 秒由 `0x1994c` 读到 ICC2 打开返回值 3，16.949 秒进入 `0x197c4`，句柄 3、读上限 128 B、调用返回地址 `0x19850`。此轮在末态采样前中断，末条记录为 34.833 秒的 `getty`。保留了观测窗内的原始记录。
- 完整对照轮 `natural-02` 在 17.007 秒进入同一读入口，55.010 秒结束观测。两个观测窗均无匹配的 ICC2 读返回、命令 4 分派、`dwc3` 模块初始化或 `usb_add_gadget_udc` 命中，GIC 日志均无 INTID 151。`natural-02/state.json` 中 `attached=true`、`running=false`、`connected=false`、事件环地址和事件数均为 0。零垫片 UDC 注册、枚举和 PTP 会话为 `NOT_RUN`。
- `natural-02` 的 ICC 通道掩码为 CPU2 `0x2`、CPU3 `0x6`。CPU3 已打开 ICC2，CPU2 采样时只置 ICC1 位。RTOS `0x028efc98` 为模式 944，`0x026d21fc` 两个低位字节依次为 `00 0f`。上游 USB 连接事件来源和电池、模式 1017 的因果关系为 `UNKNOWN`。 [ICC2 和模式契约](re-mc892-linux-ipc-usb.md#icc2-的-120-b-帧与-usbd-分支) · [模式门控](re-mc892-mode-and-apu-dispatch.md)

## 原厂驱动、IRQ 与枚举

诊断轮继续使用同一份零售 NAND 和原厂模块，从原厂 `usbd` 的读包装 `0x197c4` 注入 120 B ICC2 帧，依次执行初始化 `0`、USB 标识 `2`、语言与字符串 `3`、模式选择 `4`。入口仍走原厂 `0x1a180` 分派；写回得到诊断确认。模式 3 和 20,000 次配置轮询上限来自原厂代码观察，`MC892-DIAG` 是诊断序列号。真实 ELF 文本与 DTB 均来自 NAND，诊断运行在客体用户态 RAM 和寄存器补回缺失的 ICC2 交互。帧字节、写入地址和恢复 PC 见各轮 `events.jsonl`。 [DWC3 与 FunctionFS 契约](re-mc892-linux-lpae-dwc3.md)

`diag-ss-01` 记录下列实测地址和返回值，整轮标为 `DIAG_SHIM`。

| 时间（秒） | 观测 |
| --- | --- |
| 18.038 / 18.178 | CPU3 初始化 `dwc3` 和 `dwc3_pvc03v`，前者 `.text=0xbf01c000`。 |
| 18.192 | 子驱动到达 `.text+0x6f0`，设备资源为 `0x7c200000–0x7c270000`。 |
| 18.319 / 18.326 | `.text+0x41bc` 调用 `usb_add_gadget_udc@0xc01e95f0`，`.text+0x41c0` 返回 0。 |
| 19.463 | `usbd 0x1ce60` 将 `/tmp/ptp` 与原厂描述符交给 FunctionFS 初始化。 |
| 19.640 / 19.656 | 绑定时 `.text+0x3c98` 调用 `request_threaded_irq`，IRQ 参数 `0x97`（151），`.text+0x3c9c` 返回 0。 |

修复前 `diag-02/gic.log` 首次拉高 INTID 151 时目标为 `0x1`，CPU3 确认次数为 0，事件环积压 20 B。修复在 DWC3 首次写入非零事件环大小时只将 SPI 151 交给 CPU3，并设为电平触发。此时早于 gadget bind 的 IRQ 申请，后续亲和性仍由客体控制。`diag-ss-01/gic.log` 中 CPU3 确认了 60 次 INTID 151，记录了 60 次撤销电平。60 次闭环后另有一条尾部拉高，出现在暂停采样后的主机断开。采样时 `pending-event-bytes=0`、`irq=false`，命令、DMA、丢事件错误均为 0。独立 qtest 在 `0x1f0000000` 以上验证小端事件环、TRB 和载荷 DMA，并检查改写 SPI 151 触发位时保留邻接 SPI 位。

| `DIAG_SHIM` 轮次 | 在线枚举结果 | PTP 停点 |
| --- | --- | --- |
| `diag-04` | HS，43 笔控制阶段，地址 1、配置 1，`GET_CONFIGURATION` 返回 `01`。EP0 64 B，配置描述符 39 B，bulk `01/81` 各 512 B。 | `OpenSession` 16 B OUT 超时，EP2 `active=false`、`trb-address=0`。 |
| `diag-ss-01` | SS，43 笔控制阶段，地址 1、配置 1，`GET_CONFIGURATION` 返回 `01`。EP0 512 B，配置描述符 57 B，包含 3 个 SuperSpeed companion 描述符，bulk `01/81` 各 1024 B。 | 同一 16 B OUT 保持 `pending`，实际长度 0，6 秒超时。 |
| `diag-peer-01` | HS。`usbd 0x1b3c0` 进入读到 `configured` 的分支。 | 诊断 ICC2 命令 7 进入 `0x1ce8c`，`0x1ced0` 的包长查询返回 0。命令 7 应答为 `-1`、0 B，OUT 超时。 |
| `diag-peer-02` | HS。同样命中 `usbd 0x1b3c0`。 | 诊断将两个 512 B 值写入 `0x2eba0`，`0x1ced0` 返回 `0x200`。OUT 仍超时，EP2 保持已启用、未激活、TRB 地址为 0，窗口内无命令 7 完成应答。 |

命令方向复核为 `DISASM_VERIFIED`。两轮记录中的 `usbd-ptp-out-read` 标签对应的地址 `0x1CE8C` 实际是设备的 bulk IN 写入。模式 3 的 `0x1DC40` 槽把 ICC2 命令 7 路由至 `0x1CE8C → 0x1B66C → 0x19534`，`ioctl 0x4008678D` 由原厂 `usb_f_fs.ko .text+0x2C94` 调用 `ffs_epfile_write`。主机 bulk OUT 需 ICC2 命令 6，其 `0x1DC44` 槽路由至 `0x1CF28 → 0x19574`，`ioctl 0x4008678C` 由模块 `.text+0x2C50` 调用 `ffs_epfile_read`。历史两轮未投递这次 OUT 接收请求，EP2 未获得 TRB 符合诊断请求方向。

补跑 `diag-ss-cmd6` 和 `diag-hs-dma`，辅助程序在 `usbd` 原入口投递诊断 ICC2 `0/2/3/4/6` 帧，并在等待枚举期间临时调用客体 `usleep`。诊断写入只用于用户态 RAM 和寄存器，NAND 前后散列相同。原厂 FunctionFS 打开后的文件描述符为 `0x11`。SS 在 22.191 s，HS 在 22.228 s，物理 EP2 均以 `status=ok, actual=16` 接收 `10000000010002100000000001000000`。两轮 `ioctl 0x4008678C` 均返回 16，命令 6 给出类别 1、状态 0 的诊断回写。HS 另在 `0x82EC9000` 读取原厂 TRB，载荷地址 `0x82EC7000` 的 16 B 与主机发送值逐字节一致。

配套的 `diag-ss-dma` 复测在 23.430 s 完成 16 B OUT，`0x82EBE000` 的 TRB 指向 `0x82C2F400`。暂停在 `usbd 0x1CF64` 时，DMA 缓冲和诊断传给命令 6 的物理缓冲 `0x2FF00` 都含原始 16 B，用户虚拟地址 `0x2FF00` 仍为零。原厂 `usb_f_fs.ko .text+0x2358…0x2390` 在标志 `0x40` 有效时映射传入的物理地址，并从 `.text+0x2714…0x271C` 复制完成后的载荷。此次测量覆盖 OpenSession 请求从主机进入原厂 USB 栈并交付物理缓冲。原厂 RTOS 的 PTP 应答未运行。收据附于同一 `mc892-stock-usb/` 目录。

HS/SS 在线配置均含 `06/01/01` 的 Still Imaging 接口和 `82` interrupt IN（64 B）。语言为 `0x0409`，字符串为 `Panasonic`、`DC-S1`、`MC892-DIAG`。`OpenSession` 请求为 `10000000010002100000000001000000`，事务号 0、会话号 1。四轮都没有 PTP 应答容器。`GetDeviceInfo (0x1001)`、`CloseSession (0x1003)`、原生模式 4 和真机 USB 均为 `NOT_RUN`。Python 测试中三个标准 PTP 操作及分片、合并容器的处理为 `SIMULATED`。

## 主机接口和复跑

通过 QEMU 的本地 Unix QMP socket 使用 `/machine/mc892-dwc3`。

| QOM 属性 | 行为 |
| --- | --- |
| `host-link` | 写入 `connect-hs`、`connect-ss`、`reset` 或 `disconnect`。若 gadget 未启动，附接会等待 `RUN_STOP`。 |
| `host-ep0` 至 `host-ep15` | 写入 `{"token":"setup","data":"8006000100000800"}`、`{"token":"out","data":"…"}` 或 `{"token":"in","length":18}`。物理 EP 为 `2 × 端点号 + 方向`。每 EP 一个槽，单次上限 64 KiB。 |
| 同一 `host-epN` | 读取 `status`、`actual`、`data`。IN 的载荷用十六进制编码。`pending` 可重复轮询，取回终态会释放槽。 |
| `state` | 读取连接、速度、IRQ、事件环和各端点配置、资源、TRB 地址、主机槽。读取动作保留队列。 |

```sh
PY=/home/user/github-project/lumix/s1/.venv/bin/python
QEMU=/tmp/mc892-p7b-qemu/obj/qemu-system-arm
NAND=/home/user/github-project/lumix/s1/build/e2e-logs/nand.img

"$PY" -B qemu/observe_mc892_boot.py --qemu "$QEMU" --nand "$NAND" \
  --out /tmp/mc892-p7b-run/boot-replay --seconds 55 --collect-runtime-state

"$PY" -B qemu/mc892_usb_host.py --qmp /path/to/qmp.sock state
"$PY" -B qemu/mc892_usb_host.py --qmp /path/to/qmp.sock --speed ss \
  --trace /tmp/mc892-p7b-run/usb-replay.jsonl enumerate
```

枚举执行设备、配置和字符串描述符读取、`SET_ADDRESS`、`SET_CONFIGURATION`、`GET_CONFIGURATION`，校验 PID `2382`、`2374` 或 `2370` 对应的接口与端点。使用 `--enumerate-only` 可只枚举。PTP 先发 `OpenSession`，收到成功应答后再读 `GetDeviceInfo` 并发 `CloseSession`。出错时保留现场，可查询 `state` 后断开。 [主机实现](../qemu/mc892_usb_host.py) · [板级 qtest 和 Python 单测](../qemu/test_dwc3_device.py)

QEMU 8.2.2 从 `mc892-phase6-final/source` 另拷源码并在新 `obj` 目录配置。最终二进制 SHA-256 为 `b8ed4f70e80ddb23898ab3dba5d613413d17089060f9783f5131620fe2bccfc0`。完整运行的 NAND 前后 SHA-256 均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。原厂 `dwc3.ko` SHA-256 为 `7ce10db512cba3b2b6c0888672ba7f937890e7f986fd72ca230a143b5506457d`，`usbd` 为 `709c13c95ab60aa01188c0487712d1f97259da20916d133914572cd6d4f6ae52`。

构建保留于 `/tmp/mc892-p7b-qemu`，原始收据保留于 `/tmp/mc892-p7b-run`。各枚举轮的 `host.json` 和 `usb-traffic.jsonl` 保存描述符、控制传输、PTP 超时和端点末态，`gic.log` 保存中断记录。`diag-peer-*` 暂停在用户态后取 printk 的地址翻译失败，相关错误保存在 `events.jsonl`。

指定的三套单测共 45 项，44 项通过、0 项跳过。DWC3 套件 24/24 通过，含 standalone 和 QEMU 对象的 `-Wall -Wextra -Werror` 编译检查。唯一失败 `test_re_index.StockTests.test_real_firmware_cli_and_no_key_leak` 比较当前重建目录和冻结目录。重建产物 478,277 B、120 个地址窗，逐字节差异只有 `input_sha256` 中 `mc892_dwc3.c` 和 `mc892_dwc3.h` 的两个散列。对照和产物见 `catalog-diff.json`、`rebuilt-mmio-catalog.json`，冻结注册表的更新需由协调方执行。`hygiene`、`links`、`git diff --check` 通过，临时固件提取件已清理，记录见 `cleanup.json`。
