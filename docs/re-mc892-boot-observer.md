# MC892 冷启动观测器

`qemu/observe_mc892_boot.py` 是可复用的冷启动观测器。它启动本机 QEMU 8.2.2 `mc892` 四核 TCG，从固定摘要的 NAND 冷启动，不预装载映像、不注入客体代码。GDB 仅设置/移除断点、继续、指定线程单步，并读取寄存器和内存；不通过 GDB 写客体内存。固件本身会正常写邮箱和 GIC MMIO，不能把它描述成“客体无写入”。观测器只在阶段到达后安装相关断点，避免启动初期反复停在高频 SGI 站点或复用地址 `0x3d0`。

## 使用

```sh
python qemu/observe_mc892_boot.py --seconds 10
```

可指定本地 QEMU、NAND 和新建的证据目录：

```sh
/home/user/github-project/lumix/s1/.venv/bin/python -B qemu/observe_mc892_boot.py \
  --qemu /home/user/github-project/lumix/s1/build/mc892-clean-final/obj/qemu-system-arm \
  --nand /home/user/github-project/lumix/s1/build/e2e-logs/nand.img \
  --out /tmp/mc892-observer-run-01 \
  --seconds 60 --collect-runtime-state
```

`--out` 必须位于仓库外且尚不存在。默认输出目录在仓库外 `build/e2e-logs/`。启动前后都会校验 NAND SHA-256 为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`；版本不是 QEMU 8.2.2 或 NAND 摘要不符则拒绝启动。观察时间到只表示停止采集，不代表阶段成功；未收齐证据仍为 `NOT_VERIFIED`。

证据目录包含：

- `events.jsonl` 记录同一 QEMU PID/run UUID 下的启动配置、阶段断点、单步结果、根文件系统读回摘要和 ICC 传输证据。
- `native-trace.log` 保存窄地址范围的 QEMU 执行跟踪。CPU3 写 ICC 就绪字节后开启 GIC 分发器写、客体 CPU 接口读写跟踪，供 S4 核对 SGIR、IAR 和 EOIR。
- `qemu.stderr`：QEMU 标准输出和错误输出。
- `summary.json`：阶段验收状态、证据项、来源元数据和可选原生跟踪摘要。
- `runtime_state.json` 在启用 `--collect-runtime-state` 时输出，包含采样点、四核 MMU、ThreadX、LOAD 复制结果和启动因果采样 `boot_causality`。

S4 用 CPU3 的 SGIR 存储指令断点和 CPU2 的 SGIR 写观察点采集两个方向。`QEMU_VERIFIED` 要求所有动态条件在同一个 QEMU PID 和 run UUID 下成立。

## S1 资源读取成功并到达交接入口

原厂 `program` 在 `0x296b10` 调用资源读取函数 `0x2969f6`，并在 `0x296b14` 检查返回的 `r0`。观测器从复位开始只设置资源入口断点，由首次命中的 CPU0、CPU1 或 CPU2 确定发送核。随后要求该核在 `0x296b14` 返回 `r0 == 0`，并按序到达 `0x296b38` 和 `0x296bf8`。零售 `uiTSK288` 的亲和掩码为 `0x4`，对应 CPU2。事件和 S1/S2 汇总的 `cpu` 字段记录实际核号。

`0x296bf8` 将邮箱地址 `0x80008000` 装入 `r1`，随后由 `0x296bfc` 的 `str r0, [r1]` 执行写入。到达 `0x296bf8` 即完成 S1。对 S2，观测器还记录 `0x296bfc` 处的 CPU、`r1`、`r0` 和写前邮箱值，移除断点后单步同一线程并回读邮箱。S2 要求 S1 的发送核将本来为 `0xffffffff` 的邮箱写成 `0x80000000`。

停止包的信号号也参与判定；例如 GDB 中断 `T02` 不会当作断点命中。单步必须返回同一线程，并得到预期下一 PC。

## S2 发送核写 SGIR，CPU3 执行 loader3 跳转

S1 通过并确认邮箱写入后，观测器才安装 `0x297634` 断点。原厂指令 `str.w r0, [r3, #0xf00]` 的有效地址须精确等于 `0x70001f00 + (cpu << 15)`。CPU0、CPU1、CPU2 分别须写 `0x70001f00`、`0x70009f00`、`0x70011f00`，写入值为 `0x00080002`（目标 CPU3、SGI 2）。SGIR 断点只检查首个候选，写入核须与 S1 一致。移除断点后单步该核，要求 PC 从 `0x297634` 到 `0x297638`。

只有上述 SGIR 写入证据成立后，观测器才临时设置低地址 `0x3d0` 断点，并仅继续 CPU3。这里对应 loader3 的 `mov pc, r2`，不是交接目标地址；必须记录 CPU3 在 `0x3d0` 停止时 `r2=0x80000000`，移除断点后再单步 CPU3，并观察实际 PC 到达 `0x80000000`。从复位就断在 `0x3d0` 会混入 CPU0 的早期路径，因此禁止这样做。

S2 同时校验 RTOS 发送核的邮箱写入、SGIR 地址/值/目标/单步，以及 CPU3 的 `0x3d0 → 0x80000000` 分支单步。

## S3 · CPU3 启动 Linux 并实际挂载两个根文件系统

S2 通过后在同一 QEMU 进程内依序确认 CPU3 到达 `start_kernel`（`0xc0499898`）、`mount_block_root`（`0xc049a054`）和 `run_init_process`（`0xc0008788`）。

1. 在 `run_init_process` 检查原厂 Linux banner 的版本为 3.18.18，从 CPU3 的实际 printk 缓冲读取 `VFS: Mounted root (squashfs filesystem) readonly on device 31:0.`，并校验物理地址 `0x80400000` 起的 SquashFS 超级块与首 2,950,869 B 的 SHA-256。
2. 单步 RTOS 的 `0x296bb2`，核对分支到 `0x296a50` 的 PC、LR 和 SP。在同一调用上下文确认实际走到 `0x296a70`，读盘参数为 `0x42e00000 → 0x80700000`、长度 `0xa00000`，并在 `0x296a74` 读到零返回值。调用前 RAM 必须与原厂 rootfs2 不同，返回时 `0x80700000` 的超级块与首 9,775,976 B 必须匹配。
3. 捕获 CPU3 的 `sys_mount` 中 `do_mount` 调用和返回（`0xc00d6f5c → 0xc00d6f60`）。核对源为 `/dev/mtdblock1`、目标为 `/mnt/rfs2`、类型为 `squashfs`、标志为只读的新挂载，且同一栈帧返回零。

两个读回摘要均与固定 NAND 中去除物理页备用区后的原厂 SquashFS 前缀比较，长度取已经核对的 `bytes_used`。rootfs1 的 `0x806ffffc` 与 rootfs2 的 `0x810ffffc` 缓存戳均位于校验区间外。缺失读盘调用、仅看到正确内存映像、路径参数不符、缓存命中跳过实际读取或挂载失败时，S3 为 `NOT_VERIFIED`。

## S4 · ICC1 通知与 ICSM 事件体的双向传输

S4 要求同一 QEMU 进程满足 S3，并在同一段 ICC1 持续就绪的时间内各观察到一次 Linux → RTOS 和 RTOS → Linux 的完整传输。R5-D 的反汇编确认了两层数据。ICC1 环传 20 B 通知，通知指向的 ICSM 块存放 488 B 事件。

CPU3 进入 Linux init 后，观测器按加载地址和指令签名识别原厂 `cpu_iccdrv`，单步确认其在 `.init.text+0x284` 向 `0x80001007` 写 2。每次暂停重新检查下列共享字段。

| 物理地址 | 就绪条件 |
| --- | --- |
| ICC `0x80001000`，窗口 `0x1000` B | `+0` 的 LE16 为 `0x10c0`，`+2` 的字节为 0。`+4..7` 记录四核状态，CPU2 和 CPU3 均为 2。两核在 `+8+4×CPU` 的 LE32 通道位图都置位 bit 1。 |
| ICSM `0x80002000`，元数据窗口 `0x2000` B | 前三字节同 ICC，`+4` 的 LE32 为 `0x28`。`+8`、`+0x18` 的两个描述符各含四个 LE32，依次为池基址、槽长 `0x200`、槽数 8、占用位图。位图高 24 位为 1，低八位各对应一槽，置位表示占用。两种头的 `+3` 均按未定义字节处理。 |

| 发送 → 接收 | 环 PA | 帧路由 | 通知池号及池起址 | 发送核 SGIR 物理写入 | 接收核 IAR、EOIR |
| --- | --- | --- | --- | --- | --- |
| Linux CPU3 → RTOS CPU2 | `0x80001938` | `0x8001` | 1，`0x80005000` | `0x70019f00 ← 0x4000e` | CPU2，`0x0c0e → 0x000e` |
| RTOS CPU2 → Linux CPU3 | `0x80001368` | `0xc001` | 0，`0x80004000` | `0x70011f00 ← 0x8000e` | CPU3，`0x080e → 0x080e` |

1. 环头为小端 `<u32 total_len, u16 r, u16 w>`，总长须等于 `0x2e0`。两个游标均须在 `[0, 0x2d8)` 内且按 4 B 对齐。观测器在空环记录 `(p,p)`，在门铃写入前看到 `(p,q)`，消费后看到 `(q,q)`，其中 `q = (p + 4 + 20) % 0x2d8`。4 B 帧头给出目的核、通道 1 和载荷长 20，通知可跨数据区末端回绕。
2. 通知以 LE16 `+0` 给出池号，以 LE32 `+4`、`+8` 给出物理地址和分配槽长 `0x200`。地址须等于该池起址加 `槽号 × 0x200`，槽号为 0–7。发送核停在门铃写入前、该槽仍占用时，读取完整 488 B 事件体，从 LE32 `+0`、`+4` 提取命令和控制字。日志分别记录 20 B 通知与 488 B 事件体的 SHA-256、槽地址、槽长、实读事件体字节数、占用位图及这两个字。Linux 字符设备写前或读后也须读到相同通知和事件体。零售启动实测四笔命令为 `0x5003 → 0x500c → 0x500d → 0x5004`。
3. Linux 的 SGIR 地址取自原厂 `cpu_iccdrv .text+0x930` 的 `str r6, [ip]`。观测器先校验指令签名，再于断点上用 QMP 翻译 `ip`，适用于更换进程页表的 LPAE 内核。RTOS 使用 `0x70011f00` 写观察点，并在命中核翻译有效地址。两个方向都用 `vCont;s` 仅单步发送核，核对该步恰好有一次 4 B SGIR 原生写入，随后关联目标核的 IAR/EOIR 顺序及上表原值。RTOS 的 `0x6d2cec` 清除 IAR 中的源核位，`0x6c5094` 将裸 INTID 写至 EOIR。CPU2 的 IAR 必须给出 CPU3 来源，随后才接受该次 `0x000e`。GDB 内存采样均经 `GuestRAM` 限定在板级 RAM。IAR/EOIR 数值取自客体原生跟踪。
4. 例如 Linux 从 `p=0x2d4` 发出通知，池 1 的 `0x80005e00` 对应槽 7。发布时应见 `r=0x2d4, w=0x14` 和位图 bit 7 置位。消费后应见 `r=w=0x14`，此时即使槽已释放，仍使用发布时采到的命令、控制字与摘要。若错过发布、发布采样时槽已释放、同向门铃混杂、丢失 IAR/EOIR 或通道中途关闭，这笔传输不计入 S4。

`events.jsonl` 中的 `icc_ready` 标记就绪区间起点，`icc_not_ready` 结束区间。`transfer` 记录中的 `baseline_id`、`capture_sample_id`、`end_sample_id` 对应空环、发布、消费三个暂停点。`completion_sample_id` 记录游标和中断证据齐备的暂停点。Linux 读记录通过 `capture_sample_id` 关联同一池槽的发布。采样一旦见到槽已释放，即撤销关联。Linux 字符设备断点和周期采样仅在交接后分阶段启用。若 Linux SGIR 映射不可用或采样窗口未覆盖完整双向链，S4 保持 `NOT_VERIFIED`。

## 运行态快照

`--collect-runtime-state` 在通过 S2 的交接点及观测结束的暂停点采样。若时间窗口内未交接，记录一份 `before_verified_handoff` 快照。CPU3 交接后的 MMU 演进可对比 `cpu3_handoff` 与 `post_handoff_final`。

- **MMU**记录逐核执行安全域和可读的 CP15 `SCTLR`、`TTBR0`、`TTBR1`、`TTBCR`、`DACR`。短描述符全表为 4,096 项，与 loader3 四张恒等表（`0x120000`、`0x124000`、`0x128000`、`0x12c000`）的已核对描述符比较，报告 PA 与 AP、XN/PXN、domain、TEX/C/B、S、nG、NS 的变化，粗页表条目报告 L2 表地址。短表分表按实际表长读回。
- **LPAE** 在 `TTBCR.EAE=1` 时追加读 `MAIR0/1`，从 `T0SZ/T1SZ/EPD` 解出两个根的活动 VA、起始级、对齐和大小。`lpae.roots` 保存根描述符原值，`lpae.tables` 保存逐表 PA、映射 VA 和读回摘要，`lpae.counts` 按 TTBR 和级别计数。L1/L2 块与 L3 页均展开；空描述符计翻译 fault，保留格式、非零块地址 SBZ 位和无法读取的下级表写入 `lpae.issues`。断链产生 `partial` 状态，其余有效叶仍保留。
- **LPAE 访问权限** `mappings` 按同 TTBR、同叶大小、连续 VA/PA 和相同权限合并，区间右端不含。记录裸 AP、XN/PXN、AttrIndx、SH、nG、NS、AF 和下级表限制，解算 Cortex-A7 MAIR 及 PL1/PL0。`kernel_wx` 检查 pinned V2.40 内核的 text/rodata/data/BSS 和冲突 PA 别名。`loader3_pa_diff` 分窗口比较物理重叠并给出权限及内存属性差分，`live_match` 要求 CPU0–2 的短表与 loader3 基线一致，DACR/TRE 满足对应解释。`device_type_ranges` 收录所有 Device/Strongly-ordered 叶区间，`mmio_candidates` 收录 PA 位于已知 RAM 窗外的候选。`translation_spot_checks` 用 QMP 独立复核两个根、内核 PC 和节边界样点。
- **ThreadX**核对 `0x02a48400` 的 294 个 324 B 槽和 `0x02a5fbe4` 的索引。每槽同时匹配 `THRD`、ID 与索引指针才算活体。活体记录名称、状态、等待原因、入口、优先级和栈边界，汇总活体、厂商非休眠任务、ThreadX ready 和各核运行指针。CPU0–2 的当前 TCB 指针由 `0x20040 + 4 × 核号` 读取。为有效栈分别报告 TCB 保存 SP 深度、能与当前任务关联的寄存器 SP 深度，以及原厂 `0xef` 填充前缀所估算的高水线。所有深度以栈顶末字节加 1 为基准。异常模式、无有效填充前缀或栈不可读时，相关字段保留为空。
- **启动因果**在同一暂停点记录四核 PC，单独汇总任务 `001/059/102/103/226/240/288/291/292` 的 TCB、厂商状态、ThreadX 状态、等待原因、优先级、保存 SP 和当前核。在 `uiTSK001` 从保存 SP 到栈顶的有效窗口中按 32 位对齐搜索 Thumb 返回地址 `0x005b082f`，仅报告窗口边界、命中标记与地址。读取事件 99/100 在 `0x02a62dd0/0x02a62dd4` 的对象指针及各对象 `+8` 的位图，并读取 `0x026c1b70/74/80`。这些读取均经 `GuestRAM` 校验物理地址，无法读取时保留空值。真实样本和因果判读见[启动任务追踪](re-mc892-linux-start-task.md#10-秒零售-nand-冷启动)。
- **LOAD**读取 `postboot1..5` 的运行时头，验证源、目的和清零区间，比较当前复制源和目的的完整摘要，并记录清零区当前是否仍全零。2、4 的原厂空头标为 `empty_load_stub`；对已被任务正常修改的目的区，`copy_not_matched` 只描述采样时的内容。

## 合成测试与边界

```sh
/home/user/github-project/lumix/s1/.venv/bin/python -B -m unittest -v qemu.test_boot_observer
```

S4 回归覆盖错误共享头、核状态与通道位、池描述符、越池和未对齐地址、512 B 槽长与 488 B 事件体、释放后残留、回绕、单向传输、SGIR 错核错窗、缺失或错序的 IAR/EOIR，以及跨就绪区间拼接。两条环各测试全部 182 个对齐起点。两个方向独立检查单核 RSP 单步与 `GuestRAM` 的 MMIO 读保护。LPAE 测试覆盖安全域寄存器银行、MAIR、双根起始级、40 位地址、APTable 和执行限制、非法叶与断链，以及 loader3 PA 去重。

观测器声明 `debugger_memory_writes=false`、`guest_code_injected=false`，表示调试器没有发起内存写或注入客体代码；这不代表客体固件不写内存或 MMIO。正式采集只使用固定原厂 NAND，不读取或输出密钥，不修改 NAND；运行结束会再次核对 NAND 摘要。

## 验证记录（2026-12-02）

- T3-A 在原厂 NAND 上复跑单进程 S1–S4，其中无插件 PID 836709 四阶段均为 `QEMU_VERIFIED`。现场收据和时间线见 [端到端冷启动记录](re-mc892-e2e-coldboot.md#2026-12-02--t3-a-四核加固与零售冷启动)。

- 早期 8 秒短跑停在 CPU0 `0x004c4754`，S1 至 S4 均为 `NOT_VERIFIED`。交接前快照读取了 4 核各 5 项 CP15 寄存器和各 4,096 项短描述符，全部与 loader3 基线一致。识别出 294/294 个活体 TCB，91 个厂商状态非休眠，`postboot1` 的 549,260 B 复制结果匹配。实机测试为 `NOT_RUN`。

## P6-F 零售复跑（2026-12-03）

`/tmp/mc892-p6f-run/` 的单进程四阶段均为 `QEMU_VERIFIED`，末态 CPU3 共 135,273 个叶描述符，合并为 221 个区间。TTBR0 L1 活动槽 3 项，TTBR1 从 L2 开始。QMP 样点 7/7 与递归翻译一致。内核四个核对区域均为 PL1 `RWX`。共享 ICC/ICSM 元数据区间从 loader3 的 Normal NC/RWX 变为 Linux Device/RW-NX。完整统计、映射表、运行摘要与静态外设契约见 [P6-F 证据](re-mc892-linux-lpae-dwc3.md)。
