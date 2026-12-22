# LUMIX S1 项目协作说明

## 当前工作范围

本阶段优先推进原厂固件取证、真机验证和项目工具工作。QEMU 验收到原厂零售 NAND 冷启动进入正常 UI 主循环，按 A1 保持零外部注入、零诊断写。QEMU 的启动后菜单、拍摄落卡、PTP、无线及外设保真安排在后续阶段。真机与原厂专题按各自收据验收。提交后继续执行全仓回归门禁。 [当前验收判据](HANDOVER.md#本阶段验收与优先级)

## LeanREA 取证流程

借用 LeanREA 的本地 CLI 流程初筛新二进制。先辨认格式和架构，再沿符号、导入和字符串查到调用点。把大型反汇编留在本地，只读取相关函数和地址范围。原厂镜像保持只读，提取产物放进独立目录。流程已按本项目裁剪成项目外挂的 leanrea skill（`.dsh/skills/leanrea/SKILL.md`，不在 Git 索引内，故不写作相对链接），上游为 [aicodeking/leanrea](https://github.com/aicodeking/leanrea)。

- **Linux ELF** 最省的一步是 `research/probes/s1_rootfs_inspector.py --firmware <zip> --key-file <key> elf <镜像内路径>`（头、依赖、动态符号一次出 JSON），取文件用同命令的 `read` 子命令。再往下才用 `file` 和 `readelf -hlSW` 查看架构与段，用 `readelf -dW`、`nm -D`、`strings -a -t x` 和 `rg` 查依赖、动态符号和字符串偏移。找到入口后，用 `arm-none-eabi-objdump` 查 ARM 调用点。比较版本时先比装载段、依赖和动态符号，再看有差异的函数。批量清点继续用 [根文件系统检查器](research/probes/s1_rootfs_inspector.py)。[原厂 libicc.so 的取证实例](docs/re-mc892-linux-ipc-usb.md)
- **BIS H8** 用 [SSP0 镜像导出工具](qemu/mc892_bis_image.py) 生成 H8S ELF，再用 `file` 和 `readelf -hlW` 核对入口和装载段。指令执行和 SPI 行为用 H8S 仿真及收发日志复核。
- **APU0 与原厂固件容器** 用项目现有的 [分段读取和微码执行器](research/probes/s1_coproc_re.py)。APU0 裸微码由该执行器还原指令字序。涉及分支、寄存器或就绪位时，用 C/Python 差分或 QEMU 运行日志核对。

派工和回报时给出产物路径、文件偏移或运行地址、复跑命令及观察值。仅凭反汇编得到的结论应注明推断依据。关于原厂菜单、外设 IRQ 或启动行为的结论应附实际运行证据。
