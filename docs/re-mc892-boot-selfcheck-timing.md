# DC-S1 MC892 V2.40 冷启动自检与时序

**零售冷启动执行 CRC32 入口 `0x00587938` 共 3 次，实际处理 1,024、1,024、131,068 B。** 连续 60.002 s 的无调试器运行中，累计 133,116 次单字节迭代，未出现 90,225,664 B 的 UPD 整段扫描。独立整段切片的循环是 631,579,648 条客体指令，三次 TCG 宿主耗时为 323、312、321 ms。loader 检查的是 NAND 介质元数据和设备就绪条件。`program` 接手后重读 NAND 元数据，并在五次 postboot 装载时检查 `LOAD` 魔数。

实跑观察均来自固定输入下的 QEMU 8.2.2。静态推断来自经描述符 SHA-256 核验的明文指令。`UNKNOWN` 表示路径、模式或机身表现尚未测定。除 `loaderN+偏移` 外，地址均为客体 VA。`program` 的链接基址是 `0x00130000`。 [启动链](re-mc892-qemu-boot.md) · [板级 NAND 布局](re-mc892-soc-qemu-bringup.md)

## 1. CRC32 整段扫描、调用者与开销

包装函数 `0x00587938` 位于 `program +0x457938`。它接收数据地址、字节数和输出指针。`0x587946 bl 0x5878dc` 初始化，`0x58794e bl 0x5878ec` 更新，`0x587956 bl 0x587918` 取反并输出。更新循环 `0x5878fa..0x58790c` 依次是 `ldrb.w r2,[r1],#1`、`eors`、`uxtb`、`cmp r1,r4`、查表 `ldr.w`、`eor.w`、`bcc 0x5878fa`，每字节 7 条，另有固定的调用、初始化和收尾开销。

| 运行上下文 | 调用址及指令 | 输入与观察 | 证据等级 |
| --- | --- | --- | --- |
| CPU0，HM-C/HM-D DDR 资源装载 | `0x60f684`、`0x60f69a` 调 `0x60f5e6`，其 `0x60f634 bl 0x587938` | `r1=0x400` 各一次。NAND 介质别名分别为 `0x43c20000`、`0x43f20000`，CRC 输入 RAM 为 `0x84268000`、`0x84568000`。`0x60f638..0x60f642` 保存结果的两个半字 | 实跑观察和静态推断 |
| CPU2，postboot5 装入 `wifi_info` | `0x01bf8108 bl 0x00ffa958`，后者 `b.w 0x587938`。入口现场 `LR=0x01bf810d` | 逻辑源 `0x42720000`，128 KiB。对 `0x05536f84` 起的 131,068 B 算 CRC。`0x01bf8112` 比较 4 B，`0x01bf811a cbz r0,0x01bf8158`。夹具记录头 `00000000`，实算 `8b2a7ae8`，走 `0x01bf811c` 并继续启动。UPD 同名分段独立复算与现场一致 | 实跑观察和静态推断 |
| 其他直接分支站点 | `0x225bf0`、`0x387bf6`、`0x60f608` 均为 `bl 0x587938`。`0x01bf81d4 bl 0x00ffa958` | 前两处从记录取得长度并比较各自的记录值。`0x60f608` 是 1,024 B 的缓存检查分支。`0x01bf81d4` 计算后写记录首字。60 s 窗口前三处 0 次，末处为静态引用 | 静态推断，已监视站点有实跑计数 |
| 流式接口 | `0x5fc7d4/0x5fc7ee` 调初始化，`0x5fc82c` 调更新，`0x5fc83c` 调收尾 | 60 s 内初始化、更新、收尾各 3 次，与上述 3 次包装调用吻合。厂商升级任务如何绑定该接口为 `UNKNOWN` | 静态推断和实跑观察 |
| 独立 UPD 切片 | 夹具 `0x00010040 blx ip`，`ip=0x00587939` | `[0x200, EOF)` 共 90,225,664 B，3/3 次得 `48830b6a`。实际计数为每轮 90,225,664 次循环，耗时从入口到返回指令前计 | 实跑观察，单核 Cortex-A7 TCG 夹具 |

