# MC892 第七阶段整合验收

2026-12-03 在 `main` 整合电源模型、DWC3 虚拟 USB 主机、APU0 SSP2、JPEG 五窗及 PVC SDIO/MT6630。QEMU 8.2.2 从独立源码目录净重编。固定 V2.40 NAND 的零 shim 启动通过 S1–S4，耗时 17.911 秒。移交和末态均读取 294/294 个 ThreadX TCB。全仓验收 41 套 874/874 项通过，失败、错误和跳过均为 0。DC-S1 机身验证为 `NOT_RUN`。

本页保存 Phase 7 统一构建的签核。后续 `aa99bfe` 已通过 912/912 项并复核原厂 H8 首包，应按对应二进制和收据比较。 [当前交接](../HANDOVER.md) · [BIS、APU0 与图像专项](re-mc892-peer-handoff.md)

## 派单与合入

| 派单 | 主线提交 | 交付与验收范围 |
| --- | --- | --- |
| P7-A1 / A2 | `a08d888` / `bc26578` | 电源契约、电池提示对照、原厂键消息。Relay 原 A2 记录为 `done`，原厂主菜单仍为 `NOT_VERIFIED`。 [电源和菜单](re-mc892-battery-unlock-menu.md) |
| P7-B | `5e8bf05` | DWC3 虚拟 USB 主机及原厂驱动的诊断枚举。后续 OUT 传输进展见 [USB 收据](re-mc892-dwc3-live-usb.md)。 |
| P7-C1 / C2 / G | `6910a02` / `b8ea538` / `a9a6cff` | ARM/Thumb 插件构建、活体套件和原厂 Hook 契约。 [套件](re-mc892-runtime-plugin-suite.md) · [Hook](re-mc892-plugin-hooks.md) |
| P7-D / I | `f80c073` / `fb249a0` | 槽 3、原样主循环与隔离命令环消费，C/Python 差分同步。 [APU0](re-mc892-apu0-consume.md) |
| P7-E | `311a7be` | JPEG 五个整页窗。后续 JPD 部分控制窗和解码验证另见 [JPEG 模型](re-mc892-jpeg-cdu-model.md)。 |
| P7-F / H | `b6fa15a` / `4222a08` | MT6630 硬件契约和 PVC SDIO 模型。 [无线模型](re-mc892-wifi-sdio-model.md) |
| P7-Z | `b661e9d` / `454d49f` | 更新板级覆盖目录，整合净重建与本页终验。 [MMIO 分类](re-mc892-mmio-xref-catalog.md) |

## P7-A2 电池提示与按键

原派单交付树 `1da96be` 的五个文件已经独立复核，117 项回归全部通过，实质交付以 `bc26578` 合入本地 `main`。最终统一构建使用同一 QEMU、供电、输入与采样参数做了两轮无按键对照，唯一处理变量是 UART `0x14` 的数据字段。七次按键在独立正常供电轮实测。 [电源契约](re-mc892-battery-auth.md) · [P7-A2 交付与证据](re-mc892-battery-unlock-menu.md)

| 工况 | 零售 QEMU 观测 |
| --- | --- |
| UART `0x14` 数据为 `00 00 00 00` | 5.4 秒抓到原厂时区提示。电池提示发布点命中为 0，随后停在模式 1017 的 `0x1E` 重启提示。MENU/SET、四方向、DISP、MENU/SET 共七次按键均进入 `0x2E1990`。按键后七帧与按键前的 SHA-256 相同，主菜单为 `NOT_VERIFIED`。 |
| UART `0x14` 数据为 `FF FF FF FF` | 约 11.4 秒命中发布点 `0x224F20` 与 `0x54F9AC(0x4F)`，15 秒抓到原厂电池提示。 |
| 按键轮和异常响应轮 | APU0 停在 `0x3EB3`，命令生产数 17、消费数 0，就绪半字 `0x7B005FC8` 为 0。RTOS 和外部 Data Abort 均为 0。CPU3 Data Abort 分别为 4,082 和 4,029，属于 LPAE 转换、访问标志或权限异常。 |

APU0 活体追踪在 `0x3F9B` 将就绪半字的字址 `0x2FE4` 存入 `M[0x020C]`，1,386 次微码存储中没有写到目标半字。静态候选 `0x366A` 位于 `0x3196` 的下游，可经该指针执行间接半字写。写入值和触发自然槽 3 的来源仍待确认。

