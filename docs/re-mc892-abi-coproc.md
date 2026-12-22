# 初代 DC-S1 MC892 V2.40 更新包、运行时证据与协处理器

原厂更新包的 **53/53 个分区**通过明文 SHA-256 核验，其中 46/46 个加密段在内存解密，7/7 个明文段直接校验。描述符索引从零计数。请求列出的八个专用载荷家族实际覆盖 **21 段**，从索引 32 至 52。两份 CDNN 模型分别解析出 **117/117、97/97** 个与头部计数相符的层名。两组 EEPROM A/B 在本更新包中分别逐字节相同。机身在线测量与逐机校准读回均未执行。[机读注册表](../registry/mc892_v24.json) · [探针](../research/probes/s1_abi_probe.py)

**43/43 个 EGL/VG 接口**已按原表顺序登记名称、Thumb 入口及首条指令。LUT 解析代码接受尺寸 9 和 17，17 档取三个坐标均为偶数的 729 个点。六个 EEPROM 分区名传入同一个字符串比较例程，36 种 CRC 配置在 33 个非零 OW 页体上分别为 0/33 命中。

## 如何读取注册表

| 字段 | 坐标或证据含义 |
|---|---|
| `target` | ZIP 唯一成员为 `S1___V24.bin`，90,226,176 B，BCD 为 `0240`，载荷 CRC32 为 `48830b6a`。完整 BIN 的 SHA-256 为 `1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd`。 |
| `partitions[].bin_offset` | ZIP 内 BIN 的绝对文件偏移。`anchors[].offset`、字体和名称偏移均从所属**解密分段**的首字节起算。flag 3 在原 BIN 的对应位置存放密文。 |
| `anchors` | 74 个定点检查，包括 43 个文本、23 个原始字节串、7 个定值填充区和 1 条 Thumb 指令。填充检查逐字节覆盖登记区间，端点取左闭右开。 |
| `observations` | 17 组从原像重新计算的结构观测，包括五个 LOAD 头、模型类别槽及全部层名位置、向量、字库标记、图形接口名称、设备树内存节点和 EEPROM 分页。 |
| `static_analysis` | v3 在 v2 的五组检查中补入两张图形入口表、8 处已解码的取址操作数、7 个 Thumb 例程和两段文件尾部区间。移除 v3 新增字段并把 `schema_version` 还原为 2，可重现 v2 注册表及其摘要。 |
| `evidence` | `DISASM_VERIFIED` 用于已解码且逐字节匹配的指令。`INFERRED` 用于由字节、结构或名称支持的解释，原始观测另按对应方法精确比较。`UNKNOWN` 的值为 JSON `null`。分区记录和观测对象的等级适用于其内字段，芯片 ISA 和载荷解释另有独立等级与依据。 |

本注册表与文档是 MC892 V2.40 的离线只读静态分析与结构校验基线，范围不含固件修改与真机测试。

## RTOS、菜单、显示和 LUT

