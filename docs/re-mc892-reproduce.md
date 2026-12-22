# MC892 V2.40 复现与验收

2026-12-04 的证据基线为 `aa99bfeddbcf2e570a612f16d25be4d93c38cd12`。全仓门禁 43 套、912/912 项通过，失败、错误、跳过均为 0。固定 NAND 默认冷启动在同一四核 QEMU 进程通过 S1–S4。主菜单和分页仍为 `NOT_VERIFIED`，P7-A2 的 Relay `done` 表示任务交接状态。真机计数 `HARDWARE_VERIFIED = 0`。 [启动四阶段](re-mc892-boot-observer.md) · [P7-A2 实测](re-mc892-battery-unlock-menu.md)

## 准备本机路径

使用 Bash 和 jq，从待验提交的仓库根目录执行。新输出都写到仓外独立目录。历史验收用的 ZIP、NAND、构建和收据作为只读输入。已有 Python 为 `$base/.venv/bin/python`，构建脚本当前也固定使用这一路径。

```bash
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
base=/home/user/github-project/lumix/s1
py="$base/.venv/bin/python"
firmware="$base/lumix-s1/firmware/S1___V24.zip"
key_file="$base/../S1/S1-key.txt"
src="$base/build/mc892-phase7-source"
stock_build="$base/build/mc892-stock-combined"
stock_nand="$base/build/e2e-logs/nand.img"
receipts="$base/build/e2e-logs/mc892-stream-irq"
generic="$base/tools/qemu/usr/bin/qemu-system-arm"
export PYTHONDONTWRITEBYTECODE=1
export S1_QEMU="$generic"
umask 077
replay=$(mktemp -d "$base/build/mc892-replay.XXXXXXXX")
git rev-parse HEAD | tee "$replay/checkout.txt"
test -x "$py"
```

| 用途 | 本机依赖及输入 |
|---|---|
| 固件完整性、NAND 生成 | Python 3、Node.js、Info-ZIP、SHA-256 工具和可读取的外部 AES 密钥文件。只向工具提供文件路径，密钥值留在本机私有文件与工具管道中。 |
| `-M mc892` 构建 | QEMU **8.2.2** 原始源码树，主机 C 编译器、GNU 构建工具、Ninja、pkg-config，以及 GLib、libfdt、pixman、Capstone 和 libjpeg 开发文件。复用项目 venv。其中缺少可用的 distlib 时，脚本会向本次私有构建目录安装哈希固定的 0.3.9。 |
| 通用 ARM 夹具 | 项目保留的 **11.1.3** 通用 QEMU，含 `virt-11.1`，以及 `arm-none-eabi-` 工具链。若宿主动态库缺失，先用 `ldd "$generic"` 定位。[Arch 上的固定版本提取脚本](../qemu/install-arch.sh) 可从已缓存的包重提。 |
| 完整门禁 | 上述两种 QEMU、可读固件和密钥、Git、OpenSSL、FFmpeg/ffprobe、7z、NumPy、Pillow、`$base/.cache/dc-s1/VariCam_VLTs.zip`，以及干净的 `$base/Luminol` checkout，HEAD 为 `626d3726b6c11e99c771e5d3a40b7c74633e6ce0`。测试依赖的本地样本位置按各脚本查找规则解析。 |
| 冷启动观测 | 使用 Python 自带的 GDB remote 客户端和本机 Unix socket。整套复跑在本机执行。 |

## 原厂 ZIP 到零 shim NAND

原包缺失时，从项目首页的松下 DC-S1 许可页取得 V2.40，按下列摘要核验。[原厂样本与来源](baseline.md) · [固件清单](../evidence/dc-s1-v24.json)

```bash
printf '%s  %s\n' a4bb56afe92ce767b5d12b9a03d29482106ff9ee84106811a7d84a6b303d0883 "$firmware" | sha256sum -c -
unzip -t "$firmware"
test "$(unzip -p "$firmware" S1___V24.bin | sha256sum | cut -d ' ' -f 1)" \
  = 1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd
"$py" -B inspect_container.py "$firmware" --summary-only --key-file "$key_file" \
  > "$replay/container.json"
jq -e '.status == "OFFLINE_VERIFIED" and .verified_entries == 53 and .skipped_entries == 0' \
  "$replay/container.json"
"$py" -B qemu/mk_mc892_flash.py --firmware "$firmware" -o "$replay/nand.img"
chmod a-w "$replay/nand.img"
nand="$replay/nand.img"
printf '%s  %s\n' 3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414 "$nand" | sha256sum -c -
```

ZIP 为 88,129,170 B，BIN 为 90,226,176 B，成员 SHA-256 为 `1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd`。生成器使用固定外部密钥路径，校验分区后发布 138,412,032 B、65,536 页的 NAND。省略所有 `--shim` 选项。仅复跑后续步骤时，可令 `nand="$stock_nand"` 并核验同一摘要。 [容器检查器](../inspect_container.py) · [NAND 生成器](../qemu/mk_mc892_flash.py)

## 构建板模和审计插件

