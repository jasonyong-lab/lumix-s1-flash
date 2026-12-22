# MC892 V2.40 电池外设与零 shim 菜单验收

**电池提示配对、原厂键消息与 S1–S4 已复验。主菜单及分页仍为 `NOT_VERIFIED`。** QEMU 8.2.2 从固定零售 NAND 冷启动，S1–S4 全部通过。ADC0 ch11 保持 `0x350` 时，接入 USBCHARGE 串口对端并返回 `14 00 00 00 00` 后，电池对话框 `0x4F` 的发布点命中为零。只将 `0x14` 的四个数据字节改为 `FF` 即复现该提示。MENU/SET、DISP 和四个方向键均进入原厂按键消息。正常电量工况停在模式 1017，APU0 就绪检查超时报错并显示 `0x1E`，按键前后画面一致。

后续在 GPIO/ADC 键扫和外部 192/193 诊断节拍下，观测到原厂时区左右导航、Clock Set 提交和拍摄 HUD。另有 MENU/SET 的 1108→992→1108 轮，最终是 `0x001E` 重启提示。对应证据和自然首场/就绪条件见 [当前交接](../HANDOVER.md) · [BIS 与图像专项](re-mc892-peer-handoff.md)。

## 外设与触发证据

| 接口 | 实现及验收 |
|---|---|
| SSP3 | `7F043000` 继续使用 PL022，`7F081C0C` 的 `10000001/10000000` 界定三字节事务。保存 `0420+2*i`（`i=0..15`）及 `041A/041C/044C/045A/0488` 的字节写入，读命令的奇地址位选择第三字节返回。qtest 覆盖 `0438/0439` 读改写、截断及复位。零售轮在 `26E8AC` 读得 `0439` 的返回 `0x60`。 |
| I²C0 | 现有控制器 `7F058000` 上增加 7 位地址 `0x30` 的休眠写入对端。qtest 验证 `60 → 01 → 10` 的 ACK、STOP 后重开、控制器隔离及其他访问的 NACK。低电量轮的原厂 `384C0E` 发起事务，经 `38C504/38C516` 写入地址和寄存器，`38C55C` 到终态 8。 |
| ADC 与 GPIO | ADC0 ch11 仍由现有 ADC 输入设备按 `+0C.bit11` 选通、`+00.bit0` 启动及 `+40` 读回。测试验证电池 ADC 与按键 ADC1 相互独立。量产焊盘电平和 ADC 电压换算为 `UNKNOWN`。 |
| USBCHARGE | PL011 ch2 `7F052000`。保留 `00/0C/14/15` 的 10/7/5/3 字节响应及合法请求长度。`1F` 的选择 1/2 各返回一份 16 B 记录，默认两份都以 `FF` 起始，其余为零。实测两个请求均为 4→17 B，`2E9E8E` 命中两次且无 `0x124306` 分派。旧全零记录对照发布两次 `0x124306`。`1F/19/1E` 的非法选择返回 `FE 00 00 00`。 |

无串口轮和 `0x14=FF FF FF FF` 轮均观测到 `[026D9F30]=FFFFFFFF`、`u16[026CE868]=0100`、`u16[001592A0]=0`。后者在 11.405 s 命中 `224F20`，当次 `[026D6F1C]=1`。原厂 `224F12` 从 `124315` 减 `11` 得到 `0x124304`，由 `554640` 向 Q274 发布。消费端经 `2BD4A4 → 54CEBA → 54F9AC(4F)`。正常串口轮的对应值为 `00000000/0000/1`，`[026CE838]=1`。该对照定位了 UART 状态与提示的因果关系。真机电池记录内容及 SSP3 复位值为 `UNKNOWN`。 [P7-A1 寄存器与双端协议](re-mc892-battery-auth.md)

## SSP3 开机状态 `0438/0439`