| 问题 | MC892 更新包的观测 | 运行时结论 |
|---|---|---|
| 任务与心跳 | `program` 含完整标识 `ThreadX SMP/Cortex-A7/RVDS Version G5.6.1.5.1 / v2.0rel2.6`。`uiTSK`、`uiALM`、`uiCYC`、`uiMPL` 的 ASCII 拼写各出现 1 次。`postboot1` 有 UTF-16LE 的 `FreeRTOS V9.0.0`。 | 静态任务表、任务总数、活动任务与心跳周期均为 `UNKNOWN`。字符串次数只计文本。 |
| 在线手册与字库 | **索引 19 是 `osdover`，20 是 `osddata`**。`osdover` 开头为 `FDL Font\0`，全段共 7 处匹配。同一段含独立的 UTF-16LE 菜单项 `Online Manual`、`線上手冊`。两种完整名称在 `postboot1` 的对应编码计数均为 0。 | 菜单资源位于 `osdover`。`postboot1` 另含 `Vlog_709` 文本及 OpenVG 诊断。文字选择、字体索引与动态分派关系为 `UNKNOWN`。 |
| OpenVG、EGL 与 DMP | `program` 内有 36 项 EGL、7 项 VG。每个名称都有独立的表记录、带 Thumb 位的入口指针、清位后的链接 VA、分段偏移及首条指令字节。 | 实际显存 VA、宽高、行跨度与像素格式为 `UNKNOWN`。 |
| VLT 读取与应用 | `program` 的尺寸和 RGB 格式串各有一处传给同一转换例程的 `r1` 引用。`postboot3` 含八个问号的 `.VLT` 文件名掩码，`osdover` 含 `Read LUT File`，`postboot5` 含 V-Log 菜单 XML 标识。 | 机内解析器的三重循环支持 9³ 和 17³ 输入。`program` 中 ASCII `LUT_3D_SIZE 17` 计数为 0。显示管线的插值和应用阶段为 `UNKNOWN`。[桌面 VLT 解析器](../inspect_vlt.py) |
| ISO、AF 与防抖 | 已在 `osdover` 逐字节核对 `Dual Native ISO Setting`、`AF Mode`、`Image Stabilizer` 三个标签。 | 菜单文字可定位。控制对象地址和硬件参数生效时序为 `UNKNOWN`。 |
| FS、libc、缓存与休眠 | 注册表分别登记 `parse_path`、`open`、`read`、`write`、`close`、`seek`、`mkdir` 的证据状态。`dram_sleep` 为独立的 6,144 B 分段，整段摘要已核对。 | 文件及 RTOS 调用约定、缓存维护接口与休眠清理语义为 `UNKNOWN`。 |

### 图形查询函数与静态交叉引用

采用委托给定的 `program` 链接基址 `0x00130000`。43/43 个图形名称各自恰有一个四字节对齐的小端地址字引用。记录按 8 B 步长分为 36 项和 7 项两组，43 个配对值各不相同，均带 Thumb 位且落入该分段的链接范围。以下两项从表项独立取址，用 GNU ARM objdump 解码，遍历条件分支至各自返回点。区间左闭右开，可达范围不计函数间对齐字节。

| 名称 | `program` 段内区间 | 静态链接 VA 区间 | 指令 / 返回点 | 28 B 代码 SHA-256 |
|---|---|---|---:|---|
| eglGetError | [0x25C67C, 0x25C698) | [0x38C67C, 0x38C698) | 11 / 1 | `dded237bff76f6f1438b4c663cc563be041d451da13b2f366faef91f99aa6e38` |
| eglQueryAPI | [0x25DC8E, 0x25DCAA) | [0x38DC8E, 0x38DCAA) | 11 / 2 | `805076070c4712b80a3c879245d76bd2c83b9b590f2697d86050ab0bd2fc799c` |

两个函数各有一个直接调用，其目标相同。该调用关系和上表两项登记为 `DISASM_VERIFIED`。程序的高 VA 别名及共享被调函数的原厂名称为 `UNKNOWN`。

完整入口表位于 `static_analysis.program_symbols.review.graphics_tables[].records`。EGL 表起于 `program+0xCBEFF8`，原始 288 B 的 SHA-256 为 `cb21b813df71d9beea80906b158da6e4fe6d17e43a2792f2153d8f8c2ec92498`。VG 表起于 `program+0xCC10F8`，原始 56 B 的 SHA-256 为 `8630b02de939d0b777d833a8923cca4b7ee408f2a019e48d32df865232ee2f09`。探针从名称反查每条记录，另用原表起点顺序读取全部 `<II` 对做独立测试。

| 原表接口 | 表记录段内偏移 | 原始 Thumb 指针 | 指令段内偏移 | 首条指令字节（内存序） |
|---|---:|---:|---:|---|
| `eglInitialize` | `0xCBF008` | `0x38C6B3` | `0x25C6B2` | `2d e9 f0 47` |
| `eglSwapBuffers` | `0xCBF0E8` | `0x38F5E3` | `0x25F5E2` | `2d e9 f0 41` |
| `eglQueryDisplayDMP` | `0xCBF100` | `0x38FAA9` | `0x25FAA8` | `2d e9 f0 41` |
| `vgDrawSubImageDMP` | `0xCC1100` | `0x42CC93` | `0x2FCC92` | `2d e9 fe 4f` |

