# DC-S1 (MC892 V2.40) Stage-2 v2 机内 JPEG 17³ 永久烧录、回放自动 Bypass、机内 UI 与 USB 调试完整手册（`HARDWARE_VERIFIED`）

2026-12-06 在零售初代 **Panasonic DC-S1（MC892 V2.40）** 真机上完成纯易失 RAM（**零刷机、零 NAND/Flash/EEPROM 写入**）Stage-2 v2 全功能真机闭环验收：

- **真机实拍 JPEG 17³ Direct-YCbCr NEON 永久烧录**（主图 `6000×3368` + 屏幕预览 `1920×1080` + EXIF 缩略图 `160×120` 同步永久烧录，且精确跳过 1/3 纵向降采样码率预估 Pre-Pass）：`HARDWARE_VERIFIED`
- **多 LUT（1–3 层）独立浓度预合成叠加 + 9³ `0xBEEF` 实时监看同步重烘焙**：`HARDWARE_VERIFIED`
- **回放自动 Bypass + 退回取景自动恢复**（看回放老照片恢复原色、新拍带 LUT 照片单层不重染，半按快门退回取景瞬间恢复 Live View LUT）：`HARDWARE_VERIFIED`
- **机内双模式 OpenVG 图形 UI（底部 3 行调参条 + 居中 3 标签控制面板）+ 触控防穿透**：`HARDWARE_VERIFIED`
- **6K Open Gate / 高速 4K 录制时长不限时（纯 RAM 开关，完整保留原厂热/电/卡停录保护 `0x013F4F02`）**：`HARDWARE_VERIFIED`
- **USB 只读心跳保活（`keepalive`）防 MNT 4–7 分钟自动休眠断链**：`HARDWARE_VERIFIED`

---

## 1. 固件实证锚点与安全边界（`DISASM_VERIFIED` + `HARDWARE_VERIFIED`）

### 1.1 纯易失 RAM 布局与零非易失写入红线

- 全程驻留于已验证的 RW+X 1 MiB 易失 RAM 段 **`0x00E00000..0x00EFFFFF`**（L1 描述符 `0x00E15C06`，`program` `0xFF` 擦除尾区 `0x00DF6000..0x00F50000`）：
  - `0x00E04000..0x00E04053`：`g_ctx`（84 B，与 Stage-1 向后兼容）
  - `0x00E04054..0x00E040AB`：Stage-1 块写跳板（88 B）
  - `0x00E040AC..0x00E0AFFF`：Stage-2 v2 `.text + .rodata`（当前 `24,548 B`，`.data = 0 B`）
  - `0x00E0B000..0x00E37FFF`：Stage-2 v2 `.bss`（`102,608 B`：原厂快照、3 层 `17³` LUT、合成表、4.8 KB L1 热点 Y 查表、9³ 缓冲、UI 与 SD 目录状态）
  - `0x00E38000..0x00E3DFFF`：双载荷 S1L1 v2 暂存区（`24 KiB >= 22,636 B`）
- 在线执行 `uninstall --v2` 会按精确原厂字节复原全部 Hook 点并执行 Cortex-A7 4 核 SMP I-Cache/BPI 同步；断电重启同样 100% 回到原厂状态。

### 1.2 全量 Hook 与原厂字节校验表

