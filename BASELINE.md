# Panasonic LUMIX DC-S1 原项目记录（MC892 V2.40）

> 以下记录来自闪光诊断功能加入之前的版本。文中的实机验证只针对当时的功能和构建。当前版本进度请看[项目首页](README.md)。

初代 **Panasonic LUMIX DC-S1（MC892 V2.40）** 纯易失 RAM 机内运行时增强套件、全分区固件逆向文档与桌面工具链。

- 原项目将增强代码和 LUT 放在易失 RAM，设计上不刷写 NAND、Flash 或 EEPROM。内存中的运行状态会在断电后丢失。存储卡上的配置和已处理的照片会保留。实验性代码仍可能引起死机或拍摄中断。

---

## 当前能力与验证状态

| 功能模块 | 状态 | 说明 |
|---|---|---|
| **9³ `0xBEEF` 实时监看 LUT** | `HARDWARE_VERIFIED` | 支持普通照片风格（Standard 等，无需 V-Log）实时 LCD/EVF/HDMI 监看与双槽无闪烁乒乓切换 |
| **17³ Direct-YCbCr NEON 机内 JPEG 永久烧录** | `HARDWARE_VERIFIED` | 挂钩真 `CDU_Enc` (`0x005E00E0`) 全链路 A/B/C，主图 + 预览 + 缩略图同步永久烧录，精确跳过码率预估 Pre-Pass |
| **1–3 层 LUT 独立浓度叠加** | `HARDWARE_VERIFIED` | 0–100% 独立浓度预合成叠加，运行时零额外像素开销，并实时重烘焙 9³ 监看表 |
| **回放自动 Bypass + 退回取景恢复** | `HARDWARE_VERIFIED` | 按回放自动关闭监看 LUT（老图原色、新图不二次叠色），半按快门退回取景自动恢复 |
| **机内原厂风中文 UI（`Lumix S1 Mod`）+ 触控防穿透** | `HARDWARE_VERIFIED` | 复用机内原厂 FDL 矢量中文字库，纯 RAM 将原厂「设置 → 其它 → 在线使用手册」改名为 **`Lumix S1 Mod`** 无缝进入（零 AF 对焦框、`uiTSK` 心跳唤醒丝滑流畅），同时保留纯取景右方向键（Fn14）底部 3 行快调栏与后转盘/顶拨轮/触控操作 |
| **SD / CFexpress 卡直读 `*.S1L` 与配置持久** | `HARDWARE_VERIFIED` | 机内扫描 `A:\LUT\*.S1L` / `B:\LUT\*.S1L` 热加载 LUT，支持 `A:\S1_CFG.BIN`（CRC32）保存与自动恢复全部开关及 3 层配置 |
| **6K Open Gate / 高速 4K 不限时录制（面板开关）** | `HARDWARE_VERIFIED` | 集成于 `Lumix S1 Mod` 面板「视频 → 录制不限时」开关（与 USB `rec-unlimit` 双向同步并支持保存），完整保留原厂 `0x013F4F02` 温控/低电/卡满保护 |
| **USB 只读心跳保活（`keepalive`）** | `HARDWARE_VERIFIED` | 防止 MNT 模式下 4–7 分钟自动休眠断链，随时 `Ctrl+C` 干净释放 |
| **53/53 官方固件分区逆向与 QEMU 冷启动** | `OFFLINE_VERIFIED` | 全分区校验建档，零售 NAND 零 shim 通过 S1–S4 冷启动 |

---

## 快速导航

