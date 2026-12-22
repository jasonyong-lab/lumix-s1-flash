# DC-S1 V2.40 特性门控、镜头 FPGA 与 FreeRTOS

**第 37 分区 `usbcharge` 包含可从 Reset 路径到达的 FreeRTOS 调度器。** STM32L0 启动代码创建 `IDLE` 任务，PendSV 读写 `pxCurrentTCB` 并切换任务栈。松下公开的 FreeRTOS V9.0.0 源码中，IAR Cortex-M0 端口的六段汇编与映像中 50 条指令的助记符顺序一致。第 5 分区的 `XLR` 版权文本由 29 张语言表共同引用。该 UI 文本与第 37 分区各有独立的取证链。 [松下 DC-S1/S1R 开源发布](https://ospo.panasonic.com/oss/dsc/DC-S1.html)

**ACT 的持久化链、OW 地区字段和录像外层限时已定位。** 原厂卡授权处理先验签和解密，成功分支更新 ACT 工作页并标记待同步。四张常规模板覆盖 57 个不同 QID，三个回退列表也已检查。它们与遥控菜单均命中 0/18 个 400 Mb/s ALL-I QID。单次录制计算中的 600、900、1799 秒由格式字段决定，外层另读地区状态和开机硬件状态。

**镜头 FPGA 镜像由主机程序按 CFG Flash 页搬运，工作期镜头消息走独立的 MMIO 窗。** 623 帧中有 606 帧非零，971,880 个有效位中有 51,932 个置位。EFB 记录装入主 I²C1 寄存器。CRAM 的 I²C 配置口位为 1，主、从 SPI 配置口位均为 0。

`OFFLINE_VERIFIED` 用于原包摘要、容器、字节结构及统计复算。`DISASM_VERIFIED` 用于核验过指令和读写目标的静态路径。`UNKNOWN` 表示字段或间接边的含义仍未定位。`NOT_RUN` 标记机身、镜头、卡授权、板上 CFG 以及录制测试。下文 P 为 `program`，B1 为 `postboot1`，B3 为 `postboot3`。偏移默认相对分区起点。MCU 小节另以 16 B 包装头之后的载荷为零点。

## ACT、OW 与视频

### 卡文件到持久化及读回

| 阶段 | 标签 | 可复算指令与数据 |
|---|---|---|
| 卡文件 | `DISASM_VERIFIED` | 原厂导出 `SERIAL.LST` 请求 66 B。导入 P+5349B6 请求 128 B，+5349C8 比较实读量。P+5349E0 对前 64 B 求摘要，+5349EA 传入后 64 B 作验签，+5349EE 的成功分支到 +5349F6，+534A26 调逆变换服务。内容字段比较后，P+534AD2 通过调用方指针返回类别。 |
| 消费类别 | `DISASM_VERIFIED` | P+51C3F2 调导入，P+51C466 读栈上返回类别。两支分别经 +51C478、+51C4AA 查询已有状态。新状态走 +51C486 标记待同步，再经 +51C494 更新选中的工作页状态。 |
| 延迟持久化 | `DISASM_VERIFIED` | P+48A1CA 置 `0x026D1804+0x0C`。P+38BCBC 进入完整同步，P+48A024 调 +489DF6。另一同步入口在 P+48A17C。+489DFA 查待同步状态，+489E02 读工作页尾。+489E16 或 +489E24 首先提交另一份副本，然后提交当前副本。+489DC2 进入介质写服务。具体机器上的一次写入结果为 `NOT_RUN`。 |
| 初始化和选择 | `DISASM_VERIFIED` | P+0F4558 进入 +489F82，+489E60 选择 OW，+489FAA 调 ACT 选择器。P+489F1E/+489F26 把介质上两份前 512 B 读入 `0x001D0000/0x001D0200`。选择器检查两份的 `+0x1FE` 标记和 `+0x1FC` 选择词并统一工作页。发行模板的两份标记均为 `0x1234`，两组状态词初值均为零。 |
| 只读谓词 | `DISASM_VERIFIED` | P+380D12 和 P+37F3FC 分别检查工作页 `+0/+2` 的 LE16 是否等于 1，P+380D20 为逻辑或。三个入口的直接边依次为 7、64、3。B1 另有 9 处对 `+2` 作零/非零判断。P+2E3E14/+2E3E30 进入 UI 属性分派，P+2EB5FC/+2EB622/+2EC2E2 进入模式表分派，P+464D08/+465646/+468C64/+46A5F4 进入媒体字段处理。 |

参照旧报告中的卡请求、介质地址和分区校验。 [SFU2 信任路径](re-mc892-trust-sfu2.md) · [EEPROM 结构与驱动](re-mc892-eeprom-cal.md)

### OW 地区状态与模板

OW A 工作页基址为 `0x00150000`。第 174 页的 `+0x26/+0x28` 就是 `0x00165C26/0x00165C28`。固件内嵌、OW A、OW B 三处发行模板一致，两个 LE16 初值是 `0x0000/0x0102`。`P+39B6B6` 直接读取第一个半字，`P+39B6DA` 读取地区码并把 `0x15` 归一为 `0x109`，`P+39B6E2` 另把 `0x11D` 归一为 `0x100`。各销售国家和地区的码表为 `UNKNOWN`。

P+0F4810 调 P+1481A8。该分类器在第一个 OW 半字非零时查归一后的地区码，含两个 TBB，目的地址只有 `+148240/+148242`，JSON 列出返回 1 的码。P+0F4818 将结果与另两个谓词一起存入 `0x026D934C` 的三个字。P+39B742 读取首字。P+3B46DA/+3B4732 消费它，分派值 1 到 mixed，2 到 other_clock，余下再据 `[0x02904609]` 的字节选择 PAL/NTSC。开机这条分类器路径产生 0 或 1，选择器的 2 号入口已定位。首字运行期所有写入者、物理销售区名和制式字节的完整上游仍为 `UNKNOWN`。B1 英文资源 ID 1759、1817、1818 对应 System Frequency、NTSC region、PAL region。

| 模板 | P 磁盘偏移 | 不同 QID |
|---|---:|---:|
| NTSC | `B105F8` | 29 |
| mixed | `B1066E` | 47 |
| other_clock | `B1072C` | 9 |
| PAL | `B10964` | 18 |

P+3B4712 逐半字查成员。P+37D3F4 先查成员和适用条件，回退入口 P+37D3FC 调 P+3B471E。该入口另有 P+3B475E/+3B4762/+3B4766 所取的备用列表，实读各含 7、12、5 项。18 个 400M ALL-I QID 为 `2F 33 35 3B 3E 41 46 49 4C 84 8A 8C 8F 93 96 9B 9E A1`。四张常规模板、三张备用列表、56 个遥控画质值分别命中 0/18。编码分派 P+4A4786 去除 bit15 变体再查 ID，格式行和两时钟选择号归到 12 条具名 H.264 4:2:2 10 bit 400 Mb/s Intra 编码配置。其它间接入口的可达性为 `UNKNOWN`，零售机列出或录制这 18 项为 `NOT_RUN`。

| 功能 | 取证链 | 边界 |
|---|---|---|
| V-Log / SFU2 | 英文资源 ID 3377 列出 V-Log 等升级项，B1+108304 取 ID 3383 生成 View Assist 标签。B3+1A1308 向元数据写入 `V-Log`。ACT 查询参与 UI、模式和媒体分派。 | 每个功能与 ACT 单字的一一绑定为 `UNKNOWN`。 |
| HDMI RAW | 英文资源 ID 3425 列出 HDMI RAW 和扩展录像组，B1+126B94 装入 ID 3426。P+176798 按结构 `+0x0C` 和 `+0x28` 分流，`RawType` 诊断在 P+1767BA。三套栅格由只读表复算。 | 接收设备协商、实际输出、授权前后状态为 `NOT_RUN`。 |
| Open Gate | `CF→673→4179` 对应 5952×3968，23.976 fps HEVC 200 Mb/s。CF 出现在 NTSC 和 mixed；5.9K/5.4K 的 D0–D4 也有可定位格式。 | 相机实时条件和逐功能授权绑定为 `UNKNOWN`，实体成片 `NOT_RUN`。 |

松下公开功能表确认视频升级和 RAW 的发行背景。 [DC-S1 更新说明](https://av.jpn.support.panasonic.com/support/global/cs/dsc/download/ff/dl/s1.html) · [已有画质交叉表](re-mc892-video-sfu2.md)

### 录像上限

B3+78A6 调 B3+9972，用格式尺寸、容器、辅助字段、帧率及 B3+247A2A 的时钟状态计算秒数。模式 3、默认预算的两套时钟均有 4/216 行为 600 秒、19/216 行为 900 秒、9/216 行为 1799 秒、184/216 行保持 46980 秒预算。例子为格式 612、673、679，分别落入 600、900、1799 秒。实际停录还取决于其它运行期条件。

B3+78AC 经 P+4268F6 调 P+148256。在硬件半字为零的分支，或 OW `+0x15C26=1` 且归一地区码属于 `102/108/109/111/113/128/129` 时，外层把不少于 1800 秒的结果限到 1799。开机 P+0F47F6/+0F47F8 从 `0x7F082018` 取 bit4，P+0F47FC 写入 `0x028D9AB4`，其来源已追至硬件寄存器。B3+9972 的时钟状态使用独立的软件结构 `0x049E2804`。P+B0AE30 有 `NOTIFY_OVERHEAT` 命名表项，录像高温停录事件与这些预算常量的绑定为 `UNKNOWN`。

B1+2821C 取上下文 `[sl,+14]`，非零且对象类型为 37 时，按 1、2、其余分别取 900、1800、2700 写入 `[r4+0x19D3C]`，随后清该选择字节并计算比率。B3+78BE 则经 `r0` 返回录制预算。B1 局部半字的厂方语义和到 B3 的数据边为 `UNKNOWN`。有正常授权的机身录制秒表和温度轨迹为 `NOT_RUN`。

## Lattice LCMXO2-4000ZE

### 位流内记录与 CRC

`36_lns_fpga` 的头长 16 B，版本 `0x1006`，流长 `0x9310`。位流从 +10 起，+15A 同步，+9320 结束，分区余量为 FF。以下是依 CRC 边界逐条消费的记录。TN1204 说明同步和串行配置，原 TN1246 的现行编号为 FPGA-TN-02163。未列入厂商命令表的串行记录用 Trellis 格式和实际字节验证。 [TN1204](https://www.latticesemi.com/~/media/BE8110AA25534DD89AC3A70A13D09F91.ashx) · [TN1246 现行版](https://www.latticesemi.com/api/document/download?id=46300) · [Trellis 位流解析](https://github.com/YosysHQ/prjtrellis/blob/2d12005ab9703ff60603d7ae91dca254939e671f/libtrellis/src/Bitstream.cpp)

| 分区偏移 | 操作码 | 实证及公开依据 |
|---|---|---|
| `160` | `3B` | Trellis RESET_CRC，重置累加器。 |
| `164` | `E2` | TN1246 §16.4 VERIFY_ID，IDCODE `0x012B4043` 对应 4000 HE/ZE，Diamond 型号标明 ZE。 |
| `16C` | `02` | Trellis 写 8 B 反序压缩字典。 |
| `178` | `22` | Trellis CTRL0，数据 `0x40000000`。+180 到 +184 是独立 dummy。 |
| `184` | `46` | INIT_ADDRESS，TN1246 表 16.17 给出 CFG 起始地址语义。 |
| `188` | `B8` | Trellis 压缩帧记录，E0 标志，帧数 `0x026F`，帧组末尾验 CRC。 |
| `92FD` | `72` | EFB 寄存器预装载，记录总长 9 B。长度和后继命令由 CRC 验证。 |
| `9306` | `C2` | TN1246 表 16.29 USERCODE 为零。串行记录头带 CRC 位，+930E 起存 2 B 校验。 |
| `9310` | `22` | CTRL0 第二次出现，与首个控制字相同。 |
| `9318` | `5E` | TN1246 表 16.19 DONE，随后四个 FF。 |

三组 CRC 分别是 `4981`（`[164,180)+[184,92F3)`）、`B1D6`（`[92FD,930E)`）、`CD6B`（`[15A,9320)` 全段算 CRC 后倒转位序）。流内显式 UFM、Feature Row、FEABITS、EBR 载荷命令均为 0。CFG Flash 写页属于外层主机调用。

`72 10 40 05 80 04 10 00 00` 的 `40/05` 对应从 I²C1 CR 起连续五个寄存器。写入值按 CR、CMDR、BR0、BR1、TXDR 排列，启用 I²C1，设置 CKSDIS 和 16 的预分频。TN1246 表 3.3 定义 `CMDR=0x04` 中 STA/STO/RD/WR 均为零，TXDR 是待发送值寄存器。主模式时钟为 `f_WB/64`，实际 WB 时钟和 TXDR 上线状态为 `UNKNOWN`。本记录无内嵌 CRC，其字节进入 USERCODE 组 CRC。公开对照记录的 flags bit4 同样为 1，厂商位名、bit7 变体和 CTRL0 bit30 的含义保留 `UNKNOWN`。 [TN1246 表 3.1–3.6](https://www.latticesemi.com/api/document/download?id=46300#page=13) · [Diamond 对照记录](https://github.com/awto-au/pluribus/blob/5d891e7d8f126f7710c9211091465fec071adcbd/docs/cmd-0x72.md)

### 帧和布线

623 个帧各展开 200 B，前 5 B 为零。有效矩阵为 623×1560，121,485 B，SHA-256 为 `ac92035ceef18edb3f16177f343096787a2754142be37cc4e2df7dd5113f5766`。含补齐前缀为 124,600 B，SHA-256 为 `33051c03bec2a127eaa107b5fb2378961e8042ff4d474a8925e7016dc9a8ac3a`。非零帧 **606/623**，非零列 **1,195/1,560**。共 **51,932/971,880** 个置位，约 5.34%。帧索引按传输顺序，位列 0 是最后一个有效字节的最低位。JSON 提供每帧、每列计数和半开区间。

| Trellis 4000 tile 类型 | 含置位 tile/总数 | 矩形内置位数 |
|---|---:|---:|
| PLC | 376/540 | 49,332 |
| PIC_T0 | 8/18 | 106 |
| PIC_B0 | 7/18 | 57 |
| PIC_R1 | 9/17 | 217 |
| PIC_L1 | 11/15 | 184 |

使用固定版 tilegrid 和对应 `bits.db`，CFG0 与 CFG1 至 CFG3 矩形里的置位数为 6、1、0、1。CFG1 的局部 `F5B38` 为 1，即矩阵 `[620,241]`，选中 `SYSCONFIG.I2C_PORT=ENABLE`。`F5B32/F5B36` 为零，分别是主 SPI 口选择位和从 SPI 口启用位。CIB_CFG1/2/3 的布线匹配包括 `G_VSTX0200→G_VSTX0200_B2T`、`BRANCH_HPBX0000→JCLK1` 和 `H02W0501→V00T0000→JC4`。探针另复算 R13C19 的一项反极性 LUT INIT。上述匹配给出局部逻辑和布线，网名到镜头触点、完整网表及 EFB 次 I²C 的运行状态为 `UNKNOWN`。 [Trellis 4000 tilegrid](https://github.com/YosysHQ/prjtrellis-db/blob/9754ff473bfaa1e6edfaf57ce13bd447c76a88f6/MachXO2/LCMXO2-4000/tilegrid.json) · [CFG1 规则](https://github.com/YosysHQ/prjtrellis-db/blob/9754ff473bfaa1e6edfaf57ce13bd447c76a88f6/MachXO2/tiledata/CFG1/bits.db) · [CIB_CFG2 规则](https://github.com/YosysHQ/prjtrellis-db/blob/9754ff473bfaa1e6edfaf57ce13bd447c76a88f6/MachXO2/tiledata/CIB_CFG2/bits.db)

### 主机 CFG Flash 与镜头工作窗口

P+28D6E2 选择镜头 FPGA 存储源，P+28CF34 从窗口 `+0x3E` 读版本并与包头比较。P+28CEFA 调 P+46C208，再经 +46C270 到 +46C12A。总线为通道 1，控制器 `0x7F058100`，地址字节 `0x80`，对应 7 位 `0x40`。P+46C20E 和 +46C232 分别引用 `C6` 离线入口和 `0E 04` CFG 扇区擦除选择。P+46C13C 处为 CFG 起始地址命令，+46C14C 引用 `70`，每 16 B 原包数据装入一页，连命令共 20 B。样本长度对应 2,353 页。P+46C178 轮询 `3C` 返回字第三字节 bit4（寄存器 bit12），+46C1EA 检查 bit8/9 后至 +46C1FC 的 Refresh。回读路径 P+28D7B4→+46C284 使用透明配置入口、`73` 单页读取及 +46C2DA 逐页对比。板上实际 CFG 写入、回读和配置完成信号为 `NOT_RUN`。 [TN1246 配置操作表](https://www.latticesemi.com/api/document/download?id=46300#page=61)

| `0x70500000` 窗内位置 | 工作期读写和调用证据 |
|---|---|
| `+00` | P+23642E/+236430 读取状态低四位；事件回调 P+1D706A 后比较状态 7/9。 |
| `+06` | P+236502 读九半字。第 i 个输出字节对为第 i 个半字的低字节、下一半字的高字节，输出 16 B。P+3387A2 之后按对交换其中五组字节，再写解析字段。 |
| `+0C`／`+1E` | P+23656C 读五半字短帧。P+236582 写入五半字短帧，其中末字节为前九字节和加 `0x69` 的低 8 位。 |
| `+18` | P+236536 以无符号低 8 位累加前 15 B，写 16 B。P+2364D8 有另一条完整 16 B 的搬运路径。 |
| `+2A/+2C` | 半字控制区。P+1D704A 调 P+23630C 处理 `+2A` 的 bit2。P+236496 对 bit5 执行先清后置，P+236488 则操作 `+2C` 的 bit13。 |
| `+40/+80` | P+2364B2/+2365DC 访问两块半字缓冲，每次最多 32 个半字。 |

P+339402 查 8 B 事件记录，事件 2 的回调是 P+339374，经 +1D7046 读状态和缓冲，再调 +33872A。该函数按工作状态选短帧或长帧，并在长缓冲路径累加有效载荷与最后一个字节比较。主机 sysCONFIG 总线、FPGA 内 EFB 以及工作期镜头 MMIO 各有对应指令。EFB 运行对端、挂载触点电气层和镜头总线现场抓包分别为 `UNKNOWN`、`UNKNOWN`、`NOT_RUN`。

## FreeRTOS 调度器

### USBCHARGE 启动与切换

`usbcharge` 载荷链接基址 `0x08000C00`，长度 68,983 B，GNU ARM 反汇编逐字节复核了 68,982 B 指令行及一个尾字节。STM32L0 的 Reset 载荷偏移 `+10A30`，通过 C 初始化到 `+4AB0`。主函数 `+4B68…+4B76` 把 48 个向量复制到 `0x20000000`，`+4B80` 在 `0x40010000` 置低两位，选择 SRAM 向量视图。初始化展开的 1,212 B RAM 也参加字符串和指令签名扫描。 [STM32L0 向量重映射](https://www.st.com/resource/en/reference_manual/rm0376-ultralowpower-stm32l0x2-advanced-armbased-32bit-mcus-stmicroelectronics.pdf#page=253)

| 路径 | 载荷偏移与证据 |
|---|---|
| 启动调度 | 主函数 `+4D96` 经 CMSIS `osKernelStart`（`+3BA8`）到 `vTaskStartScheduler`（`+9E34`）。`+9E4C` 调 `xTaskCreate`（`+99D0`），传入栈 64 字、入口 `+A12A`、`IDLE` 标签 `+9E70`。`+99E4` 分配 84 B TCB。应用线程走 CMSIS `osThreadCreate`（`+3BC8`），`+3BE6` 进入同一创建函数。 |
| 启动首任务 | `+9E62` 调 `xPortStartScheduler`（`+A93C`），设置系统中断优先级后由 `+A95E` 到 `+F602`。加载当前 TCB 栈指针，写 PSP、CONTROL，恢复任务寄存器并跳入任务入口。 |
| PendSV | 向量 14 为 `0x080101C3`。`+F5C2` 读 PSP，保存 r4–r11 和 TCB 顶栈，`+F5DE` 调 `vTaskSwitchContext`（`+9FE4`）。切换函数沿步长 20 B 的就绪链表读取 owner，`+A028` 更新 `0x20003B18` 的当前 TCB 指针。处理器随后恢复 PSP 和寄存器。 |
| SVC 与 SysTick | 向量 11 为 `0x08010201`，载荷 `+F600` 只有 `BX LR`，与 IAR CM0 兼容入口一致。向量 15 为 `0x08008FDD`，包装器先经 `+A1AC` 查询调度器状态，再调用 `+A9A4`，后者进入 `+9F2C` 更新节拍，并按返回值向 ICSR 写 PendSV 请求位。 |

松下开源页的 freeRTOS 下载指向 `STM32Cube_FW_L0_V1.10.0.zip`。ZIP 中 FreeRTOS `include/task.h` 声明 `V9.0.0`，`CMSIS_RTOS/cmsis_os.c` 对应启动和线程创建封装，`portable/IAR/ARM_CM0/portasm.s` 中的六例程和映像对应。三个成员逐一按 ZIP 中央目录 CRC 校验，SHA-256 分别为 `b0610dc1a3e35e988a19b493cde3c96123dbae3bedfcff48a8f6df04df4cff65`、`c6be9f2208eeb94f9397608b273086a19b7a386aa4a98d78d6a3ff11081fe3af`、`9f2fea8382f1c25aa12560c96003bc2b321119f8c73036e20182a9be37b9c121`。二进制版本归属依据是厂方公开源和实际指令对应，编译开关为 `UNKNOWN`。 [松下开源源码包](https://ospo.panasonic.com/oss/source/dsc/DC-S1/STM32Cube_FW_L0_V1.10.0.zip) · [已有 MCU 载荷与向量报告](re-mc892-coproc-isa.md)

B1+260A30 的 UTF-16LE 版权段前有 `XLR\0`。29 张 `osdover` 语言索引的 ID 5762/5763 都指到这一对 B1 资源。MCU 调度器的 CPU 与启动链由第 37 分区给出。外置 DMW-XLR1 固件和机身运行轨迹均为 `NOT_RUN`。

### 53 分区签名普查

所有非空分区按声明范围检查 ASCII、UTF-16LE 版本和内核符号、对齐的 Thumb PSP 读/写和 128 B 以内的配对，以及 A32 SRSDB/RFEIA 两个参考签名。除所列阳性，命中数为 0。全量 JSON 留有逐分区 SHA-256、偏移与命中列表。对 Linux 额外解开 5,187,520 B 内核、两个 SquashFS 的全部 572 个普通文件（其中 ELF 443 个）及一份嵌套 gzip 数据库。公开签名之外的协处理器私有 ISA 内核归属为 `UNKNOWN`。

| # | 分区 | 实证 |
|---:|---|---|
| 00 | loader1 | 签名 0 |
| 01 | loader2 | 签名 0 |
| 02 | loader3 | 签名 0 |
| 03 | program | ThreadX SMP，P+EF4E2 / +12415A 的 TCB 指令；FreeRTOS 签名 0 |
| 04 | storage | 长度 0 |
| 05 | postboot1 | UTF-16LE 版本标题 1，FreeRTOS 文本 20 处，调度器指令簇 0 |
| 06 | postboot2 | LOAD 空桩，签名 0 |
| 07 | postboot3 | 签名 0 |
| 08 | postboot4 | LOAD 空桩，签名 0 |
| 09 | postboot5 | 签名 0 |
| 10 | dram_sleep | 签名 0 |
| 11 | eep_ow_a | 签名 0 |
| 12 | eep_ow_b | 签名 0 |
| 13 | eep_adj | 签名 0 |
| 14 | eep_fix | 签名 0 |
| 15 | eep_act_a | 签名 0 |
| 16 | eep_act_b | 签名 0 |
| 17 | history | 签名 0 |
| 18 | music | 签名 0 |
| 19 | osdover | 53 处 UTF-16LE `XLR\0`，29 张索引绑定 B1 许可证，调度器签名 0 |
| 20 | osddata | 签名 0 |
| 21 | fileinfo | 签名 0 |
| 22 | ninsho_db | 签名 0 |
| 23 | koutei_kao | 签名 0 |
| 24 | avchd_info | 签名 0 |
| 25 | wifi_info | 签名 0 |
| 26 | menu_save | 签名 0 |
| 27 | zboot | 签名 0 |
| 28 | dtb | 签名 0 |
| 29 | zimage | Linux 3.18.18，解压前后 FreeRTOS 签名 0 |
| 30 | rootfs1 | 181 文件、93 ELF，分区及文件签名 0 |
| 31 | rootfs2 | 391 文件、350 ELF，分区及文件签名 0 |
| 32 | apu0_data_i | 签名 0 |
| 33 | apu0_data_e | 签名 0 |
| 34 | apu0_code_i | 签名 0 |
| 35 | apu0_code_e | 签名 0 |
| 36 | lns_fpga | CRAM 配置，调度器签名 0 |
| 37 | usbcharge | **阳性**，PSP 读 1、写 2，加载入中断向量并由启动链启用 |
| 38 | ipu_data | 签名 0 |
| 39 | ipu_code | 签名 0 |
| 40 | rc_data | 签名 0 |
| 41 | rc_code | 签名 0 |
| 42 | nr_data | 签名 0 |
| 43 | nr_code | 签名 0 |
| 44 | hm_c_prog | 签名 0 |
| 45 | hm_d_prog | 签名 0 |
| 46 | hm_c_ddr | 签名 0 |
| 47 | hm_d_ddr | 签名 0 |
| 48 | hm_d_nw | 签名 0 |
| 49 | hm_d_nw_sng | 签名 0 |
| 50 | hr_c_prog | 签名 0 |
| 51 | hr_d_prog | 签名 0 |
| 52 | hr_c_ddr | 签名 0 |

## 离线复算

```sh
/home/user/github-project/lumix/s1/.venv/bin/python -B research/probes/s1_feature_fpga_re.py --json
/home/user/github-project/lumix/s1/.venv/bin/python -B -m unittest -v test_re_feature_fpga
```

脚本以官方 V2.40 UPD 成员摘要和各分区 SHA-256 固定样本。容器解密使用 `inspect_container.py` 的管道，GNU objdump 读取匿名内存文件。工具从 stdout 输出偏移、摘要、统计和指令见证。测试以原包校验主链，并用内存夹具检查压缩帧边界、0x72 截断和未知变体、CRC 篡改拒绝、镜头打包与签名检测，另在内存核对交付件和 CLI 输出的密钥泄漏。
