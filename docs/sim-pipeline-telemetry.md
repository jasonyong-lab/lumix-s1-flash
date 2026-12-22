# 仿真成像管线 3D LUT 布局与内存访问遥测报告

## 1. 机读核心指标

- `IMAGE_LOAD_BASE`: `0x130000`
- `LUT_GRID_SIZE`: `UNRESOLVED`
- `LUT_PIXEL_FMT`: `UNRESOLVED`
- `LUT_AXIS_ORDER`: `UNRESOLVED`
- `LUT_BUFFER_ADDR`: `UNRESOLVED`
- `WRITER_HOTSPOT_PC`: `UNRESOLVED`
- `READER_HOTSPOT_PC`: `UNRESOLVED`
- `CACHE_SYNC_SITE`: `0x26cddc`
- `PROTOCOL_TABLE_OFFSET`: `0x1c66ca0`
- `BUFFER_SHARING_MODE`: `UNRESOLVED`

`PROTOCOL_TABLE_OFFSET` 记录 postboot5 的 ISO 15740 PTP 标准操作码跳表起点。它在 `rtos_low` 内偏移 `0x1c66ca0`，对应 `postboot5+0x76ca0`，替代原字段记录的 `0x1158658` 内部命令表。第 2 节保留内部表的历史取证，第 7 节给出新字段的指令证据。

## 2. 原始证据索引

| 指标 | 证据文件路径（`/tmp/sim_diag/...`） | 关键数值摘录 |
|---|---|---|
| `LUT_GRID_SIZE` & `LUT_BUFFER_ADDR` | `/tmp/sim_diag/static_grids.json`、`/tmp/sim_diag/logical_nand_grids.json`、`/tmp/sim_diag/ram_grids.json`、`/tmp/sim_diag/grid_scan_summary.json` | 物理 NAND、去除页备用区后的逻辑 NAND 和稳态六个 RAM 采集窗口各检出 0 个网格。前 5 项偏移、节点格式、轴序和缓冲区基址均为 `UNRESOLVED`。 |
| `WRITER_HOTSPOT_PC` & `READER_HOTSPOT_PC` | `/tmp/sim_diag/gdb_connectivity.log`、`/tmp/sim_diag/write_profile.json`、`/tmp/sim_diag/read_profile.json`、`/tmp/sim_diag/boot_read_profile.json` | GDB 连通并读到四核状态。稳态读写和复位入口读观察点均缺候选地址，状态为 `NOT_RUN`。PC、LR、调用栈和访问计数均未采集。 |
| `CACHE_SYNC_SITE` | `/tmp/sim_diag/phase0c/ram_xref_report.json` 的 `cache_sync_sites`、同目录 `disassembly.txt`。历史编码普查见 `/tmp/sim_diag/static_audit.json` 和 `program_audit.json`。 | 稳态快照中有 8 个带邻近同 ISA DSB 的候选。字段采用 RTOS `program` 的 `0x26cddc`，Thumb-2 `DCCMVAC` 后每轮地址加 64 B，`0x26cde4` 回跳。循环退出后执行 `DMB SY`，附近的 `DSB SY`（`0x26cda4`）位于前一个例程。与 LUT 访问的关联为 `UNRESOLVED`。 |
| `PROTOCOL_TABLE_OFFSET` | `/tmp/sim_diag/phase0c/ram_xref_report.json` 的 `protocol_tables` 和 `protocol_review`、同目录 `disassembly.txt`。历史模式扫描见 `/tmp/sim_diag/static_audit.json` 和 `program_audit.json`。 | `0x1158b08` 为 `rtos_low` 窗口内偏移，亦为该槽的 PA。对应 `postboot1+0x208b08`，是已复核记录中首个标准操作码槽。步幅 12 B，指针字段 +4，16 槽内覆盖 8/8 种操作码，7 个不同 Thumb 目标均查到代码入口。协议调用与 LUT 归属仍为 `UNRESOLVED`。 |

## 3. 运行路径与后续建议

- 实际执行路径：`Path B`。在 `main@e04be2d` 上用 QEMU 8.2.2 和 V2.40 零 shim NAND 冷启动。同一实例在启动后 0.073 s 和 60.060 s 暂停采样，每次采集六个窗口、共 608,321,536 B，随后恢复执行。QMP 属性清单里没有照片风格选择项，正常 UI 内的切换路径未验证。快照、内存地图、摘要和回收记录见 `/tmp/sim_diag/qemu_capture.json`、`/tmp/sim_diag/mtree_steady.txt`、`/tmp/sim_diag/qom_properties.json`、`/tmp/sim_diag/snapshot_sha256.json`。
- `LUT_RT_MAX_TABLE_BYTES` 维度建议（17³ = 29,478 B，33³ = 215,622 B）：保留当前每表 29,478 B 的 17³ 工程默认值。等运行时确认 33³ 且平台具备三个缓冲区合计 646,866 B 的空间后，再启用 215,622 B。容量按每节点 6 B 计算，见 `/tmp/sim_diag/lut_capacity.json`。
- LUT 网格扫描要求三个可分离单调轴及逐行字节匹配。该扫描的候选列表为空，通道联动的网格和采样时点外的瞬时数据不在覆盖范围内。LUT 缓冲区、观察点序列与跨模式共享待解析。运行期关联验证需要可复现的照片风格切换路径或经独立核对的 LUT 地址。
- 装载基址口径：`0x130000` 是客体 RTOS `program` 基址。第 60 秒快照从该地址起的首个 2 KiB 页与 NAND 一致，整段有 7,167/7,232 页一致。原始物理 NAND 文件的扫描坐标以 `0x0` 为起点，按该坐标记录静态命中偏移。基址、分区和校验记录见 `/tmp/sim_diag/sim_env.json`、`/tmp/sim_diag/nand_layout.json`、`/tmp/sim_diag/program_mapping.json`。