| 子系统 | 挂钩地址 | 原厂指令字节 | 目标 / 说明 |
|---|---|---|---|
| MNT USB RPC 冷入口 | `0x01C52600` | `0xE92D 0x4FF1` | `b.w stage1_entry`（`0x00E04054`），原厂跳板 `0x01C53C60` 不变 |
| **真 `CDU_Enc` 编码器（Site A）** | `0x0059D7FE` | `0xF042 0xFC6F` | `program` `BL 0x005E00E0`（Pass-1） |
| **真 `CDU_Enc` 编码器（Site B）** | `0x0065E054` | `0xF782 0xF844` | `program` `BL 0x005E00E0`（实拍主图/预览/缩略图主路径） |
| **真 `CDU_Enc` 编码器（Site C）** | `0x014FE50C` | `0xFAC386F3` | `postboot3` `VclCduJpegControlEnc::Start` A32 `BLX 0x005E00E0` |
| **回放自动 Bypass（AVIO 平面切换）** | `0x004D4136` | `0xF098 0xF93A` | `program` `0x004D40E8 → BL 0x0056C3AE`，配合模式字 `u8[0x026D1C64] == 2`（回放） |
| OpenVG HUD 渲染（`uiTSK239/240`） | `0x00F72698` / `0x00F6B2DC` | `0xF41C 0xDFA3` / `0xF424 0xD981` | `BL eglSwapBuffers (0x0038F5E2)`，画布 `1600×1200`、LCD 扫描区左上 `1024×682` |
| 物理按键与拨轮过滤 | `0x00403C8C` | `0xF7FF 0xFF6F` | `BL key_filter (0x00403B6E)`，快门半按/全按永久透传 |
| **触控屏防穿透（`TPL_GetTouch`）** | `0x00224D6A` | `0xF355 0xFDED` | 全固件唯一 `BL 0x0057A948` 调用点；UI 打开时排空 FIFO 并返回 `0` |
| **原厂菜单无缝入口（在线使用手册）** | `0x005CAFD4` | `0xF08A 0xF877` | `BL 0x006550C6`：直接打开 `Lumix S1 Mod` 中文大面板，零 AF 框残留 |
| **原厂菜单项纯 RAM 改名 `Lumix S1 Mod`** | `0x01032B0E` / `0x01032B40` | `0xF243 0x0245` / `0xF243 0x0145` | `postboot1` `osd_get_char`/`osd_get_str` 拦截 `str_id == 0x084F` 返回 UTF-16LE `"Lumix S1 Mod"`，零修改 `osdover` |
| **`uiTSK` 心跳刷新（丝滑修复）** | `0x002BD8AC` | `0xF2C6 0xFE40` | `BL 0x00584530`，配合 Queue `0x112`（`0x00554640`）主动唤醒与立即脏标 `0x026D22D8` |
| 6K / 高速 4K 时长开关（面板可切换） | `0x013F9B4A` / `0x013F78B2` | `0x462C` / `0xD104` | `0xBF00` (`nop`) / `0xE004` (`b.n +8`)；集成于面板「视频 → 录制不限时」；停录保护 `0x013F4F02` 零修改 |

Phase A 中文原厂风 UI、原厂菜单改名与 400M 归档细节另见 [Phase A 机内菜单与 400M 归档笔记](re-mc892-phase-a-ui-and-video-notes.md)。

### 1.3 真机关键踩坑与实证结论

1. **真 `CDU_Enc = 0x005E00E0`（而非 `0x005E078E`）**：
   - `0x005E078E`（`0x0059D72C` / `0x0065E1B0`）经真机实测为 **`CDU_Dec`（回放 JPEG 解码器）**，实拍 0 命中。
   - 真正的编码器 `0x005E00E0` 与 DC-S5 Luminol `0x068243C0` 参数偏移逐字节一致：`+0x04 y_addr`、`+0x08 c_addr`、`+0x20 w`、`+0x24 h`、`+0x28 y_stride`、`+0x2C c_stride`、`+0x3C packed (0=semi-planar)`、`+0x48 fmt_48 (0=NV12, !=0=NV16)`。
   - 实拍 FINE JPEG 真机实测记录：`idx 0` 为 `6000×1120, stride=38400` 码率预估 Pre-Pass（`param+0x74 == 0xFFFFFFFF`，由 `0x0065D452` 写入，已显式过滤防 M/S 尺寸每 3 行重染）；`idx 1` 主图 `6000×3368 (stride=12800)`、`idx 2` 预览 `1920×1080`、`idx 3` 缩略图 `160×120` 全部以 `NV16` 命中烧录（中心像素 `0x14F84C → 0xFB1444`）。
