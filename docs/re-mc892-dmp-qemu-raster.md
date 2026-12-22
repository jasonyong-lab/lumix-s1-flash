# P6W2-A 零售 OSD 光栅化

**QEMU_VERIFIED。** 零 shim 的 V2.40 零售 NAND 冷启动后，客体 DMP 双门铃驱动板模写入 `0x08CBE800`。同一进程中，R5-F 的 `auto_capture` 从该 PA 抓得 **698,368/698,368 个非零像素**。抓帧时累计配对完成 **245 个 DMP 作业**，其中 184 个进入光栅化。独立冷启动轮的 S1–S4 全部为 `QEMU_VERIFIED`。三套回归共 **91 项通过，0 项跳过**。

## 零售实测

使用私有 QEMU 8.2.2，二进制 SHA-256 为 `c63c4f2283128b984fa8f41f1453300a8ea609add036fd03732ffab61e94c89b`。两轮均从 `-bios` 装载同一份零售 NAND 并执行原厂代码，调试器仅用于断点和只读采证。NAND 在执行前后的 SHA-256 均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。

| 观察点 | 结果 |
|---|---|
| S1–S4，运行 `8a558778-6752-47bc-adc6-28695d259535` | 15.932 s。RTOS 资源装载及交接路径，CPU3 邮箱与 SGI2，两份 Linux 根挂载，RTOS 和 Linux 双向 SGI14 及 ICC/ICSM 就绪均通过 |
| 显示轮，运行 `6032e2da-1f80-43eb-b767-049aa391d87a` | 67.075 s；232+233 配对与 LCD 同步请求各 892 次，`gfx_refresh` 提交 6 次，19–67 s 显示探测窗口观察到 0 次客体异常 |
| 显示轮 19.018 s，VD 配对前 | DMP 两门铃各 5 次；18,160 个包、101 个配对作业、40 个光栅化作业、797,577 次像素写入，最近目标 `0x08CBE800` |
| 首次成功 `auto_capture`，19.476 s | R5-F 源 `0x09411800`，698,368/698,368 个非零像素，累计 137 个配对作业 |
| 目标抓帧，43.074 s | 层型 6，`B=0x7C050C00`，PA0/PA1 均为 `0x08CBE800`，源步幅 6400 B，1024×682。DMP 最近写入目标也是 `0x08CBE800` |
| 目标抓帧时的 DMP | 两门铃各 17 次，60,852 个解码包，245 个配对作业，184 个光栅化作业，4,047,245 次像素写入，61 个跳过作业，0 个失败作业，0 个拒绝批次 |
| 显示轮结束 | 两门铃各 21 次，71,528 个解码包，281 个配对作业，220 个光栅化作业，4,859,662 次像素写入，61 个跳过作业，0 个失败作业，0 个拒绝批次 |