| `program` 中被检查的名称 | 原像结果 |
|---|---|
| uiTSK、uiALM、uiCYC、uiMPL | 各有 1 个独立 ASCII 名称、0 个对齐的绝对链接地址字、1 个定位到该名称的 Thumb 16 位 PC 相对取址编码。以 `TSK`、`Task`、`Thread` 结尾的标识符还命中图形接口 `eglReleaseThread`。 |
| ThreadX 创建与列表 | 对 `tx_thread_create`、`_tx_thread_create`、`_txe_thread_create`、`tx_application_define`、`_tx_thread_created_count`、`_tx_thread_created_ptr`、`tx_thread_info_get` 搜索 ASCII 和 UTF-16LE，两种编码均为 0/7 个名称命中。以上结果未给出可计数的静态任务数组，任务总数与任务入口维持 `UNKNOWN`。 |
| AVIO_ReadLUTFile | 在带括号的格式串开头出现 1 次，绝对链接地址字为 0 个，Thumb 16 位 PC 相对取址编码为 1 个。这条证据落在读取诊断，机内 17³ 应用函数仍为 `UNKNOWN`。 |
| 文件 I/O 和休眠 | 小写 `open/read/write/close/seek` 子串数依次为 5、23、26、7、1，独立名称均为 0。`parse_path`、`mkdir`、`dram_sleep` 在 `program` 中连小写子串也未命中。 |

独立名称要求后接 NUL，前方为段首或非可打印字节。以半字对齐扫描得到的候选编码记为 `INFERRED`。v3 对下列取址指令逐条解码，并核实位于从函数入口可达的指令集合中。段内偏移以解密后的分段首字节为零，区间左闭右开。

### UI 名称、LUT 解析与 .VLT 掩码的原厂代码

| 分段与资源 | 取址指令偏移 | 可达代码区间（段内） | 可达指令数 |
|---|---:|---|---:|
| `program` · `uiTSK` | `0xEF4EA` | `[0xEF4C8, 0xEF5B0)` | 89 |
| `program` · `uiALM` | `0xEF172` | `[0xEF15A, 0xEF1AA)` | 32 |
| `program` · `uiCYC` | `0xEF2A0` | `[0xEF284, 0xEF2FA)` | 48 |
| `program` · `uiMPL` | `0xEF3D2` | `[0xEF3B4, 0xEF41C)` | 40 |
| `program` · `AVIO_ReadLUTFile` 诊断 | `0x43C59E` | 入口 `0x43C58E`。主体 `[0x43C58E, 0x43C76C)`、`[0x43C840, 0x43C8D8)`，共享返回 `[0x43C55E, 0x43C562)` | 253 |
| `program` · 逐行扫描辅助例程 | 由上项 6 个 `BL` 直接调用 | `[0x43C320, 0x43C360)` | 32 |
| `postboot3` · `\????????.VLT` | `0x1B6FE` | `[0x1B6A8, 0x1B760)` | 78 |

四个 UI 名称都通过 `r1` 传给 `program+0x1FFC98`，同一调用还传入对象内缓冲区与编号。随后代码把调用方提供的配置字复制到按编号选定的对象中。`uiALM` 和 `uiCYC` 还调用同一个下游例程。可直接识别的是名称和对象初始化的关系。已创建任务的主循环入口、心跳周期与全系统任务数仍为 `UNKNOWN`。

`AVIO_ReadLUTFile` 出现在一条带 `id/addr/size` 的诊断格式串中。取址后的诊断位置是 `nop.w`。函数把指针、剩余长度和模式传给逐行扫描例程。该例程比较 CR（13）与 LF（10），区分单字节行结束符和 CRLF，按模式处理分隔符并返回游标增量。这里观察到的输入是已有字节缓冲区，打开文件的调用方为 `UNKNOWN`。

尺寸格式 `%15s %d` 有两处原始 ADR16 编码命中，其中 `0x43C630` 的 `r1` 操作数位于解析路径。RGB 格式 `%d %d %d` 在 `0x43C702` 有一处 `r1` 引用。两处都调用 `program+0x1A8004`。尺寸行比较返回值 2，RGB 行比较返回值 3。尺寸行解析出的整数与 17、9 比较，相等时两条分支到达同一后续块。每个 RGB 通道都以有符号比较检查上限 4,032，超过上限的值被截到 4,032。

