# Windows 原生 `mc892` QEMU 构建与验证

本页记录在 Windows 上构建本项目 QEMU 8.2.2 设备模型的独立步骤。该模拟器用于验证板级/寄存器/回调状态机，不是 DC-S1 实机，也不能替代真实快门、热靴、闪光回电或传感器时序测量。

## 前提

- 官方 QEMU 8.2.2 源码包（`download.qemu.org` 的 tarball，不是 GitHub archive）。
- 与 `subprojects/dtc.wrap` 匹配的 dtc 源码树（提交 `b6910bec11614980a21e46fbccc35934b671bd81`）。
- MSYS2 或等价 MinGW-w64 环境，包含：`gcc`、`make`、`ninja`、`meson`、`pkgconf`、`glib2`、`pixman`、`libjpeg-turbo`、`python3`。
- QEMU 的 `qemu-system-arm.exe` 运行时需要 MSYS2 `mingw64/bin` 中的 DLL 在 `PATH` 中。

`qemu/build_qemu_mc892_win.sh` 只修改临时源码副本，不修改传入的官方源码树。

## 构建

```sh
export S1_DTC_SRC=/path/to/dtc
JOBS=8 sh qemu/build_qemu_mc892_win.sh /path/to/qemu-8.2.2 /path/to/qemu-mc892-win
```

脚本会：

- 加入 `CONFIG_MC892` 与 MC892 设备源；
- 应用 `pl022-slave-clock.patch`；
- 保留 Windows 下无需安装树 softlink 的目标构建；
- 构建 `obj/qemu-system-arm.exe`；
- 断言 `-M help` 出现 `mc892`。

## 已在本机验证

```text
QEMU emulator version 8.2.2
mc892                Panasonic Lumix DC-S1 MC892 V2.40
```

使用 TCP qtest 读取 `0x7c168000`：

```text
readl 0x7c168000
OK 0x0000000000000000
```

## 不能用它证明的事项

- 真实首张快门延迟、曝光间隔、闪光触发、热靴单触点/多触点行为、回电和连续出光完整性。
- 原厂完整固件启动：本仓库不包含可启动原厂镜像所需的明文固件和密钥，且不得将密钥或原厂镜像纳入仓库。
- QEMU 设备模型是研究模型，不是松下原厂硬件时序的认证等价物。

真实结论必须在获得机主明确授权的 DC-S1 实机上，用外部时基和实际闪光/曝光参考采集。