| 你想做什么 | 入口文档 |
|---|---|
| Phase A 原厂风中文菜单（`Lumix S1 Mod`）、录制不限时开关与 400M 逆向归档 | [Phase A 机内菜单与 400M 归档笔记](docs/re-mc892-phase-a-ui-and-video-notes.md) |
| Stage-2 v2 完整构建、`.cube` 烘焙、保活调试、快捷键与诊断命令 | [Stage-2 v2 真机验收与调试完整手册](docs/re-mc892-still-jpeg-lut-v2-hw.md) |
| USB MNT 模式进入方式（零持久写入）与实机首测报告 | [USB MNT 实时 LUT 真机首测报告](docs/re-mc892-mnt-live-lut-hw.md) |
| 全仓子系统文档总索引与证据口径 | [文档索引](docs/README.md) |
| 内录/外录 35 个拍摄模式族、地区与帧率规格 | [初代 DC-S1 拍摄模式表](docs/video-modes.md) · [视频表与 400M ALL-I 逆向](docs/re-mc892-video-sfu2.md) |
| 桌面工具、固件容器校验、QEMU 板级复跑与历史终验 | [复现与验收手册](docs/re-mc892-reproduce.md) · [交接与优先级](HANDOVER.md) |

---

## 快速构建与离线测试

构建裸机载荷需要 GNU Arm Embedded 工具链（`arm-none-eabi-gcc`）；离线测试需要宿主机 C 编译器与 Python（`pytest`、`numpy`、`Pillow`），真机部署需要 `libusb` + `pyusb`。

```sh
# 1. 编译 Stage-1 与 Stage-2 v2（产物留在 .gitignore 忽略的 build/）
make -C sdk/runtime/mnt_lut clean all
make -C sdk/runtime/mnt_lut_v2 clean all
arm-none-eabi-size sdk/runtime/mnt_lut_v2/build/stage2_v2.elf

# 2. 离线回归测试（协议安全门禁 + 9^3/17^3/NEON/多层合成 + OpenVG UI 状态机）
python3 -B -m unittest -v test_mnt_live_lut
python3 -B -m pytest -q -p no:cacheprovider tools/lut_codec tools/ui_engine

# 3. 仓库卫生扫描（核对零密钥/固件/EEPROM 泄露）
python3 -B research/probes/s1_verify_repo.py hygiene
```

将 `.cube` 烘焙为双载荷 `.s1l` v2（`22,636 B`：64 B 头 + 9³ 监看 + 17³ 成片）：

```sh
python3 -B tools/lut_codec/s1_lut_bake.py \
  --input /path/to/look.cube --with-ycbcr17 --title MY_LOOK --out-s1l /tmp/my_look_v2.s1l
```

---

## 真机热装与调试速查（`DC-S1 V2.40`）

1. **进入服务 / USB MNT 模式（`04DA:2370`）**：关机状态下同时按住 **回放键（PLAY） + `AF ON`** 再开机 → 连接 USB-C，运行 `lsusb -d 04da:2370` 确认（**注意**：重新插上电池后的首次开机进不去，需先正常开机再关机一次，再按组合键开机）。
2. **首次务必备份本机 EEPROM**（保存在仓库外本机安全目录，**严禁共享或提交**）：

```zsh
DEPLOY=(sudo "$(command -v python3)" -B tools/usb_transport/s1_hw_deploy.py --settle 0.01 --timeout 4.0)

$DEPLOY probe
$DEPLOY backup-eeprom --out-dir "$HOME/.local/share/lumix-s1/my_eeprom_backup"
```

3. **热装、加载 3 层 LUT、开启 UI、调试保活与原子卸载**：

```zsh
# 热装 Stage-2 v2（纯易失 RAM）
$DEPLOY install --v2 --force-v2-arena \
  --backup-dir "$HOME/.local/share/lumix-s1/my_eeprom_backup" \
  --confirm LIVE_RAM_S1_V24

# 加载 3 路 LUT 并开启机内 OpenVG 双模式 UI（含触控防穿透 & 回放自动 Bypass）
$DEPLOY layer-load --layer 0 /tmp/lut_1_v2.s1l
$DEPLOY layer-load --layer 1 /tmp/lut_2_v2.s1l
$DEPLOY layer-load --layer 2 /tmp/lut_3_v2.s1l
$DEPLOY chain-commit
$DEPLOY ui --on

# 间歇调试防 USB 自动休眠（需要执行命令时按 Ctrl+C 停止）
$DEPLOY keepalive

# 诊断与原子卸载（逐字节校验全部 Hook 恢复原厂）
$DEPLOY jpg-diag
$DEPLOY ui-diag
$DEPLOY uninstall --v2
```