三个从零开始的循环各以解析出的尺寸为上界。9 档处理 729 个点。17 档遍历 4,913 个位置，三个坐标按位或后只要最低位为 1 就跨过该输入行。其余 729 个位置的坐标各自除以 2，再与 9 档汇合，调用 `program+0x43C360` 取得用于定位目标记录的两个半字结果。随后代码打包通道并写入每条记录的两个半字。`review.file_formats.downstream` 登记了 6 处逐行扫描、2 处格式转换和 1 处坐标查表调用。这些数字是代码中的直接调用点数。图像管线实际使用该表的位置为 `UNKNOWN`。

`postboot3` 的另一条独立路径在选择值为 2 时把 `\????????.VLT` 作为 `r2`、`%s` 作为 `r1`，传给与相邻 `.DAT` 分支相同的目标，再把生成的本地字符串交给后续处理。`postboot3` 的在线基址以及从此路径直达 `AVIO_ReadLUTFile` 的调用关系均为 `UNKNOWN`。注册表为落在分段外的调用保留各自的调用点分组，目标文件偏移为 `null`。

### 装载坐标与内存权限

| 索引 | 分段 | BIN 内起点 | 长度（B） |
|---:|---|---:|---:|
| 3 | program | 0x17E00 | 14,811,136 |
| 5 | postboot1 | 0xE37E00 | 4,718,592 |
| 7 | postboot3 | 0x12D7E00 | 8,257,536 |
| 9 | postboot5 | 0x1AD7E00 | 917,504 |
| 10 | dram_sleep | 0x1BB7E00 | 6,144 |
| 19 | osdover | 0x1FDA600 | 9,961,472 |
| 20 | osddata | 0x295A600 | 10,354,688 |
| 46 | hm_c_ddr | 0x497BE00 | 3,145,728 |
| 47 | hm_d_ddr | 0x4C7BE00 | 1,048,576 |

`postboot1` 至 `postboot5` 均以 `LOAD` 开头。标记后依序读取六个小端字 w0…w5，五段都满足 w0＝w3，且 w3−w2＝w5−w4，两边均非负。Linux DTB 根节点使用 2 个地址单元和 2 个长度单元。两个 `device_type=memory` 子节点的 `reg` 分别给出物理起点 `0x82000000`、长度 32 MiB，以及物理起点 `0x1F0000000`、长度 128 MiB。探针从节点和大端单元重新解析这两个数对。RTOS 高低 VA、`.data/.bss`、上述分段的在线落位及页权限均为 `UNKNOWN`。填充字节只能描述更新包内容。

`static_analysis.section_layout.<分段>.trailing_ff` 记录直到段末的最长连续 `0xFF` 序列。探针复算整个后缀，独立测试对区间逐字节计数，并核对前一个字节。两端都是解密后的文件坐标。

| 分段 | 起点（含） | 终点（不含） | 长度（B） | 起点前一字节 |
|---|---:|---:|---:|---:|
| `program` | `0xCC6000` | `0xE20000` | 1,417,216 | `00` |
| `postboot3` | `0x7C1984` | `0x7E0000` | 124,540 | `00` |

两段均无 ELF 首部，NUL 结尾的 `.data`、`.bss`、`.shstrtab` 三种拼写均为 0 次。`postboot3` 的 LOAD 字段关系如上。

## 八个专用载荷家族

下表按更新包中的分段计数，同一器件可以包含程序、数据和模型多个分段。USBCHARGE 的向量和指令属于 ARM Cortex-M 证据。