同一原厂冷启动把 TCG 的物理访存坐标与 346 条 PL022 DR、CS 数值记录逐条配对。`loader2` 前缀 `0000043E`、加载到 SRAM 后的 `7B10033E` 先后发 `04 39 FF`，返回字节皆为 `00`。紧接着 `7B106280` 调 `7B100304`，`7B10030A/7B10032E` 控制 CS，`7B100568` 发 `04 38 60`。这是跟踪中第一笔写 `0438`，且发生在进入 `program` 之前。冻结 QEMU 的 `power_spi_reset` 清零，传输路径按所选字节读写。 [loader2 映射](re-mc892-qemu-boot.md)

`7B100114 → 7B106228` 先采 ADC1 ch20。`7B106232` 的区间为 329–445，对应 MENU/SET 梯。`7B10625A` 清 `0439` 旧值的 bit5/6，`7B106266` 在主电源拨杆 `7F081000.bit4=0` 时置 bit6。这个分支内有两路可置 bit5。`7B106270` 需要 ADC 命中且 `0435.bit7=0`，`7B10627A` 需要 `7F082804.bit4=0`。私有单变量冷启动从 ADC 700 改成 387，原厂回读分别得到 700 和 387。两轮分别跳过和执行 `7B106270`，均执行 `7B10627A`、写 `0438=60`。 [按键电平与梯值](../research/probes/s1_input_map.py)

原厂端口表 `C10840` 把 `7F082804` 绑定到 GPIO 501。`3815DE–3815EA` 在 SSP3 `0489.bit2=1` 时读取 `GPIO501.bit4` 并反相，写入开机原因的基值 `[026D1801]`。这与 loader 的逻辑极性互证，低电平激活，高电平不激活。当前板模将该地址交给通用寄存器 bank，loader 写 `47010000` 后读回的 bit4 为 0。原厂通用端口例程 `221728/221778` 将 `0x40000000` 用于写高位配置字段。随后原厂对 501、主电源输入 `7F081000` 和录像键输入 `7F08040C` 均写 `77010010`。这些写入界定 GPIO 配置和取样步骤，501 的实体连接器、外部电平以及上拉来源仍待实测。

