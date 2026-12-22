# MC892 V2.40 同函数同输入的两份映像差分

**一份合成镜像里改 1 bit 的表字节，能让同一个固件函数对同一输入的输出整体改变；改另一张与它无关的表，输出逐字节不变。** 这是本仓"字节级补丁真的会改变固件行为"的最小可复跑证据：同一段原厂 CRC32 例程、同一组输入、同一个 QEMU 11.1.3 切片夹具，只有镜像内容不同。两份镜像的整机冷启动都走完 S1–S4。

诊断对象是 `program` 里的 IEEE CRC32 表（例程 VA `0x587938` 读它），以及一张它不读的 SHA-256 K 常量表。两者都在启动自检覆盖区间之外（见 [启动自检覆盖测绘](re-mc892-boot-selfcheck-coverage.md)）。

## 1. 两张表的位置

| 表 | 部件偏移 | 客体 VA | 前 4 个字（小端） |
|---|---:|---:|---|
| IEEE CRC32（256×4 B） | `0xB4D448` | `0xC7D448` | `00000000 77073096 EE0E612C 990951BA` |
| SHA-256 K（64×4 B） | `0xB4D848` | `0xC7D848` | `428A2F98 71374491 B5C0FBDC 09B5DBA5` |

例程通过 `program +0x4578F4`（`ldr` 字面量）取 CRC 表基址、`program +0x4E4E42` 取 SHA-256 K 表基址，两处与 `s1_trust_sfu2_probe.primitive_reads` 的公开表摘要一致。**偏移是部件相对偏移**（`program` 部件偏移 = VA − `0x130000`），与派单交接页早先写成 VA 的示例不同。

## 2. 方法

`qemu/s1_hle_runner.py` 的切片夹具在 `-M none -cpu cortex-a7` 上载入 `program` 的指令片段、两张表片段与 4 组输入，`blx 0x587939` 调用原厂一次性包装例程；每组输入返回状态字与 32 位 CRC。三份镜像只差在 `parts["program"]` 的一个字节：

| 镜像 | 改动 | 原始字节 → 补丁字节 |
|---|---|---|
| `A` 原厂 | 无 | — |
| `B` CRC 表项 1 | `program + 0xB4D44C` | `96 → 97`（`0x77073096` → `0x77073097`） |
| `C` 装载范围外对照 | `program + 0xB4D848`（在 `table` 切片 `[0xB4D448,0xB4D848)` 之外） | `98 → 99`（`0x428A2F98` → `0x428A2F99`） |

驱动脚本已进仓：[qemu/table_diff.py](../qemu/table_diff.py)（`python -B qemu/table_diff.py --out <dir>`，输出 `table-diff.json` 与 `verdict` 三项判据）；本节数字由它复现。

## 3. 结果

| 输入 | 字节 | `A` 原厂 | `B` CRC 表补丁 | `C` 阴性对照 | `B` 与 `A` 差异 |
|---|---:|---|---|---|---|
| 空 | 0 | `00000000` | `00000000` | `00000000` | 无（例行不读表） |
| `123456789` | 9 | `cbf43926` | `00a8ea83` | `cbf43926` | 全 32 位改变 |
| 字节斜坡 | 256 | `29058c73` | `2cab62ca` | `29058c73` | 全 32 位改变 |
| UPD 载荷 | 90,225,664 | `48830b6a` | `0102d031` | `48830b6a` | 全 32 位改变 |

- `A` 的四个值与 Python `zlib.crc32` 逐一相同，其中 `48830b6a` 与容器外层 CRC 一致（`DISASM_VERIFIED` + `QEMU_VERIFIED`）。
- `B` 的三组非空输入全部改变；空输入不变，符合"表只在有空字节时被索引"（`QEMU_VERIFIED`）。
- `C` 的四组输出与 `A` **逐字节相同**。**但必须说明这个对照的适用范围**：`0xB4D848` 落在固件切片装载范围之外（`table` 切片为 `program[0xB4D448,0xB4D848)`），所以 `C` 相等是因为被改的字节根本没被载入，而不是因为"另一张表不影响 CRC"。它只能证明"切片装载范围之外的改动不进入本次观测"，不能当作"无关表改动无影响"的阴性对照。真正的阴性对照需要在同一卸载-装载范围内改一个不被读取的字节，本仓尚未做（`NOT_RUN`）。

## 4. 整机对照

把 `B` 的字节同样打进完整合成 NAND（`--patch program:0xB4D44C:97`），用 `qemu/observe_mc892_boot.py --seconds 60` 跑零售冷启动：

| 镜像 | S1 | S2 | S3 | S4 |
|---|---|---|---|---|
| `B`（CRC 表项补丁） | `QEMU_VERIFIED` | `QEMU_VERIFIED` | `QEMU_VERIFIED` | `QEMU_VERIFIED` |

收据 `/home/user/github-project/lumix/s1/build/b1/run-crctable/summary.json`。可见该表不在启动自检覆盖区间内，补丁不阻止启动（与 [覆盖测绘](re-mc892-boot-selfcheck-coverage.md) 的 13 组矩阵一致）。

## 5. 适用范围与未验证项

| 项 | 状态 |
|---|---|
| 表字节改变 → 例程输出改变（切片夹具） | `QEMU_VERIFIED` |
| 装载范围外字节改变 → 输出不变 | `QEMU_VERIFIED`（仅此口径） |
| 无关表改变 → 输出不变（真正的阴性对照） | `NOT_RUN` |
| 打过补丁的整机镜像仍过 S1–S4 | `QEMU_VERIFIED` |
| 该补丁在真机上的表现 | `NOT_RUN`（`HARDWARE_VERIFIED = 0`） |
| 其它函数（LUT 采样、查表分派）的同类差分 | `NOT_RUN`；本轮只做 CRC32 表这一处 |
| 该差分作为回归被门禁自动执行 | `NOT_RUN`；脚本已进仓但未接入 `research/probes/s1_verify_repo.py` 套件（避免新增跳过项） |

## 6. 复跑

```sh
base=/home/user/github-project/lumix/s1
"$base/.venv/bin/python" -B qemu/table_diff.py --out "$base/build/table-diff"

img="$base/build/b1/v-crctable.img"
"$base/.venv/bin/python" -B qemu/mk_mc892_variant.py -o "$img" --patch program:0xB4D44C:97
"$base/.venv/bin/python" -B qemu/observe_mc892_boot.py \
  --qemu "$base/build/mc892-stock-combined/obj/qemu-system-arm" --nand "$img" \
  --nand-sha "$(sha256sum "$img" | cut -d' ' -f1)" --seconds 60 --out "$base/build/b1/run-crctable"
```
