# MC892 PVC SDIO 与 MT6630 模型

模型给 `/sdio@7c304000` 提供 `[0x7c304000, 0x7c305000)` 的 32 位小端 MMIO，并接入虚拟 `037a:6630` SDIO 卡。零售 DTB 声明 0x2000 字节，驱动实际映射 0x1000 字节。两路高电平中断为 INTID 91/92，模型分别承载主机状态和卡功能 IRQ。零售驱动将两路 IRQ 注册到同一处理函数，实际硬件分流为 UNKNOWN。[P7-F 契约](re-mc892-wifi-sdio-contract.md) · [取证分析器](../research/probes/s1_wifi_sdio_re.py)

| 覆盖范围 | 模型行为 |
|---|---|
| CMD `00`、ARG `10/18`、RESP `30..68` | 参数先低 16 位后高 16 位。短响应的低／高半字位于 `30/38`，`40` 给出 opcode。支持 CMD0/5/3/7/52/53，返回 R4/R5 和合成 RCA 1。其他命令给出超时状态。 |
| CLK `90`、IOS `a0`、RESET `380` | CLK bit 8 开门，INFO2 bit 14 在同步模型中保持空闲。IOS 保留 `ee/80ee`。RESET 写低三位任一位清主机状态并取消传输。CMD0 重置卡，QEMU 设备复位同时重置两侧。 |
| INFO1/2 `70/78`、MASK1/2 `80/88` | 状态写零清除，掩码位 1 屏蔽。INFO1 bit 0/2 为命令完成／数据结束，bit 7 表示可写。INFO2 bit 8/9 为 PIO 读／写就绪。未屏蔽的主机事件拉高 INTID 91。 |
| STOP/BLKCNT/BLKSZ `20/28/98`、FIFO `c0`、模式 `360/390` | CMD53 支持固定／递增地址、字节模式和块模式。字节计数 0 表示 512 B。块长和块数需与 SDIO 参数一致。PIO 按块报告就绪，用 32 位 FIFO 搬运，块末尾的无效字节读零、写入时忽略。STOP bit 0 或新命令可取消在途搬运。 |
| SDIO IRQ `d0/d8/e0` | 卡的功能及 master IRQ 经 CCCR IEN 使能后锁存到 `d8` bit 0，由 `d0` 和 `e0` 控制 INTID 92。`d8` 写零确认，卡源新置位或主机重新使能时重新采样。 |
| DMA `3e0/3e8/820/828/840/850/880` | CMD53 捕获方向、块几何、模式和单一 32 位地址。写 `828` bit 0 后同步搬运。写卡 `31` 用状态 bit 16，读卡 `10031` 用 bit 17。完成或错误在 `840/850` 锁存，写零清除。扩展状态为可清零的保留值。 |
| Function 0／CCCR、FBR、CIS | 功能 1/2 立即从 enable 进入 ready。CMD52 RAW 支持写后读。三条 CIS 链均包含 MANFID `037a:6630`、FUNCE（512 B）和 `ff` 结束符。OCR、CCCR 版本及其他 CIS 字节由模型提供，FBR 块长可写。 |
| Function 2／WMT `04/05/10/14/18/1c/d8` | 所有权切换、IRQ 门控及普通／合并状态。FIFO 支持零售 SDIO/STP 帧、芯片 ID、E3 版本读取、DAI_PAD 三个已知寄存器的掩码写与读回，以及 FM 通信模式回执。每份 E3 补丁先匹配两条 20 B 地址命令，再按阶段与长度确认 37／64 片。完成一份补丁后识别原厂切换指令 `01 07 01 00 04`。独立夹具也可直接发送 WMT 内容。 |
| Function 1／WLAN WCIR、WHLPCR、WHCR、WHISR/WHIER | driver-own／fw-own 切换，CMD52 IRQ 门控，WHCR 选择 WHISR 读清除／写 1 清除。增强 IRQ 读取返回 4 B 状态和零填充。WCIR bit 21 只在完成两段下载并接收启动命令后置位。 |
| Function 1／WTDR1、WRDR0/1、WRPLR、邮箱 | 两段配置从 RX0 回 12 B ACK，带事件 ID、原序号和状态。数据包计入两段长度（218112 B、19264 B）。WRPLR 报告两路剩余字节数，RX 按实际读取消费。READY 后能力查询给 RX1 合成事件头。H2DSM 保存写入值，D2HRM 空闲时读零。 |

