# FLASH.S1P 0.2.0-beta 构建与验证

## 复跑入口

为保留原有插件、Wi-Fi 和服务器资产，`release.py` 不再清空已有的非空目录。再次打包请传入 `--output` 指向新目录。

### review7 精简卡

在下方检出的 Wi-Fi fork `781571ecd0fdc99e905a7120b216e7cd4536f03c` 根目录运行 `python -B tools/build_lutista.py`，再运行 `python -B -c "from tools import build_lutista as b; b.build_flash_direct(b.ROOT/'out/flash-direct')"`。保持 `S1_FLASH_COLLECTOR_URL` 未设置。使用同一套工具链回到本目录执行以下命令。DEST 须为电脑上的新目录。

```sh
python -B verify.py --web --sdk build/sdk25 --compat-sdk build/sdk24
python -B tests/direct.py build/sdk25
python -B review_bundle.py build/sdk25/out/sd_card build/sdk25/out/flash-direct DEST
python -B tests/review_profiles.py build/sdk25/out/sd_card build/sdk25/out/flash-direct DEST
python -B tests/review_stage.py build/sdk25 DEST/FLASH-02-WiFi-review7.zip
python -B tests/review_stage.py build/sdk25 DEST/FLASH-03-Direct-review7.zip
```

打包脚本锁定 Core、FLASH 和两组配套的 REMOTE/ELF 摘要，并逐字节比对仿真输入。更换工具链或地址须重新复核。每个 CHECK.html 都在本机检查所选文件，仅直传版含授权配置生成器。请勿把配置文件、真实上传码或设备文件放入仓库。

直传测试需要当前仓库的 collector、OpenSSL 和 curl。它在 Unicorn 中执行直传版的实际 REMOTE 和 Linux ELF，通过模拟系统调用对接虚拟卡、真实本机 curl 和临时证书的回环 HTTPS 服务器。Linux 还复跑 /proc/self/fd 管道，Windows 宿主以临时文件代替 CA 和合成请求体的文件描述符。使用合成 SFT 与随机测试码，无需公网、实机或真实上传码。测试不涵盖实机无线驱动、原厂 curl、DNS、时钟和整机恢复。

开发依赖为 Python 3.12、Arm GNU Toolchain 13.3.Rel1、带 POSIX threads 的原生 GCC、Unicorn 2.1.4 与 Node.js 22+。运行界面测试还需 Chrome、Chromium 或 Edge。交付的插件和单文件查看器本身不需要这些开发工具。建议把源码和交叉工具链解到无空格的英文短路径。以下命令在源码目录执行，Windows 可以把 `python` 换成 `py -3.12`。

- 发行包的 `source` 目录包含源码，旁边的 `references/lutista-plus-fork` 提供编译所需的 SDK 头文件。在 `source` 运行 `python -B build.py` 即可重建插件，交叉工具链须在 PATH 中。发布脚本现在也在这个路径放头文件，因此解包后的“从包内源码重建”能真实跑通。
- 在 GitHub 检出本仓库时，源码位于 `plugins/flash_s1p`。测试使用最新 Core 2.5 与旧 Core 2.4 两份独立源码树。可以按下方命令下载，也可用 `--sdk` 和 `--compat-sdk` 指向已有源码树。可执行测试无需相机、固件原件、卡或密钥。

```sh
git clone https://github.com/jasonyong-lab/s1-mod-lutista-plus.git build/sdk25
git -C build/sdk25 checkout --detach 781571ecd0fdc99e905a7120b216e7cd4536f03c
git clone https://github.com/qh7574/s1-mod-lutista-plus.git build/sdk24
git -C build/sdk24 checkout --detach 163abd86e7273b00b19bd986963ab252d912a342
python -m pip install unicorn==2.1.4
python -B build.py --sdk build/sdk25
python -B verify.py --sdk build/sdk25 --compat-sdk build/sdk24 --web
python -B release.py --sdk build/sdk25 --compat-sdk build/sdk24
```

`build.py` 输出 `build/FLASH.S1P`、ELF、链接图、原始负载和 `build.json`。构建检查文件长度、BSS、入口、未解析符号、浮点指令和 ARM 直接跨状态分支。每函数静态栈帧上限 1024 B，不代表整条调用栈高水位。产物摘要取决于工具链和源版本。0.2.0-beta 的新增预期：`FL_BUILD=0x00020000`、`full_abi=2.5`、`slot=5`、产物 23,484 B、SHA-256 `e97cf99d14878f5712c73727db7ad59860d3bbf5a14762a7f6e7b4ed7fccb628`。发布脚本重新运行测试、组装独立查看器、打包并在干净临时目录从包内源码二次构建，逐字节比较插件。`--compat-sdk` 可省略，但会少了 2.4→2.5 对照；正式发布建议显式提供。

