# DC-S1 2.4 固件、外部 key 与样本记录

2026-12-01 在本地 Arch Linux x86-64 复核。研究对象是松下分发的 ZIP 容器、文件条目和公开资料。可复跑命令见 [README](../README.md)，机器可读输出见 [2.4 JSON](../evidence/dc-s1-v24.json)。

使用本地只读 inventory.py（`.dsh/skills/leanrea/scripts/inventory.py`） 登记分发目录与参考源码，保存到工作根的 `.cache/dc-s1/firmware-inventory.json` 和 `.cache/dc-s1/luminol-inventory.json`。固件清单使用 100,000,000 字节的全文件散列上限。

## 原厂包

| 项目 | 松下页面 `OFFICIAL` | 本机 `OFFLINE_VERIFIED` |
|---|---|---|
| 型号、发布日期、版号 | 初代 DC-S1，2025-01-23，Ver.2.4 | 与该型号下载页及其跳转对应。MC892 双头均为 BCD 0x0240（2.4.0），机身版本读回为 `NOT_RUN` |
| ZIP 名称及字节数 | `S1___V24.zip`，88,129,170 字节 | 同名，88,129,170 字节 |
| 文件条目 | `S1___V24.bin` | 恰好 1 项，解压后 90,226,176 字节，Deflate 压缩数据 88,128,996 字节，CRC-32 `a5a7f1fc` |
| ZIP SHA-256 | 下载页未列摘要 | `a4bb56afe92ce767b5d12b9a03d29482106ff9ee84106811a7d84a6b303d0883` |
| BIN SHA-256 | 下载页未列摘要 | `1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd` |

来源链为型号页、许可页、官方 HTTPS 文件。初次传输超时后，从同一文件地址按 HTTP Range 补齐，核对返回区间、总长度和续传分段 ETag。原始脚本先成功返回 0。改进后的脚本重新读完整个包与成员，结果与 GNU `sha256sum`、Info-ZIP `unzip -v/-t`、`unzip -p | sha256sum` 一致。ZIP 留在主项目 `firmware/`。`.gitignore` 的 `/firmware/` 命中，Git 索引中此目录为零项。[松下 DC-S1 型号页][fw] · [下载许可页][license] · [实际文件地址][zip]

来源证据是官方页面和 HTTPS 分发路径。以上 SHA-256 是本地样本标识，CRC-32 是成员读出校验。下载页没有列出独立发布摘要或分离签名。后续探针以升级器引用的内置公钥验证 BIN 的 ECDSA P-256 签名，两种密码库结果一致。ROM 信任根的引导关系为 `UNKNOWN`，机身更新为 `NOT_RUN`。 [松下下载页][fw] · [验签证据](re-mc892-trust-sfu2.md)

## 外部 S1-key.txt

| 问题 | 证据与结论 |
|---|---|
| 能直接读到什么 | `OFFLINE_VERIFIED`。只读检查用户提供的原路径 `/home/user/github-project/lumix/S1/S1-key.txt`。有一个由 32 个十六进制字符组成的字段，解码长 16 字节（128 位），旁注提到 AES-128-CBC 和 IV。长度和标注可核实。 |
| 来源与用途 | `OFFLINE_VERIFIED`。用外部 S1-key.txt、5 轮 AES-128-CBC 与各条目 IV 校验 MC892 V2.4，46/46 个加密段与表内 SHA-256 相符，另有 7/7 个明文段通过。与固定版本 S5 参考密钥的相等性为 `false`。来源链止于用户提供的文件，其他版本和地区的适用性为 `UNKNOWN`。[53 项分段表](firmware-container.md) · [上游对照](luminol.md) |
| DMW-SFU2 | `OFFICIAL` + `DISASM_VERIFIED`。DC-S1 从 1.2 起支持另购的功能升级。后续只读反汇编在 `03_program` 命中实际 FAT32 8.3 路径 `\PRIVATE\PANA_GRP\PAVC\LUMIX\ACTV\SERIAL.LST`（写出 66 B）与 `ACTIVE.LST`（请求读 128 B）及 `eep_act_a/b`（包内 `+0x1FE=0x1234`）；个体机身授权加密校验规则、逐功能门控位及与外部 AES 密钥的关系仍为 `UNKNOWN`。[松下激活流程][activation] · [视频表与 SFU2 分析](re-mc892-video-sfu2.md) |
| 签名 | 外部密钥用于分段解密。BIN 的 `[0x220,0x260)` 64 B ECDSA P-256 签名覆盖 `[0x2A0,0x15F8)` 的目录结构，目录内 53/53 个组件摘要匹配。 [逐段检查器](../inspect_container.py) · [内置公钥与签名字节](re-mc892-trust-sfu2.md) |

原件保存在大写 `S1/`。运行记录只保存分段校验结果、文件元数据及密钥相等性。MC892 样本中还识别出 pvc03v 设备树、ThreadX/FreeRTOS 文本、Linux 3.18.18 和两段 SquashFS 4.0。[静态结构与读取范围](firmware-container.md) · [运行记录](../evidence/run-20261201.json)

## 固件检查器的模拟回归

以下输入由测试临时生成。普通 BIN 的内容为 ASCII `abc`。ZIP 包含一个目录、一个三字节 BIN 和一个空文件，报告按顺序列出文件成员。[可复跑测试](../test_offline.py)