DMA 单次最多 511 × 512 B，要求地址和长度 8 B 对齐，拒绝越过 4 GiB。回调先探测整个范围，QEMU 包装层只接受对应方向的直接 RAM 映射。探测失败时不读写 guest RAM，搬运失败时不消费卡端回执。PIO 和 DMA 暂存传输数据，补丁和 RAM 下载只检查包结构、顺序和长度。

## 证据与验收

- **DISASM_VERIFIED**。主机访问、驱动命令、WMT 模板、WLAN 配置元组和 ACK 字段来自 P7-F 零售反汇编。
- **OFFLINE_VERIFIED**。独立测试经 MMIO 跑两条数据路径、双 IRQ、两份 WMT 补丁和两段 WLAN 下载，并检查板上地址窗口。用同一组严格警告选项构建独立共享库和 QEMU 8.2.2 对象。
- **SIMULATED**。卡的身份响应、补丁／下载确认、READY、IRQ 分配和 IRQ 状态由模型产生。增强 WLAN IRQ 尾部布局、设备主动邮箱消息和能力数据体仍待核对。
- **NOT_RUN**。零 shim 驱动启动、无线关联、数据面及原生 PTP/IP。

### 零 shim 冷启动

固定 V2.40 NAND 连续两轮各观测 60 秒，留存前后 SHA-256。第二轮的 CPU3 MMIO 插件覆盖零售 Linux 内核和模块代码，目标窗 `0x7c304000–0x7c305fff` 访问为 0。两轮均观测到 `nwa` 处理 ICC1 `0x5004/2`，`NETUTIL_SetModelConfig` 返回 1，`netstart` 挂载第二根分区后拉起 `net` 与 `psm`。两轮均无 `0x5005/0`、`netdevstart`、`modprobe pvc_sdio` 或 `mmc_add_host`，控制器在 QMP 中仍为关钟、未选卡。

零售应用调用点 `program 0x52a272` 进入 `NETMW_init@0x37d910` 并投递内部事件 `0x01000002`。`postboot5 0x1c073ec → 0x1c07056 → 0x1c07d92 → Netmw_init_wifi@0x1c0c54e → Netmw_nlw_nwa_if_link_start_wifi@0x1c39c2e` 产生 ICC1 `0x5005`。另一处 `program` 构造点在 `0x3814d0`。两处构造点在冷启动轮内均未到达。Linux 使用 `nwa 0x115e4–0x11608` 验证事件及本地状态，再经 `0x11954` 调 `NETUTIL_StartNetDvice(0)` 执行无线脚本。`0x5007` 经 `0x11a44` 执行制造脚本。

两轮均观测到 `psm` 的 Unix socket `/tmp/unix_sockstream_ptpip`。两轮内 `postboot5` 的 `0x39/0x0a` 启动请求、`psm` 的 `ptpip` fork/exec 及 TCP/IPv4 `15740` 绑定均无命中。原生 PTP/IP 还需要完整的零售无线连接、IPv4 和上层激活链。

### 独立驱动诊断

**DIAG_SHIM**。独立外置 initramfs 从 RAM 运行，在同一份零售 NAND 的原厂 `psm` 就绪后主动执行 `netdevstart; wifidevstart`。基线 `pvc_sdio ch=0` 完成 probe 并记录 `mmc0: new SDIO card at address 0001`，目标窗 4,950 次 MMIO，QMP 显示时钟开启、卡已选择、功能位 `0x06`。随后 WMT 在芯片 ID 读取超时，补丁计数为 0。

