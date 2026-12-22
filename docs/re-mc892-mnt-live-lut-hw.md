# DC-S1 (MC892 V2.40) USB MNT 实时 LUT 真机首测报告（`HARDWARE_VERIFIED`）

2026-12-05 在零售初代 **Panasonic DC-S1（MC892 V2.40）** 真机上完成零刷机、纯易失 RAM 的 USB MNT 实时 LUT 闭环验证。**G1（普通照片风格实时监看 LUT）**、**G2（USB 易失 RAM 热装与原子卸载）** 及 **G3（100 项库 `item_001/005/100` 真机乒乓热切）** 均达到 **`HARDWARE_VERIFIED`**。脱敏收据见 [真机首测收据 JSON](evidence/real_s1_mnt_live_lut_20261205.json)。

---

## 1. 安全边界与真机加固点

* **零非易失写入**：全程不写 NAND、不写持久 EEPROM、不刷 `.upd` 固件。所有代码与 LUT 仅驻留易失 RAM（`0x00E04000..0x00E06BA7` 与冷入口 `0x01C52600`），在线执行 `uninstall` 或断电重启即 100% 恢复原厂。
* **三道硬门禁**：`tools/usb_transport/s1_hw_deploy.py` 默认只读，拦截写操作码（`0x9C` / `0x3A`）；执行 `install` 必须同时满足确认口令 `LIVE_RAM_S1_V24`、通过 SHA-256 复验的 513 KiB 活体 EEPROM 备份目录（含唯一机身校准 `eep_adj_128k.bin`，离线保管不入库），以及活体 `probe` 全部指纹通过。
* **Cortex-A7 4 核缓存一致性**：
  1. 挂钩点选在冷入口 `0x01C52600`（`0xE92D 0x4FF1` → `0xF5B1 0x9528`，即 `b.w 0x00E04054`），与热分发器 `0x01C53C6A` 相距 5.7 KiB，原厂跳板 `0x01C53C60` 保持未改动；
  2. `0x9C` 写完 Stage-1 与冷钩子后，强制只读 `0x5C` 扫过 128 KiB `eep_fix`（`0x001B0000`，4× 32 KiB 4 路 L1 D-Cache），把脏缓存行驱逐到 L2（PoU）后再触发首次 `0x3A`；
  3. 自包含 Stage-1（80 B，[stage1.S](../sdk/runtime/mnt_lut/stage1.S)）在块写后调用原厂 `0x005B767D` 清理 D-Cache 并广播 4 核 SMP `ICIALLUIS/BPIALLIS`；
  4. Stage-2（[lut39.c](../sdk/runtime/mnt_lut/lut39.c)）每次写乒乓槽与快照复原均执行 `0x005B767D` D-Cache Clean；`sub=0x07 (UNHOOK_SELF)` 在机身内先 `lut_shutdown()` 再复原 `0x01C52600 = 0xE92D 0x4FF1` 并广播 SMP I-Cache 同步。

---

## 2. 零售真机进入 `04DA:2370` 的两条无持久写入路径

相比早期调查文档 [USBMNT/MNT 通道进度](re-mc892-mnt-usb-lut-channel.md)，本轮经反汇编与真机复验纠正了旧结论：真正通向 MNT 模式 4（`04DA:2370`）的是 `0x0040283C` 动态调用 `0x00523C20(r0=2)`（读取 `u8[0x026D1FF6]`），而非 `0x0068711C`（`r0=4`）。零售机因 OW-A `u16[0x00165C26] == 1`，默认插线枚举 PTP `04DA:2374`。两条原厂内置入口均不向永久 EEPROM 落盘：

| 入口 | 触发方式 | 内存状态与关机保护 |
|---|---|---|
| **方案 1（真机已实测）** | 关机状态下同时按住 **回放键（PLAY） + `AF ON`** 再开机 → 插 USB-C（注：重插电池后的首次开机进不去，需先正常开关机一次再按组合键进入） | `0x00224A06 → 0x002E3168 → 0x00224A30` 将 RAM 中的 `u16[0x00165C26]` 暂置为 `2`。关机同步路径 `0x005B9FDE` / `0x005BA0A2` 在写盘前均检查 `cmp r1, #2`，大于等于 `2` 时强制从 `[0x026D1804+4]` 写回原值 `1`，绝不污染 EEPROM |
| **方案 2（静态闭合）** | 正常开机后：同时按 `右 + 下 + MENU/SET` → 长按 `DISP.` 2–3 秒 → 再次同时按 `右 + 下 + MENU/SET` → 插 USB-C | 仅推进纯易失 RAM `u8[0x026D1FF5]`（`0→1→2`）与 `u8[0x026D1FF6]`（`→2`），不触碰 OW-A 内存区 |