## 4. 任务 C 稳态 RAM 取证

- 复用任务 B 的六个 60.060 s 物理窗口，六份 SHA-256 均匹配。窗口基址、范围偏置与页表字见 `/tmp/sim_diag/phase0c/ram_windows.json` 和 `/tmp/sim_diag/phase0c/mapping-evidence.json`。
- 索引得到 26 条完整 C 字符串和 10 个对齐的绝对地址引用。文件模式 `\????????.VLT` 在 `0x140b900`，0 处绝对地址引用。Linux 高内存有 8 条 PhotoStyle 字符串，32 位虚拟映射待解析。另记录三处 RTOS PhotoStyle／ViewAssist 关键字字节位置，前缀的 NUL 边界待确认。地址、字节上下文和未确认的关键字位置见 `/tmp/sim_diag/phase0c/ram_xref_report.json`。
- 协议索引保留 341 个满足操作码、步幅和地址范围门槛的布局候选。逐项复核排除 303 个含填充区目标的布局、35 个含启动例程地址或数据字段的布局。两项是同一记录表的交错子集，`0x1158b08` 的 12 B 记录得到 Thumb 函数入口佐证。运行时 PTP 分派与缓存循环执行均待观察。摘要见 `/tmp/sim_diag/phase0c/summary.md`。

## 5. 任务 D 协议分派、缓存边界与字符串取址

- 从 `0x1158b08` 按 12 B 槽、操作码 `0x1000–0xffff` 和连续两个非法槽停止的规则展开，得到 `[0x1158b08, 0x115abd8)`。有效槽 699 个，其中 `0x1xxx` 264 个、`0x9xxx` 0 个、其他 435 个。内部跳过 `0x1158b5c` 的 `0x0053` 槽。原始 handler 指针范围为 `0xf5e215–0x1099c25`，清除 Thumb 位后 699/699 落在 postboot1 链接 VA `[0xf50000, 0x13d0000)`。
- 反汇编核对了三个子表基址 `0x115696c`、`0x1156b10`、`0x1158658`。同构记录区为 `[0x115696c, 0x115b1a8)`，共 1,541 槽。操作码分派从 `0x1158658`（`rtos_low` 偏移，`postboot1+0x208658`）扫描至 `0x115b19c` 的 `0xffff` 哨兵。该子表共 924 槽，含 279 个 `0x1xxx`、0 个 `0x9xxx` 与哨兵。924/924 个 handler 目标落在 postboot1 链接 VA，原始指针范围为 `0xf5a281–0x1099c93`。
- 分派例程入口 `0xf5fe06`。`0xf5fe68` 读取 16 位操作码，`0xf5fe6c` 从常量池 `0xf6011c` 装入子表基址。`0xf5fcf8` 逐 12 B 查找，`0xf5fe74` 读取槽内 `+4` 指针，`0xf5fe7e` 执行 `BX r0`。另有两处以同表为源的 `BLX r0`，位于 `0xf5fea4`、`0xf5fecc`。分派的运行期触发为 `NOT_RUN`。
- 缓存范围清理例程 `clean_dcache_range` 的入口为 `0x26cdc4 PUSH {r3, lr}`，退出为 `0x26cdfc POP {r3, pc}`。`r0` 为起始 MVA，`r1` 为字节长度，`0x26cdd8` 将其转换为排他结束地址。`0x26cddc` 对 `r0` 执行 `DCCMVAC`，每轮步进 64 B，循环退出后在 `0x26cde6` 执行 `DMB SY`。LUT 缓冲区归属仍为 `UNRESOLVED`。

| 物理锚点 | 字符串边界与内容 | 核实的 Thumb PC 相对取址 |
|---|---|---|
| `0x140b900` | `0x140b900`–`0x140b90d`（末端 NUL），`\????????.VLT` | `0x140b6fe ADR r2`，`0x140b704 BL 0x4cb5f4` |
| `0x1c1721c` | `0x1c1721c`–`0x1c1722d`，`"PhotoStyle[IN] : "` | `0x1c16e70 ADR r0`，下一条为 `NOP.W` |
| `0x1c18d24` | `0x1c18d24`–`0x1c18d36`，`"PhotoStyle[OUT] : "` | `0x1c1894e ADR r0`，下一条为 `NOP.W` |
| `0x56c95d` | `0x56c958`–`0x56c985`，`AVIO_ViewAssistSet(output:%d type:%d id:%d)\r\n` | `0x56c8e4 ADR r1`，`0x56c8ea NOP.W` |

- 四个字符串邻域均未检出对齐指针字或 Thumb-2、ARM32 `MOVW/MOVT` 构造。四处 ADR 周围各 ±2048 B 中，只有 ViewAssist 邻域出现特征值 17。`0x56c2cc` 的 `MVN.W r0, #17` 实际写入 `0xffffffee`，`0x56c2ce` 和 `0x56c84a` 分别为这条取反指令和 `0x56c848 LDRH.W` 的后半字。4913、35937、29478、215622、33、4095 和 1023 在四个邻域均为 0 处命中。网格尺寸仍为 `UNRESOLVED`。
- 六份 60.060 s 快照 SHA-256 均与任务 C 一致。Python 3.9.23 下诊断单测 46/46 通过。原始字节、扫描结果和指令见 `/tmp/sim_diag/phase0d/deep_probe_report.json`、`/tmp/sim_diag/phase0d/summary.md`、`/tmp/sim_diag/phase0d/instruction_refs.txt`、`/tmp/sim_diag/phase0d/cache_fn_bounds.txt`。

## 6. 任务 E PC 相对寻址、函数切片与协议语义

