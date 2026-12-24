# Codex 验收清单

状态：**可验收（离线与仿真部分）**。本清单不把任何未接相机的合成结果当作真实闪光结论。

本轮结果含 2e2b4b5 之后的本地修复与 TRACE 对照分析。下方快照仅标识修复前的远端基线。指定测试不覆盖全部仓库。

## 仓库快照

- 主仓库：`s1-flash-release`
- 分支：`main`
- 验收功能基线：`76a4ebe`（`Add Windows MC892 QEMU build support`）
- 验收文档提交：以 `git log -1` 为准；文档提交不改动功能代码
- 远端：本地已验证的 `5d75531`、`fc108c9` 曾待推送；当前分支状态以 `git status --branch` 为准，工作树无未跟踪文件。
- 基线：`89180ee`
- 当前未跟踪文件：无
- 历史副本：`s1-phase-c`、`s1-flash-lab` 未修改

## 验收范围

本轮可验收内容：

- Alpha 2 严格配对、分段曝光统计和逐指标缺帧判定。
- S1FT v2 编码/解码，保留 v1 兼容。
- 真机预遍、缩略图、平钟、未知事件、DROPPED 和模式事件的诊断语义。
- 离线策略、帧身份、时基注入、预算反例、VD 网格评分。
- Windows 原生 MC892 QEMU 的源码构建脚本与 SD 输入跨平台修复。

不在验收范围：

- 真实快门延迟、曝光间隔、闪光同步、热靴单/多触点和出光完整性。
- 任何需要连接、部署或刷写真实相机的结论。

## 必跑命令

```sh
python -B -m pytest -p no:cacheprovider -p no:faulthandler \
  tools/usb_transport/tests tools/ui_engine/test_s1_ui.py \
  research/probes/test_verify_repo.py

python -B ../00-交接/alpha2_probe.py --strict
python -B research/probes/s1_verify_repo.py links
```

预期结果：

```text
344 passed, 26 subtests passed
QEMU HostCore / VIN: 22 passed（板级扩展套件合计 60 passed）
Unmet targets: 0
links: PASS
```

本文记录 2026-12-24 在 Windows 10 + Python 3.12 上的复现条件，缺任一项会得到不同数字，但都不代表功能退化：

- `26 subtests passed` 需要 `pytest-subtests`；未安装时同一套件只报 `344 passed`。
- 原生 GCC 与 `arm-none-eabi-*` 必须在 `PATH` 中，否则 `test_s1_ui.py` 的编译类用例失败。本机为 `D:/lumixs1/.build-tools/arm13/arm-gnu-toolchain-13.3.rel1-mingw-w64-i686-arm-none-eabi/bin` 加 `F:/ai-tools/WinLibs/mingw64/bin`。
- 用户名或 `TEMP` 含非 ASCII 时，GCC 输出路径会被截断成 `pytest-of-??????` 并使链接失败。设 `TEMP`/`TMP` 到纯 ASCII 目录可复现。
- QEMU HostCore / VIN 的 22 项需要 `MC892_QEMU_BUILD`、`MC892_BOARD_QEMU` 指向本机模型，并把 MSYS2 的 `mingw64/bin` 放进 `PATH` 提供运行期 DLL；`sdk/tests/test_host.py` 还需要带 `pywin32` 的解释器（本机为 `.build-tools/s1-test-venv`），否则 worker 全部报 `PROTOCOL`。
- `test_verify_repo.py` 的 `RealRepositoryTests` 会校验工作树干净并比对 Luminol 参考克隆；本机参考在 `.build-tools/Luminol-ref-626d372`（HEAD 与脚本期望值一致），但脚本默认路径是 Linux 布局，需显式传参：`python -B research/probes/s1_verify_repo.py hygiene --luminol <该目录>`。工作树若有未提交改动，该用例也会失败。

严格探针关键值：

```text
valid pair: 1
mismatched participant_id / drive_mode / image_format: 0
full_to_exposure: 10
exposure_gap: 0
gap_12: -20
gap_23: 20
missing frame 3: (10, -20, None)
missing frame 2: (10, None, None)
```

## ARM 构建

```sh
mingw32-make -C sdk/runtime/mnt_lut_v2 -j4
```

记录值：

```text
text = 29232 B
data = 0 B
bss = 108960 B
stage2_v2.bin = 29236 B
SHA-256 = 146ce852833e4714aa9537f8875722d8038fa3d7370d9136ae2c29416be8364a
```

`text` 是 `arm-none-eabi-size` 给出的 `.text`+`.rodata` 合计；`.rodata` 按 8 字节对齐后与 `.text` 之间有 4 字节填充，因此 BIN 比 `text` 大 4 字节。

## QEMU 模型

已从官方 QEMU 8.2.2 源码构建 Windows MC892 模型。构建入口：

```sh
export S1_DTC_SRC=/path/to/dtc
JOBS=8 sh qemu/build_qemu_mc892_win.sh /path/to/qemu-8.2.2 /path/to/qemu-mc892-win
```

本机最终产物：

```text
qemu-system-arm.exe = 45M
SHA-256 = 16863bf5fd10d050c539ca6741665dda42abddee3a4208fca9098a80c6e79a97
QEMU emulator version 8.2.2
mc892   Panasonic Lumix DC-S1 MC892 V2.40
```

最小启动验证（TCP qtest）：

```text
readl 0x7c168000
OK 0x0000000000000000
```

QEMU 是可运行的板级模型，不是实机时序证明。当前没有可启动的明文原厂 V2.40 固件/合法密钥；`ocf-archive` 的 `decrypted_partitions` 经已知函数字节核对仍是密文，不能用于反编译闪光路径。

## 建议的 Codex 审查顺序

1. `tools/usb_transport/flash_timeline.py`：严格分组、跨控制域配对、缺帧原因。
2. `tools/usb_transport/flash_trace.py`：v1/v2 头部、丢弃计数、未知事件、缩略图门槛。
3. `sdk/runtime/mnt_lut_v2/flash_trace.c`、`flash_trace.h`：v2 记录器、停止竞争、丢弃计数。
4. `sdk/runtime/mnt_lut_v2/flash_panel.c`、`lut_v2.c`：DRAIN、SMALL JPG、预遍分类、Site C。
5. `qemu/build_qemu_mc892_win.sh`、`qemu/mc892_sd_input.c`、`docs/flash-qemu-win-build.md`：Windows MC892 构建。
6. `docs/flash-alpha2-handover.md`、`docs/flash-offline-research.md`：边界和后续断点。

## 阻塞项

真实目标仍严格阻塞在实机数据：

- 需机主明确授权后才能连接 DC-S1、执行只读 PTP/USB 采集或部署 resident。
- 需要真实快门/曝光/同步参考、闪光灯实际出光脉冲和至少 A/B 对照轮次。
- 没有这些数据，不得声称已降低真实首张延迟、连拍限速或提高实际出光完整性。

下一阶段入口见 `docs/flash-alpha2-handover.md` 和 `docs/flash-offline-research.md`。