从未打项目补丁的 QEMU 8.2.2 源码构建。官方 `qemu-8.2.2.tar.xz` 的记录 SHA-256 为 `847346c1b82c1a54b2c38f6edbd85549edeb17430b7d4d3da12620e2962bc4f3`。脚本复制输入树到本次构建目录，再配置 ARM softmmu、TCG、板模、Capstone 与插件。 [构建脚本](../qemu/build_qemu_mc892.sh) · [板模构建背景](re-mc892-soc-qemu-bringup.md)

```bash
test "$(cat "$src/VERSION")" = 8.2.2
build="$replay/qemu"
JOBS=8 sh qemu/build_qemu_mc892.sh "$src" "$build" 2>&1 | tee "$replay/qemu-build.log"
board="$build/obj/qemu-system-arm"
audit="$build/obj/mc892-audit.so"
"$board" --version
"$board" -machine help | grep '^mc892 '
sha256sum "$board" "$audit" | tee "$replay/qemu-sha256.txt"
```

应见 `QEMU emulator version 8.2.2` 和 `mc892 Panasonic Lumix DC-S1 MC892 V2.40`。需要同历史收据使用完全相同的二进制时，令 `build="$stock_build"`，重设 `board` 与 `audit`。复核的历史摘要如下。其他构建路径或工具链可产生不同的可执行文件摘要，应记录实测值与命令。

| 历史构建产物 | SHA-256 |
|---|---|
| `build/mc892-stock-combined/obj/qemu-system-arm` | `c35bd1114d6fc22ab632c103fd767d09048979b2341e2d35016adb8b1b5b0232` |
| `build/mc892-stock-combined/obj/mc892-audit.so` | `b5a92d4736897e9a79eb5c63071c97240acc12c24fbb9201365670ad639fb82c` |

TCG 插件统计指令及读写。需要窄范围板级审计时，执行下列短命令，文件由 `--audit-out` 写入指定路径。S1–S4 使用下一节之后的独立观测器入口。 [板级短测](../research/probes/s1_soc_re.py)

```bash
"$py" -B research/probes/s1_soc_re.py board --firmware "$firmware" --qemu "$board" --nand "$nand" \
  --audit-out "$replay/cold-board.tsv" --timeout 60 > "$replay/board.json"
```

## 全仓门禁

```bash
"$py" -B research/probes/s1_verify_repo.py tests --dry-run --json > "$replay/test-plan.json"
"$py" -B research/probes/s1_verify_repo.py --all --json --key-file "$key_file" \
  --qemu-build "$build" --board-qemu "$board" > "$replay/gate.json"
jq '{status,hygiene:.hygiene.status,links:.links.status,registries:.registries.status,
     suites:.tests.suite_count,totals:.tests.totals}' "$replay/gate.json"
```

历史 `gate-aa99bfe.json` 的总状态和四个分项均为 `PASS`。当次检查 56 篇 Markdown、651 条链接、12 份 JSON，链接问题和密钥扫描命中均为 0。测试执行约 180 秒。提交变更后，文档与链接数量可以增长。以实际子项状态、退出码和测试统计为准。 [门禁选项、退出码和报告字段](repo-verify-tooling.md)

## 默认冷启动 S1–S4

```bash
"$py" -B qemu/observe_mc892_boot.py --qemu "$board" --nand "$nand" \
  --out "$replay/retail" --seconds 60 --collect-runtime-state > "$replay/retail.stdout.json"
jq -e '[.status, .S1.status, .S2.status, .S3.status, .S4.status]
       | all(. == "QEMU_VERIFIED")' "$replay/retail/summary.json"
```

观测器要求 `--out` 尚未存在，启动和退出各验一次 NAND 摘要。运行只用四核 TCG、固定 NAND 和默认设备输入。观测器通过本地 QMP/GDB 读证据，不写调试器客体内存。S1–S4 必须在同一个 PID 和 run UUID 内各自满足判据。脚本可正常写出 `NOT_VERIFIED` 的报告，因此还要检查 JSON。 [严格判据](re-mc892-boot-observer.md)

| 阶段 | 成功条件 |
|---|---|
| S1 | RTOS CPU2 的资源读取成功，并执行到交接路径。 |
| S2 | 原厂指令写 `0x80008000` 邮箱、发 SGI 2，CPU3 从 loader3 跳至 `0x80000000`。 |
| S3 | CPU3 的 Linux 3.18.18 实际挂载两个 SquashFS。报告同时核对 RTOS 对 rootfs2 的实际读盘。 |
| S4 | ICC1/ICSM 两端就绪，双向 SGI 14 和对应事件证据齐全。 |

历史收据 `mirror-cold/summary.json` 记录 PID `886113`、run UUID `d7517821-0ac5-4802-bc81-1d0faab2b11a`、15.532 秒、NAND 摘要前后一致。两次运行时快照各含 294 个 ThreadX TCB。典型输出还包括 `events.jsonl`、`native-trace.log`、`qemu.stderr`、`runtime_state.json`。S4 结论覆盖双系统启动和 IPC。菜单、录制、拍摄与真实外设各有独立验收条件。 [冷启动历史](re-mc892-e2e-coldboot.md)