| 家族 | 索引及全部成员 | 载荷与架构证据 |
|---|---|---|
| APU0 | 32–35，`apu0_data_i`、`apu0_data_e`、`apu0_code_i`、`apu0_code_e` | 两个 `_e` 段分别为 131,072 B、65,536 B，全段为 FF。`code_i` 段首多个 4 字节字以 A7 结尾。具体 ISA 与音频处理职责为 `UNKNOWN`。 |
| LNS FPGA | 36，`lns_fpga` | `LENSFPGA` 包装内含 Lattice 厂商文本、Diamond 3.9.1.119、`Architecture: xo2c00`、器件 `LCMXO2-4000ZE-3CSBGA132` 和 `FF FF BD B3` 同步字。器件归属 Lattice MachXO2。 |
| USBCHARGE | 37，`usbcharge` | `USBCHARGE` 包装后 16 B 处有小端向量。首字 SP 为 `0x20004690`，Reset 原始字为 `0x08011631`，最低位为 1。首 16 槽中 4–10、12、13 为零。`stm32l0xx_hal_msp.c` 指向 STM32L0 系列。`00 24` 由 Thumb 反汇编确认为 `movs r4, #0`，探针独立解码立即数与寄存器。精确 MCU 料号、M0/M0+ 核型为 `UNKNOWN`。 |
| IPU | 38–39，`ipu_data`、`ipu_code` | 数据段 262,144 B 全零。代码段与 RC、NR、HM-C、HR-C 程序的前 16 B 相同。`osdover` 含独立菜单项 `High Resolution Mode`。IPU 的 ISA 及其在高像素合成中的具体职责为 `UNKNOWN`。 |
| RC | 40–41，`rc_data`、`rc_code` | 数据段 262,144 B，只有 24 B 非零。代码段有上述共同前缀。ISA 与算法为 `UNKNOWN`。 |
| NR | 42–43，`nr_data`、`nr_code` | 数据段从连续 8 个 00、8 个 01、8 个 02 起步。代码段单独核验。降噪阶段及 ISA 为 `UNKNOWN`。 |
| HM | 44–49，`hm_c_prog`、`hm_d_prog`、`hm_c_ddr`、`hm_d_ddr`、`hm_d_nw`、`hm_d_nw_sng` | `hm_d_ddr` 含 CEVA、XM4、CDNN 和层类名称。两份网络头均直接标明 XM4。本包分别登记其余三个 HM 段的完整摘要和内容指纹，对应核的 ISA 为 `UNKNOWN`。 |
| HR | 50–52，`hr_c_prog`、`hr_d_prog`、`hr_c_ddr` | 两个程序段和一个 DDR 段。`hr_c_prog` 有上述共同前缀。高分辨率处理与 IPU 的分工为 `UNKNOWN`。 |

USB 部分还包含 `HID Interface`、`usbd_conf.c`、`ChargingTask` 与 `UsbPortDetTask`。HID 类描述符给出版本 1.11、报告描述符长 19 B，后接中断 IN 端点描述符。这些字段支持 USB HID 接口识别。具体充电协商命令和机身交互时序为 `UNKNOWN`。

五个程序段 `ipu_code/rc_code/nr_code/hm_c_prog/hr_c_prog` 的**最长共同前缀为 46 B**，SHA-256 为 `d99a4128e1737d59a7c6c08b37d42e61d92f5f78338e0909488431dee19ee49b`。前 16 B 按小端四字读取为 `0, 0, 0, 0x92A0C000`，这个 16 B 模式在每段的 16 B 对齐位置恰好出现一次。零基偏移 46 处，IPU 为 00，另四段为 A0。强制按 ARM 或 Thumb 解释这 16 B 都会得到指令拼写，芯片标识或 ISA 归属仍为 `UNKNOWN`。

按分段首字节做 4 B 对齐读取，外设地址类别的原始字频如下。同一批数据另扫描驱动名称，没有把偶然的高位匹配升格为寄存器访问。

| 主机分段 | 全部小端字 | 高 8 位 7B | 高 16 位 7C15 | 高 16 位 7C16 |
|---|---:|---:|---:|---:|
| program | 3,702,784 | 1,798 | 1 | 71 |
| postboot1 | 1,179,648 | 1,200 | 2 | 4 |
| postboot2 | 32,768 | 0 | 0 | 0 |
| postboot3 | 2,064,384 | 53 | 0 | 0 |
| postboot4 | 32,768 | 0 | 0 | 0 |
| postboot5 | 229,376 | 111 | 1 | 0 |

`postboot3` 的 `VclCduJpegControlDec::`、`VclCduJpegControlEnc::` 各出现 10 次，`VCL_DEVICE_INFO_CDU` 出现 2 次，直接支持 JPEG 解码和编码软件中使用 CDU 名称。`program` 中有 `USBCHARGE`、小写 `usbcharge` 和一条 USB 微控制器固件地址不匹配诊断。小写名称与六个 EEPROM 名称调用同一比较例程。USB 固件传输调用链、CDU/JPU 与具体地址的绑定，以及 S5 文档中的 **0x7B** 伴随核在 MC892 上的身份，均为 `UNKNOWN`。