零售三次调用在 60 s 观测中分别约耗 85、5、440 µs，含现场 TCG 翻译与探针开销。三次循环合计 931,812 条客体指令。完整扫描的 312–323 ms 发生在本机 x86-64 的单核 TCG RAM 夹具中。Cortex-A7 真机耗时为 `UNKNOWN`。HM 资源读取与 CRC 的长度不同，板模应保留原厂读盘、计算和结果写回的顺序。 [HM 介质映射](re-mc892-xm4-cdnn-ipu.md#提交器及介质后端)

## 2. 交接前的 loader 比较

`loader1/2/3` 和 `program` 明文开头是 ARM 指令。`UPD\0`、长度和表项在外部分发容器内。物理 NAND 夹具按分区拼装，UPD 容器头没有随分段写入。`LOAD` 头位于五个 postboot 分段。 [升级包与启动指令](re-mc892-updater-safety.md#启动代码与一级页表) · [零售 NAND 构造器](../qemu/mk_mc892_flash.py)

| 阶段 | 字段或量 | 比较与交接指令摘录 | 不满足条件的行为 | 证据等级 |
| --- | --- | --- | --- | --- |
| loader1 | 引导读的 `C9` 备用区标记 | `+0x5a4 cmp r1,#0xc9`，`+0x5a6 bne +0x5be`。备用搜索 `+0x676 cmp r0,#0xc9`、`+0x678 beq +0x69c` | 快速读取失败后可进入备用搜索。标记不匹配使其继续试候选页。穷尽且成功标记为零时，`+0x68e beq +0x6aa`，原地停等 | 快速比较通过的分支实跑 3 次。备用比较和最终停等为静态推断 |
| loader1 | 固定搬运量与启动窗读回 | `+0x124/+0x128` 固定页 8 和 `0x1800` B。SRAM `0x70029d78 cmp r3,r4`，`r3=(读回值 & 0xfff)`，`r4=0x102` | `0x70029d7c bne 0x70029d70` 持续重读窗口，满足条件后跳往地址 0 | 实跑观察和静态推断 |
| loader2 | 两段读入的 `C9` 备用区标记 | 低地址 `0x9e0 cmp r1,#0xc9`、SRAM `0x7b100f60 cmp r1,#0xc9`，分支分别在 `0x9e2`、`0x7b100f62` | SRAM 备用搜索 `0x7b101032 cmp r0,#0xc9`，失败继续找页。穷尽且成功标记为零时 `0x7b10104a beq 0x7b101066`，原地停等 | 固定启动路径上两处匹配分支实跑 16、24 次。备用搜索结果为静态推断 |
| loader2 | 启动窗和 DRAM 保留状态 | `0x7b100148 cmp r3,r2` 检查低 12 位为 `0x116`。`0x7b10015c cmp r0,r1` 比较保留字节是否为 1。冷路径 `0x7b100164..0x7b100170` 传页 27、`0xc000` B 和目标 0 | 窗口读回不同则 `0x7b10014c bne 0x7b10013c` 重读。保留值 1 则 `0x7b100160 beq 0x7b100174`，跳过读入 | 读回、冷读和交接实跑。保留分支为静态推断 |
| loader3 | NAND ID、启动记录 `C9`、坏块表 `BB` | `+0x5d38 cmp r1,#0xec` 和 `+0x5d5c cmp r0,#0xda` 是本样本所走的 ID 分支。`+0x5b86 cmp r0,#0xc9`，`+0x5c00/+0x5c18 cmp r0,#0xbb` | ID 拒绝分支 `+0x5d68` 返回失败。首份 BBT 不可用则进 `+0x5c04` 试备份。候选或表失败返回 1。`+0x6078 cmp r0,#0` 后失败路径写控制器状态，再停在 `+0x6084 b +0x6084` | ID、`C9` 和首份 `BB` 实跑。备份和停等为静态推断 |
| loader3 | 程序块 OOB `59`、逻辑块号上界 | `+0x6020 cmp r0,#0x59` 和 `+0x5d8a..+0x5d9c` 拼出的 `OOB +2/+3` 大端块号，`cmp r1,r3` 比较边界导出的上限 | 其他标记在 `+0x6022` 跳过当前块。块号越界由 `+0x5d9e bgt +0x5e96` 走 `+0x5f3c` 返回 1，经 `+0x602a` 进入装载失败路径，最终停在 `+0x6084` | 比较 142 次，113 次进入程序块读取。`+0x64fa` 提交 28,928 笔 512 B DMA。成功分支实跑，失败分支为静态推断 |
| loader3 → `program` | `program` magic、声明长度、入口、`LOAD` 头 | `+0x3e0 ldr pc,[pc,#0xd4]` 从 loader 自己的 `+0x4bc` 取固定 `0x00130004`。目标首条 `0x130004 mrc p15,0,r2,c0,c0,5` 读 MPIDR。在已还原装载和交接路径中，这四项均未识别出比较指令 | 此交接没有对应的字段失败分支。CPU3 走自己的等待和邮箱交接 | CPU0–2 各一次到 `program+4` 为实跑观察。字段比较结论为静态推断 |

独立 GDB 读监视在复位时即覆盖 `0x130000..0x1301ff`。第一次停止是 CPU2 到达 `program+4`，此前该范围无客体数据读取命中。后置阳性对照命中 CPU2 的 `0x2f19ea`，正读取 `0x00f50000` 的第一个 `LOAD` 头字。表中停等是原厂反汇编指向的指令回环。零售镜像无这类失败的运行样本，相机显示、错误字符串与外部看门狗是否接管均为 `UNKNOWN`。

## 3. `program` 上电后重读 NAND 与装载检查

**RTOS 确实重读引导区和两份 BBT。** CPU0 在 `0x26553c bl 0x264f80` 进入 NAND 初始化子程序。`0x264fae cmp r0,#0xc9` 实读备用字节 `c9 ff 92 00 ff 02 03 ff`，`0x265008 ldrh.w r0,[r1,#0x202]` 取 `0x0092` 边界。`0x265024`、`0x265078` 分别请求行 `0x80`、`0xc0`，即物理块 2、3 首面。`0x265030`、`0x265084` 比两个 `BB` 标记，`0x2650cc cmp r5,r9` 比两侧从 OOB `+4` 取出的低六位，现场为 `0==0`。`0x265104 movs r0,#0` 后返回成功。60 s 轮中搜索入口只命中一次，自插件安装约 4.459 s 起，至成功约 4.460 s。

失败路径从 `0x265034` 或 `0x265088` 把相应副本候选设为 `0xff`，余下路径可检查另一副本。配对字段不同时有表处理分支。不可用分支 `0x2650ee movs r0,#1` 返回，调用者在 `0x265540 cmp r0,#0` 后走初始化错误退出。该轮实跑通过两个标记、配对比较与成功返回。错误退出为静态推断。超过 60 s 或重新初始化时的频率、真机处理为 `UNKNOWN`。

**CPU2 在装入五个 postboot 时逐个检查 `LOAD`。** 调用点 `0x2e9a14 bl 0x2f19bc`。待装入长度来自 RAM 中的描述符，向上取整到 2 KiB。`0x2f19ec cmp r0,r1` 比 RAM 头首字和 `0x44414f4c`。GDB 观察的 `r5` 依次是 `0x00f50000`、`0x013d0000`、`0x013f0000`、`0x01bd0000`、`0x01bf0000`，每次两操作数相同。在 60 s 轮中五处都走 `0x2f1a2e` 返回 1。魔数不同或读盘报负值会经 `0x2f19f0` 返回 0，调用者在 `0x2e9a18` 转错误调用 `0x2e9a28 → 0x574984`。头中清零端点与复制源端点用于 `0x2f1a0a` 和 `0x2f1a22` 的循环比较。`w3=w0` 和长度相等是宿主核验器对样本的断言。机身显示何种错误为 `UNKNOWN`。 [LOAD 头、表和区间](re-mc892-qemu-boot.md#五个-postboot-与-dram-保留路径)

## 4. 上电覆盖范围与单字节变化

三轮固定 NAND 轨迹均观察到同类启动活动。常规上电路径包含介质读入、RTOS 元数据初始化、postboot `LOAD` 魔数检查，以及条件满足时的局部 CRC。全 UPD 扫描在独立夹具确认可运行。现场升级、诊断、恢复模式的调用者与运行频率为 `UNKNOWN`，保留启动的跳过条件只完成静态核对。

| 自检点 | 阶段 | 触发条件 | 失败行为 | 证据等级 | 模拟器影响 |
| --- | --- | --- | --- | --- | --- |
| loader1/2 引导标记、设备读回 | boot | 固定冷装载及窗口切换 | 备用页、重读或原地停等 | 正常边实跑，异常边静态 | 保留窗口读回和 NAND OOB 的先后关系 |
| loader3 ID、BBT、`59`、块号 | boot | 冷装载，非保留状态 | 试备用表、跳块或停等 | 正常边实跑，异常边静态 | 保留每块筛选和 512 B DMA 粒度 |
| loader 的 `program` 头比较 | never | 本文还原的交接路径是固定入口 | 无对应字段失败分支 | 交接实跑，比较范围静态 | 交接时间无需附加主程序头扫描 |
| RTOS 的 `C9` 与双 BBT 重读 | boot | NAND 设备初始化 | 选择可用副本或初始化错误返回 | 一次实跑，异常边静态 | 交接后仍需保留真实 OOB 读回 |
| postboot `LOAD` 魔数 | boot | 五段各自进入装载 | 返回 0，调用者进错误分支 | 成功实跑，异常边静态 | 保留传输、比较、区间初始化次序 |
| HM 前 1,024 B CRC | boot | 对应资源装载，本次为读盘后计算 | 读盘失败向上返回，缓存不一致可重读 | 计算实跑，缓存及异常边静态 | CRC 与整份资源读入分别计时 |
| `wifi_info` 记录 CRC | boot | postboot5 的记录载入分支 | 夹具已走记录不符的本地处理并继续启动 | 实跑观察 | 模型需允许原厂处理初始记录不符 |
| UPD 载荷 90,225,664 B CRC | never（已观察的零售冷启动） | 独立夹具直接调用。真实 update、诊断、恢复触发为 `UNKNOWN` | 夹具计算并返回结果。真实验收分支 `UNKNOWN` | 切片实跑，冷启动计数实跑 | 冷启动无需添加 631,579,648 条扫描循环 |

**单字节结论。** 本次覆盖的冷启动路径没有通用的 `program` 正文逐字节完整性扫描。已检查的 OOB 标记、块号、`LOAD` 魔数和局部记录各自有上述检查。单字节变化落在已知 CRC 输入内、仍走同一计算和比较路径且参考值保持原样时，IEEE CRC32 会检出。仅存放新计算值的路径不能作为拒绝判据。实际机身还涉及片内 Boot ROM、物理 ECC 和看门狗，均未实测。此轮全程使用原样本。

### 收据与复跑

收据根为 `/tmp/mc892-boot-selfcheck.NYTJlwh1/`。`retail-observed/summary.json` 为 PID 15、UUID `40ac80b9-c14d-4fb4-8f18-8d33dd3fee03`，16.805 s 内同 PID 达成 S1–S4。`retail-extended/extended.json` 与 `checkpoints.tsv` 为 PID 6 的 60 s 连续观测。`retail-controls/checkpoints.tsv` 为独立 21 s 分支观测。`register-observation/registers.jsonl`、`postboot-record-observation/registers.jsonl`、`header-watchpoints/registers.jsonl` 记录参数、OOB、记录比较和读监视。`isolated-crc/summary.json` 和三份 `checkpoints.tsv` 保存全长度计算输出与计数。PID 属各自运行环境，按目录与收据配对。

两份 TCG 插件在同一 QEMU 中工作。原有 `mc892-audit.so` 记录至 `program+4` 的控制流边与 I/O。补充插件在选定 VA 注册执行回调，记录指令执行次数及单调时钟。GDB 轮只用硬件断点、读监视、单步和寄存器、内存读取。补充插件的 RAM 访存阳性校验未命中。交接前的数据读取以 GDB 阳性对照和监视窗口判定。

| 输入 | SHA-256 |
| --- | --- |
| `build/mc892-stock-combined/obj/qemu-system-arm` | `c35bd1114d6fc22ab632c103fd767d09048979b2341e2d35016adb8b1b5b0232` |
| 同目录 `mc892-audit.so` | `b5a92d4736897e9a79eb5c63071c97240acc12c24fbb9201365670ad639fb82c` |
| `build/e2e-logs/nand.img`，各轮前后 | `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414` |

在仓库根目录执行下列命令。脚本和探针源码保存在收据根。运行脚本要求新输出目录，复跑时将收据根内的探针源码和脚本复制到新的 `/tmp` 子目录，相对输出路径随目录迁移。

```sh
py=/home/user/github-project/lumix/s1/.venv/bin/python
src=/home/user/github-project/lumix/s1/build/mc892-stock-combined/source/include/qemu
run=$(mktemp -d /tmp/mc892-boot-selfcheck-replay.XXXXXXXX)
original=/tmp/mc892-boot-selfcheck.NYTJlwh1
cp "$original"/checkpoints-full.c "$original"/checkpoints-controls.c \
   "$original"/static-expanded.py "$original"/extended.py "$original"/controls.py \
   "$original"/registers.py "$original"/header-watchpoints.py \
   "$original"/postboot-record.py "$original"/slice.py "$run/"
cc -O2 -fPIC -shared -I "$src" -o "$run/checkpoints-full.so" "$run/checkpoints-full.c"
cc -O2 -fPIC -shared -I "$src" -o "$run/checkpoints-controls.so" "$run/checkpoints-controls.c"
"$py" -B "$run/static-expanded.py"
"$py" -B "$run/extended.py" 60
"$py" -B "$run/controls.py" 21
"$py" -B "$run/registers.py"
"$py" -B "$run/header-watchpoints.py"
"$py" -B "$run/postboot-record.py"
"$py" -B "$run/slice.py"
```

静态脚本复用 `inspect_container.py` 的校验和解密。短反汇编经匿名内存文件交给 `arm-none-eabi-objdump`。收据中仅保留指令摘录、摘要、计数和运行日志。 [容器读取器](../inspect_container.py) · [同机 S1–S4 判据](re-mc892-boot-observer.md)