---

## 3. 真机实测结果与经验修正

* **USB 稳定性**：真机 `04DA:2370`（`EP 0x01 OUT / 0x81 IN`）在高频连续 `0x5C`（1030 B 回包）读 512 KiB 时，2 ms 静置间隔会触发偶发 `[Errno 5] Input/Output Error`；同时对未停滞的 DWC3 端点盲目调用 `clear_halt()` 会破坏 data toggle。修正为仅在 `EPIPE` 时 `clear_halt` 并使用 `--settle 0.01 --timeout 4.0` 后，513 KiB 备份、`install`、`demo-triad`、`item_001/005/100` 与 `uninstall` 全程零错误通过。
* **原厂函数返回契约**：真机实测发现 `0x0056C3AE` 为 `void` 函数——当通道已处于目标关闭态（Type 0）时，它经 `0x0056C4F4` 提前返回且不改写 `r0`，导致残留表地址 `0x0282348C` 留在 `r0`。已在 [lut39.c](../sdk/runtime/mnt_lut/lut39.c) 改为 `void` 调用签名，修复后 `demo-triad` 四态全绿。
* **真机验收摘要**（2026-12-05，相机处于 **Standard (`STD.`) 普通照片风格**）：
  * `probe`：`is_dc_s1_mc892=true`、`eep_act_valid=true`、`trampoline_stock=true`、`hook_state="stock"`、`slots_verified=true`、`ready_for_install=true`；`eep_fix` SHA-256 `2604bad6…` 与 V2.40 解密固件一致。
  * `install`：`stage1.bin` 80 B、`stage2.bin` 2 块上传、128 块 L1 D-Cache 驱逐耗时 2.13 s、`LUT_INIT` 返回 `rc=0, initialized=1`。
  * `demo-triad`（`--out-mask 0x7`）：`bypass_start (slot 0) → S1_IDENTITY_9CUBE (slot 1) → S1_TEALORANGE_100 (slot 2) → bypass_end (slot 0)` 全返回 `rc=0`，肉眼在 LCD 实时观测到明显青橙变色及干净恢复。
  * 100 项库真机热切：`item_001.s1l → item_005.s1l → item_100.s1l` 连续生效，乒乓槽位依次翻转 `1 → 2 → 1`，全返回 `rc=0`。
  * `uninstall`：`rc=0, initialized=0`，主机 `0x9B` 复核 `0x01C52600 == [0xE92D, 0x4FF1]`，拔线重启后机身完全正常。

---

## 4. 复跑命令（从仓库根目录执行）

```bash
# 1. 编译真机加固载荷（产物留在被 .gitignore 忽略的 build/）
make -C sdk/runtime/mnt_lut clean all

# 2. 离线回归单测（同时由 research/probes/s1_verify_repo.py tests 自动执行）
python3 -B -m unittest -v test_mnt_live_lut

# 3. 真机接入 04DA:2370 后：只读验真 + 强制 EEPROM 备份
sudo $(which python3) -B tools/usb_transport/s1_hw_deploy.py --settle 0.01 --timeout 4.0 probe
sudo $(which python3) -B tools/usb_transport/s1_hw_deploy.py --settle 0.01 --timeout 4.0 \
  backup-eeprom --out-dir ./my_s1_eeprom_backup

# 4. 热装易失 RAM 载荷 + 三态演示 + 原子卸载
sudo $(which python3) -B tools/usb_transport/s1_hw_deploy.py --settle 0.01 --timeout 4.0 \
  install --backup-dir ./my_s1_eeprom_backup --confirm LIVE_RAM_S1_V24
sudo $(which python3) -B tools/usb_transport/s1_hw_deploy.py --settle 0.01 --timeout 4.0 \
  uninstall
```

配套离线烘焙器见 [s1_lut_bake.py](../tools/lut_codec/s1_lut_bake.py)，宿主机部署器见 [s1_hw_deploy.py](../tools/usb_transport/s1_hw_deploy.py)。当前已闭环的是 **实时监看通道（LCD/EVF/HDMI）**；机内 JPEG 直出烘焙与脱离 USB 的 SD 卡加载为后续里程碑（见 [下一轮 LUT 目标](next-goal-prompt.md#dc-s1-实时-lut-下一轮目标)）。