## 无机身的独立入口

```bash
# 快速跑板级 ADC qtest，然后按需扩大到外设回归套件
MC892_BOARD_QEMU="$board" "$py" -B -m unittest -v \
  test_re_soc_qemu.QemuPeripherals.test_qemu_82_qtest_adc_and_configuration_windows
"$py" -B research/probes/s1_verify_repo.py tests --json --qemu-build "$build" --board-qemu "$board" \
  --suite test_re_soc_qemu --suite qemu.test_jpeg_cdu --suite qemu.test_wifi_sdio \
  --suite qemu.test_dwc3_device > "$replay/board-tests.json"

# 通用 ARM：只启动仓内自带串口夹具，预期 S1LAB_ARM_VIRT_OK
S1_QEMU="$generic" "$py" -B qemu/smoke.py --timeout 5

# 宿主 SDK：固件指纹、视频表、同一轮 HUD 快照回放
"$py" -B -m sdk.host.runtime --verify-only --firmware "$firmware"
"$py" -B -m sdk.host.runtime --video > "$replay/sdk-video.json"
"$py" -B -m sdk.host.runtime --snapshot "$replay/retail/runtime_state.json" \
  --observer-events "$replay/retail/events.jsonl" --format ascii
```

[qtest 寄存器与 IRQ](re-mc892-qtest.md) · [宿主 SDK、LUT 和 PTP 回放](mc892-sdk-guide.md) · [ARM/Thumb 运行时插件与独立 QEMU 回执](re-mc892-runtime-plugin-suite.md)

桌面工具走文件或合成数据。下面的模式查询返回北美 V2.4 已激活的 5952×3968、24p、200 Mb/s MOV。直闪模拟的相对曝光为 0 EV。

```bash
"$py" -B shooting_modes.py --firmware 2.4 --sfu2 --mode mov-6k --fps 24
"$py" -B flash_sim.py --mode M --shutter mechanical --seconds 1/200 \
  --gn 32 --power 1/4 --aperture 4 --iso 100 --distance 4 --since 2 --recycle 2
unzip -p "$base/.cache/dc-s1/VariCam_VLTs.zip" 'VLTs E-L/Nicest 709 E-L.vlt' > "$replay/NICE709.vlt"
"$py" -B inspect_vlt.py "$replay/NICE709.vlt" --probe 256 0 0 --cube "$replay/NICE709.cube"
"$py" -B tether_sim.py --scenario disconnect-reconnect
```

[拍摄模式](video-modes.md) · [LUT 和图片样本](baseline.md) · [媒体、音频、预算与标定命令](../README.md)

## 诊断与证据留存

| 现象 | 定位方法 |
|---|---|
| `input source changed`、`source directory already in use` 或补丁行不匹配 | 查看旧构建的 `source/.mc892-source`。净重建应使用上游 8.2.2 输入目录及全新的输出目录。`--incremental` 用于沿用同一输入源的私有构建。 |
| 报告缺少 `mc892` 或 `virt-11.1` | 核对两个可执行文件的版本及机器列表。板级命令显式用 `--board-qemu` 或 `--qemu "$board"`，通用夹具用 `S1_QEMU` 指向 11.1.3。 |
| `NAND SHA-256 mismatch`，或生成器提示路径已存在 | 核对 ZIP/BIN 和 NAND 摘要，换新输出文件名后重新生成。诊断 shim 的镜像单独保存。 |
| `--out` 已存在、QMP/GDB socket 无法就绪 | 传新的仓外子目录，路径过长时先用 `mktemp -d /tmp/mc892.XXXXXXXX` 取得短父目录。查看 `qemu.stderr`。 |
| 门禁 `FAIL`、`INCOMPLETE` 或发生跳过 | 查看 `gate.json` 的四项状态与 `.tests.suites[]`。按套件名复跑，检查依赖和仓外样本路径。密钥缺失时卫生项为 `SKIPPED_NO_KEY_FILE`，完整门禁随之失败。 |
| 冷启动停在某阶段 | 从 `summary.json` 取第一个失败阶段，用 `events.jsonl` 和 `native-trace.log` 对照该阶段判据。可增加窗口重试，每次使用新目录。保留每轮原始数据。 |

历史证据目录为 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-stream-irq/`。保存本次 checkout SHA、QEMU/NAND 摘要、构建日志、`gate.json` 和冷启动目录，沿用其相对布局便于复查。历史 `verified-reply-mirror.json` 还索引三组独立诊断。标志 0 时原厂发布反向环，追加图像节拍后 ARM 取走，标志 1 时转入 `0x17A5`。自然正向消费、就绪半字写入和主菜单仍待验收。诊断记录中的显式定相、外部帧和图像节拍应随收据保留。 [首包与反向环](re-mc892-apu0-consume.md)

```bash
jq '{status,suites:.tests.suite_count,totals:.tests.totals}' "$receipts/gate-aa99bfe.json"
jq '{status,duration_seconds,provenance}' "$receipts/mirror-cold/summary.json"
jq '.cases[] | {case,before_flag,forward,reply,halt}' "$receipts/verified-reply-mirror.json"
```