## 板级接线和运行验收

| 模块 | 验收 |
| --- | --- |
| JPEG CDU/JPU | 板级 qtest 覆盖五个地址窗、四路 GIC 及 JPU 有界 RAM 读取。零售冷启动采样时通道空闲。 [模型](re-mc892-jpeg-cdu-model.md) · [板级测试](../qemu/test_jpeg_cdu.py) |
| PVC SDIO/MT6630 | 板级 qtest 覆盖 `0x7C304000`、INTID 91/92 与复位状态。零售冷启动采样时控制器未开钟、未选卡。零售驱动绑定、无线关联及原生 PTP/IP 待验证。 [模型](re-mc892-wifi-sdio-model.md) · [板级测试](../qemu/test_wifi_sdio.py) |
| SSP2/APU0 | qtest 验证 INTID 402 的上升沿转发、持续高电平、APU 局部复位和整机复位后再次触发。零售固件初始化时实写 `CR1=4`、`IMSC=0`，随后启用 GIC 402。观测窗内 402 电平变化与确认均为 0。独立消费者夹具完成 17/17 条，零售自然轮为 0/17 条。 [指令和夹具证据](re-mc892-apu0-consume.md) · [接线回归](../research/probes/test_re_apu_consume.py) |
| DWC3 | 板级回归覆盖 QMP 主机连接、控制传输、端点和 DMA。最终零售轮附接 HS 主机时控制器未进入运行态，INTID 151 确认为 0。此前 HS/SS 枚举在 `DIAG_SHIM` 下完成，USB-PTP 停在 `OpenSession`。 [活体 USB 证据](re-mc892-dwc3-live-usb.md) |
| ARM/Thumb 插件 | 将独立复跑的期望 QEMU SHA-256 固定为本轮净编摘要。四枚插件共六次调用，HUD 恢复原帧，能力审计 21/21 条与来宾 RAM 一致。零售固件经 `QEMU_RAM_LOADER` 执行插件后恢复计时。 [插件套件和证据口径](re-mc892-runtime-plugin-suite.md) |

## MMIO 与复跑

目录记录 126 个窗口、893 个页，其中专用 52 页、通用 64 页、风险 777 页。五个 JPEG 页的 252 条静态访存划入已建模范围，历史指令证据保留。Top-15 来自 55 个候选页，共 680 条已解析读写，包含 679 条 4 B 访问和一条 2 B 写。 [MMIO 目录](re-mc892-mmio-xref-catalog.md) · [Top-15](re-mc892-mmio-top15-semantics.md)

密钥卫生、文档链接和注册表校验通过。两个新增外设通过 `-Werror` 编译。整体构建记录 9 条来自 QEMU 8.2.2 上游源码的 `const` 限定符告警。

在主仓根目录执行。首个命令复用本轮的独立 QEMU 8.2.2 源码，向新目录生成构建。全仓门禁可直接复用已经验过的 `mc892-phase7-final`。

```sh
base=/home/user/github-project/lumix/s1
py="$base/.venv/bin/python"
build="$base/build/mc892-phase7-final"

sh qemu/build_qemu_mc892.sh "$base/build/mc892-phase7-source" "$base/build/mc892-phase7-repeat"
"$py" -B research/probes/s1_verify_repo.py --all --json --qemu-build "$build" --board-qemu "$build/obj/qemu-system-arm"
```

| 收据 | 路径或摘要 |
| --- | --- |
| 统一 QEMU 和构建日志 | `/home/user/github-project/lumix/s1/build/mc892-phase7-final/`，二进制 SHA-256 `6383228c04ecd31608e416cb213990083c7e09f9d9adffcd232a6b0d902028fc` |
| 固定零售 NAND | 前后 SHA-256 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414` |
| 最终零售活体 | `s1/build/e2e-logs/mc892-phase7-live/`，包含 `final-live-verification.json`、`matched-status14.json`、原始记录、截图和复跑命令 |
| 原 P7-A2 收据 | `s1/build/e2e-logs/mc892-p7a2-battery-menu/`，包含交付原始记录、SHA-256 清单和独立复跑日志 |
| 最终门禁与插件复验 | `s1/build/e2e-logs/mc892-phase7-final-signoff/`，包含 `full-repo-gate.json` 和 `runtime-suite-final/telemetry.json` |