2. **MMU 三域实时映射（`0x5C` 活体读 `TTBR0` 实证）**：
   - `TTBR0[0x160] = 0x16015C06`（Cached）、`TTBR0[0x161] = 0x16111C02`（Uncached）、`TTBR0[0x300] = 0x30011C02`（Uncached 真实 DRAM）、`TTBR0[0xB00] = 0xB0011C02`。
   - 域 1（`0x80000000..0xEFFFFFFF`）硬件地址减 `0x80000000` 映射到 CPU VA：`< 0x16100000` 为 Cached（逐行 Clean+Inv/Clean），`>= 0x16100000` 为 Uncached（直接读写 + `dsb sy`）。
3. **DC-S1 实机物理键位与拨轮（与固件字符串表 `C3AAD0` 不同）**：
   - `LEFT = 0x01`、`RIGHT (Fn14) = 0x02`、`UP = 0x04`、`DOWN = 0x08`、`CENTER (MENU/SET) = 0x10`、`SHUTTER_HALF = 0x200`、`SHUTTER_FULL = 0x800`。
   - `MENU/SET` 周围后转盘为 `raw8[0x3E]`（`CONTROL_DIAL`），前后辅助拨轮为 `raw8[0x40..0x43]`。
4. **OpenVG 视口与硬件叠层**：
   - `eglQuerySurface` 返回 `1600×1200`（stride 6400 B），但 LCD 扫描输出仅左上角 **`1024×682`**；Y 翻转必须使用 `surf_h = 1200`，UI 排版必须约束在 `1024×682` 内，且绘制前后须保存并临时关闭 `VG_SCISSORING (0x1131)` 与 `VG_MASKING (0x1130)`。

---

## 2. 模块清单与构建方法

### 2.1 核心源码

| 模块 | 路径 | 说明 |
|---|---|---|
| 17³ 标量核 / NEON 核 | [lut17_core.c](../tools/lut_codec/ycbcr17_ref/lut17_core.c) / [lut17_neon.c](../tools/lut_codec/ycbcr17_ref/lut17_neon.c) | Direct-YCbCr 四面体插值 + 16px NEON 加速 + 2×2 Bayer 抖动 |
| 多层复合 / 9³ 监看重烘焙 | [lut17_chain.c](../tools/lut_codec/ycbcr17_ref/lut17_chain.c) / [lut17_beef9.c](../tools/lut_codec/ycbcr17_ref/lut17_beef9.c) | 0–3 层独立浓度预合成 + `0x00B74A44` 18-bit `0xBEEF` 重打包 |
| 机内双模式 UI 引擎 | [s1_ui.c](../tools/ui_engine/s1_ui.c) / [s1_ui.h](../tools/ui_engine/s1_ui.h) | 纯裸机零堆 OpenVG 状态机与 5×7 位图字渲染（底部 3 行条 + 3 标签大面板） |
| Stage-2 v2 驻留固件 | [lut_v2.c](../sdk/runtime/mnt_lut_v2/lut_v2.c) / [lut_v2.h](../sdk/runtime/mnt_lut_v2/lut_v2.h) / [cdu_hook_shim.S](../sdk/runtime/mnt_lut_v2/cdu_hook_shim.S) | MNT RPC、CDU_Enc A/B/C、AVIO 回放自动 Bypass、EGL/按键/触控 Hook |
| USB 部署与调试工具 | [s1_hw_deploy.py](../tools/usb_transport/s1_hw_deploy.py) | 只读默认、EEPROM 备份、热装/卸载、3 层 LUT 加载、诊断与 `keepalive` 保活 |

### 2.2 构建与离线验证命令

在仓库根目录 `/home/user/github-project/lumix/s1/lumix-s1` 执行：