| 输入（`SIMULATED`） | 实际退出码 | 实际输出 |
|---|---:|---|
| 正常 ZIP | 0 | 313 字节，SHA-256 `ef01fa54074ad7c8831a5ff7daa0e9694877b5b0a5626b72bcea66fa17876ccc`，两个文件成员大小为 3 与 0，二者摘要都符合独立期望值 |
| 普通 BIN | 0 | 3 字节，SHA-256 `ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad` |
| 截断 ZIP 尾部 | 1 | 标准错误报告文件不是可读 ZIP，无成功 JSON |
| 保留目录、改坏成员 | 1 | 标准错误指出 `inner/PROBE.BIN` 的 CRC 错误。原脚本对此样本返回 0，逐项读完后修复 |
| 缺失的 .bin | 1 | 文件不存在 |
| .txt | 2 | 命令行指出应输入 .zip 或 .bin |

## 官方 VLT 与公开相机样片

松下 VariCam 库 `VariCam_VLTs.zip` 实测 924,238 字节，SHA-256 `b8bdf86d15c5c4c0f2947818d40677402450576fd43062ff6681572f79d839ba`。35/35 份 VLT 的内容均通过 Rev.1.0 校验。原始文件名均不符合 DC-S1 短名规则，退出 1。仅改成短名后 35/35 均退出 0。状态为 `OFFLINE_VERIFIED`，S1 机内注册与监看为 `NOT_RUN`。[官方样本库][library] · [格式规范第 2 页][format] · [S1 文件名要求 F-15][vlt]

样本 `VLTs E-L/Nicest 709 E-L.vlt` 按原字节另存为 `NICE709.vlt`。67,837 字节，文件 SHA-256 `b7f2a7ee8f1afbee3c41da4f74dc890beebab65d469fcbd5d493a984b1931524`。17³ = 4,913 行，实见输出范围 256–3763。输入码值 (256,0,0) 返回 (295,256,256)，与第 2 个数据节点逐值一致。网格按 R 最快、G 次之、B 最慢排列，输入轴为 0,256,…,3840,4095。桌面参考采用三线性插值，机身内部插值算法 `UNKNOWN`。色卡上排是输入码值，下排是 LUT 输出，均按 0–4095 映射到 8-bit 供查看。[格式规范][format] · [工具](../inspect_vlt.py)

桌面转换把源 VLT 重采样到均匀的归一化 17³ 网格，导出 CUBE。FFmpeg 以三线性方式读取转换文件，对 5 个端点和一个非节点输入逐通道比较。以 16-bit 输出计，5 个端点最大误差 1，指定非节点最大误差 6。此误差只适用于记录的 6 个探针。输入色域与传递曲线沿用源 LUT，转换不对素材重新指定色彩空间。此外，对 `03_program` `AVIO_ReadLUTFile`（`0x43C58E`）的只读反汇编确认，机身解析器接受 `9³` 和 `17³` 两种尺寸，且在 `17³` 时仅采样全偶坐标的 729 点（等效 `9³`）并截断到上限 `4,032`；显示管线后续阶段仍为 `UNKNOWN`。[FFmpeg LUT 读取实现](https://github.com/FFmpeg/FFmpeg/blob/master/libavfilter/vf_lut3d.c) · [独立读取测试](../test_offline.py) · [LUT 与 ABI 逆向](re-mc892-abi-coproc.md)

公开 JPEG 另作 `OFFLINE_VERIFIED`。-stk 的《Squeegee Unger 2》来自 Wikimedia Commons，许可 CC BY-SA 4.0。下载的是 2025-04-26 重新导出的版本，4,343,739 字节，SHA-256 `ad51aa2361b42339072ab5c9af55959bc77231e9b1ac86d5f941eef7fedb4a88`。本地 EXIF 为 Panasonic DC-S1、ISO 400、1/500 s、f/3.5、27 mm，处理软件 darktable 4.6.1，机身固件 `UNKNOWN`。对全图 6022×4016 个像素读出的 R/G/B 最大码值像素数分别为 6,935,074、7,407,754、7,940,984。衍生的示波图沿用 CC BY-SA 4.0。计数描述最终 JPEG，场景照明、阶梯曝光与线性 RAW 均未给出，机身动态范围实测为 `NOT_RUN`。[作者与文件版本][photo] · [许可][cc]

## Prior-Knowledge Interpretation

同一文件的散列可用于跨机器复查样本，发布者身份另需可验证的来源链或签名。格式层可重复的观察在系统地图中对应桌面证据，机身是否接受输入需要记录机身版本、菜单及设备输出。

[fw]: https://av.jpn.support.panasonic.com/support/global/cs/dsc/download/ff/dl/s1.html
[license]: https://av.jpn.support.panasonic.com/support/global/cs/dsc/download/ff/dl/s1_dl.html
[zip]: https://av.jpn.support.panasonic.com/support/share2/eww/com/dsc/ff/zip/S1___V24.zip
[activation]: https://av.jpn.support.panasonic.com/support/global/cs/dsc/download/ff/enhance/s1/index.html
[library]: https://pro-av.panasonic.net/en/cinema_camera_varicam_eva/support/lut/index.html
[format]: https://content.connect.panasonic.com/jp-ja/fai/file/73778#page=3
[vlt]: https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf#page=535
[photo]: https://commons.wikimedia.org/wiki/File:Squeegee_Unger_2.jpg
[cc]: https://creativecommons.org/licenses/by-sa/4.0/
