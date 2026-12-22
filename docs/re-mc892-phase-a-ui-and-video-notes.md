# DC-S1 (MC892 V2.40) Stage-2 v2 Phase A 机内原厂风中文菜单（`Lumix S1 Mod`）、录制不限时开关与 400M 逆向归档笔记

本文档记录初代 **Panasonic LUMIX DC-S1（MC892 V2.40）** Stage-2 v2 在完成 Phase A（原厂纯黑双栏中文菜单、`Lumix S1 Mod` 原厂菜单无缝入口、`uiTSK` 丝滑刷新修复、`录制不限时` 面板开关、SD/CFexpress 卡直读与 `S1_CFG.BIN` 配置读写）后的稳态里程碑，并归档已暂缓的 400M ALL-Intra（GK/PAL 50Hz）逆向诊断根因，供后续 Phase C（神牛闪光灯四合一优化）或重启 400M 实验直接衔接。

- **安全红线**：**零刷机、零 NAND/Flash 写入、零持久 EEPROM 写入、零修改 `osdover` 分区**。所有增强代码与状态均驻留易失 RAM（`0x00E00000..0x00EFFFFF`），执行 `uninstall --v2` 或断电重启即 100% 恢复原厂；原厂温控/低电/卡满停录保护（`0x013F4F02`）保持原样未修改。

---

## 1. Phase A 核心能力与验证状态

| 功能项 | 验证状态 | 说明 |
|---|---|---|
| 原厂纯黑双栏中文菜单（`Lumix S1 Mod`） | `HARDWARE_VERIFIED` | 复用机内原厂 FDL 矢量中文字库（`0x00F737AC`/`0x00F737B4`/`0x00F737E6`），零内嵌字库，左栏 3 标签（`LUT` / `视频` / `系统`）+ 右栏列表与分页滚动条 |
| 原厂「设置 → 其它 → 在线使用手册」无缝入口 | `HARDWARE_VERIFIED` | 挂钩 `0x005CAFD4`（`BL 0x006550C6`），点击直接展开 `Lumix S1 Mod` 大面板，零原厂 AF 对焦框残留 |
| 原厂菜单项纯 RAM 改名 `Lumix S1 Mod` | `HARDWARE_VERIFIED` | 挂钩 `postboot1` `osd_get_char`（`0x01032B0E`）与 `osd_get_str`（`0x01032B40`），拦截 `str_id == 0x084F` 返回 UTF-16LE `"Lumix S1 Mod"`，覆盖全部 27 种语言；`ui --off` 或 `uninstall --v2` 立即还原原厂文案 |
| `uiTSK` 丝滑渲染与零延迟唤醒 | `HARDWARE_VERIFIED` | `lut_init()` 全 `.bss` 清零 + `0x002BD8AC` 心跳 Hook + Queue `0x112`（`0x00554640`，`msg[2]=0x00124113`）主动唤醒 + 立即脏标 `0x026D22D8`，真机实测操作流畅无卡顿 |
| **「录制不限时」机内面板开关 + 配置持久** | `HARDWARE_VERIFIED` | 位于 `视频`（`VIDEO`）标签第 1 行，与 USB RPC `rec-unlimit` 双向同步，并随 `A:\S1_CFG.BIN` / `B:\S1_CFG.BIN`（CRC32 校验）自动保存与恢复 |
| SD / CFexpress 卡直读 `*.S1L` 目录 | `HARDWARE_VERIFIED` | 扫描 `A:\LUT\*.S1L` 与 `B:\LUT\*.S1L`（最多 64 项）并机内热加载至 3 层 LUT 槽 |
| 纯 Live View 守卫 + Back 键 + 拨轮/触控 | `HARDWARE_VERIFIED` | `0x04973AA0` 守卫防止原厂菜单内误触发底部栏；Back Bank 1（`pkt[5] & 0x4000`）正常逐级返回；后转盘切行、顶拨轮调值、触控直接点击与防穿透 |
| `uninstall --v2` 全量 Hook 原子卸载 | `HARDWARE_VERIFIED` | 逐字节校验 MNT、CDU A/B/C、AVIO、EGL、Key、Touch、Online Manual、`uiTSK` 心跳、OSD 字符串与 6K 全部恢复原厂 |

