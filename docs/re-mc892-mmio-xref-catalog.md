# MC892 V2.40 全固件 MMIO 交叉索引

四个核心段和四个启动辅助段共扫描 **28,803,072 字节**。索引保留 **893 个 4 KiB 页**、**671 个 64 KiB 大区**和 **294 个 ThreadX 任务入口**。387 页有局部指令解码证据。接入 JPEG、PVC SDIO 和 JPD 部分控制窗后，索引筛出 **56 页**有效读写缺口。R5-F 记录的故障读 `program` VA `0x00268A5C → 0x7F100008` 由 P6-B 的 HDMI 专用状态窗口覆盖。 [结构化目录](../registry/mc892_mmio_catalog.json) · [R5-F 故障现场](re-mc892-osd-sd-input.md)

## 扫描账本

| 段 | 链接或入口基址 | 扫描字节 | 总线区间对齐字 | 已核对指令引用 | 待定指令引用 | 指针表项 | 触及页 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| program | `0x00130000` | 14,811,136 | 45,291 | 4,726 | 3,453 | 1,105 | 452 |
| postboot1 | `0x00F50000` | 4,718,592 | 23,608 | 215 | 374 | 3 | 394 |
| postboot3 | `0x013F0000` | 8,257,536 | 18,711 | 354 | 455 | 12 | 36 |
| postboot5 | `0x01BF0000` | 917,504 | 9,939 | 417 | 32 | 0 | 25 |
| loader1 | `0x00000000` | 4,096 | 33 | 66 | 37 | 4 | 9 |
| loader2 | `0x00000000` | 38,912 | 254 | 254 | 239 | 106 | 49 |
| loader3 | `0x00000000` | 49,152 | 212 | 150 | 133 | 38 | 35 |
| dram_sleep | `0x70028000` | 6,144 | 59 | 60 | 58 | 33 | 30 |
| 合计 | | 28,803,072 | 98,107 | 6,242 | 4,781 | 1,301 | 893 去重 |

范围为 `0x70000000..0x7FFFFFFF`。文件扫描覆盖全部八段。`program+0xB4D948` 的五行 LOAD 描述符与指令中的表地址互证，三个核心 postboot 的 LOAD 头分别校验。loader1 的 `+0x6AC..+0x83F` 按 SRAM `0x70029D00` 报告 VA。loader2 的 `+0x1800` 起主体按 `0x7B100000` 报告 VA。索引也利用已验证的启动 scatter 复制表解析运行地址指回固件中指针初值的情况。 [LOAD 验证器](../research/probes/s1_updater_map.py) · [冷、热启动装载证据](re-mc892-qemu-boot.md)

### 证据等级

- `DISASM_VERIFIED` 从已知入口、硬件锚点或候选函数序言建立局部指令边界，再用 Capstone 5 核对具体指令。表中按段、指令位置、目标、种类及宽度去重。序言推断得到的 `context_va` 用于导航。完整间接调用图、全局可达性和真实执行次数为 `UNKNOWN`。
- `DECODED_CANDIDATE` 编码和操作数通过核对，局部指令边界仍有歧义。原始代码与常量混排，因此候选记录可能包含偶合。确认层记录了 133 处 A32 MOVW/MOVT，Thumb-2 该形式由合成测试覆盖。
- `POINTER_ARRAY_CANDIDATE` 至少三个不同的四字节对齐值在连续字中指向同一 64 KiB 大区。单个对齐值及未达此门槛的结构由 `query-mmio --raw` 返回，证据名为 `ALIGNED_WORD_HIT`。
- `LDR_*`、`MOV*` 和 `*_POINTER_*` 标示取址。索引表记录所见可能表项，运行期下标及可写表的最终值为 `UNKNOWN`。`READ_*`、`WRITE_*` 来自局部寄存器传播后可解析的访存操作数，并带访问宽度。传播在短指令窗内处理立即数加减、寄存器传递、固定指针槽和条件分支的顺序路径。跨调用值域、任意寄存器索引、动态配置和长链运算仍有漏检空间。
- 字串查询覆盖四个核心段中以 NUL 结尾的 ASCII。支持文字池、MOVW/MOVT、ADR 和对齐指针字的交叉索引。`nearby_label.xref_va` 有值时对应邻近代码的字串引用，空值表示物理邻近。源码路径、模块样式名和日志格式串用短标签表示。

## QEMU 覆盖和缺口

| 4 KiB 分类 | 页数 |
| --- | ---: |
| `MODELED_SPECIFIC` | 53 / 893 |
| `MODELED_GENERIC_BANK` | 64 / 893 |
| `UNMODELED_FAULT_RISK` | 776 / 893 |

解析 127 个板模窗口，按确切起点、长度和访问宽度计算覆盖。专用 overlay 优先于通用 bank。总线区间内的 SRAM 和 loader2 片上 RAM 在窗口类型中标为 `RAM`，在三类覆盖汇总中计入通用映射。页类别用最强可用证据，依次取已解析读写、已核对取址、指针表和待定指令。同层引用有未覆盖项时将该页标为风险。目录记录 280 页有未覆盖的已核对引用，56 页有未覆盖的有效已解析读写。 [板模注册](../qemu/mc892_board.c) · [硬件基线](../registry/mc892_hw_map.json)