完整快捷键说明与进阶排障见 [Stage-2 v2 真机验收与调试完整手册](docs/re-mc892-still-jpeg-lut-v2-hw.md)。

---

## 后续路线图

- **阶段 A — 原厂风中文菜单与脱机 LUT 工作流（已完成）**：
  - ✅ 扩容易失 RAM 布局并升级为原厂纯黑双栏中文菜单 **`Lumix S1 Mod`**（复用机内 FDL 矢量中文字库，保留底部 3 行快调栏，纯 RAM 改名并无缝挂接原厂「设置 → 其它 → 在线使用手册」入口，修复 `uiTSK` 心跳与 Queue `0x112` 唤醒实现丝滑刷新）；
  - ✅ 实现 **SD / CFexpress 卡 `A:\LUT\*.S1L` / `B:\LUT\*.S1L` 机内直读**、`A:\S1_CFG.BIN` 配置持久化，以及面板内 **「录制不限时」** 开关。
- **阶段 C — 同步 Luminol 闪光灯四合一优化（适配神牛等副厂灯，下一重点）**：
  - 按 `Fn 实时环境光预览` → `闪光帧率策略` → `M档/TTL 快速连拍` → `神牛 TTL 延迟优化` 依次完成 MC892 移植、实机标定并接入 `Lumix S1 Mod` 面板。
- **阶段 B（暂缓归档）— 400M ALL-Intra 与手动双原生 ISO**：
  - GK/PAL 机身 400M ALL-Intra 已定位至 `postboot3 @ 0x013F36B8` 申请 `424 MiB` 触发 `pool_id=49 (grp=3)` OOM 根因，默认关闭并归档于 [Phase A 与 400M 归档笔记](docs/re-mc892-phase-a-ui-and-video-notes.md)；手动双原生 ISO 锁定待 Phase C 后择机推进。

---

## 仓库目录结构

```text
sdk/runtime/mnt_lut/        Stage-1 块写跳板与 v1 实时 9^3 LUT 运行时
sdk/runtime/mnt_lut_v2/     Stage-2 v2 完整驻留固件（17^3 JPEG / 多层 / 回放 Bypass / UI / 6K）
tools/lut_codec/            .cube/.vlt 烘焙器与裸机 17^3 标量/NEON/多层/9^3 核心库及单测
tools/ui_engine/            零堆 OpenVG 双模式 UI 状态机、宿主机帧缓冲预览与单测
tools/usb_transport/        USB MNT 传输层、安全门禁与 s1_hw_deploy.py 部署/保活工具
docs/                       真机手册、53/53 分区逆向专题、视频模式表与证据索引
qemu/ & registry/           MC892 板级 QEMU 建模、RTOS/硬件映射注册表与离线探针
```

---

## 历史逆向基线与归档索引

本项目前期已完成初代 DC-S1 V2.40 全量 **53/53 官方固件分区**校验建档、五路/六路深度逆向、桌面分析工具与 QEMU 8.2.2 `-M mc892` 零售 NAND 零 shim 冷启动（历史基线 `aa99bfe` 通过 43 套 912/912 项全仓回归）。详细复跑与归档文档见：

- [系统地图](docs/system-map.md) · [固件容器实测](docs/firmware-container.md) · [基线记录](docs/baseline.md)
- [升级校验](docs/re-mc892-updater-safety.md) · [信任根与 SFU2](docs/re-mc892-trust-sfu2.md) · [EEPROM 校准](docs/re-mc892-eeprom-cal.md)
- [RTOS/MMU ABI](docs/re-mc892-rtos-abi.md) · [协处理器 ISA](docs/re-mc892-coproc-isa.md) · [OSD/SD/按键](docs/re-mc892-osd-sd-input.md) · [QEMU 复跑手册](docs/re-mc892-reproduce.md)

---

## 致谢与许可

- 本项目在架构与算法设计上参考了上游 **LUMIX DC-S5 开源项目 [LumiMod/Luminol](https://github.com/LumiMod/Luminol)**（MIT License，`Copyright (c) 2026 LumiMod`），特此致谢。
