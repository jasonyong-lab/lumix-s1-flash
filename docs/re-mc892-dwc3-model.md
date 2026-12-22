# MC892 DWC3 USB 外设模型

P6W2-B 实现了外设寄存器、DMA 事件环、端点命令箱和虚拟主机收发队列。P6W2-Z 已接入 `-M mc892`，板级 MMIO、复位和 QOM 状态经 qtest 获得 `QEMU_VERIFIED`。后续已在 `DIAG_SHIM` 下由原厂 Linux 驱动和 `usbd` 完成 HS/SS 枚举。零 shim UDC 注册、枚举和会话仍为 `NOT_RUN`。 [枚举和 OUT 数据](re-mc892-dwc3-live-usb.md)零售驱动契约为 `DISASM_VERIFIED`，宿主编译及回放为 `OFFLINE_VERIFIED`，模型选定的能力值、主机时序和测试负载为 `SIMULATED`。 [P6-F 反汇编与 DTB 契约](re-mc892-linux-lpae-dwc3.md#dwc3-原生外设模型)

## MMIO 与中断

寄存器偏移相对 `0x7c200000`。模型映射半开区间 `[0x7c200000, 0x7c270000)`，零售子驱动从 `+0xc100` 映射至窗口末端。接口接受对齐的 32 位小端访问。保留的对齐位置读零，写入无效果。INTID 151 对应 GIC 外部 GPIO 119，高电平有效。`DISASM_VERIFIED` 确认地址、IRQ 和表中的驱动字段。

| 偏移 | 寄存器 | 模型行为 |
|---|---|---|
| `0xc100` | `GSBUSCFG0` | 读写锁存，probe 将低字节设为 `2`。 |
| `0xc110` | `GCTL` | `PRTCAPDIR[13:12]` 初值为 `2`，bit 11 上升沿清理设备状态，复位位由驱动清除。 |
| `0xc120` | `GSNPSID` | 只读 `0x5533250a`。 |
| `0xc140…0xc15c`、`0xc600` | `GHWPARAMS0…8` | 只读能力值，详见下表。 |
| `0xc200`、`0xc2c0` | `GUSB2PHYCFG0`、`GUSB3PIPECTL0` | 锁存配置和 bit 31 PHY 复位读回。驱动负责置位、等待和清除。 |
| `0xc400/04/08/0c` | `GEVNTADRLO/HI/SIZ/COUNT` | 64 位 DMA 基址、对齐的环字节数、bit 31 IRQ 屏蔽、待处理字节数。架构步长 `0x10`，宣告并实现环 0。 |
| `0xc700` | `DCFG` | 锁存 `[2:0]` 速度上限和 `[9:3]` 设备地址等字段。总线复位清除地址。 |
| `0xc704` | `DCTL` | bit 30 `CSFTRST` 同步自清，清空设备寄存器、端点配置和事件环。bit 31 `RUN_STOP` 同步驱动启停。 |
| `0xc708` | `DEVTEN` | 按设备事件编号使能，零售 gadget 启动值 `0x1e1f`。 |
| `0xc70c` | `DSTS` | 只读。bit 22 `DEVCTRLHLT` 随 `RUN_STOP` 清零或置位，`[2:0]` 为协商后的速度。离线时速度字段返回 `0`。 |
| `0xc720` | `DALEPENA` | 物理端点使能位图，实现低 16 位。关端点会撤销其挂起请求。 |
| `0xc800/04/08/0c + 0x10×ep` | `DEPCMDPAR2/PAR1/PAR0/DEPCMD` | 参数回读和命令门铃。16 个端点支持传输，槽 16–31 的激活命令报告错误。 |

## 能力常量

零售反汇编确认 `GSNPSID` 高半字及驱动读取的字段。以下复位读数为 `SIMULATED`。修订选用 upstream v3.18 可识别的 2.50a。`GHWPARAMS0` 的地址和总线宽度字段沿用 QEMU 8.2.2 `hw/usb/hcd-dwc3.c` 的全局寄存器布局，低位选择 peripheral。事件环和端点数量由本模块实现确定。[Linux v3.18 DWC3 定义](https://github.com/torvalds/linux/blob/v3.18/drivers/usb/dwc3/core.h) · [QEMU 8.2.2 DWC3 全局寄存器](https://gitlab.com/qemu-project/qemu/-/blob/v8.2.2/hw/usb/hcd-dwc3.c)

| 能力项 | 值 | 依据 |
|---|---|---|
| `GSNPSID` | `0x5533250a` | `0x5533` DesignWare 签名，2.50a 模拟修订。 |
| `GHWPARAMS0` | `0x40204048` | peripheral，64 位地址，64 位主总线数据宽度，32 位从总线数据宽度。 |
| `GHWPARAMS1` | `0x00008000` | `[20:15]=1`，一个事件环，电源优化字段为 0。 |
| `GHWPARAMS2` | `0x00000000` | 保留能力读取。 |
| `GHWPARAMS3` | `0x00210015` | `[17:12]=16`、`[22:18]=8`，即 8 IN／8 OUT，含 EP0 的两个方向。低位宣告 SS Gen1、USB2 UTMI 和 FS 接口。 |
| `GHWPARAMS4…8` | 均为 `0x00000000` | 可选休眠、暂存缓冲区和扩展能力取零。 |

## 连接、复位与事件环

- `mc892_dwc3_host_connect` 接入虚拟线缆。`RUN_STOP` 已置位时立即开始连接，停机时在下一次启动完成连接。连接和 `mc892_dwc3_host_reset` 取主机速度与 `DCFG` 上限的较低者，依次发送 Reset 和 ConnectDone。速率码 HS=0、FS=1（兼容 3）、LS=2、SS=4。`mc892_dwc3_host_disconnect` 或在线时停止控制器产生 Disconnect。挂起传输随断链或复位取消，已预挂的 EP0 OUT SETUP 可跨总线复位保留。
- `CSFTRST` 与 `GCTL.CORESOFTRESET` 清理设备和事件状态，保留全局配置及虚拟线缆状态。软件重新写入环和 `RUN_STOP` 后重新连接。设备软复位保留可领取的主机请求结果和统计。整机复位清理线缆、主机队列和统计。PHY 位、驱动的两轮等待及真实链路状态变化属于不同层次，这里的 PHY 复位过程仅回放寄存器状态。
- 事件以 LE32 写入 DMA，写回之后才增加 `GEVNTCOUNT` 并更新中断。零售的 256 B 环每 64 个事件回绕一次，与驱动 u8 游标一致。写 `COUNT` 按 `value & 0xfffc` 扣除，超额确认时归零。仅切换 `SIZ[31]` 时保留游标和待处理内容，解除掩蔽后未消费内容立即拉高 IRQ。更改基址或容量从头建立新环。
- 环满、环边界或 DMA 失败时保留未消费事件并记录丢弃。设备事件编码为 `1 | (type << 8)`，类型 `0/1/2` 分别对应 Disconnect、Reset、ConnectDone。端点事件的物理 EP、类型、状态和参数占 `[5:1]/[9:6]/[15:12]/[31:16]`。三类传输事件受 `SETEPCONFIG.PAR1[10:8]` 分别控制。

## 命令和 TRB

门铃写 `CMDACT=0x400` 执行，完成时同步清零。失败置 bit 15，保留参数寄存器读回。命令和事件编码按 P6-F 和上游同版驱动解释。参数语义未被零售路径使用的部分保留为读写邮箱，例如 `PAR2` 的上下文状态。[Linux v3.18 gadget 命令路径](https://github.com/torvalds/linux/blob/v3.18/drivers/usb/dwc3/gadget.c)

| 命令 | 实现 |
|---|---|
| `STARTCFG(9)` | 从物理 EP0 发出，参数 0 初始化所有端点，参数 2 保留 EP0 配置并重配其余端点。 |
| `SETEPCONFIG(1)` | 解析 `PAR0` 类型和最大包长及 `PAR1` 环号、物理端点和事件使能，接受 control、bulk 和 interrupt。 |
| `SETTRANSFRESOURCE(2)` | 按零售 `PAR0` 为已配置端点分配一个资源。 |
| `SETSTALL(4)`、`CLEARSTALL(5)` | 控制主机 STALL。EP0 共享 stall 状态，下一次成功 SETUP 恢复控制传输。 |
| `STARTTRANSFER(6)` | `PAR0/PAR1` 为 TRB 地址高／低字。校验配置、使能、边界、类型与 HWO，返回非零 `[22:16]` 资源索引。 |
| `UPDATETRANSFER(7)` | 校验正在使用的资源索引，在当前 TRB 游标继续，返回原资源索引。 |
| `ENDTRANSFER(8)` | 校验索引并撤销传输。普通与 force remove 均同步完成，guest 回收未完成的 HWO。CMDIOC 可产生类型 7 的命令完成事件，参数带命令号和索引。 |

TRB 为 16 B LE，顺序为 `buf_lo/buf_hi/size_status/control`。遍历连续 TRB 时，按零售池上限在一次主机传输中最多检查 32 项。先检查整段描述符和 DMA 缓冲，再复制数据、写回 24 位剩余长度、清除已处理 TRB 的 HWO，最后发事件。`CHN` 允许一笔请求跨相邻 TRB，`LST` 结束资源。尚未结束的资源前移游标，IOC 可报告 XferInProgress。短传输更新剩余字节，ISP 可为短的链中 TRB 报告 XferComplete。超长 OUT 请求保留已挂 TRB，主机可用更短的请求重试。QEMU 侧 DMA 后端只接受可直接访问的普通 RAM，对写操作额外检查写权限。

EP0 SETUP 使用物理 EP0 OUT、8 B 和 `TRBCTL=2`。模型读取 `bmRequestType` 方向和 `wLength`。无数据请求走 IN `STATUS2`（3），有数据请求按方向走 `DATA`（5），再在反方向走 `STATUS3`（4）。主机先投递对应零长度状态 token，XferNotReady 通知 guest 挂状态 TRB，然后以 XferComplete 完成。状态结束后 guest 重新挂 SETUP。IN 数据阶段支持显式 ZLP，OUT 支持带剩余计数的 bounce 缓冲。描述符和配置由 guest 提供，设备地址按 guest 写入的 `DCFG` 回读。[Linux v3.18 EP0 处理](https://github.com/torvalds/linux/blob/v3.18/drivers/usb/dwc3/ep0.c)

## 使用与验证

`MC892_STANDALONE` 版本用 `mc892_dwc3_new` 注入 DMA 和 IRQ 回调。`mc892_board.c` 调用 `mc892_dwc3_init` 挂到板的 sysmem 与 GIC，`build_qemu_mc892.sh` 安装并编译模块。`mc892_dwc3_get_core` 提供同一 API。`/machine/mc892-dwc3` 的只读 `state` 返回签名、能力、运行和连接态、速度、IRQ、事件环状态及错误和收发计数。 [板模](../qemu/mc892_board.c) · [构建脚本](../qemu/build_qemu_mc892.sh)

`mc892_dwc3_host_queue` 每个物理端点可排一笔尚未领取结果的传输，物理端点号为 `2×USB 端点号+方向`。SETUP 和 OUT 复制输入字节，IN 提供接收上限。guest 尚未提交 TRB 时队列可等待，guest 执行 START 或 UPDATE 后继续。`mc892_dwc3_host_take` 返回完成状态、字节数和 IN 内容，接收缓冲过小时保留结果。`SET_CONFIGURATION` 完成后可投递 PTP 模式的 EP `0x02` OUT、`0x81` IN 和 `0x83` interrupt IN，分别对应物理 EP 4、3 和 7。

`OFFLINE_VERIFIED` 覆盖 probe 的签名／能力解码、core／PHY reset、事件环配置、端点初始化、启停、速度读回及 IRQ 确认。合成 DRAM 放在 `0x1f0000000`，同时校验事件环、TRB、数据缓冲的高地址字。测试覆盖事件跨 256 B 回绕、满环和 DMA 越界、EP0 GET_DESCRIPTOR／SET_ADDRESS／SET_CONFIGURATION、控制 OUT 和 ZLP、链式 TRB、STALL、ENDTRANSFER、非法命令、未对齐访问。PTP 验证使用 `SIMULATED` 的 GetDeviceInfo，确认 12 B 命令头、DeviceInfo 数据容器与 `0x2001` 响应逐字节通过 DMA；另有 interrupt IN 收发测试。

```sh
export MC892_QEMU_BUILD=/path/to/unified-build
export MC892_BOARD_QEMU="$MC892_QEMU_BUILD/obj/qemu-system-arm"
/home/user/github-project/lumix/s1/.venv/bin/python -B -m unittest -v qemu.test_dwc3_device test_re_linux_hw_contract
```

测试把 `mc892_dwc3.so` 和 `mc892_dwc3.o` 写入临时目录。QEMU 编译复用 `/home/user/github-project/lumix/s1/build/mc892-clean-final` 的 QEMU 8.2.2 头文件和 `mc892_board.c` 的编译数据库参数，可通过 `MC892_QEMU_BUILD` 指定等效构建目录。两种编译均启用 `-Werror`，外部构建目录作为只读输入。

3 项整机 qtest 确认 `0x7C20C120` 的 `GSNPSID`、`GCTL`／`DCTL`／事件环地址与大小读回、设备软复位、整机复位和 QOM `state`，全套 DWC3 共 18 项通过、0 项跳过。`NOT_RUN` 包括零售 `usb_add_gadget_udc`、ICC2／ConfigFS 绑定、Linux GIC IAR／EOIR、主机枚举和实机 PTP。当前模型覆盖单事件环、单资源端点和顺序提交的控制阶段。PHY 电气与定时、xHCI／OTG、USB streams、等时和 Link TRB、迁移状态、传输途中 SETUP 抢占均在模型范围外。 [DWC3 测试](../qemu/test_dwc3_device.py)