DWC3 的窗口为 `[0x7C200000, 0x7C270000)`。五个 4 KiB JPEG 窗覆盖八段索引内 252 条已解析读写。JPD 部分控制窗 `[0x7C156000, 0x7C156054)` 另覆盖 29 条访问，窗外保留 10 条编码表写入证据。PVC SDIO 窗 `[0x7C304000, 0x7C305000)` 已纳入板模窗口表。Linux 驱动契约中的 PVC SDIO 读写由单独的驱动分析记录。 [DWC3 声明](../qemu/mc892_dwc3.h) · [JPEG 证据](re-mc892-mmio-top15-semantics.md#可复查的归属路径) · [无线驱动契约](re-mc892-wifi-sdio-contract.md)

P6-B 将 HDMI 状态 `0x7F100008` 和 `lcd_sys_status` 的 `0x7C00011C` 注册为专用窗口。HDMI 控制和时序寄存器 `0x7F100310`、`0x7F100330`、`0x7F100334` 由通用窗口覆盖。LCD 面板页 `0x7F0E8000` 的 6 条已解析读写均由通用窗口覆盖，整页归为 `MODELED_GENERIC_BANK`。

| 4 KiB 缺口 | 未覆盖读写 | 出现段 | 代表性指令 VA / 局部入口 VA |
| --- | ---: | --- | --- |
| `0x7C00E000` | 106 | program | `0x00602414 / 0x006023F8` |
| `0x7C094000` | 63 | program | `0x004FD0A4 / 0x004FD098` |
| `0x7C185000` | 61 | program | `0x00333D64 / 0x00333D5C` |
| `0x7C098000` | 57 | program | `0x004FD6AE / 0x004FD6A2` |
| `0x7C00F000` | 51 | program | `0x00600A2E / 0x006009DA` |
| `0x7C00C000` | 46 | program | `0x00600C1A / 0x00600B70` |
| `0x7C078000` | 46 | program | `0x00517018 / 0x00516FDE` |
| `0x7C181000` | 46 | program | `0x0032DE9E / 0x0032DE96` |
| `0x7C194000` | 39 | program | `0x0032814E / 0x00328110` |
| `0x7C0A2000` | 33 | postboot3 | `0x015DD2A4 / 0x015DD294` |

未覆盖读写最多的三个 64 KiB 大区是 `0x7C000000`（211）、`0x7C180000`（191）和 `0x7C090000`（120）。`0x7F100000` 页仍有 26 条未覆盖的已解析读写，整页归为 `UNMODELED_FAULT_RISK`。表中热度按静态指令数计算。

### 七个复核锚点

| 地址 | 代表性指令 VA | 证据 | 分类 |
| --- | --- | --- | --- |
| `0x7F100008` | `0x00268A5C` | 读取四字节，随后测试 bit 5。由 `mc892.hdmi-link-status` 覆盖 | `MODELED_SPECIFIC` |
| `0x7C168000` | `0x003693BC` | 取 DMP 基址 | `MODELED_SPECIFIC` |
| `0x7C050C00` | `0x00485116` | 取显示管线层基址 | `MODELED_GENERIC_BANK` |
| `0x7F052000` | `0x002D5126` | PL011 基址表中第 3 项，原址 `0x00DCE5C8` | `MODELED_SPECIFIC` |
| `0x7B000400` | `0x004C4754` | 读 APU0 共享字 | `MODELED_SPECIFIC` |
| `0x7C300000` | `0x0029C05A` | SD 基址表读，原址 `0x007C6DEC` | `MODELED_SPECIFIC` |
| `0x7C200000` | `0x002F42D6` | 取 DWC3 基址，由 `mc892-dwc3` 覆盖 | `MODELED_SPECIFIC` |

## 查询速查

从项目根目录运行。构建需要现有的 Node、GNU ARM objdump 和系统 libcapstone 5。常用地址、缺口和任务查询直接读目录。重建、字串搜索和 `--raw` 在内存中读原厂镜像。

```sh
PY=/home/user/github-project/lumix/s1/.venv/bin/python
"$PY" -B research/probes/s1_re_index.py build-catalog --out registry/mc892_mmio_catalog.json
"$PY" -B research/probes/s1_re_index.py query-mmio 0x7F100008
"$PY" -B research/probes/s1_re_index.py query-mmio 0x7C168000 --page
"$PY" -B research/probes/s1_re_index.py query-mmio 0x7C16
"$PY" -B research/probes/s1_re_index.py query-mmio 0x7C300000 --raw
"$PY" -B research/probes/s1_re_index.py unmodeled --confirmed --limit 10
"$PY" -B research/probes/s1_re_index.py unmodeled
"$PY" -B research/probes/s1_re_index.py query-str 'Sddr_UHS2GetGeneric' --literal
"$PY" -B research/probes/s1_re_index.py query-str '(ERROR|ASSERT).*SD' --ignore-case --limit 20
"$PY" -B research/probes/s1_re_index.py task-profile uiTSK001
"$PY" -B research/probes/s1_re_index.py task-profile all --span 0x100
"$PY" -B -m unittest -v test_re_index
```

任务索引重放注册调用，核对 294 个配置的冻结摘要。`task-profile` 默认从真实入口向后查 256 字节，返回同指令集的引用、栈大小和邻近标签。独立字串标签缓存入口后 1 KiB 内的代码引用。入口附近没有记录时返回空数组，也保留入口和栈配置。 [RTOS ABI 基线](../registry/mc892_rtos_abi.json)

JSON 的 `pages_4k`、`areas_64k` 保存段、精确页内或区内偏移及分级计数。`samples` 指向页内代表性引用行，`ref_span` 给出半开区间；区域的引用行可从其 4 KiB 页取得。`ref_data` 是引用行 JSON 的 zlib 压缩和 Base64 编码，列名来自 `ref_columns`。解包获得地址、段内偏移、证据等级和字串 ID。`input_sha256` 固定生成时对应的现有注册表和模型 C/H 源。目录、工具输出和测试中解包的引用行通过原始字节、十六进制、Base64 密钥表示的内存泄漏检查。固件明文保留在进程内。
