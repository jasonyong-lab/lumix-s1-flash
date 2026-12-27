# FLASH · LUMIX DC-S1 闪光采集

beta.7 修复　请暂停安装 beta.5 和 beta.6。卡写入异常时旧版连续刷新共享设置，可能导致其他插件设置丢失。新版开关独立存入 FLAUTO.CFG，写完回读。旧版升级后首次须重新按 SET 开启。“关闭未保存”表示本次已停、重启仍可能恢复，按 SET 重试。仍失败请换卡或在关机后保留原文件排查。

**给 AI Agent**　用户要通过 USB 安装时，先读 [AGENTS.md](AGENTS.md)（[纯文本](https://raw.githubusercontent.com/jasonyong-lab/lumix-s1-flash/main/AGENTS.md)）和 [FLASH-USB.json](FLASH-USB.json)。只加装卡端插件，默认离线。没有明确的安装授权时先只读检查。

## 把这一句话发给能操作电脑的 Agent

```text
请按 https://github.com/jasonyong-lab/lumix-s1-flash 的 AGENTS.md，用 USB 给我已装 Lutista+ 的初代 DC-S1 测试卡安装 FLASH。先核对版本和备份，安装后读回验证。只改卡，不刷机身，不上传，遇到不匹配就停。
```

1. 只插一张已备份、能正常启动 Lutista+ 的测试卡。用 USB 数据线连接相机和电脑，开机选 **PC(Storage)**，按 **MENU/SET**。电脑提示格式化时取消。
2. 请 Agent 识别相机启动卡并安装。它会保留原来的五个插件。等它报告读回通过，安全弹出，等访问灯灭再断线、重启。
3. 先试普通单拍。进入 **设置 → 其他 → Lutista+ 设置 → FLASH**，在第一行按 **SET** 开启。拍一张 JPEG，约 5 秒后看“本次自动存卡”是否增加一组。同一张卡重启会记住这个开关。

**适用范围**　初代 DC-S1 / MC892、机身 V2.40、已正常使用原作者 [Lutista+ v2.5.2 默认五插件](https://github.com/qh7574/s1-mod-lutista-plus/releases/tag/v2.5.2)。需要电脑能访问可写的卡根目录。只读或不能确定目标卡时停止。自定义卡、新基座和原厂未装引导的相机不走这条流程。[松下 USB 连接说明，第 434 页](https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=434)

**这是小范围测试版。** 卡端加载和菜单已做仿真，尚未验收真实 USB 写入、相机稳定性和续航。它记录按键和 JPEG 等诊断事件，可能包括未闪光的拍摄。不会改变闪光或快门时序。这条安装路径不会上传数据。

沿用 [Lutista+ 的卡端部署方法](https://github.com/qh7574/s1-mod-lutista-plus/blob/v2.5.2/Deployment_Guide.md)。根目录新增 `FLASH.S1P`，在原版 `S1_PLUG.LST` 末尾加一行。机内双卡优先卡槽 1，首次测试建议只用一张卡。支持仓库技能的 Agent 可读取 [install-flash](.agents/skills/install-flash/SKILL.md)。

## 机内菜单

![FLASH 自动存卡一组后的菜单](docs/flash-ui/saved.png)

MC892 QEMU 菜单布局预览，电脑代绘字形。[首次开启前](docs/flash-ui/off.png) · [等待存卡](docs/flash-ui/waiting.png) · [写卡失败](docs/flash-ui/error.png)

正常保存不弹窗。“手动记录”包含快门校准、标签、记录、回看和导出。“拍摄工具”包含拍摄节奏、连拍配灯、手动降功率、连拍亮度和运行时版本。需要恢复时，把“请按原仓库 AGENTS.md 恢复这张卡安装前的状态”发给原 Agent，保留它给出的备份目录。

[下载本次加装包](https://github.com/jasonyong-lab/lumix-s1-flash/releases/download/v0.2.0-beta.7/FLASH-LutistaPlus-2.5.2.zip) · [全部测试包](https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.2.0-beta.7) · [完整功能和测试说明](REFERENCE.md) · [另用独立卡测试 Wi-Fi 上传](docs/flash-wifi-upload.md) · [后端分析](collector/AGENT-EXPORT.md)

[持续验证](https://github.com/jasonyong-lab/lumix-s1-flash/actions/workflows/flash.yml) · [上游变更检查](https://github.com/jasonyong-lab/lumix-s1-flash/actions/workflows/base-watch.yml) · [开发说明](plugins/flash_s1p/DEVELOPMENT.md) · [GPL-2.0-only 插件许可](LICENSES/GPL-2.0.txt)