基线实采首笔 32 B DMA，目标为 function 2 FIFO `0x18`。首四字节 `1e 00 00 00` 声明 30 B 有效 SDIO 帧，后接四字节 STP 头 `80 40 14 00` 与 20 B WMT 寄存器读取，末尾是两字节 STP 尾随字段及两字节总线填充。读取地址为 `0x80000008`。驱动在 `mtk_stp_sdio .text+0x2334/0x23c4` 读取 `0x10/0xd8`，用上半字长度和 bit 1 从 `0x1c` 取回包，并在 `+0x2830` 核对帧长。

改动后，零售 WMT 读取芯片 ID `0x6630`、版本 `0x8a11` 并选中 `MT6630.E3`。两份原厂补丁分别通过 37/37 和 64/64 片确认，QMP 补丁计数为 2。原厂 `mt6630_sw_init` 随后发出 DAI_PAD opcode `0x08` 的三项掩码寄存器写请求，目标分别为 `0x8002506c`、`0x80025070` 和 `0x80025300`。原厂模块 `.data+0x946` 定义请求元组，`.data+0x93e` 定义 8 B 响应，其末字节是成功写入的项数。模型检查写入地址，整组校验后应用掩码，并支持寄存器读回。

后续 FM 通信配置使用 opcode `0x05`、子类型 `0x02`。驱动将同一个模式字节写入命令与期望回执，见 `mt6630_sw_init .text+0xd6d8–0xd6ec`。模型的 function 2 所有权切换以 `+0x05` 的写值 2/1 分别进入 driver-own／firmware-own，`+0x04` 的 bit 8 随之置位／清零。补齐切换前出现连续 `set firmware own! (sleeping) fail`，补齐后同一路径无该告警。

最终诊断中原厂 `wlan_gen3.ko` 完成两段 RAM 固件下发与能力查询，QMP 为 `wlan-sections=2, wlan-ready=true`。内核 `register_netdev` 对 `wlan0` 的调用返回 0，`wifidevstart` 随后发出 `SIOCGIWRANGE` 和针对 `wlan0` 的 `0x8be0` 私有 ioctl。诊断从原厂脚本开始，运行配置文件 `/tmp/mediatek/WIFI` 未由前置 `NETUTIL` 准备，内核记录了缺失文件。零 shim 路径仍等待 RTOS 的 `0x5005`。

同构建的扫描诊断显式执行原厂 `ifconfig wlan0 up` 和 `iwlist wlan0 scan`。两命令退出成功。内核对 `wlan0` 发出 `SIOCSIWSCAN` 和 `SIOCGIWSCAN`，function 1 FIFO `0x34` 收到 236 B 命令，头八字节为 `ec 00 00 80 03 a0 01 0d`。观察窗内没有后续 function 1 CMD53 读出扫描事件，内核在接口启用时记录 `wlan0: link is not ready`。模型还缺扫描完成事件、BSS 结果与关联数据路径。

仓外收据位于 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-wifi-sol/`。零 shim 使用 `baseline`、`stock-extended` 与 `stock-wlan-netdev-model`。驱动诊断使用 `diagnostic-retry`、`diagnostic-wmt-tx`、`diagnostic-patch-reset`、`diagnostic-wlan-netdev` 与 `diagnostic-wlan-scan`。

## 板级接线

`mc892_wifi_sdio_init()` 创建 `mc892-wifi-sdio` 子对象，将两路 IRQ 连到 GIC 输入 59/60，并独占映射零售 DTB 已启用的 `/sdio@7c304000`。QMP 查询 `/machine/mc892-wifi-sdio` 的 `state` 可读取时钟、选卡、DMA、IRQ、补丁和 WLAN READY。

## 复跑

```sh
MC892_BOARD_QEMU=/home/user/github-project/lumix/s1/build/mc892-wifi-sol/obj/qemu-system-arm \
MC892_QEMU_BUILD=/home/user/github-project/lumix/s1/build/mc892-wifi-sol \
  /home/user/github-project/lumix/s1/.venv/bin/python -B -m unittest -v qemu.test_wifi_sdio test_re_wifi_sdio
/home/user/github-project/lumix/s1/.venv/bin/python -B research/probes/s1_verify_repo.py hygiene --json
/home/user/github-project/lumix/s1/.venv/bin/python -B research/probes/s1_verify_repo.py links --json
git diff --check
```