```zsh
# 1. 编译 Stage-2 v2 裸机载荷（需要 arm-none-eabi-gcc；产物在 .gitignore 忽略的 build/）
make -C sdk/runtime/mnt_lut_v2 clean all
arm-none-eabi-size sdk/runtime/mnt_lut_v2/build/stage2_v2.elf

# 2. 离线单元测试（协议门禁 + 9^3 容器往返 + 17^3/NEON/多层/UI 全套回归）
/home/user/github-project/lumix/s1/.venv/bin/python -B -m unittest -v test_mnt_live_lut
/opt/anaconda/bin/python -B -m pytest -q -p no:cacheprovider tools/lut_codec tools/ui_engine

# 3. 仓库卫生校验（确保未误带入 build/ 或 EEPROM 备份文件）
/home/user/github-project/lumix/s1/.venv/bin/python -B research/probes/s1_verify_repo.py hygiene
```

### 2.3 将 `.cube` 烘焙为双载荷 `.s1l` v2（22,636 B）

```zsh
# 将任意 17^3 / 33^3 / 65^3 .cube 烘焙为 64B 头 + 2,920B 9^3 监看 + 19,652B 17^3 成片
/home/user/github-project/lumix/s1/.venv/bin/python -B tools/lut_codec/s1_lut_bake.py \
  --input /path/to/my_look.cube \
  --with-ycbcr17 \
  --title MY_LOOK \
  --out-s1l /tmp/my_look_v2.s1l
```

---

## 3. 真机 USB MNT 调试、保活与操作全流程

### 3.1 相机进入 USB MNT 模式（`04DA:2370`，零持久写入）

- **真机服务模式入口**：
  - **方案 1（推荐）**：关机状态下同时按住 **回放键（PLAY） + `AF ON`** 再开机 → 插 USB-C 线连接电脑（**注意**：重新插上电池后的**第一次开机**进不去服务模式，需先正常开机再关机一次，然后再按住 **回放键 + `AF ON`** 开机即可进入）。
  - **方案 2（开机热进）**：正常开机状态下同时按 `右 + 下 + MENU/SET` → 松开后长按 `DISP.` 2–3 秒 → 再同时按一次 `右 + 下 + MENU/SET` → 插 USB-C。
- **Windows 用户注意事项**：
  - 安装 `pip install pyusb libusb-package` 后，`s1_hw_deploy.py` 会自动查找 `libusb-package` 后端，无需手动把 DLL 路径写进 `PATH`；Zadig 仍需对 `04DA:2370` Interface 0 安装 WinUSB。
  - Windows `.bat` 脚本路径必须使用纯 ASCII 字符，避免 `cmd.exe` 按 GBK 误解析 UTF-8 中文路径导致 `OSError [Errno 22]`。
  - 建议直接使用 `install --v2 --enable-ui` 在单次 USB 会话内完成热装 + 开启 `Lumix S1 Mod` 菜单（避免大传输后的 Windows USB 重枚举等待；SD 卡 `A:\LUT\*.S1L` 扫描请进机内 `Lumix S1 Mod` 菜单点击「扫描SD卡LUT」，切勿在 USB 线程同步阻塞扫卡）。若分步执行，Windows 下 `install` 后可等待 3–8 秒，且 MNT 空闲断链实测可能短至 30–60 秒。
  - Stage-2 v2（修复版）已将全部 v1（2,984 B）与 v2（22,636 B）`.s1l` 统一暂存于 `0x00E38000`（不再写旧地址 `0x00E06000`），且宿主机在检测到旧版 v2 代码占用 `0x00E06000` 时会直接拒绝写入，杜绝覆写 `.text` 导致的 `0x3A sub=0x03` 崩溃断电。
- 宿主机可用 `lsusb | grep 04da`（或 `s1_hw_deploy.py list`）确认枚举为 **`04da:2370`**。

### 3.2 定义快捷变量与首次 EEPROM 安全备份

```zsh
# 强烈建议加上 --settle 0.01 --timeout 4.0 避免高频 USB 读取触发 Errno 5 / 110
DEPLOY=(sudo /home/user/github-project/lumix/s1/.venv/bin/python -B \
  tools/usb_transport/s1_hw_deploy.py --settle 0.01 --timeout 4.0)

# 1. 只读探测机身指纹与 Hook 状态
$DEPLOY probe

# 2. 首次使用务必备份 513 KiB 活体 EEPROM（保存在仓库外的本地安全目录，严禁入库）
$DEPLOY backup-eeprom \
  --out-dir /home/user/github-project/lumix/.sim_diag/phase1_step39/my_s1_eeprom_backup
```