43.074 s 的紧排 RAW 为 2,793,472 B，SHA-256 为 `1088ef2bb22ba43def826fb5726edd11d018aa30b072608e9758bdd94298588e`。按小端字重算，`0xFF010101` 占 686,607/698,368，`0xFFDCDCDC` 占 11,761/698,368。这里的非零口径是四字节像素中任一字节非零。P6-B 基线同尺寸的 10 次抓帧均为 0/698,368。[P6-B 零售验收](re-mc892-osd-sd-input.md#p6-b-零售验收)

- 首次非零显示的持久收据、RAW 与 PNG 位于 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-p6w2a-osd-first-frame/{summary.json,capture-43.rgba,capture-43.png}`。
- Phase 6 统一构建复验的冷启动与显示日志位于 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-phase6-final-signoff/{boot,osd}/`。 [整合收据](re-mc892-phase6-signoff.md)

## 命令与光栅化边界

| 证据状态 | 范围 |
|---|---|
| `DISASM_VERIFIED` | `3D2F4E` 在两个门铃之前写入各路 PA 和 8 B 单位的长度。几何 `007C.bit0` 与像素 `01A6.bit0` 配对启动，几何 `0085` 可接续前一像素 `00A6`。寄存器包的字节掩码、剪裁框含端点、颜色字低位起 R/G/B/A、目标布局、采样宽高和矩阵字段均沿用 P6-A 的指令锚点。[DMP 指令与采证](re-mc892-dmp-gpu.md) |
| `QEMU_VERIFIED` | 配对触发后从客体 RAM 取命令，绘制到 `01A4` 指定的 RAM，R5-F 从描述符所指的槽位回读。qtest 验证反序敲门铃、描述符锁存、INTID 256、实写和 R5-F 回读，以及 MMIO 和 RAM 末端跨界拒绝 |
| `SIMULATED` | 目标 selector 0 采用紧排 RGBA8888，路径坐标 Y 向上，存储顶行先出。软件实现清除、矩形与多边形填充、裁剪框并集、奇偶或非零环绕规则、source-over、二次和三次曲线固定 16 段展平。捕获所见 `0156=0x001B0020` 的纹理按 4 B/像素、显式宽高和步幅取客体 RAM 快照，仿射最近邻采样 |
| `UNKNOWN` | 真机写回与 LCD 扫描的通道顺序、纹理格式的完整枚举、硬件抗锯齿、扩展路径标志、描边、渐变、mask 以及其余混合方式。当前软件遇到超出实现范围的作业会计入跳过 |
| `NOT_RUN` | 实体机身抓帧、真机显存逐字节对照及 LCD 色彩校准 |

两路描述符在各自门铃时锁存，完整配对后先校验命令包和作业序号，再按顺序执行并继承寄存器状态。原有门铃计数、完成位、ISR 应答和排空路径继续使用原接口。命令读取限制为每路 65,536 个 32 位字，每批 512 个配对作业。目标每边最多 4096，纹理读取最多 16 MiB，每个路径最多 8192 条非水平边，另设每批扫描工作量上限。DMA 在 32 位物理地址域内预检整段直接 RAM，坐标在行写入前裁剪到目标边界。传输回调失败时停止该作业，已完成的跨度仍记入像素写入数。

`/machine/mc892-osd` 的只读 `dmp_raster_state` 返回 `decoded_packets`、`completed_jobs`、`rendered_jobs`、`pixels_written`、`skipped_primitives`、`failed_jobs`、`rejected_batches`、`last_target`。`display_state.dmp_raster` 提供同一组值。`completed_jobs` 包含已光栅化、跳过和失败的配对作业。`pixels_written` 累计成功的像素写入，包含透明清除和重复覆盖。

## T4-A1c 原始双路回放

`SIMULATED`。以原 PA 重放采集的命令字，源 JSON SHA-256 为 `e6bf22525f87158452d956b473110cf3b98157ca82a6c849fa4dba0a785d47a9`。C 与 Python 均从零初始化目标表面，以 6400 B 步幅截取 1024×682。

| 回放范围 | C | Python |
|---|---|---|
| 首批截至第 54 个作业，即末个清除矩形。原始前缀长 2832/3112 字 | 83,160/698,368 个非零像素 | 83,160/698,368，裁剪 RAW 逐字节相同，SHA-256 `754bfa68dbc5c581531f1fbcf8f4e24ad7705a334613acd60c0a9b39aca53786` |
| 全部 5 批、10 路、34,024 字对 | 83,980/698,368 个非零像素。18,160 个包，101 个配对作业，37 个光栅化，61 个跳过，3 个因采样源缺失失败。SHA-256 `7453705723384ac6eed08dfdab1c8ad13044691dc2131c07414c92b53602d9c9` | 83,160/698,368。旧回放器跳过曲线路径 |

完整回放的输入采证只含命令流。纹理内容由 standalone 的已知 RGBA 样本测试覆盖，零售整机的纹理读取使用客体 RAM。逐项回放账本在 `/tmp/mc892-p6w2a-run/standalone-t4a1c.json`。

## 复跑

私有构建输入从 `/home/user/github-project/lumix/s1/build/mc892-clean-final/source` 复制到 `/tmp/mc892-p6w2a-src`。在副本中删除 `.mc892-source` 和 `configs/devices/arm-softmmu/mc892.mak`，移除 `hw/arm/Kconfig` 的 `config MC892` 段及 `hw/arm/meson.build` 的四条 `CONFIG_MC892` 记录。构建脚本在 `/tmp/mc892-p6w2a-qemu` 重新安装板模，构建日志为 `build-initial.log` 和 `build-raster.log`。

```bash
JOBS=6 qemu/build_qemu_mc892.sh /tmp/mc892-p6w2a-src /tmp/mc892-p6w2a-qemu
P=/home/user/github-project/lumix/s1/.venv/bin/python
Q=/tmp/mc892-p6w2a-qemu/obj/qemu-system-arm
NAND=/home/user/github-project/lumix/s1/build/e2e-logs/nand.img
RUN=/tmp/mc892-p6w2a-run

"$P" -B qemu/observe_mc892_boot.py --qemu "$Q" --nand "$NAND" \
    --out "$RUN/retail-boot-repeat" --seconds 60
"$P" -B "$RUN/probe_final.py" "$PWD" "$Q" "$NAND" "$RUN/retail-display-repeat" \
    --plugin "$RUN/p6b-final-trace.so" --actions "$RUN/final-input-actions.json" \
    --pair-start 19 --pair-stop 64 --seconds 67 --lcd-sync --capture

MC892_QEMU_BUILD=/tmp/mc892-p6w2a-qemu MC892_BOARD_QEMU="$Q" \
    "$P" -B -m unittest -v qemu.test_osd_sd_input test_re_dmp_gpu test_re_soc_qemu
```

显示探针、只读 TCG 采证插件源和输入序列沿用 P6-B，副本记录在 `/tmp/mc892-p6w2a-run/`。完整回归见 `unittest-final.log`，standalone 的 ASan 和 UBSan 回归见 `sanitizers.log`。

连接已有 QMP socket 可用 `mc892_screen dmp-raster-state` 查询计数，`grab auto` 按 R5-F 描述符抓取紧排 RAW。PNG 转码由调用方用 `--format rgba|bgra|argb|abgr` 指定 32 位输入的字节顺序，默认 `rgba`。原有 `rgb565`、`yuyv` 和 `yuv` 仍可使用。

```bash
"$P" -B -m qemu.mc892_screen --socket /tmp/mc892.qmp dmp-raster-state
"$P" -B -m qemu.mc892_screen --socket /tmp/mc892.qmp grab auto /tmp/mc892-osd.rgba
"$P" -B -m qemu.mc892_screen frame "$RUN/retail-display/capture-43.rgba" \
    "$RUN/retail-display/capture-43.png" --width 1024 --height 682 --format rgba
```
