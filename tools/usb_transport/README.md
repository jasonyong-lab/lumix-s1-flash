# LUMIX S1 USB PTP 宿主机工具

使用 Python 3.11+。Linux 和 macOS 的 USB 模式通过 PyUSB 1.3.1+ 加载系统的
libusb 1.0。macOS 可用 Homebrew 安装 libusb，Linux 需要当前用户有目标 USB
设备节点的访问权限。目标设备需实现本项目的 LUT 扩展。 [PyUSB 安装说明](https://github.com/pyusb/pyusb) [PyUSB 发布说明](https://github.com/pyusb/pyusb/releases)

从仓库根目录执行

```sh
python -m pip install 'pyusb>=1.3.1'
python -m tools.usb_transport.lut_live_cli --mock status
python -m tools.usb_transport.lut_live_cli --vid 0x04da --pid 0x2374 status
python -m tools.usb_transport.lut_live_cli push table.binlut --profile-mask 0x01 --strength-permille 750
python -m tools.usb_transport.lut_live_cli bypass --profile-mask 0x01
python -m tools.usb_transport.lut_live_cli diag-dump 0x1000 0x2000 -o diag.bin
python -m tools.usb_transport.lut_live_cli benchmark table.binlut --iterations 20
```

USB 默认 VID/PID 为 `04da:2374`。会话操作默认采用 ISO 15740 的
`0x1002/0x1003`（OpenSession/CloseSession）；仅为兼容按早期草稿构建的
设备，才用全局选项 `--legacy-session-opcodes` 切换回错误的
`0x1001/0x1002`（0x1001 是 GetDeviceInfo）。USB 后端选择 `06/01/01` 接口的
Bulk-IN、Bulk-OUT 和 Interrupt-IN 端点，并按 USB Still Image Class
规范发送整包倍数传输所需的零长度包。
[PTP 操作码](https://learn.microsoft.com/en-us/windows-hardware/drivers/image/ptp-required-commands)
[USB Still Image Class 规范](https://www.usb.org/documents?search=still+image)

## 扩展数据与参数

- `0x9F01` 按小端解析 64 字节状态，包括预留字段。
- `0x9F02` 的 Param1 至 Param3 依次为 profile mask、强度千分数和 flags。
  工具发送完整 `.binlut` 文件，保留 32 字节头和原始负载。
  CRC 采用负载的 IEEE CRC-32（`zlib.crc32`）。`push` 要求置
  `COMMIT_NOW`，对照提交前后的计数及提交后 active CRC。
  `bypass` 以强度 0、`BYPASS | COMMIT_NOW` 和空 Data 容器提交，
  并检查提交计数和状态的 `BYPASS` 位。
- `0x9F03` 的 Param1 至 Param3 依次为诊断地址、字节数和方向
  （0 为读，1 为写）。分片最多 4 KiB，片段止于 4 KiB 页边界。
  `diag-dump` 将原始字节写入指定文件或标准输出。
  Python API `LUTClient.diag_write(address, data)` 可写入设备开放的诊断窗口。
  每片收到成功响应后即已完成，多片写入中途报错时，先前成功的片段已经生效。

三个 Opcode、两种结构体布局与 flags 常量来自
[线协议头](../../contracts/lut_wire_v1.h)。CRC 覆盖范围、bypass 数据阶段和
诊断参数顺序由宿主工具与 Mock 采用上述约定。设备错误会保留原始 PTP
响应码、事务 ID 和响应参数，供对照固件的错误定义。

Bulk-IN 超时后继续读取当前事务，默认每次无进展时重试两次。
写入超时、读重试耗尽或 PTP 帧失步后需重连。恢复时可通过 `status`
核对已提交的 CRC 和计数。

## 延迟与测试

`benchmark FILE` 每轮计入提交前状态查询、完整上传、设备响应和提交后状态验证。
省略 FILE 时测量状态查询往返。输出包含最小值、均值、中位数、P95、
最大值和采样数，所有样本严格小于 100 ms 时通过。超阈值退出码为 2，
设备或输入错误退出码为 1。

```sh
python -B -m pytest -p no:cacheprovider -q tools/usb_transport/tests
```

测试只需 pytest，覆盖字节环回、PyUSB 接口替身和固定时钟的延迟判定。
真机及 macOS USB 实测状态为 `NOT_RUN`。