### CEVA/XM4 CDNN 模型

两段均以 `CDNN` 开头。从段内 `0x20` 起有 7 个 32 B 类别槽，空槽全零，槽 0 是 `__background__`。`0x10` 的小端计数等于实际非空前景槽数。`0x100` 起的图描述含 `XM4`、`PVANET-lite` 和层记录数。探针在声明的图描述长度内匹配记录类型字 28、含 NUL 的名称长度和 ASCII 名称，检查重名、越界与实际记录数量。

| 分段 | 非空前景类别 | 图描述长度 | 声明 / 解析层名 | 可复核的层名 |
|---|---|---:|---:|---|
| hm_d_nw | person、person_face、animal、animal_face、bird、bird_face | 34,736 B | 117 / 117 | data、conv1、inc3a/pool1、rpn_bbox_pred、proposal1 至 proposal6 |
| hm_d_nw_sng | person、person_face，其余四个前景槽全零 | 30,688 B | 97 / 97 | data、conv1、inc3a/pool1、rpn_bbox_pred、proposal1、proposal2 |

`observations.<段名>.value.layer_name_offsets` 包含全部层名及各自的段内文本偏移。`hm_d_ddr` 独立出现 `CDNNManager`、`userConvLayer`、`DetectionOutputLayer` 与 `proposal0`。相机选择哪张网络以及实际识别质量属于机身运行问题。

## EEPROM 校准保护与备份

六段均保留整段 SHA-256。下表以 512 B 为观察窗口，每页末 2 B 单独统计。这一分页用于比较固定镜像，各段持久化记录的实际语义另行登记。

| 段 | 长度（B） | 起始连续零（B） | 非零字节数 | 全零页 / 总页 | 独立观测 |
|---|---:|---:|---:|---:|---|
| eep_ow_a、eep_ow_b | 各 131,072 | 510 | 各 5,578 | 各 53 / 256 | 两段逐字节相等。每段有 223 页的前 510 B 全零，这些页出现 171 种不同的两字节页尾。 |
| eep_adj | 131,072 | 28 | 234 | 243 / 256 | 首个非零字节位于段内 28，首 32 B 有定点校验。 |
| eep_fix | 131,072 | 512 | 31,665 | 101 / 256 | 首 512 B 全零，随后含非零数据，探针对首个数据窗口作精确字节校验。 |
| eep_act_a、eep_act_b | 各 2,048 | 510 | 各 1,538 | 各 0 / 4 | 两段逐字节相等。前 510 B 全零，段内 `0x1FE` 为小端 `0x1234`，余下 1,536 B 全 FF。 |

OW 首三页的 510 B 页体完全相同，页尾原始字节依次为 `e3 a5`、`f2 24`、`27 7f`。只依赖这 510 B、使用同一初始条件的算法会为三页给出相同结果。探针另核对全部页尾依序拼接后的 SHA-256。内层校验算法、页号参与方式、活动副本选择、通用头部魔数和在线 VA 均保留为 `UNKNOWN`。ACT 的 `0x1234` 只绑定到这两个镜像的固定位置。

### 页尾检验与名称比较例程

对 OW A、B 各自的全部 256 页复算 XMODEM、IBM-3740、ARC、MODBUS、KERMIT、IBM-SDLC。每种模型检查三种输入顺序，即 510 B 页体、LE16 页号接页体、页体接 LE16 页号，再按两种端序解释存储的页尾。模型参数及 `123456789` 的标准检验值登记在 JSON 中。A、B 各自实测得到相同计数。

| 模型与输入 | 两种页尾端序的结果 |
|---|---|
| XMODEM、ARC、KERMIT，仅页体 | 每种均命中 53/256 页，全部为页体和页尾都为零的页。在 223 个全零页体中命中 53/223，在 33 个非零页体中命中 0/33。 |
| IBM-3740、MODBUS、IBM-SDLC，仅页体 | 每种均为 0/256。 |
| 六种模型，页号置于页体之前或之后 | 24 种组合各为 0/256。 |