---

## 2. 关键技术实现与固件锚点（`DISASM_VERIFIED`）

### 2.1 易失 RAM 布局（`stage2_v2.ld`）

驻留于 `0x00E00000..0x00EFFFFF`（RW+X 1 MiB，`L1 = 0x00E15C06`）：

| 地址区间 | 用途 | 当前实测大小 |
|---|---|---|
| `0x00E04000..0x00E04053` | `g_ctx`（与 Stage-1 ABI 兼容） | `84 B` |
| `0x00E04054..0x00E040AB` | Stage-1 块写跳板 | `88 B` |
| `0x00E040AC..0x00E0AFFF` | Stage-2 v2 `.text + .rodata`（`.data = 0`） | `24,548 B` |
| `0x00E0B000..0x00E37FFF` | Stage-2 v2 `.bss`（原厂快照、3 层 `17³` LUT、合成表、9³ 缓冲、UI 与 SD 目录状态；`lut_init()` 入口显式清零） | `102,608 B` |
| `0x00E38000..0x00E3DFFF` | 双载荷 `.s1l` v2 暂存区（`24 KiB >= 22,636 B`） | `24,576 B` |

### 2.2 新增 UI / 菜单入口 / 字符串改名 Hook 清单

| 子系统 | 挂钩地址 | 原厂半字 | 运行时行为与原子恢复 |
|---|---|---|---|
| 在线使用手册点击入口 | `0x005CAFD4`（`program`） | `0xF08A 0xF877` | `BL online_manual_hook_entry`：`ui_enabled != 0` 时直接打开 `UI_MODE_PANEL`（`panel_level = 1`），否则透传原厂 `0x006550C6` |
| `uiTSK` 100 Hz 心跳刷新 | `0x002BD8AC`（`program`） | `0xF2C6 0xFE40` | `BL ui_heartbeat_hook_entry`：消费挂起触控与 `g_ui_dirty`，拉高 `0x026D22D8` 立即脏标并调用原厂 `UI_DisplayUpdate (0x00584530)` |
| `uiTSK` 主动唤醒队列 | `0x00554640`（调用，无补丁） | — | 向 Queue `0x0112` 投递已验证无副作用的 `msg[2] = 0x00124113` 唤醒 `uiTSK`，消除静止画面下按键/触控延迟 |
| OSD 字符串单字符查询 | `0x01032B0E`（`postboot1`） | `0xF243 0x0245` | `B.W osd_get_char_hook_entry`（叶函数，零栈开销）：`r0 == 0x084F && g_osd_str_enabled` 时返回 UTF-16LE `"Lumix S1 Mod"[r1]`，其余执行原 `movw r2, #0x3045` 并跳回 `0x01032B12` |
| OSD 字符串指针查询 | `0x01032B40`（`postboot1`） | `0xF243 0x0145` | `B.W osd_get_str_hook_entry`（叶函数，零栈开销）：`r0 == 0x084F && g_osd_str_enabled` 时返回 `k_menu_title_s1mod`，其余执行原 `movw r1, #0x3045` 并跳回 `0x01032B44` |

**`str_id = 0x084F` 全语言实证**（`osdover` 指针表基址 `0x2F2254`，每语种步长 `0xC118` = `0x3046 × 4 B`，`postboot1` 查找表仅在 `0x01032DC8` 引用一次）：
- `lang[0]`（日语）：`取扱説明書のWebサイト`
- `lang[1]`（英语）：`Online Manual`
- `lang[6]`（简中）：`在线使用手册`
- `lang[7]`（繁中）：`線上手冊`