`program` 中 `26F366` 首次把 `0439` 返回值 `0x60` 存入 `026E0929`，`26F386` 计算 `0x60 & ~0x20`，`26E8EE → 26E670` 写 `0438=40`。`026E092A` 先暂存写入字节，`26F394` 再把它设为有效标志 1。`26F39E` 按独立缓存 `026E0929.bit5` 返回 1，继续调用可直接走 `26F396`，无需重新读总线。bit6 采用另一对缓存，`26F3B6` 把读回值存到 `026E092B`，`26F3C2` 清 bit6 后写 `0438`，`26F3D0` 置 `026E092C=1`，`26F3DA` 返回首次采样 bit6 的反值。两对缓存由 program 启动 scatter 从 `DE59ED..DE59F0` 复制四个零。针对 program 和五个 postboot 的固定地址写入普查，只找到首读相关写点，现有冷启动采证期间未见缓存失效。上述写序列给出固件发送的字节，实体 SSP3 对端的锁存语义尚未实测。 [普通开机确认的消费者](re-mc892-mode-and-apu-dispatch.md#普通开机确认和-intid-192)

`/home/user/github-project/lumix/s1/build/e2e-logs/mc892-ssp3-sol/verified.json` 收录原厂线序、各分支操作数和动态写回。实验只改变私有 ADC 输入并采集总线与指令，NAND 和来宾代码保持原样。

### GPIO 501 电平与普通开机确认

板模允许主机通过 `set_pad_level` 驱动 `7F082804` 的 GPIO 501 输入。现有宿主命令可用 `pad 0x7F082804 0` 或 `pad 0x7F082804 1`。QTest 核对显式输入只覆盖 bit4，并在整机复位前后复读。 [焊盘命令](../qemu/mc892_screen.py) · [板级回归](../qemu/test_osd_sd_input.py)

私有 QEMU 仅把 `7F082804` 加入已有 `set_pad_level` 输入表。两轮用同一二进制和 NAND，开机前分别驱动低和高。高电平是候选闲置值，真机上拉未测。loader `7B106276` 实读 `0000/0010`，相应写 `0438=60/40`。低电平时 `26F366()` 返回 1，`2E18D0` 生成四次中心键采样。高电平时返回 0，`2E18D0` 命中零次。两次普通冷启动都没有自然 Q117，末态为 `1017/FF0D/1001` 并出现 `0x1E`。14 秒置主电源拨杆 OFF，原厂 CPU0 多次从 `7F081000` 读回 bit4=1。两轮均未执行 `384BAA`、`384C76` 或 `70028038`。

保持两种 GPIO 输入，另以 16 ms 节拍各提供 160 组 INTID 192→193。静置对照的原厂 ISR 实际各服务 160 次 192、158 次 193。低电平经 90 次 `33B598` 等待后发布 `03B201`，第 105 对首次采到 1108。高电平在 `33B552` 后继续执行 `33B570/33B576`，只命中一次 `33B598`，第 10 对首次采到 1108。两轮提交均为 `FFFF`，APU0 ready 半字仍为 0，活动帧仍为时区提示。 [原厂 IRQ 与确认路径](re-mc892-mode-and-apu-dispatch.md#普通开机确认和-intid-192)

实体 MENU/SET 轮在相同节拍、已经采到 1108 且时区提示 `0x023F` 时按下并释放。高电平轮 5.882 s 按、6.328 s 放，持键和放键后均抓到 `a2c2…` 的时区帧，放键后重启标志仍为 0。低电平轮 7.498 s 按、7.958 s 放，持键时仍是时区帧，放键时原厂错误已切换至 `0x1E`。两轮最终均为 `d7f6…` 的重启帧。普通开机输入高低对照、IRQ 时序、PNG 和核验器位于 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-gpio501-sol/`。该构建只用作外部输入对照。

### 时区提示的实体按键分派

保持 GPIO 501 为高和 192→193 的诊断节拍。独立的无断点 TCG 对照中，静置轮未进入 `403DBC` 后的按键分派，实体 MENU/SET 的按下和释放各进入一次。按下后 Q274 四字为 `20/20/0/0`，释放后为 `0/0/0/20`，依次为保持、按下、重复、释放。两次均经过 `403CC2`，此时 `[026D2048]=0`。按下与释放后采到的模式、门控、对话框、重启标志分别为 `1108/FFFF/023F/0`，两帧 SHA-256 相同。高电平轮的原厂合成中心键命中为零。

`403DBC` 调用 `3FD178`。其第一项就绪状态 `[026D2030]=1`，第二项弹窗掩码 `[026D2034]=0x10`。`3FD184` 因掩码非零跳至 `3FD1DA` 返回 0，`403DC0` 选择 `403DCA → 403DCC → 3FFCAC`，`403DC2` 和 `403DDE` 均未执行。独立只读 RSP 轮在 4.028 s 捕获 `40C328`，其 `r0=026D1FF4、r1=0x10、r2=0、lr=3B0607`。原厂调用 `2BD6AE → 3B05EC → 4BE3CA` 在 slot 4 发布时区提示后，经 `4BE4CC → 40C31E` 置掩码 bit4。`4BD72C(4) → 40C336` 是该位的原厂清除路径。

在只设 `556818` 断点的独立复跑中，5.890 s 从外部 ADC 按下 MENU/SET，5.974 s 读到 `r0=8、r1=473、r2=8、lr=555F73`，6.352 s 释放。无断点追踪也记录 `555F6E → 556806 → 556818 → 55689E`，即原厂时区处理函数收到事件 8 后直接返回。静置轮调用 `556806` 两次，加入实体按键后多一次。四轮结果及掩码写入在同一目录的 `verified.json` 下 `timezone_route`。QTest 只提供外部 IRQ 和 ADC 输入，RSP 与 TCG 只采集状态。

原厂输入翻译器 `490224` 把事件码送入 `49BE76` 的消息 `0F000002`。`49BEAA` 先读取活动对话框，`5564DA → 555BAC` 再按对话框 ID 选择处理函数。原厂表项 `555E92[0x63]` 将 `0x23F` 路由到 `555F6C → 556806`。下表来自原厂指令和表项。实体 ADC 对照命中事件 8。

| 事件 | 原厂输入翻译及处理 |
|---|---|
| `0` | 在 `3FFCF6–3FFD06`，Q274 数据 `+4.bit8`（`KEY_DELETE`）产生事件 0，前一分支的 `+4.bit9` 有优先权。`556834` 清 slot 4，调用 `54F932(0x23F)` 并置配置 bit23。 |
| `0x13` | 在 `3FFD42–3FFD4C`，Q274 数据 `+0x14.bit15` 产生事件 `0x13`。该路径要求 `r7=1`，即未被前面的 `+4.bit8/9` 分流。`556868` 同样关闭对话框，并由 `40C6C0` 写 `[026D2078]=1`。 |
| `7/0x12/0x48` | `556826` 清 slot 4 后调用 `621818(2)` 进入页面分派。`3FFFD0–3FFFDA` 可把 Q274 数据 `+4.bit4`（`KEY_RIGHT`）翻译为事件 7。该分支未在本轮激活。 |
| `8` | 在 `3FFD7E–3FFD88`，Q274 数据 `+4.bit5`（`KEY_CENTER`）调用 `4A7496`。当 `[029007D0]` 为 0 或 1，`3FFD9E` 编码为 8，`55689E` 直接返回。 |

`556834` 和 `556868` 仅按事件码选择分支。两条关闭路径都以 `0x23F` 为对话框 ID，`54F932` 在该条目已激活时清其状态。指令中没有独立的 APU0 就绪或模式 1108 检查。中心键分支检查的 `029007D0` 有两个固定地址写入点，`4A7A6E` 写 0，`4A73CC` 写调用参数。`4A7AF6` 调用显示例程后，`4A7AFC` 向后者传入 2。上述实体对照没有观察到关闭或页面切换。 [Q274 采样和键位](re-mc892-osd-sd-input.md#adc-与焊盘)

### 原厂时区设置页复验

三轮均用固定 NAND、同一 GPIO501 高电平和 192→193 外部图像节拍，在模式 1108、对话框 `0x023F`、重启标志为零时改变一个实体键输入。RIGHT 通过 GPIO 焊盘送到 Q274，原厂 `556826` 命中并渲染时区地图。DELETE 命中 `556834`，之后原厂显示「No memory card」。MENU/SET 经 ADC 到达，`556818 → 55689E` 返回，画面仍为原时区提示。三个释放掩码为 `10/100/20`。

独立连续输入轮在同一原厂进程中先按 RIGHT、再按 LEFT，依次抓到 `GMT +1:00` 和 `GMT +2:00`。两帧均在 `dialog=0`、重启标志为零时采集，Q274 释放位为 `0x10` 和 `0x02`。另一轮的 RIGHT、LEFT、RIGHT 序列随后显示原厂「Please set the clock」，`dialog=0x0E`，重启标志仍为零。

连续三个 RIGHT 的复跑进入原厂 Clock Set 编辑页。`0x0E` 的表项 `555F66 → 555AFA` 接受事件 7、`0x12` 或 `0x48` 后调用 `555224`，`66F78E` 切换到编辑场景 `0x1F`。原厂 `Clock Set` 在 UP 后将小时从 `0` 切到 `23`。随后 RIGHT 显示原厂「The clock setting has been completed」，`dialog=0x9C`，画面为 `23:00 1.JAN.2019`，重启标志仍为零。额外一轮再按 RIGHT 将完成提示切为 `0x03` 的「No memory card」。各轮末态均进入 `0x001E`。诊断由主机提供 GPIO、ADC、图像 IRQ 和电池串口，原厂指令生成画面。复跑入口、PC、时间线和截屏在 `s1/build/e2e-logs/mc892-key-types-root/`，核验见 `verified.json`。

启动前接入只读 SD 样本，清除时区提示或关闭时钟完成提示后均曾显示原厂拍摄状态屏。随后 MENU/SET 实际由 Q274 接收，`trace-menu-gate` 定向跟踪记录 `403DC2 → 403DDE → 400C3A`，最远标记为 `400CD2`。实体 CENTER 的原厂表项 `C3AFD4` 静态通向 `40A4D4 → 3FD462 → 4BD188 → 4BD124`，可即时提交模式。原厂动态从 1108 进入 992，`[026D222C]` 的阶段读数保持 `0xFF`。出重启提示前的场景读数为 `1`，末次采样为场景 `5` 和 `dialog=0x1E`。

原厂 `4BC780` 按 `[02918044].bit5` 等待，设置该位的路径 `5BA652 → 288956` 发布本地消息 `F0040014`，处理表入口 `55EC42 → 5BA5DA → 5BA5E4` 清位。定向复跑记录中，原厂先由 `2D6F44 → 54F868` 报就绪超时，再消费消息并清位。发布与消费的完整时间线见下文「实体 MENU/SET 后的模式 992」。原厂主菜单及分页仍待验证。

回放键冷启动对照均接入同一只读 SD 并将 GPIO 501 设高，两组没有外部图像节拍。持键轮从释放 CPU 前按住 PLAY，6.2 秒释放，原厂 Q274 实际记录按下掩码 `0x40` 和释放掩码 `0x40`。两组从模式 944 进入 1017，APU0 就绪半字始终为零，并经 `2D6F44` 显示 `0x1E`。三处对应采样均取得相同画面。收据 `s1/build/e2e-logs/mc892-live-bis-boot/playback-verified.json`。

## 模式与第二道门控

- 正常电量的时区帧在模式 944 出现。`4BC1DE` 写低字节 `0x0C`，`4BD246` 收到 `0x0F000001` 后变为 `0x0D`。`369EA2` 实测 `[026CE720]=0`、请求参数 `r4=1`、`[026D1E64]=0xFF`。继而 `34D600` 从 `[026D96E4]` 读到 1，`34D67A` 写 `0x1001`，该次调用延后 `0x03B201` 应答。`4BC7DC` 比较的 `r0=0x0D`，`4BC7DE` 回到 1017。9.8–63 s 的 `[028EFC98]=1017`，`[026D21FC]=0x0000FF0D`。
- `uiTSK136` 走 `2D6D5C → 2D6EEE → 2D92B6 → 4C5640`。初始化完成位 `[026CEA48]=1`，锁存 `[026CEA18]=0`，`[026CEA2C]=7B005FC8`。`4C5650` 从该 APU0 共享半字读到 0，`4C5652` 因 `r1=0` 返回未就绪。超时分支 `2D6F44` 命中时 `r4=0x1F6`，`2D70E2` 传类型 8、值 `0x0201`，`2D62F2` 上报 `0x3E000201`，随后 Q274 消息 2 携 `0x3E800201`。`2BDA8C → 54F868(1E)`，写观察点证实 `54F8B2` 将 `[02706866]` 从 0 写为 1。
- 另用 `battery-adc=0x270` 验证低电量路径。`2ED334` 比较下限 `0x26B`，`2ED322` 的门限为 `0x290`。`2ED340` 写 `[026CE720]=1`，`369E92` 回送 `0x03B201`，门控低字节变为 `0x0F`，`4BC8CC` 实读模式 1108、`[026D21FC]=0x0000FFFF`。随后显示 `0x56`，模式推进到 1467，并执行 `384BAA → 70028038` 休眠。

冷启动移交和 S4 快照各读取 294/294 个活体 TCB。正常电量显示轮在 63 s，`uiTSK059/240/292` 的 vendor state 为 `4/4/4`、wait reason 为 `32/32/32`，`uiTSK237–239` 为 `16/16/16`。本轮 APU0 就绪半字的生产时序及正常菜单可达性为 `UNKNOWN`。DC-S1 机身为 `NOT_RUN`。 [模式 1017 与启动任务](re-mc892-mode-and-apu-dispatch.md) · [APU0 共享对象](re-mc892-apu-startup.md)

## 活体 OSD 与物理输入

截图来自 `mc892-osd` 的 R5-F `auto_capture`，1024×682、源步幅 6400 B。正常轮在 9.8 s 完成 245 个 DMP 配对作业，184 个光栅化，非零像素 698,368/698,368。在同一进程通过 `mc892_sd_input` 依次按下、释放 MENU/SET、下、右、上、左、DISP、MENU/SET。`2E1990` 的原厂按键记录中的按下掩码依序为 `20/01/10/08/02/80/20`。时区提示轮也采到单独 MENU/SET 的按下与释放。 [R5-F 与 DMP 抓帧](re-mc892-dmp-qemu-raster.md)

| `/tmp/mc892-p7a2-run/` 下的 PNG | SHA-256 | 画面 |
|---|---|---|
| `retail-no-uart/capture-20.png` | `1be2561344cd3659f6c547e72b7c24995ed748490c8ba3cb49940b8f04b338d4` | This battery cannot be used |
| `retail-early/capture-6.5.png`、`capture-01-after-center.png` | `a2c2a13d04b4561a967f953dcecb87d37ddb9609cf7b5ba380bc4bdd607bd310` | Please set the time zone，按键前后相同 |
| `retail-osd/capture-9.8.png` 及同目录 7 张 `capture-0*-after-*.png` | `d7f61f45bc10f99e23a165dbbbdb8b69bc8c03fd98e1017ca208d6ee843573e7` | Please turn camera off and then on again，按键前后相同 |
| `retail-low-power/capture-15.png` | `cb0e68684901a4d93e05830aeeb5ebb16bd3e9d4cf2bce18a18acfd8560fd587` | 黄色警告、白色电池图标 |

正常显示轮 65 s 的完整异常日志有 **0 次 RTOS Data Abort，0 次 external Data Abort**。CPU3 的 4,447 次 Data Abort 均为 LPAE 页表转换、权限或访问标志类。统计按 `-d int` 的 CPU 与 DFSR 分组，脚本为 `/tmp/mc892-p7a2-run/summarize.py`。

`retail-boot-and-display/` 使用串口对端在同一 QEMU 进程完成 S1–S4 和 LCD 抓帧，共 22.526 s。`summary.json` 四项均为 `QEMU_VERIFIED`。`abort-counts.json` 同样记录 RTOS、external Data Abort 各 0 次。`capture-before-center.png` 和 `capture-after-center.png` 各有 698,368/698,368 个非零像素，均为上表重启提示的 SHA-256。

## 构建与复核

从 `/home/user/github-project/lumix/s1/build/mc892-phase6-final/source` 复制到 `/tmp/mc892-p7a2-src`，在副本剥离旧 MC892 构建登记后，由 [构建脚本](../qemu/build_qemu_mc892.sh) 在 `/tmp/mc892-p7a2-qemu` 新建 `source` 与 `obj`。最终 `obj/qemu-system-arm` 的 SHA-256 为 `a45bdef74f80693b0d9a4f236757aa394609232d5d4eed0568229e6fa64d37ee`。

`/tmp/mc892-p7a2-run/retail-boot/summary.json` 记录 17.837 s 的独立 S1–S4 冷启动。各显示子目录保留 `timeline.jsonl` 和 `interrupts.log`。只以 `-bios` 读取 `/home/user/github-project/lumix/s1/build/e2e-logs/nand.img`，轮前轮后均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。采证使用硬件调试断点、写观察点、RSP 读回和外设 QMP 输入。正常轮主机接入 PL011 ch2 串口对端，客体执行原厂固件。

[电池回归](../qemu/test_battery_menu.py)包含 3 项 UART 单元和 4 项板级 qtest。指定四套回归合计 117 项通过、0 项跳过，额外的 DWC3 回归 18 项通过。日志在 `/tmp/mc892-p7a2-run/{unittest,dwc3-regression}.log`。以下命令从仓库根目录运行。

```bash
P=/home/user/github-project/lumix/s1/.venv/bin/python
BUILD=/tmp/mc892-p7a2-qemu
RUN=/tmp/mc892-p7a2-run
Q=$BUILD/obj/qemu-system-arm
NAND=/home/user/github-project/lumix/s1/build/e2e-logs/nand.img

"$P" -B qemu/observe_mc892_boot.py --qemu "$Q" --nand "$NAND" \
  --out "$RUN/retail-boot-repeat" --seconds 60 --collect-runtime-state
PYTHONPATH="$PWD" "$P" -B "$RUN/live.py" retail-early-repeat \
  --peer --profile model --neutral --trace-keys --key-start 6.7 --vd-start 4.5 \
  --capture-at 5.4 --capture-at 6.5 --seconds 37
MC892_QEMU_BUILD="$BUILD" MC892_BOARD_QEMU="$Q" "$P" -B -m unittest -v \
  qemu.test_battery_menu qemu.test_osd_sd_input qemu.test_usbcharge_ptp test_re_soc_qemu
"$P" -B research/probes/s1_verify_repo.py hygiene --json
"$P" -B research/probes/s1_verify_repo.py links --json
git diff --check
```

## 自主 LCD 时序下的按键复核

在固定 V2.40 NAND 上接入正常 USBCHARGE 串口对端，由新板模自行产生 LCD 同步。24 秒内通过机身 ADC 和 GPIO 输入 9 次按键并释放。每次均命中 Q274 的原厂输入消费者 `403C12`，前四个数据字记录保持、按下、重复和释放。时区提示期间的 MENU/SET、右、左均保留时区画面。重启提示期间的 MENU/SET、下、右、上、左、DISP 均保留重启画面。PNG 在每次释放后重新从原厂活动帧缓冲取得。

| 主机时间 | 原厂状态与画面 |
|---|---|
| 5.400 s | 原厂时区提示 `0x023F`，模式 944。PNG 为 `a2c2a13d04b4561a967f953dcecb87d37ddb9609cf7b5ba380bc4bdd607bd310`。 |
| 6.447 s | 模式 1017，门控 `0x0000FF0D`。原厂 `34D67A` 将确认状态置为 `0x1001`。 |
| 8.592–8.597 s | `2D6F44` 进入 APU0 超时分支，`54F868` 请求重启对话框 `0x001E`。 |
| 9.800–22.650 s | 重启画面的 PNG 为 `d7f61f45bc10f99e23a165dbbbdb8b69bc8c03fd98e1017ca208d6ee843573e7`。最后仍为模式 1017，APU0 环计数 17/0，就绪半字为 0。 |

首次实体按键之前出现的中心键记录来自固件。SSP3 `0439` 读取的 `0x60` 令 `26F366` 返回 1，`2E18D0` 把 `[026D1814]` 置 4，`2E2A42` 在四次采样中递减到 0。该计时字节可在 `2E32C6` 强制中心键位，期间机身 ADC 中心键梯仍在中性值 700。实体按键的按下和释放以各自的 QMP 时间窗独立配对。

模式确认使用另一条调度路径。原厂 `33B502` 可经 `26F366/26F3A2` 处理 SSP3 位及 `0x1001`，随后在 `34D5F4(1)` 的相应分支经 `33B850` 发送 `0x03B201`。Q117 的 `uiTSK060` 路径在 `3B0142` 测试 `[026D0F04]` 非零再调用 `33B5B0`，零值也有 `6457CC → 33B7E6 → 33B84E → 33B5B0` 的入口。独立观察点轮中，`[026D0F04]` 从启动 scatter 复制到末态维持 0，未进入 `33B5B0`。零值分支何时由原厂调度、它是否随 APU0 就绪一并恢复，待运行确认。

另用原来由主机提供 LCD 同步的构建，在 11.000 s 将机身电源拨杆置 OFF，16.200 s 置 ON。该轮至 30 秒保持模式 1017 与重启画面，原厂休眠入口 `70028038` 命中 0 次。两种 LCD 驱动方式均观测到相同的时区和重启 PNG。主菜单为 `NOT_VERIFIED`。

证据位于 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-stock-menu/`。`autonomous-popup-input/verified.json` 汇总 9 对按下与释放、逐帧 SHA-256 和超时顺序，同目录有 PNG、原始时间线及 QEMU 记录。`commands.txt` 可复跑原厂按键与电源拨杆场景。`ack-upstream/` 有只读 RSP 和写观察点记录。自治 LCD 构建摘要为 `c35c2c8c369330dfb97ddaed66fd689f83d818c00dcf55ea9cd168ca1c86302e`，NAND 轮前轮后摘要与上文一致。

## 实体 MENU/SET 后的模式 992

原厂 V2.40 单轮诊断沿用固定 SHA-256 的原始 NAND 镜像和只读 SD 样本。私有 QEMU 设置 GPIO 501 为高，通过真实键位对应的 GPIO/ADC 依次送入 DELETE、MENU/SET、MENU/SET、右、下。启动图像时序由主机对 GIC 输入 160/161 施加 175 对脉冲，对应 INTID 192/193，代表外部诊断节拍。输入装配完毕后启动 CPU，随后连续运行。TCG 记录指定指令和实际读写地址，qtest 只读取观测值及驱动外部 IRQ。NAND 和 SD 摘要前后一致。

| 主机时间 | 原厂执行与状态 |
|---|---|
| 5.764197 s | `4BC8CA` 首次向 `028EFC98` 写入 1108。此后 DELETE 清除时区对话框。 |
| 6.205523–6.221398 s | 第一次 MENU/SET 按下，CPU2 执行 `40A4D4 → 3FD462 → 4BD188 → 4BD124`，在 `4BD134` 写入提交参数。`4BD258` 全轮零次。 |
| 6.355156–6.355166 s | `5BA652` 置 `02918044.bit5`，`288956` 发布 `F0040014` 并走返回 0 的分支。`4BC780` 读回后走 `4BC786 → 4BC5BC`，向 `028EFC98` 写入 992。按键后截到拍摄 HUD。 |
| 7.732683–7.733043 s | CPU0 到达 APU0 就绪超时 `2D6F44`，CPU2 随后在 `54F8B2` 写重启标志 `02706866`，对话框为 `0x001E`。 |
| 8.728632–8.760694 s | CPU2 在 `55EC42 → 5BA5DA` 消费 `F0040014`，`5BA5E4` 清除 bit5。下一次 `4BC780` 走 `4BC78C`，之后 `4BC8CA` 再次写入 1108。最终帧仍显示原厂重启提示。 |

本轮的模式 992 由异步消息挂起位维持。APU0 超时早于该消息消费约 0.996 秒，消费延迟的调度原因待定位。APU0 启动环在首次采样为 `17/0/0`，末态达到 `63/0/0` 的生产／消费／就绪状态。原厂累计在 `4C5650` 读取 `7B005FC8` 494 次，末次仍进未就绪分支，`2D6F58` 零次。可检验的下一外设条件是 BIS 对端驱动自然 SSP2/GPIO 握手，使原厂 APU0 在 `2D6F44` 前开始消费并让 `7B005FC8` 返回非零。实际首帧和 GPIO 沿顺序见 [BIS 就绪与 SSP2 记录](re-mc892-apu0-consume.md)，恢复后能否显示主菜单仍待验证。

持久证据位于 `/home/user/github-project/lumix/s1/build/e2e-logs/mc892-menu-992/`。原 `replay.sh` 固定了当时的 checkout 路径及 `a9e1caa`，复跑时在独立的该提交 checkout 中使用脚本副本，并将副本的 `repo` 指向实际检出路径。脚本沿用 `mc892-gpio501-sol/qemu-system-arm` 和只读 SD。只复核原始观察可执行 `python3 -B verify.py stock`。`stock/trace.tsv`、`stock/events.jsonl`、`stock-disassembly.txt` 和 `verified.json` 记录精确时间、反汇编、原厂画面摘要和断言。QEMU 退出码为 0。
