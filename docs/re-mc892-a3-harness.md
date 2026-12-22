# MC892 V2.40 快门落卡复跑

入口由 R54 交付树 `e84d0c606d0cbdd79c74b2f93be56190349f74a8` 恢复。QMP 快门依次调用板内 GPIO 焊盘 3 和 ADC1 ch21，使用样码 184/800。SD 只读统计在命令解码处计 CMD24/CMD25，在宿主写卡成功后累计 512 B 扇区。镜像、套接字、日志和 QEMU 构建使用任务私有目录。

## 零售采样

正式 A3 以原厂能正常拍摄为前置。启动 V2.40 零售 NAND，并从正常拍摄界面设置 JPEG、RAW 或 JPEG+RAW。使用同一个 NAND、QEMU、VIN 和屏幕工况，分别新建两轮冷启动。每轮使用同一私有 FAT32 种子的独立可写副本。以板上 SD 设备接口挂载，保留每轮固件、NAND 和 QEMU 摘要、机器参数及等待计划。A2 翻页无需先验收。

```sh
# Paused VM before boot, with qmp and card under the run's private directory.
"$PYTHON" -B qemu/mc892_screen.py --socket "$qmp" sd insert "$card" --rw

# Start the VM normally. After the camera is ready to shoot, run from the repo root.
PYTHON="$PYTHON" sh qemu/a3-command.sh "$qmp" "$card" "$out" --expect both --hold 0.6 --wait 15
# In the separate, matched no-shutter run, using that run's own socket and card.
PYTHON="$PYTHON" sh qemu/a3-command.sh "$control_qmp" "$control_card" "$control_out" \
    --expect both --hold 0.6 --wait 15 --no-shutter
```

输出目录的父目录须已存在。脚本在两个暂停点复制卡并校验打开的设备和 inode 一致，差分结束后清理快照。命令全程只用板级快门输入、QMP 运行控制和只读采样。采样含 Q274 四字及 `0x026CEA18` ready 锁存、`0x026D2030` 键路由和 `0x026D2034` 对话掩码。锁存或路由为零、掩码非零时，脚本退出 3，记录 `NOT_RUN`，不发送快门动作。

成组运行时开启只读 PC 观察和 `memory_region_ops_write` QEMU trace。跟踪 Q274 `0x2E19C4/0x403C12`、常规拍摄回调 `0x40064E/0x407356`、任务 150 生产 `0x016CE568`、CDU `0x7C064000/0x7C074000/0x7C080000/0x7C090000` 各 4 KiB 和 JPU `0x7C157000`。按 `result.json` 的 `input_events` 和 `samples` 单调及墙钟时间对齐半按、全按、释放与写卡，保留命令、首次事件时刻、计数、阴性差分及观察器覆盖。需要时可在另轮 VIN 关重复，单列其工况。归档目录中的 `REPLAY.md` 给出被动观察命令。零外部 IRQ/UART/ICC/ready 注入，零诊断 RAM/寄存器/MMIO 写。

## 卡文件输出

```sh
"$PYTHON" -B -m qemu.mc892_a3_harness verify "$before" "$after"
```

使用 7-Zip 读取无分区表的 FAT 镜像，Pillow 解码 JPEG 并读取 EXIF 或 RW2 IFD0。JSON 给出前后 SHA-256、512 B 变化 LBA、前后文件数和新增 DCIM 路径、长度与 SHA-256。新增路径按 FAT 大小写语义比较。JPEG 核查 SOI、末尾 EOI、可解码像素尺寸及 EXIF Make/Model。RW2 核查 `49 49 55 00`、IFD0 偏移、传感器宽高及 Make/Model。RW2 的像素数据不参与元数据检查。离线解析报告即使包含文件校验错误也退出 0，调用方读取各候选的 `valid` 与 `errors`。工具或卡解析错误退出 1。

现场 `result.json` 同时给出板级快门计数、Q274、SD 命令与成功扇区增量。退出 0 表示 `CARD_VERIFIED` 或 `UNCHANGED_CONTROL`，退出 2 表示 `A3_NOT_MET`。需要将现场结果与捕获回调、CDU/JPU 和同 VIN 阴性收据对应，才能验收正式 A3。
