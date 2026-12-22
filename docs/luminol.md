# Luminol 与初代 DC-S1 的功能对照

核对版本为 `626d3726b6c11e99c771e5d3a40b7c74633e6ce0`。README 将目标列为 DC-S5 / S5D 2.90，注册表以 S5 2.9 命名。下表将作者报告的真机现象归在作者标明的机型下。本轮只读源码，DC-S1 机身测试均为 `NOT_RUN`。[固定提交][tree] · 上游 README（`Luminol/README.md`） · 功能文档（`Luminol/FIRMWARE_FEATURES.md`）

| 主题 | 核对到的输入、处理和输出 | 在初代 DC-S1 项目中的取舍与依据 |
|---|---|---|
| 容器、板型与操作系统 | S5 参考密钥与外部 S1-key.txt 的相等性为 `false`。S5 `pvc03v.c` 定义 NAND、DMP GPU、`program` 0x06280000 与启动窗 `0x104`。S5 模型（`Luminol/qemu/pvc03v.c`） | `OFFLINE_VERIFIED`。S1 核验 53/53 分段；DTB 根为 panasonic,pvc03v（仅 cpu@3），实测 `program` 链接基址 `0x00130000`、`loader2` 写入窗口 `0x116`、含 STM32L0 `usbcharge` 与 Lattice `LCMXO2-4000ZE`；已构建对标 S5 的 [MC892 注册表](../registry/mc892_v24.json) 与 [启动/QEMU 对照](re-mc892-qemu-boot.md) |
| 按机型拆分 | `registry/s5_v29.json` 保存目标机型和版本资料，`sdkgen.py` 读取注册表生成目标头文件等。机身入口在 `core/`，单项功能在 `plugins/`，通过 SDK 接口协作。注册表（`Luminol/registry/s5_v29.json`） · 生成器（`Luminol/tools/sdkgen.py`） · 入口（`Luminol/core/core_main.c`） · 插件接口（`Luminol/sdk/include/s5_plugin_abi.h`） | 借鉴“型号、版本与来源一起登记”，已为 DC-S1 2.40 建立独立机读 [mc892_v24.json](../registry/mc892_v24.json)（74 锚点、43 EGL/VG 入口、21 协处理器）并由 [s1_abi_probe.py](../s1_abi_probe.py) 自动校验。DC-S1 不直接套用 S5 地址或运行时源码。[S1 版本历史][fw] |
| 配置与持久化 | 桌面工具读取有序文本 `MODS/LIST.TXT`，检查列出的文件，常规同步会保留已有清单。机身按清单顺序加载。设置另存于 A/B 两份 KV 文件，用代数和 CRC 选择有效副本。桌面清单工具（`Luminol/tools/deploy_sd.py`） · 机身清单读取（`Luminol/sdk/src/s5_plugin_mgr.c`） · KV 实现（`Luminol/sdk/src/s5_kv.c`） · 损坏回退测试（`Luminol/tests/host_mock_test.c`） | 可借鉴显式清单、先检查再处理及损坏副本测试。DC-S1 官方入口是 Save/Restore Camera Setting，激活文件走 `ACTV\SERIAL.LST`/`ACTIVE.LST` 与 `eep_act_a/b`（`+0x1FE=0x1234`）；`eep_ow_a/b` 页尾 2 B 校验已排除 36 种常规 CRC16 与 GF(2) 线性模型，真实算法仍 `UNKNOWN`。[ABI 与校准分析](re-mc892-abi-coproc.md) |
| LUT 的桌面输入输出 | `bake_s5l.py` 可读 CUBE / VLT 或内置预设，生成自定义 `.S5L`，也提供单文件信息与批处理清单。桌面计算预览表及 JPEG 用表，S5 插件在机内使用，预览与成片各有处理路径。桌面转换与检查（`Luminol/tools/bake_s5l.py`） · LUT 插件（`Luminol/plugins/lut17.c`） | 借鉴独立离线检查和已知图样对照。反汇编实证 S1 `AVIO_ReadLUTFile`（`0x43C58E`）仅接受 `9³`/`17³` 输入并在 `17³` 档跳过奇坐标下采样为 729 点（上限 4,032）。自定义 LUT 直出烘焙仍为 `UNKNOWN`/`NOT_RUN`。[ABI 与 LUT 反汇编](re-mc892-abi-coproc.md) · [本项目检查器](../inspect_vlt.py) |
| 视频模式 | S5 插件把选项与 S5 2.90 的机身实现绑定，功能文档列出 6K、视频码率等目标。视频模块（`Luminol/plugins/v_patch.c`） · 上游功能表（`Luminol/FIRMWARE_FEATURES.md`） | 已从 `MC892` 静态还原 217 UI QID → 216 格式 → 284 编码行及 Open Gate `0xCF`，查明 18 个未入菜单模板的 `400 Mb/s` ALL-I QID 与 `postboot3 +0x9972`（600/900/1799 秒）时限分支，并对照 35 个公开模式族（实机可录性 `NOT_RUN`）。[视频表与 SFU2 分析](re-mc892-video-sfu2.md) |
| 桌面联机与机身职责 | 桌面 DevLink 客户端能请求机身状态、取得屏显截图。对应服务由上游机身模块提供。截图的像素来源是屏显缓冲区。桌面端（`Luminol/tools/s5_dev.py`） · 机身端（`Luminol/sdk/src/s5_devlink.c`） | S1 的官方联机路径为松下 USB Remote Control SDK。现已静态确认 `postboot5` ↔ `usbd` 的 `04da:2370`（`MNT`）与 `04da:2382`（`PTP`）绑定、7 个扩展 PTP 操作码、TCP 15740 `ptpip`、`icc0/1/2` 通道归属与 `psm`/`cam.cgi`，实机回包仍 `NOT_RUN`。[联机模拟器](../tether_sim.py) · [Linux/IPC/USB 分析](re-mc892-linux-ipc-usb.md) |
| 离线测试 | L0 检查项目与构建条件。L1 在主机用模拟依赖测试配置损坏和回退。L2 在 QEMU 用合成图样与数值参考比较 LUT。L3 用 S5 机器模型检查启动链。LUT 套件对亮度、色度误差设有断言。测试指南（`Luminol/docs/TESTING_AND_QEMU_GUIDE.md`） · 主机测试（`Luminol/tests/host_mock_test.c`） · LUT 测试（`Luminol/tools/test_lut17_qemu.py`） · 启动链测试（`Luminol/tools/test_pvc03v_fullchain.py`） | 借鉴确定性输入、独立预期值、损坏样本和分层报告。对 S1，本轮可复跑的是主机文件测试。S5 的 QEMU 结果只覆盖该模拟环境。[本项目测试](../test_offline.py) |
| 真机证据的来源 | 作者在 `lut17.c` 注释中记载 S5 2.9 的 JPEG 编码路径来自机身日志。`neontst` 会将每项结果写入卡，功能文档报告实机 15/15。README 将 LidarEye 列为仅通过 QEMU、待实机联调。JPEG 记录（`Luminol/plugins/lut17.c`） · 日志实现（`Luminol/plugins/neontst.c`） · 作者结果（`Luminol/FIRMWARE_FEATURES.md`） · LidarEye 状态（`Luminol/README.md`） | 这些是上游作者对具体功能和机型的记录。本项目后续须在初代 DC-S1 留下型号、固件、激活状态、输入和输出样本。其传感器、JPEG 成片与监看效果均待实拍。[DC-S1 系统地图](system-map.md) |

[tree]: https://github.com/LumiMod/Luminol/tree/626d3726b6c11e99c771e5d3a40b7c74633e6ce0
[fw]: https://av.jpn.support.panasonic.com/support/global/cs/dsc/download/ff/dl/s1.html
[sdk]: https://av.jpn.support.panasonic.com/support/global/cs/soft/tool/sdk.html
[config]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=302
[vlt]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=534
[modes]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=576