### 2.3 「录制不限时」开关与 `S1_CFG.BIN` 持久化

1. **面板入口**：在原厂菜单进入 **设置（扳手）→ 其它 → `Lumix S1 Mod`**（或在纯取景界面短按 `右方向键 / Fn14` 后按 `MENU/SET`）→ 按 `左` 回到左栏切换至 **`视频`（`VIDEO`）** → 按 `右`/`SET` 或顶拨轮/触控切换 **`录制不限时`**（`关闭` ↔ `开启`）。
2. **底层同步**：
   - 开启时原子修改易失 RAM `0x013F9B4A`（`0x462C → 0xBF00`）与 `0x013F78B2`（`0xD104 → 0xE004`）并执行 4 核 SMP I-Cache 同步；关闭或 `uninstall --v2` 时按精确原厂字节复原。
   - 面板动作 `UI_ACTION_VIDEO` 与 USB RPC `RPC_SUB_REC_UNLIMIT` 均以 `g_v2.rec_unlimited` 为唯一真值源并双向同步 `g_ui.video_unlimited`。
3. **卡内配置读写**：
   - 在 `LUT` 标签第 2 页点击 **`保存配置`（`SAVE CONFIG`）**，将 24 B `struct s1_cfg_blob`（`magic = 0x46433153 "S1CF"`、`version = 1`、`flags` 含 `bit0=JPEG烧录 / bit1=抖动 / bit2=回放Bypass / bit3=录制不限时`、3 层浓度与 LUT 索引、IEEE CRC32）写入 `A:\S1_CFG.BIN`（若 A 槽未就绪则回退 `B:\S1_CFG.BIN`）。
   - 执行 `sd-rescan` 或在面板点击 **`扫描SD卡LUT`** 时，`sd_load_config()` 首次自动校验 CRC32 并恢复已保存的开关状态（含 `录制不限时`）。

---

## 3. 归档笔记：400M ALL-Intra（GK/PAL 50Hz）逆向结论（当前暂缓，默认关闭）

> **当前状态**：根据阶段决策，400M ALL-Intra 功能**暂缓投入并保持默认关闭**（正常 `install --v2` + `ui --on` 完全不触碰任何视频质量表或视频编码路径；`vid-400m` 仅作为独立显式 USB RPC 保留用于后续研究）。以下完整记录已验证的事实与剩余根因，避免日后重复排障。

### 3.1 已验证通过的部分（`DISASM_VERIFIED` + `HARDWARE_VERIFIED`）

1. **MC892 V2.40 原生内置 400M ALL-Intra 配置**：
   - 固件内置完整 `116 B / 72 B / 20 B / 24 B` 编码器参数：`0x200B`（UHD 4K 400M 25p）、`0x203A`（C4K 400M 25p）、`0x2013`（4K-A 400M 25p），且 `0x005D4778` 映射已完整存在（`0x8F → 0x2B6`、`0x84 → 0x2AC`、`0x9B → 0x2BE`）。
   - 经实机确认初代 DC-S1 无机内“系统频率”切换菜单：国行（GK）/ 欧版机身出厂固化 PAL 50Hz（`*(uint32_t *)0x026D934C == 1`）。
2. **PAL 50Hz 40B RAM 质量表 `w[3]` 帧率分裂修复已验证生效**：
   - `program` 启动段通过 `.data` 描述符（`0x001300FC: 0x00DB50C4 → 0x026B0000`）将 ROM `0x00DD8528` 拷贝至 RAM `0x026D3464`。
   - 400M 条目在 RAM 中的精确地址为 `0x026D4904`（`0x8F`）、`0x026D4684`（`0x84`）、`0x026D4A94`（`0x9B`）。原厂 `w[3] = 3`（29.97p）会导致 PAL 机身在 `0x004ACF10`（25p）与 `0x004C1B50`（29.97p）之间出现时钟域分裂。
   - 将上述 3 行的 `w[3]` 改为 `2`（25p）后，`ui-diag` 实机回读 `w3_400m_ram = {0x8F: 2, 0x84: 2, 0x9B: 2}`，与原厂 PAL 25p MOV 条目（`0xC9/0xDB/0xD7`）完全一致，且 `uninstall --v2` 可 100% 原子恢复为 `(3, 3, 3)`。

