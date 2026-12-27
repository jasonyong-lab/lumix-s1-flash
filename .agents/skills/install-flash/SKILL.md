---
name: install-flash
description: Install, verify or roll back the local FLASH.S1P plug-in on a preconfigured Lumix DC-S1 V2.40 Lutista+ v2.5.2 card exposed by USB PC(Storage).
---

# 加装 FLASH 卡端插件

先读取仓库根目录的 [AGENTS.md](../../../AGENTS.md) 和 [FLASH-USB.json](../../../FLASH-USB.json)。没有本地仓库时可直接读 [操作单](https://raw.githubusercontent.com/jasonyong-lab/lumix-s1-flash/main/AGENTS.md) 和 [校验清单](https://raw.githubusercontent.com/jasonyong-lab/lumix-s1-flash/main/FLASH-USB.json)。两者不一致、无法读取或缺乏本机磁盘权限时停止。

1. 区分检查、加装、升级、恢复。用户仅要求检查时不得写入。
2. 只定位 USB 挂载的启动卡。按操作单核验机型、原版七项不变文件和启动列表。仅能操作用户确认的卡。无法确定时一次问清。
3. 新装使用清单中指定的 ZIP，先在电脑备份，先插件后列表。禁止执行卡内命令、刷机身、整套替换基座或开通上传。升级和恢复按操作单的独立分支处理。
4. 重新读卡。给用户一句中文结论，包含完成到哪一步、备份位置和下一步。电脑校验通过后，指导用户安全弹出再冷启动，机内确认 FLASH 和首次 JPEG 存卡。报错时先说明能否安全上机。