**原始二进制页号作为固定位置输入也有独立反例。** 固定长度、固定参数的 CRC 对输入位是仿射映射。若页体全零，且页号以原始二进制位放在固定位置，那么只改变其中两位得到的四个页号，其四个页尾异或应为零。页 0、1、4、5 满足这一输入条件，四个小端页尾却异或为 `0x66EE`。穷举所有二位组合和其余六位，得到 1,122 组全零页体，其中 1,047 组异或非零。进一步只取四个页尾均非零的组合，**581/581 组**均违反该关系。页号经过非线性映射、逐页种子和外部表属于该检验覆盖范围之外的情形。

六个 `eep_*` 名字各有 1 个 16 位 Thumb PC 相对取址编码。`eep_ow_a/b` 各另有 1 个 32 位候选。反汇编验证六处名称参数随后都经过跨指令集调用到同一 ARM 例程，其中可见从两个输入指针递增取字节、计算字节差和返回。登记的语义为**名称比较**，原厂符号名为 `UNKNOWN`。在 `program` 和五个 postboot 分段中搜索首三页页尾的连续六个字节，原序和逐半字交换序均为 0/6 个分段命中。现有证据支持保留原始页尾并逐页比对。

**备份单台机身时**，使用该机型已确认的只读服务或备份接口，对六个区域分别读取两次。给两批读回件保留同一机身标识、固件版本、区域名和原始长度。对同一区域的两次读回逐字节比较，分别计算 SHA-256，再对备份介质中的副本复算一次。A/B 各自保留。出现长度、摘要或字节差异时保留两份原始读回记录，暂停恢复。此处取得的是更新包模板。单台机身的出厂标定值、活动副本和内部校验仍需该机身的只读证据。

## 复验

在工作树根目录运行。默认依次查找本树的 `firmware/S1___V24.zip` 和已配置的外部固件路径，也可将 ZIP 作为位置参数。执行期间，分段明文仅存在于内存和解码器的私有管道。

```sh
/home/user/github-project/lumix/s1/.venv/bin/python -B research/probes/s1_abi_probe.py --key-file /home/user/github-project/lumix/S1/S1-key.txt
/home/user/github-project/lumix/s1/.venv/bin/python -B -m unittest -v test_re_abi_coproc
```

实际 ZIP 测试要求固件与密钥均可读，同时复算原始 ZIP 的 SHA-256，期望值为 `a4bb56afe92ce767b5d12b9a03d29482106ff9ee84106811a7d84a6b303d0883`。负例使用内存中的注册表副本、合成页面和网络头，覆盖错误密钥、错位的菜单锚点、模型层名偏移、长度越界和填充尾字节损坏。密钥扫描比较实际密钥的原始字节、十六进制写法和 Base64 表示，仅报告是否命中。[测试](../research/probes/test_re_abi_coproc.py)

2026-12-01 第一轮使用上述解释器和外部原厂 ZIP 运行，22/22 项测试通过，0 跳过。独立逐字节复核通过 74/74 个锚点，并用另一种名称记录遍历方式重现两个模型的 117/117、97/97 个层名及其偏移。

第二轮使用 `/usr/bin/arm-none-eabi-objdump`（GNU Binutils 2.47.20260726），通过匿名内存文件反汇编。31/31 项测试通过，0 跳过。独立逐位 CRC 实现对 36 种配置逐页复核，一种合成的已知 CRC 正例命中 256/256，翻转一页的尾位后降至 255/256。六个主机分段的高位字频和 46 B 共同前缀也经另一种遍历复算。v2 投影回 v1 后的 JSON 字节 SHA-256 与第一轮相同，均为 `16cff82585ab4cf9f3887e219dd61aa1aacf53f31893d2ff247f2c9060fbaba8`。工作树 36 个普通文件中，密钥扫描命中 0 个文件。

第三轮对原厂 ZIP 运行指定命令，**44/44 项测试通过，0 跳过**。实像负例验证了互换图形入口、篡改 LUT 尺寸或代码摘要、缩短 FF 后缀都会使探针报出差异。v3 投影回 v2 的 JSON 字节 SHA-256 为 `e774c0e09a87960a3e60e51e9aa9607186f6043cb862b7e209a298586c577dfa`，与第二轮原件相同。工作树仅新增四个交付文件，36 个普通文件的密钥扫描为 0 命中。