- `0x1158658` 是 postboot1 的内部命令分派表。调用者 `0xf600a4` 进入 `0xf5fe06`，后者在 `0xf5fe68` 读取内部上下文的 `+8` 半字，从 `0xf6011c` 装入表址，沿每槽 12 B 线性查找，从命中槽 `+4` 读取处理器并跳转。924 个码值各异，范围包含 `0x0000` 与 `0xffff` 哨兵。最长物理连续递增段是 `0x3005–0x3029`，共 37 槽。历史第 2 节的“标准操作码槽”指与 PTP 标准编码数值重叠的内部槽。样本 `0x1001`、`0x1002` 分别指向 `0xfeda86`、`0x106f294`，具体内部命令名待核实。 [PTP 标准码值](https://learn.microsoft.com/en-us/windows-hardware/drivers/image/ptp-required-commands)
- 同一快照的 postboot5 在 `0x1c66c76` 从 PTP 命令记录 `+6` 读操作码，并于 `0x1c66c9c` 使用 `TBB` 分派。`GetDeviceInfo`（`0x1001`）经 `0x1c66daa` 选择三个能力数组，快照地址为 `0x1c96280`、`0x1c962ac`、`0x1c96350`。`OpenSession`（`0x1002`）经 `0x1c66dd6` 调用 `0x1c65ee4`，读取事务号和会话号，分支写入 `0x2001`、`0x201d` 或 `0x201e`。PTP/IP 操作请求与应答日志分别由 `0x1c0eeae`、`0x1c0eecc` 取址。ASCII `PictBridge` 搜索为 0 条，`0x1c5bcf4` 的 USB PID 选择代码可定位 `0x2374` 默认分支和模式 3 的 `0x2382` 分支。运行时事务为 `NOT_RUN`。 [USB 接口对应关系](re-mc892-linux-ipc-usb.md)
- `0x140b6fe` 由 `0x140b6a8` 内的文件名分支取 `\????????.VLT`，`0x140b704` 调用格式化包装 `0x4cb5f4`。该包装调用 `0x54f5ce`、`0x54f5f4`，并在 `0x4cb616` 通过栈装载 PC 返回。PhotoStyle IN 和 OUT 分别在 `0x1c16806–0x1c18204` 和 `0x1c18208–0x1c19918`，各自从锚点取日志文本后执行 `NOP.W`。ViewAssist 包装 `0x56c8d8–0x56c904` 对 output 0、1 尾跳至 `0x56c3ae`，其余值直接返回。
- `0x56c59e` 取址 `AVIO_ReadLUTFile` 日志。`0x56c632` 解析尺寸行，`0x56c646`、`0x56c64a` 检查 17、9，三个循环共用该边长。17³ 路径跳过任一坐标为奇数的输入点（`0x56c6a8–0x56c6d6`），对保留点将三个坐标分别右移一位（`0x56c8c2–0x56c8d6`）。用快照中的映射 `0xb74a44` 和基址偏移表 `0x2823424` 复算，729 个保留点覆盖索引 0–728 各一次。解析器写 4 B 头 `beef 0001`（两个 LE16），再按 4 B/点写入打包 RGB，每通道取高六位。槽位 `0x26ce100–0x26ce10c` 指向 `0x166c00`、`0x167800`、`0x168400`、`0x169000`。60.060 s 快照中四份对应头和节点区均为零。ViewAssist 文件解析布局已有静态指令证据，机读字段中的运行时活动缓冲区、模式间共享和成像管线口径仍为 `UNRESOLVED`。
- Python 3.9.23 下诊断单测 64/64 通过，六份快照 SHA-256 均与任务 C 一致。逐半字扫描获得的是地址引用候选，内联数据可能被线性反汇编解码为指令。分布与槽样本、字符串引用、五个函数切片以及人工判读清单见 `/tmp/sim_diag/phase0e/table_0x1158658_audit.json`、`/tmp/sim_diag/phase0e/pcrel_string_xrefs.json`、`/tmp/sim_diag/phase0e/slices/` 和 `/tmp/sim_diag/phase0e/review.md`。

## 7. 任务 F 的 PTP 分派、ViewAssist 提交与 PhotoStyle 控制流

Python 3.9.23 下诊断单测 73/73 通过。复用 60.060 s 的六份稳态 RAM 窗口，SHA-256 均与任务 C 一致。以下地址和控制流来自快照字节及 ARM/Thumb 反汇编。PTP 事务、LUT 上传和 PhotoStyle 生效的运行测试均为 `NOT_RUN`。

### PTP 跳表和能力数组

`postboot5` 代码窗口为 `[0x1bf0000, 0x1cd0000)`。对 `0x1c66daa`、`0x1c66dd6` 的反向扫描命中 0 个 `BL/BLX` 和 0 个对齐绝对指针。共同分派函数从 `0x1c66bbc` 进入，在 `0x1c66c76` 取命令记录 `+6` 的半字，并在 `0x1c66c9c` 执行 `TBB [pc, r0]`。索引为 `opcode−0x1001`，`[0x1c66ca0, 0x1c66cb0)` 的 16 个表项各占 1 B，目标为 `0x1c66ca0 + 2 × 表项`。首两项 `0x85/0x9b` 分别到达 GetDeviceInfo 分支 `0x1c66daa` 和 OpenSession 分支 `0x1c66dd6`。后者再调用 `0x1c65ee4`，根据请求与当前会话写入 `0x2001`、`0x201d` 或 `0x201e`。

分派器还用比较树处理间隔较大的码值。在 `0x1c66d22` 有第二张 1 B 步幅的跳表 `[0x1c66d26, 0x1c66d37)`，索引为 `opcode−0x9402`。其中 `0x9402` 在到达跳表前由 `0x1c66c80` 单独分流，`0x9407` 表项目标为默认应答 `0x2005` 的分支。三个能力数组中共 7 个不同的厂商码，均可沿比较树定位处理器。完整跳表、核心汇编及各厂商码目标见 `/tmp/sim_diag/phase0f/ptp_dispatch_refs.json`。

| 能力数组 | 构造器复制长度 | `0x1xxx` | `0x9xxx` |
|---|---:|---|---|
| `0x1c96280` | 32 B | `1001–100a, 100c, 100d, 1014, 1015, 1016, 101b`（16） | 0 |
| `0x1c962ac` | 44 B | `1001–100b, 100f, 1010, 1014, 1015, 1016, 101b`（17） | `9801, 9802, 9803, 9805`（4） |
| `0x1c96350` | 40 B | `1001–100b, 100f, 1014, 1015, 1016, 101b`（16） | `9102, 9103, 9104`（3） |

第一组的复制区无哨兵，顺序扫描直到 `0x1c962d6` 的零时读到 43 项，包含 6 个相邻格式码及下一组的 21 个操作码。另两组的复制区各含 1 个尾零。`ptp_capabilities.json` 保留原始哨兵扫描和三组实际复制边界。

`Operation_Request_cb` 是 `0x1c0edda` 中事件 `0x0d` 的分支，从 `0x1c0ee9c` 复制参数，在 `0x1c0eeaa` 以类型 7 调用 `0x1c691a4`，并于 `0x1c0eeae` 取日志字符串。类型 7 跳到 `0x1c68f5c` 并经 `0x14e54e8` 投递 `0x92`。该投递到 `0x1c66bbc` 的队列消费边仍为 `UNRESOLVED`。

### ViewAssist 提交和寄存器

`0x56c3ae` 与 8 个一跳调用目标合计检出 0 个高地址 literal 和 0 次已定位的 MMIO 写入。`0x56c3dc` 读 `0x26ce110` 为首的输出状态槽。文件解析器的入口为 `0x56c58e`，`0x56c59e` 为日志取址，函数体延伸至 `0x56c8d6` 并共用 `0x56c55e` 恢复返回。解析器从 `0x56c770` 读 `0x26ce110`，再减 20 B，并用槽号 1–4 读 `0x26ce100–0x26ce10c`。类型 1 设置分支经 `0x56c4e2 → 0x56c906` 取同组槽指针，跳过 4 B 头并在 `0x2823434` 建立八条描述符。槽 1–4 的 RAM 指针依次为 `0x166c00`、`0x167800`、`0x168400`、`0x169000`。

`0x56c558 → 0x2bebc0 → 0x29bc84` 发送带 68 B 描述符的 `0x14` 显示命令。接收侧 `0x29be5c → 0x2bed4c → 0x2bec08` 保存描述符，`0x2b6ebe → 0x2bedb8` 或同组输出分支经 `0x2f63b4` 到 `0x48ac90`。`0x48acb0` 写 `1+2×bank`，`0x48acca` 按 4 B 步进写入八组点，`0x48ace0` 清除选择。八组点数为 `125/100/100/80/100/80/80/64`，共 729 个点。快照上下文解析出的显示写地址如下。

| 显示上下文 | bank 选择寄存器 | 数据窗基址 | 最长组末字地址 |
|---|---|---|---|
| 0 | `0x7c050b00` | `0x7c051e00` | `0x7c051ff0` |
| 1 | `0x7c052b00` | `0x7c053e00` | `0x7c053ff0` |
| 2 | `0x7c058b00` | `0x7c05a600` | `0x7c05a7f0` |

上下文 0–2 的条件门控回调还分别写 `0x7c0150dc`、`0x7c0150e0`、`0x7c0150e0`。通用上下文 3 有 `0x7c054b00` 与 `0x7c055e00` 两个地址，此 ViewAssist 包装器的输出 0/1 对应上下文 0/1/2。QEMU 平坦内存图登记了 `0x7c050000` 起的显示配置窗，`0x7c05a600` 来自固件上下文。主 ISP 配置基址与上述显示窗的关系为 `UNRESOLVED`。取值和写点见 `/tmp/sim_diag/phase0f/avio_mmio.json`。

### PhotoStyle 入参和色彩字符串

内部事件 `0x01000070` 通过 `0x1c0739c` 的偏移表项到 `0x1c0758a`，再由 `0x1c0758c` 调 `0x1c16806`。在该例程内，`TBH` 表 `0x1c1698a` 将 `[请求+0x38]` 中的本地 ID `0xdb`、`0xdf` 都分派至 `0x1c16e6c`。后者保存本地设置索引 `6`，并在 `0x1c16e70` 引用 `PhotoStyle[IN]`。请求 `+0x0c` 的值 0/1 区分取设置与解析输入的分支。输入分支写 `[r7+0x40]` 指向的结构，含参数和逐字段有效标记。在 `0x1c16cf0, 0x1c170f0)` 中复核 7 处字符串引用和 4 处调用。`0x145e224 → 0x4cba68` 清零 64 B，`0x1c32a98` 两次读取状态，`0x1c0f6f0` 从 23 项的 8 B 记录表查键值并回填参数。

随后 `0x1c1710a/0x1c17116` 拷贝 144 B 和 128 B 供 `0x1c1632c` 比较。该函数调用 `0x1c1b1b4` 比较已标记的字段，差异结果存入设置块 `+0x94`。共用通知路径 `0x1c181de → 0x1c06fb8` 检查回调槽 `0x55252b0`，稳态快照该槽为零。另有共用应答路径，经 `0x1c3e052`、`0x1c3671e`、`0x1c365c8` 向 `postboot1` 跳板 `0xffb154` 交付 488 B 事件，随后由 `0x299daa → 0x296190 → 0x296d96` 提交。PhotoStyle 参数最终生效的核心处理器及通向内部表 `0x1158658` 的数据边仍为 `UNRESOLVED`。局部取址和下层调用见 `/tmp/sim_diag/phase0f/photostyle_local.json`。

在 `rtos_low`、`sram`、`loader2_body` 得到 56 条关键字字符串，复核 12 条带 PC 的 Thumb `ADR/LDR-literal` 记录，内容为 PhotoStyle、Cinelike 诊断和菜单 XML。`Gamma` 和 `YCC` 有字符串命中，Thumb 直接取址命中均为 0。`ColorMatrix`、`ColMat`、`COL_MAT`、`ColorLut`、`3D_LUT`、`LUT3D`、`PictStyle` 和 `PICT_STYLE` 的字符串命中均为 0。12 条带 PC 的全量记录、三路复跑命令、门禁及工作区收据见 `/tmp/sim_diag/phase0f/summary.md`，原始切片和机读记录位于同目录。

## 8. postboot5 PTP 分派契约与 0x7c 外设普查

Python 3.9 诊断单测 88/88 通过。任务 C 的六份 60.060 s 快照复核 SHA-256 全部一致。PTP 事务、寄存器写入和 PhotoStyle 生效的运行验证为 `NOT_RUN`。

### PTP 分派和传输

`0x1c66bbc` 从 `0x0562dce0` 读长度、类型、Opcode、TransactionID 与参数，偏移依次为 `+0/+4/+6/+8/+0xc/+0x10/+0x14/+0x18/+0x1c`。 `0x1c6730a` 从外层描述符 `+4` 取得源缓冲，发送描述符 `0x0562dd40` 也用 `+4/+8` 保存缓冲与长度。默认分支 `0x1c66d9a` 装入 `0x2005`，`0x1c66d9e` 写响应记录 `+6`。GetDeviceInfo 的 Data-IN 由 `0x1c65fac/0x1c66398/0x1c66770` 构造并投递 `0x81039`。SendObjectInfo 的 `0x1c6543a` 发起 `0x8103b` 接收，接收设置为 `0x1c68dde` 或 `0x1c6929a → 0x1c4f26e`。OpenSession 由 `0x1c65ee4` 填响应，经 `0x1c5e914` 投递 `0x8103a`。共用队列包装器为 `0x14e54e8`。

postboot5/postboot1 对分派入口的直接 Thumb `BL/BLX` 和对齐绝对指针均为 0。postboot5 有两条尾跳 `0x1c670d0`（事件 `0x81037`）和 `0x1c5d442`（事件 `0x81050`）。PTP/IP 的操作回调经 `0x81061 → 0x81037` 静态接入。三个能力数组分别有 2/2/4 处加载。 `0x1c96280` 用于默认分支，`0x1c962ac` 受会话状态 `+0x10=5` 控制，`0x1c96350` 受模式状态 `+6=3` 控制。USB 配置模式 3 的 PID 为 `0x2382`，可与后者建立静态模式关联。USB bulk 到分派器的生产边和三表的传输独占归属为 `UNRESOLVED`。

完整反汇编、调用者、传输包装器和地址来源见 [PTP 契约 (`/tmp/sim_diag/phase0g/ptp_contract.md`) 与 分派切片 (`/tmp/sim_diag/phase0g/slices/ptp_dispatch_0x1c66bbc.txt`)。

### 0x7c 外设普查

`program` 和 `postboot1` 找到 4,731 个对齐候选池字。1,214 个 Thumb LDR 引用满足局部入口与返回路径校验，覆盖 15 个 64 KB 块。792 个仅有原始编码或局部路径未闭合的命中保存在 JSON。共 99 个 256 B 窗同时加载外设值、含 STR/STRH 与特征常量。进一步要求从回跳目标可经该 store 回到分支后，命中 10 个窗、10 个候选入口。筛选检出循环内写入，寄存器用途仍需数据流核对。

| 64 KB 块 | 引用 PC | 唯一偏移 | program | postboot1 |
|---|---:|---:|---:|---:|
| `0x7c000000` | 231 | 55 | 231 | 0 |
| `0x7c180000` | 226 | 34 | 226 | 0 |
| `0x7c140000` | 118 | 17 | 118 | 0 |
| `0x7c050000` | 101 | 57 | 95 | 6 |
| `0x7c010000` | 99 | 17 | 99 | 0 |
| `0x7c060000` | 91 | 3 | 91 | 0 |
| `0x7c070000` | 91 | 3 | 91 | 0 |
| `0x7c080000` | 66 | 3 | 66 | 0 |
| `0x7c090000` | 66 | 3 | 66 | 0 |
| `0x7c190000` | 56 | 22 | 56 | 0 |
| `0x7c300000` | 48 | 20 | 48 | 0 |
| `0x7c160000` | 10 | 6 | 10 | 0 |
| `0x7c1c0000` | 7 | 2 | 7 | 0 |
| `0x7c100000` | 2 | 1 | 2 | 0 |
| `0x7c200000` | 2 | 2 | 2 | 0 |

`0x488000,0x490000)` 内，`0x48c31a` 直接加载 `0x7c015000` 并在 `0x48c34e` 更新 `0x7c0150e0`。既有平坦内存图将它登记为 DDR 控制窗。 `0x48c40e` 和 `0x48c55a` 直接加载 `0x7c057804`，后者从 `0x48c608` 跳往共享恢复点 `0x48c0b0`，通过人工切片复核。 `0x48ac90` 从上下文 `+0x30` 读数据窗，`0x48acca` 循环写入。重读三个上下文得到 `0x7c051e00/0x7c053e00/0x7c05a600`。该邻域的直接引用覆盖 DDR 控制与显示配置，主 ISP 基址为 `UNRESOLVED`。相邻 `0x7c06–0x7c09` 块在已有内存图中有 JPEG-CDU 窗，须结合实际 store 说明候选用途。

除 `0x7c050000` 外，其余 14 个块及对应函数 PC 已导出。 [完整普查 (`/tmp/sim_diag/phase0g/mmio_7c_census.json`) 循环候选与核验汇总 (`/tmp/sim_diag/phase0g/summary.md`)

### PhotoStyle 与 USB 关键字

`0x1c1708a` 传入 23，`0x1c17090` 读取 literal `0x1c17250 → 0x1c89f2c`，`0x1c17094` 调用 `0x1c0f6f0` 查询。表为 23 × 8 B，范围 `0x1c89f2c,0x1c89fe4)`。第一项为 `0xffffffff → 0xffffffff`，其余 22 项映射到 0–21。23 项记录均为数值，ASCII 地址注释为 0。RTOS 三个快照窗口搜索得到 5 个含关键字的 Thumb 取址 PC，均命中 `USB_ptp_...` 日志。其中 `0x1c4fdb8 → 0x1c9618c` 为 GetDevicePropDesc 应答通知。模式入口可从 `0x1c5b7fe → 0x1c5bcf4` 复核。

[23 条记录 (`/tmp/sim_diag/phase0g/photostyle_23_table.json`) USB 取址 (`/tmp/sim_diag/phase0g/usb_ptp_xrefs.json`) 门禁 (`/tmp/sim_diag/phase0g/gate-telemetry.json`)

## 9. 任务 H 协议 ABI、USB PID 与外设写入切片

六份稳态 RAM 快照 SHA-256 与任务 C 一致，Python 3.9 诊断单测 88/88 通过。USB 枚举、PTP 事务和外设实写为 `NOT_RUN`。

### 协议 ABI 与 USB PID

`0x1c66bbc` 保存 `r3–r9,lr`，栈帧 32 B，正常在 `0x1c66dbc` 恢复。默认分支 `0x1c66d9a/9e` 将 `0x2005` 写到 r4 指向的响应记录 `+6`，经 `0x1c66fe2` 投递后返回。模式或会话判断发生在 `0x1c66daa–0x1c66db6`。三个 Data-IN 辅助函数和 Response 都从 r0 接收暂存缓冲。SendObjectInfo 的 Data-OUT 入口从固定池自备参数。五处代表调用均无栈入参。 ABI 全文与现场切片 (`/tmp/sim_diag/phase0h/abi_contract.md`)

USB 激活跳表的模式 1、2、3 都进入 `0x1c5b7fe`。选择器 `0x1c5bcf4` 对模式 1、2 返回 `0x2374`，对模式 3 返回 `0x2382`。PTP 状态 `+6=3` 静态关联能力数组 `0x1c96350`。`+6≠3` 时，`+0x10=5` 选 `0x1c962ac`，其他值选 `0x1c96280`。 `0x2374` 的固定能力表关联为 `STATIC_NA`。 PID 映射与指令 (`/tmp/sim_diag/phase0h/usb_pid_map.md`)

### 10 个外设写入候选

确认四处输入表写入 MMIO。 `0x2cbc48` 是通往候选 `0x2cbc4a` 的实际调用入口，循环写 7 个字。 `0x33873e` 遍历 8 个描述符，每组最多 125 个字。 `0x513f5e` 依标志写 8、4、64 或 32 字的分段。 `0x54f088` 的 6 个分段各写 17 项，每项两字。四者的 3D LUT 归属为 `UNRESOLVED`。

`0x66ec32` 写 JPEG CDU 的短表与长表。 `0x4850ce` 的循环初始化四个 RAM 上下文。其余四处为 `0x224fd6` 栈上填充、`0x2a3c0c` DWC3 事件确认和两条读回路径 `0x2c90d8/0x51447a`。 完整 10 行画像与核心循环 (`/tmp/sim_diag/phase0h/mmio_10_candidates.md`) 逐指令 JSON (`/tmp/sim_diag/phase0h/mmio_10_candidates.json`) 遥测门禁 (`/tmp/sim_diag/phase0h/gate-telemetry.json`)

## 10. 任务 I 八组提交与 0x7c18 块写路径

`program` 的三条两跳路径为 `0x333296 → 0x57b1e2 → 0x33873e`、`0x39c33c → 0x39b59c → 0x54f088`、`0x5dfe1c → 0x6004f8 → 0x54f088`。两级调用 PC 依次为 `0x3332de/0x57b1e4`、`0x39c7fe/0x39b6c8` 和 `0x5dfeb2/0x600598`，均为 Thumb `BL`。 `program` 与 `postboot1` 未发现这两级的对齐函数指针或直接尾跳。

`0x333296` 在栈上建立八条描述符，数据从配置请求 `+0x10` 开始。 `0x332c22` 的两种静态配置地址对应数据区 `0x02c2b5c8/0x02c28540`，稳态快照中对应预置选择字均为零。预置 1–6 从 `0xcf89c0` 的索引选择源表，`0x331e74` 将 `(u16 & 0xfff) | ((u8 & 0x3f) << 12)` 写为 32 位词，高 14 位为零，无头字。选择值 7 直接传入调用方预打包数据。 `0x338798` 逐字写 `0x7c18bc00`，八组长度 `125/100/100/80/100/80/80/64` 共 729 字，与 AVIO `0x48ac90` 的分组相同。AVIO 使用独立长度表 `0xb74548`。通用活动缓冲和跨模式共享为 `UNRESOLVED`。 `0x54f088` 的六组各 17 个七字节输入记录，拆到 `0x7c19d050` 起的六组双字目的区。

任务 G 的 `0x7c180000` 块有 226 条已索引引用、74 个入口锚点，重点高地址子区间有 25 个锚点。除 `0x33873e` 外确认 16 个数据循环入口和两处单项查表写。从 `0x336622` 可定位 `0x7c18b000/0x7c18b400` 的 256 字双表写入。 `0x63afdc/0x63b450` 从 `0x7c18b900/0x7c18b800` 读回，外设写用于选择 bank。17³/33³ 点块写和实际用户模式归属仍为 `UNRESOLVED`。六份快照 SHA-256 一致，诊断测试 88/88 通过，运行期验证为 `NOT_RUN`。 完整报告 (`/tmp/sim_diag/phase0i/isp_0x7c18_trace.md`) 入口索引 (`/tmp/sim_diag/phase0i/mmio-7c18-entries.md`) 门禁 (`/tmp/sim_diag/phase0i/gate-telemetry.json`)

## 11. 跳板槽位选型、`0x17FE0000` 实装与 QEMU 七项安装核验

Step 1 选定的 `0x00E02000` 和 `0x01CB0000` 均在 RW+X 的 1 MiB 恒等映射段。零 shim V2.40 冷启动后，QMP 在三个 RTOS L1 表读到的段描述符分别为 `0x00E15C06` 和 `0x01C15C06`。GDB 在本轮停点实测两槽各四个 `uint32` 均为 `0xFFFFFFFF`，且原厂对照自由运行 60.161 秒后仍保持擦除值，闭合了这两个采样点"运行期是否被堆/栈占用"的待决项。

| 运行地址 | 安装前实测（V2.40） | 安装后实测 |
| --- | --- | --- |
| `0x0057B1E4` | `F5BD FAAB`，`bl 0x0033873E` | `F086 DF0C`，`bl 0x00E02000` |
| `0x01C66D9A` | `F242 0005`，`movw r0, #0x2005` | `F049 F931`，`bl 0x01CB0000` |
| `0x00E02000` | `FFFFFFFF FFFFFFFF FFFFFFFF FFFFFFFF` | `F8DF F000`，Thumb 目标字 `0x17FE008F` |
| `0x01CB0000` | `FFFFFFFF FFFFFFFF FFFFFFFF FFFFFFFF` | `F8DF F000`，Thumb 目标字 `0x17FE02ED` |

步骤 4 曾把固定映象试装在 `0x20001000`，安装门禁为 `FAIL`：CPU0 虽将该 VA 恒等翻译，但平坦物理图在该跨度内没有后备 RAM，GDB/QMP 均报 `Cannot access memory`。该基址只是 `build_plugin.py` 用于位置无关自检的 `REBASE`，并非真实可用落位区。

步骤 4b 因此改用加载器真实的暂存区起点 `0x17FE0000`（`qemu_loader.py` 的 `SCRATCH`，`SCRATCH_BYTES = 0x20000`）。三个 TTBR0 的 L1 描述符均为 `0x17F11C02`：section、base `0x17F00000`、B=1 C=1 TEX=001（normal write-back）、AP=11（full access）、XN=0，即 RW+X，1 MiB 段完整覆盖本插件使用的 16 KiB 窗口；GDB 对 `0x17FE0F00` 写 `0x11223344` 并读回一致，确认可写。打包方式为 `raw_fixed_0x17fe0000`：`build_plugin.py` 只接受单源文件且强制位置无关（VMA 0 与 `REBASE` 两次链接逐字节比对），而本插件需要 `s1_lut_poc_plugin.c` 与 `s1_glue.c` 两个翻译单元，并依赖 `s1_symbols.ld` 绑定四个固定 RTOS 地址，故改走固定基址裸映象。

`s1_lut_poc.bin` 固定链接到 `0x17FE0000`，平坦映像 1,600 B；`.bss` 为独立 8,784 B 零区 `[0x17FE0640, 0x17FE2890)`，装载后由 GDB 显式写零，总运行跨度 10,384 B。ELF 无未解析符号、无残留重定位。符号：`mc892_plugin_entry=0x17FE0000`、`s1_lut_poc_init=0x17FE0054`、`glue_isp_lut_upload_proxy=0x17FE008E`、`glue_ptp_default_hook=0x17FE02EC`、`g_poc_install_rc=0x17FE0614`、`g_state=0x17FE0618`。

七项实跑核验（同一 attach 内完成，四核全程停住）：

1. 安装前两槽全 `0xFFFFFFFF`，站点原指令 `F5BD FAAB` / `F242 0005`，暂存区可读写且 RW+X。
2. GDB 装载 + 零化 `.bss` 后于暂停核调用 `s1_lut_poc_init()`，返回 `0`，`g_poc_install_rc = 0`；调用前后 `sp=0x44F9394`、`cpsr=0x800001B2`、`lr=0x7B193430` 完全一致。
3. 两处站点机器码为 `F086 DF0C`（`bl 0x00E02000`）与 `F049 F931`（`bl 0x01CB0000`）。
4. 两处跳板为 `F8DF F000` 加 `0x17FE008F` / `0x17FE02ED`，精确等于 `(&glue_isp_lut_upload_proxy)|1` 与 `(&glue_ptp_default_hook)|1`。
5. `g_state` 前 16 字节 `magic=0x54554C31`、`poc_mode=0`。
6. 经 `0x01CB0001` 真实穿过跳板：`0x9F01` 返回 `0x2001`、响应长度 `32`、`+12` 处为 magic；未知码 `0x9FFE` 返回 `0x2005`、长度 `12`；`0x9F03` 越界地址 `0x00130000` 返回 `0x201D`，对 `&g_state` 的写请求（`dir=1`）同样返回 `0x201D`；白名单内读 `&g_state` 返回 `0x2001`、长度 `28`、首参为 magic。用例前后 `0x0562DCE0` / `0x0562DD00` 各 32 B 均按备份还原为零。
7. 装钩后自由运行 60.260 秒，显示帧号 `266 → 893`；四核采样 `pc/mode` 为 CPU0 `0x0021EB2A/0x13`、CPU1 `0x0021EB2A/0x13`、CPU2 `0x0021EB2A/0x13`、CPU3 `0xC0018968/0x13`，无 Undefined(`0x1B`) 或 Abort(`0x17`)；两处站点、两处跳板与 `g_state.magic` 全部保持完整。QMP 正常退出，`nand.img` 前后 SHA-256 均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。

门禁收据 `status = PASS`（`packaging_mode=raw_fixed_0x17fe0000`、`load_mode=gdb_restore`、`install_rc=0`、`steady_60s_ok=true`、`post_60s_intact=true`、`nand_sha256_unchanged=true`）。运行证据：`/tmp/sim_diag/phase1_step4b/qemu_gdb_verify.log`、`gate-dryrun.json`、`loader_layout.md`。本结论为 QEMU 客体执行 + 调试器装载，尚未经真机验证（`HARDWARE_VERIFIED = 0`）。

## 12. 标准 `.mc892p` 常驻安装器与 `qemu_loader.py` 回滚后存活核验

`0x00E04000` 常驻区位于 `program` 擦除尾区 `0x00DF6000..0x00F50000` 内，与 `0x00E02000` 跳板相隔 8 KiB。运行时 CPU0 `TTBR0=0x00120000`、L1 描述符 `0x00120038 = 0x00E15C06`，与跳板同一 RW+X 1 MiB section。零 shim 冷启动暂停后 `[0x00E04000, 0x00E06C00)` 11 KiB 全为 `0xFFFFFFFF`；对客体 `program` 段整段（14,811,136 B）扫描 4 B 对齐小端字，落在该窗口的条数为 0，说明原厂代码没有对齐指针指向该区。

常驻载荷以 `arm-none-eabi-ld` 通过 `--defsym=RESIDENT_BASE=0x00E04000`（`RESIDENT_SPAN=0x2C00`）链接，扁平映像 1,600 B、`.bss` 8,784 B、跨度 10,384 B：入口 `0x00E04000`、`s1_lut_poc_init 0x00E04054`、`glue_isp_lut_upload_proxy 0x00E0408E`、`glue_ptp_default_hook 0x00E042EC`、`g_poc_install_rc 0x00E0460C`、`g_state 0x00E04610`、`__bss_start 0x00E04640`、`__bss_end 0x00E06890`。

由于该载荷含固定绝对地址，无法直接交给 `build_plugin.py`（它只接受单源文件并强制 VMA 0 与 `REBASE=0x20001000` 逐字节一致）。`firmware/platform_glue/gen_mc892p_installer.py` 因此把整段映像作为 `static const unsigned char payload[]` 嵌入单文件 C 安装器：入口仍为 `mc892_plugin_entry(context, result)`，全程只用立即数常量，原生双基址 PIC 比对通过。容器为 48 B 头（`MC892PLG`、ABI 1、`MC892_V240`、`image 1952`、`entry_offset`、`bss 0`）+ 1,904 B 负载，即 1,952 B 的 `s1_lut_poc.mc892p`。

安装器在写入前做两道硬检查：两处站点仍为 `F5BD FAAB` / `F242 0005`（确认 postboot5 已解压），且两处跳板槽各 16 B 与整个 `0x00E04000, 0x00E06890)` 全 `0xFFFFFFFF`；任一不满足即零字节写入并返回负码（`-1` 站点不符、`-2` 区域被占）。通过后逐字节复制负载、按字清零 `.bss`、以 `0x0026CDC5` 清理常驻区 D-Cache、执行 `dsb sy / ICIALLUIS / BPIALLIS / dsb sy / isb`，再调用 `0x00E04055` 并回传其返回值。

用仓库原生 `sdk.runtime.qemu_loader.load()` 装载（解释器为 `.venv` 的 3.14，`short_mmu.py` 等模块要求 ≥3.10）并通过其默认 `rollback()` 回滚 `0x17FE0000` 暂存区后实测：

| 核验 | 结果 |
| --- | --- |
| 加载器返回码 | `0`（`S1_GLUE_OK`） |
| 暂存区回滚 | 装载前后 `[0x17FE0000, 0x18000000)` SHA-256 同为 `fa43239b…8e471`，安装器代码已不在暂存区 |
| 站点 | `0x0057B1E4 = 86F00CDF`（`bl 0x00E02000`）、`0x01C66D9A = 49F031F9`（`bl 0x01CB0000`） |
| 跳板 | `0x00E02000 = F8DF F000` + `0x00E0408F`；`0x01CB0000 = F8DF F000` + `0x00E042ED` |
| 常驻状态字 | `0x00E04610` 处 `magic = 0x54554C31`、`poc_mode = 0` |
| 回滚后穿 `0x01CB0001` 实跑 | `0x9F01 → 0x2001`、长度 32、`+12` 为 magic，`state_addr = 0x00E04610`、`captured_lut_addr = 0x00E051A4`；`0x9FFE → 0x2005`、长度 12；`0x9F03` 读 `g_state → 0x2001`；越界读与 `dir=1` 写均 `0x201D`；用例前后 `0x0562DCE0`/`0x0562DD00` 32 B 已还原 |
| 幂等防重入 | 第二次装载被拒，返回码 `4294967295`（`-1`，站点已非原厂）；常驻态、两处站点与跳板均未改变 |
| 60 秒稳态 | 带钩自由运行 60.201 秒，帧号 `338 → 965`；CPU0–2 `0x0021EB2A/0x13`、CPU3 `0xC0018968/0x13`，无 Undefined(`0x1B`)/Abort(`0x17`)；`[0x00E04000, 0x00E0460C)` 文本/只读段与镜像逐字节一致，`g_poc_install_rc = 0`、`g_state.magic` 不变 |
| NAND | 前后 SHA-256 均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414` |

`.data` 段（`0x00E0460C` 起，含 `g_poc_install_rc` 与 `g_state`）是运行期可变区，因此存活比对只覆盖其前的文本/只读前缀，并用 `g_poc_install_rc == 0` 与 `g_state.magic` 单独核对数据区。真机部署链路在本仓库仍不存在（`scripts/` 目录缺失，`docs/re-mc892-runtime-plugins.md` 标注 `HARDWARE_VERIFIED = 0`），本结论同样只是 QEMU 客体执行 + 调试器装载。 [部署链路笔记 (`/tmp/sim_diag/phase1_step5/deploy_path_notes.md`) 门禁收据 (`/tmp/sim_diag/phase1_step5/gate-mc892p.json`) 装载/核验日志 (`/tmp/sim_diag/phase1_step5/qemu_mc892p_verify.log`)
