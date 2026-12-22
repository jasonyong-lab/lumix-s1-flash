# QEMU 内存遥测

在仓库根目录运行以下命令。工具使用 Python 3.10+ 标准库，自动化测试使用 pytest。

## 采集和离线分析

```sh
python -B -m tools.qemu_telemetry.qmp_snapshot capture \
  --socket /path/to/qmp.sock --address 0x81000000 --size 0x100000 \
  --apply-profile ./apply-profile --wait-ready ./wait-profile-ready \
  --output-dir tools/qemu_telemetry/snapshots
```

切换和稳态脚本各接收一个参数 `A` 或 `B`，成功后退出。已有明确的稳定等待时间时，可用 `--settle-seconds` 代替稳态脚本。工具对同一物理地址范围依次执行 A、B、A 的切换、稳态确认和 QMP `pmemsave`。QEMU 与工具需能访问同一采集路径。目标目录的父目录须存在，目标目录须是新目录。三份文件通过长度检查后一起发布。B 态采集失败时尝试恢复 A，丢弃临时快照。

```sh
python -B -m tools.qemu_telemetry.qmp_snapshot offline \
  tools/qemu_telemetry/snapshots/state_a.bin \
  tools/qemu_telemetry/snapshots/state_b.bin \
  tools/qemu_telemetry/snapshots/state_c.bin --base 0x81000000
```

离线输入也可来自其他采集工具或人工构造。三份镜像须来自同一地址范围并具有相同长度。输出 JSON 包含以下信息。

- `groups` 记录逐字节满足 `A != B && A == C` 的连续区段，以长度分组并从大到小排序。默认忽略短于 16 字节的偶合变化。用 `--min-length 1` 保留全部区段，用 `--chunk-size` 调整读块大小。
- `lut_candidates` 记录 A 或 B 中具有完整阶梯结构、整个区段 A/C 一致且至少一个节点在 B 发生变化的缓冲区。区段可包含未变化的字节和行间填充，长度为 16–512 KiB 的候选优先。结构元数据来自 `grid_reference_state`。
- 地址等于基地址加文件偏移。熵按 B 的整个区段计算，单位为 bit/byte。差异直方图统计变化字节的 `A XOR B` 值。只需精确差分时，可加 `--no-grid-scan`。

## 扫描单份镜像

```sh
python -B -m tools.qemu_telemetry.grid_scanner image.bin --base 0x81000000
```

扫描任意字节偏移上的 9³、17³ 和 33³ 节点。支持小端三通道交错 16 位（含 RGB12_PAD16）和小端 RGB10（通道由低到高，高两位为零）。支持连续存储、行填充至 18 或 32 的倍数，以及按相同跨度填充每平面的行数。三轴分别允许升序或降序，三通道顺序自动识别。逐行验证完整阶梯结构，优先保留完整网格。输出跨度止于最后一个节点，包含内部填充。

## 分析访问日志

```sh
python -B -m tools.qemu_telemetry.trace_analyzer edits.log \
  --window-seconds 0.1 --output tools/qemu_telemetry/isp-lut-report.md
```

默认输出文件名为 `isp-lut-map.md`。输出位置应与本目录的同名模板区分。支持 QEMU log 后端的 `memory_region_ops_write` 和 `memory_region_ops_read`，以及 GDB 的带地址 watchpoint 命中和紧随其后的 `bt`。QEMU 可用 `-msg timestamp=on` 记录时间，原生事件的地址为 MemoryRegion 内偏移。支持在 QEMU 行末追加 `pc=0x8044 stack="load_lut;apply_profile"`，也支持显式 GDB 记录。

```text
watchpoint op=write addr=0x81000000 size=4 pc=0x8044 thread=1 ts=1.001 space=physical region=RAM stack="load_lut;apply_profile"
```

连续访问按 CPU 或 GDB 线程统计，要求地址相邻或重叠，默认滚动时间窗内至少 729 次。首尾相连或重叠的合格窗口合并，每条事件只计一次。无时间戳、PC、访问宽度或调用栈时，报告标记缺失。无时间戳的区段仅依据访问顺序统计。

## 定向测试

```sh
python -B -m pytest -q -p no:cacheprovider \
  --basetemp=tools/qemu_telemetry/.pytest-tmp tools/qemu_telemetry/tests
```