### 3.2 剩余 0 字节挂死根因（`DISASM_VERIFIED` + `HARDWARE_VERIFIED`）

尽管菜单可见性与 PAL 25p 帧率码已全部对齐，真机实测在 GK 机身按下 400M 25p 录影后仍无法正常停录/关机，并在 CFexpress 卡留下 **0 字节** 的 `PPTB4823.mdt`。只读抓取运行期内存池表后已锁定精确根因：

1. **`postboot3` 10-bit 录影缓冲分配器（`0x013F36B8`，调用点 `0x013F6D42`）**：
   - `0x013F36B8` 调用 `0x013F7EF6()` 比较目标码率是否等于 `400,000,000`（`0x013F3960`）：
     - **150M 10-bit**：申请 **`232 MiB`**（`0x0E800000`），落入 `pool_id = 7`，总计 `613.5 MiB`；
     - **400M 10-bit**：申请 **`424 MiB`**（`0x1A800000 >= 256 MiB`），触发大块分支强制路由至 **`pool_id = 49`（`0x31`，`grp = 3`）**，总计 `805.5 MiB`。
   - 返回后 `0x013F359A: cbz r0` 静默吞掉分配失败，导致编码流水线在写入第 1 帧前死锁（`PPTB4823.mdt = 0 bytes`）。
2. **真机 `0x02BF5324` 内存池表实测证据**（`*(uint32_t *)0x026E0FE4 == 7`）：
   ```text
   pool_cnt = 7
   [0] grp=0 flg=1 words=['0x1', '0x00010100', '0x00000000', '0x0', '0x02bf0000']
   [1] grp=1 flg=0 words=['0x2', '0x01000001', '0x00000000', '0x1', '0x02bf0000']
   [2] grp=2 flg=1 words=['0x3', '0x00010102', '0x00000000', '0x2', '0x02bf0004']
   [3] grp=3 flg=0 words=['0x4', '0x01010003', '0x02aaaa00', '0x1', '0x02bf0000']
   [4] grp=4 flg=1 words=['0x5', '0x00010104', '0x00000200', '0x3', '0x02bf0000']
   [5] grp=5 flg=1 words=['0x6', '0x01010105', '0x00000200', '0x0', '0x02bf0000']
   [6] grp=6 flg=1 words=['0x7', '0x00010106', '0x00000200', '0x0', '0x02bf0000']
   ```
   `grp=3`（`[3]`）受限于 `0x02AAAA00`（约 42.6 MiB / 受限区），无法满足 `424 MiB` 单次申请。
3. **未来重启实验切入点**：若后续恢复 400M 实验，可直接在 `0x013F36CC` 验证将 400M 缓冲申请改为与 150M 相同的 `pool_id = 7` / `<= 232 MiB` 区间（仅 1 条指令），即可判断编码器在 CFexpress 卡上是否可正常成片。

---

## 4. 下一阶段计划（Phase C）

- **Phase C — 神牛（Godox）闪光灯四合一优化**：
  - 参考上游 DC-S5 `Luminol` 闪光灯插件架构，在 MC892 V2.40 逆向并按序移植：
    1. `Fn` 实时环境光预览（Live View 恒定预览切换）；
    2. 闪光模式帧率策略优化；
    3. M 档 / TTL 快速连拍抑制解除；
    4. 副厂（神牛）TTL 预闪与快门延迟校准优化。
  - 所有开关统一接入 `Lumix S1 Mod` 机内原厂风中文大面板并支持 `S1_CFG.BIN` 持久化与 `uninstall --v2` 原子复原。