### 3.3 USB 调试保活（防 MNT 4–7 分钟自动休眠断开）

DC-S1 在 MNT 模式下若 4–7 分钟无 USB 通信，会自动断链休眠导致 `[Errno 110] Operation timed out`。等待编译/分析或间歇调试时，执行只读心跳保活：

```zsh
# 默认每 20 秒发一次极轻量只读 0x06+0x9B 心跳，每次发完立即释放 USB 句柄
$DEPLOY keepalive

# 可选自定义间隔（例如 15 秒）
$DEPLOY keepalive --interval 15
```

- 需要向相机发送其他 `$DEPLOY` 命令或操作时，按 **`Ctrl+C`** 干净停止 `keepalive` 即可，不会残留占锁。

### 3.4 热装 Stage-2 v2、装入 3 层 LUT 并开启机内 UI

```zsh
# 如已安装旧版先原子卸载（验证全部 10 处 Hook 字节 100% 恢复原厂）
$DEPLOY uninstall --v2

# 热装 Stage-2 v2 到易失 RAM（首次未清尾区需带 --force-v2-arena；默认自动开启 JPEG 烧录）
$DEPLOY install --v2 --force-v2-arena \
  --backup-dir /home/user/github-project/lumix/.sim_diag/phase1_step39/my_s1_eeprom_backup \
  --confirm LIVE_RAM_S1_V24

# 装入最多 3 路 LUT（支持在机内独立调节 0..100% 叠加浓度）
$DEPLOY layer-load --layer 0 /tmp/lut_swap_rb_v2.s1l
$DEPLOY layer-load --layer 1 /tmp/lut_teal_orange_v2.s1l
$DEPLOY layer-load --layer 2 /tmp/lut_magenta_v2.s1l
$DEPLOY layer-pct --layer 0 --pct 100
$DEPLOY layer-pct --layer 1 --pct 0
$DEPLOY layer-pct --layer 2 --pct 0
$DEPLOY chain-commit

# 启用机内 OpenVG 双模式 UI（同时开启触控防穿透）
$DEPLOY ui --on
```

### 3.5 机内按键与常用调试命令速查

**机内快捷键**：
- **短按右方向键（Fn14）**：呼出底部 3 行调参条（`LAYER` / `LUT` / `STRENGTH`）
  - **上 / 下方向键**：在 3 行之间切换（默认选中 `LUT` 行）
  - **左 / 右方向键 或 前后拨轮**：切层 / 切 LUT / 调浓度（实时同步监看 + 成片）
- **在底部条按 `MENU/SET`**：展开居中 3 标签控制面板（`LUT` / `VIDEO` / `SYS`），支持 **后转盘（`MENU/SET` 周围）** 上下切条目
- **半按快门 / `DISP` / `DELETE`**：立刻关闭 UI（半按/全按快门始终透传不耽误抓拍）
- **按回放键**：自动 Bypass 9³ 监看 LUT，退回取景自动恢复

**常用诊断与控制命令**：

```zsh
# 查看 JPEG 烧录计数、CDU 命中环形日志、中心像素烧录前后值
$DEPLOY jpg-diag

# 查看 UI 模式、回放模式字 0x026D1C64、EGL/按键计数、触控/AVIO Hook 字节与实时键包
$DEPLOY ui-diag

# 单独开关 JPEG 烧录 / 6K 不限时 / 临时旁路 / UI 预览
$DEPLOY jpg-bake --on          # 或 --off
$DEPLOY rec-unlimit --on       # 或 --off
$DEPLOY bypass                 # 临时关闭 Live View + JPEG 烧录
$DEPLOY ui --bar               # 或 --panel / --hide / --off

# 调试结束：原子卸载并复验全部原厂字节恢复（含 MNT、CDU A/B/C、AVIO、EGL、Key、Touch、6K）
$DEPLOY uninstall --v2
```