## 谁提供什么

| 组件 | 作用 |
|---|---|
| [qh7574/lumix-s1-devkit](https://github.com/qh7574/lumix-s1-devkit) | 既有机内引导底座 |
| [Lutista+ Core 2.5（上游 main 447233b）](https://github.com/qh7574/s1-mod-lutista-plus/tree/447233bfe2fcf6dc70c77f3115c5e119a62c3bf6) | 本版编译头、完整测试与新目标。SDK 新增远程 UI 反射函数只在尾部追加；上游五插件占槽0–4 |
| [Lutista+ Core 2.4（163abd86）](https://github.com/qh7574/s1-mod-lutista-plus/tree/163abd86e7273b00b19bd986963ab252d912a342) | 仅保留同一二进制的升级对照。0.2.0-beta 不再承诺 2.3 |
| FLASH.S1P | 手动试闪测时、功率与 ISO 换算、节奏提示、按键学习、事件捕获、统计和导出 |
| FLASH.html | 离线解码、手选 A/B、浏览器 JPEG 亮度对照和清单合并 |

### 接口与装载

`S1PL` 头为 64 B 小端 `<IHHIIIIII32s`，最低 ABI 前缀仍为 2.3。**槽 5 从 `0x00EA0000` 开始，Thumb 入口 `0x00EA0001`**，64 KiB 预算包含完整负载、对齐空隙和 BSS。Core 以文件头声明地址计算槽号，不按清单序号；上游 Core 2.5 的槽 3/4 由 REMOTE/BACKUP 使用，槽 5 是新增 FLASH 位置。Core 以 CRC32 和 SHA-256 检查负载。外部文件的 SHA-256 和发行包清单覆盖文件头在内的整个文件，这些摘要只检验一致性。启动时读取 SDK 版本、结构长度及所需函数指针。**ABI 头保留旧前缀不等于本版承诺旧 Core；0.2.0-beta 的实际目标/验证是 Core 2.5（另有 2.4 升级对照），2.3 没有本版的测试承诺。** 不同主版本、结构过短或缺必要服务时返回失败，由 Core 回滚。没有单独启动的常驻任务。

插件通过 Core 注册菜单、键事件、照片处理、uiTSK 计时器和退出回调。按键回调始终返回 PASS。插件未安装私有钩子、改写指令、调用底层快门函数、写入热靴寄存器或注入虚拟按键。注册照片服务时 Core 可能安装自己的共享处理钩子，默认照片处理关闭。关闭插件功能不代表退回原厂环境。机内菜单配置保存由 Core 负责，Core 可能在退出菜单时写入配置文件。插件日志仅在明确确认后写入。

两个写入来源使用会话编号、原子槽位和在途写入计数。停止接收后等待已有槽位提交完成，再排序回看，不在生产者中等待。最多 512 条，尝试超额写入后停止本轮。每次只导出有效条数。卡端文件名采用 `FL`、六位十六进制与 `.SFT`，从 16 个候选名中检查文件、目录和只读打开结果。Core 只提供创建或覆盖，检查和创建之间不能排除其他写入者抢占同名文件。文件分块写入，关闭后重新打开，逐字节核对并检查长度。每个方向最多 64 次传输。写卡和回读运行在确认动作之后的 UI 定时回调，慢卡可能使菜单短时停顿。失败保留内存数据，不删除卡上文件。

### 自动采集

在 FLASH 打开“自动闪光采集并存卡”，正常拍照即可，无需手动开始或停止。松开快门后约 5 秒没有新事件，会自动存卡并继续等待下一组。首次默认关闭。机身按 SET 开关后等“正在保存设置”消失，同卡重启保留选择。开启时会记录所有符合条件的 JPEG 主图事件，无法判断闪光灯是否实际触发。只在测试期间开启，建议使用普通 JPEG。每组最多 512 条事件，超量会标记溢出，写卡期间可能漏记。成功不弹窗，等 FLASH 中 “本次自动存卡”组数增加且写卡灯熄灭再关机。看到“等待存卡”或“存卡中”时请勿关机。关闭采集会尝试保存最后一组，写卡失败会暂停采集并保留内存记录，请关机前关闭自动采集并重试导出。“设置未保存”表示设置未存妥，重启请复核开关。 自动采集与手动记录、快门事件观察、两秒停录互斥。由 Core 定时器核对事件数、照片回调序号、按键状态、在途写入与两路时钟。仅有半按、缩略图或估算帧不导出。没有原厂写卡忙信号，静默窗口为保守估计。断电前未完成的记录可能丢失。

### 与机型相关的只读值

| 运行地址 | 用法与证据 |
|---|---|
| `0x026E9E58` / `0x026D6E2C` | SDK 标称 RTOS 计时字和 UI 心跳。间隔提示同时检查两种时钟，日志保留原值 |
| `0x02BF516C` | 默认关闭的机械快门事件观察。MC892 V2.40 的 program 链接基址 `0x00130000`，`+0x1920DC` 即 `0x002C20DC` 写事件字，常量位于 `0x002C2400`。在隔离仿真中，`0x002C20EE` 包装函数连续写入 3、1，只读最终值会丢掉 3 |
| `0x02906DCD` / `0x02906DD1` | 可选观察时读取模式字节。原厂取证点为 program `+0x46B9BC` 的字节写和 `+0x2D4C28` 的字节读。对焦与驱动含义参考上游 SDK，尚未实机复核 |

可选亮度只对通过 SDK 验证、非缓存、单连续亮度平面且匹配布局的主图候选读取 8 × 8 个 Y 样点。仅保留均值、低端和高端样点数。Core 或其他照片插件可能改变候选的可见性、顺序、像素或开销。只读观察不会捕获两次读取之间的所有变化，也不提供曝光事件。

## 导出格式 SFT1

全为小端无符号 32 位。该格式与仓库旧 `S1FT` 记录器不同，禁止改扩展名冒充另一格式，更不能把记录直接当作曝光或灯光采集。

- 80 B 头 `<20I` 按顺序为 magic（字节 `SFT1`）、格式版本 1、头长 80、行长 32、会话号、标签、键映射、提示间隔、开始 TK、开始 UI、结束 TK、结束 UI、条数、异常位、超额条数、标称频率提示 1000、插件构建号、运行时 ABI、功能位、保留零。
- A/B/C/D 用 1–4，未指定为 0。映射 0 表示未校准，1 为半按/全按 `0x100/0x200`，2 为 `0x200/0x800`。功能位 1 按键起算、2 亮度、4 事件观察、8 静默停录。异常位从低到高是超额、时钟、尺寸、无效照片、重复或缺失边沿、未释放、格调改变、观察时模式改变。
- 每条 32 B `<8I` 为 TK、UI、事件类别、a、b、c、y、profile。TK 和 UI 各自做 32 位环绕差。若持续时间超过半周期，停止使用时间差。相同刻度不生成 0 延迟。
- 末尾 4 B 为前面头与行的 CRC32。最大完整文件为 16,468 B。查看器会重新验证长度、异常位和事件一致性。

| 类别 | a、b、c | y 和 profile |
|---|---|---|
| 1 按下、2 松开 | 按键位、物理按住掩码、触发掩码 | 均为零 |
| 3 主图候选、4 预处理、5 小图、6 无效照片 | 宽、高、打包属性。c 的四个字节依次是标志、首片物理步长、跳步、切片数。标志的低四位分别为 NV16、估算、抽行和通道 1 | y 从低到高依次为均值、≤16 的样点数、≥235 的样点数、状态。状态 0–4 分别为关闭、有效、缓存、布局、范围。profile 为照片格调码 |
| 7 观察起点 | 最初读值、零、本次读取前 TK | 读取前 UI、对焦码加上驱动码左移 8 位 |
| 8 字段变化 | 上次读值、本次读值、上次读取前 TK | 上次读取前 UI、模式码 |
| 9 观察结束 | 最后读值、读取总数、最长 TK 取样间隔 | 最大 UI 间隔，模式变化时为 0xFFFFFFFF。profile 为最初模式码 |

## 测试范围

- `tests/engine.c` 用真实 C 引擎测试票号隔离、边界、反例、并发和功率选择。64 轮双生产者各填满 512 条。该测试不代表相机上的并发开销。
- `tests/core.py` 从上游原始源码构建测试 ELF。`tests/arm.py` 在 Unicorn Cortex-A7 中执行 ARM Core、真实清单加载器和待发布文件。模拟内存、卡、图像缓冲、时钟与输入，替换硬件钩子安装、部分文件与缓存服务、哈希服务、屏幕刷新和 Core2.5 新增的 stock RTOS DRAM 分配/DMA 地址边界。执行菜单状态机、按键分发、照片服务、计时、导出和退出。新增 5 个上游插件夹具由上游自己的 `build_blob` 编到忽略的 `build/upstream`，与真实 Core2.5、FLASH 共六插件加载；只证明启动/注册/标题/卸载，不证明各上游插件硬件功能。未执行真实显示硬件、光机或引闪链路，也不代表真机通过。
- `tests/compat.py` 和 `tests/compat.test.js` 用同一份插件在真实 Core 2.4 旧树与 Core 2.5 上验证；启动时用附加上限探测前缀兼容，不为未发布版本背书。Node 查看器测试同时核对槽5、2.5 ABI 与拒绝旧槽4包/未知 Core。
- `tests/viewer.test.js` 使用实际 ARM 仿真导出的合成记录做数据一致性和反例测试。`tests/web.py` 用单独临时浏览器配置检查查看器、窄屏、JPEG 和清单功能。
- 后续真机验收先比无插件、插件空闲、记录开启三种状态下的普通单拍和三连拍，核对照片数、文件完整性、菜单与按键行为。之后再逐项开提示、亮度和观察。只有同一时基的实际全按、曝光、同步及独立光脉冲测量才能判定提速或漏闪。

## 许可

本目录中新增的 FLASH 插件、查看器、测试与脚本适用 GPL-2.0-only。发行包 `COPYING` 包含许可全文。随包提供的上游 SDK 头文件来自 qh7574 的 Lutista+ 指定版本，保留原声明，适用上游 GPL-2.0-or-later。上游 Core 测试映像不随包发布。项目与 Panasonic 及闪光灯厂商无官方隶属关系。

无线 `/flash` 页面、`S1_WEB.ELF` 构建与采集服务的实现/测试在仓库 [`collector/`](../../collector/)、[`docs/flash-wifi-upload.md`](../../docs/flash-wifi-upload.md) 与 [jasonyong-lab/s1-mod-lutista-plus](https://github.com/jasonyong-lab/s1-mod-lutista-plus) 的 `feature/flash-wifi` 分支。

### 原版加装包回归

从 [v2.5.2](https://github.com/qh7574/s1-mod-lutista-plus/releases/tag/v2.5.2) 取得源码和原发布 ZIP，打包后运行 `python -B tests/stock252.py SDK252 LutistaPlus-v2.5.2-sd_card.zip DEST`。校验原包摘要，逐字比较启动列表，使用该标签源码编译的 Core 和原包五个 S1P。预置备份哨兵，模拟外设、卡、两路时钟和 JPEG 回调，未运行零售固件。

### MC892 上的菜单预览

使用 v2.5.2 原包和对应的 447233b 源码，在本目录运行 `python -B tests/qemu_ui.py SDK252 LutistaPlus-v2.5.2-sd_card.zip`。先完成 verify.py 构建。需要带 mc892 机型的 QEMU，路径由 MC892_BOARD_QEMU 指定。脚本在 Unicorn 虚拟卡上加载 Core、原版五个插件与当前 FLASH，模拟按键与 JPEG 回调，将各阶段内存状态交给 MC892 QEMU。QEMU 执行卡端菜单布局和数值回调，测试版本把 OpenVG 绘制及字形调用换成绘图记录。build/qemu-ui 下的 SVG 可在浏览器按画布原尺寸预览。仓库 PNG 为同尺寸浏览器渲染，字形和真实屏幕可能不同。没有执行零售 NAND 引导或实体 USB 写入。

### 跟踪基座

GitHub Actions 每日查看 Lutista+ 的最新正式版、附件摘要及两个上游仓库 HEAD。变化触发检查失败。维护者需区分文档变动与 ABI、槽位、文件布局和启动逻辑变化，经原包验证和实机测试后再扩展安装范围。更新时同步根目录 AGENTS.md、FLASH-USB.json、发布校验及 tests/upstream_watch.py。CI 使用固定版本，不自动执行新上游代码。

### 开关存储故障回归

beta.5 与 beta.6 在关闭时分别写入两份共享 KV。模拟卡返回正常写入长度却破坏尾字节时，两份 CRC 都失效。beta.7 不再调用 KV 读写开关，且不迁移旧值。只在启动卡使用独立的 FLAUTO.CFG，固定 16 字节，严格匹配包含终止符的版本标记，短文件或异常内容默认关闭并拒绝覆盖。写入后检查关闭结果，重新打开、核对长度和每个字节。读回不代表设备断电后一定持久化。关闭失败后 SET 只重试关闭。若始终无法保存，关机换卡并保留异常文件。
