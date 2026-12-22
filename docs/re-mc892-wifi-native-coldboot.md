# MC892 零售冷启动的无线请求门控

**QEMU_VERIFIED**。V2.40 默认 `vin=on` 冷启动通过模式 1017 的守卫后，CPU2 在 `program 0x004BC830` 读到无线初始化请求字 `u32[0x026D2218]=0`。`CBZ` 跳到 `0x004BC870`，绕过 `0x004BC854` 的 `app_m_net_init` 调用，随后原厂提交模式 1108。CPU3 收到 `0x5004/2`，挂载二号根分区并进入 `net`、`psm`。`0x5005/0`、`netdevstart`、`pvc_sdio`、`mmc_add_host` 各 0 次，CPU3 对 `0x7C304000–0x7C305FFF` 的读写均为 0。当前冷启动的决定条件位于原厂 RTOS 请求分支，早于 SDIO 驱动或卡检测。

## 同口径 60 秒冷启动

两轮依次启动，只有 `vin` 不同。使用 `b6e38bbb070e0a75065eeeacd33124621a7bbb05` 构建的 QEMU 8.2.2、四核单线程 TCG、固定零售 NAND。宿主使用硬件执行断点读寄存器和 RAM，用 TCG 插件统计客体访存，用 QMP 读取设备状态。无额外按键、initramfs、客体指令注入或调试器客体写入。时间为首次继续后的墙钟秒，包含取样暂停。两轮 NAND 前后 SHA-256 均为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。

| CPU3 `/dev/icc1` 通过字符驱动的命令／控制字 | `vin=on` | `vin=off` |
|---|---:|---:|
| TX `0x5003/2` | 20.635181 | 14.788423 |
| RX `0x500C/2` | 20.741074 | 14.829748 |
| TX `0x500D/2` | 27.279479 | 18.075131 |
| RX `0x5004/2` | 45.928731 | 19.106828 |
| TX `0x5000/2` | 53.356143 | 21.838629 |
| RX `0x5001/0` | 53.383622 | 21.862009 |
| TX `0x5001/1` | 54.173032 | 22.443722 |
| RX `0x5005/0` | 0 次 | 0 次 |

ICC 驱动 `.text=0xBF000000`，TX 在 `0xBF001900`、RX 在 `0xBF001A6C`，分别取自原厂 `.text+0x1900/+0x1A6C`。20 B 通知校验所属池、槽地址、分配位和 512 B 槽长，随后对 488 B 事件取命令、控制字和摘要。`events.jsonl` 留存通知原字节和事件摘要。

| Linux / SDIO 检查点 | `vin=on` | `vin=off` |
|---|---:|---:|
| `nwa 0x115B4` 消费 `0x5004/2` | 46.044205 s | 19.213833 s |
| `NETUTIL_SetModelConfig` 返回值，`nwa 0x117CC` | `r0=1`，46.094984 s | `r0=1`，19.277142 s |
| `netstart`，`do_execve@0xC00C016C` | 46.688073 s | 19.458117 s |
| `/dev/mtdblock1 → /mnt/rfs2`，`0xC00D6F60` | 返回 0，48.025831 s | 返回 0，19.774570 s |
| `net` ELF 入口 `0x1051C` 的 `__libc_start_main@plt` 调用 `0x10544` | 48.847176 s | 20.051755 s |
| `psm` ELF 入口 `0x12D18` 的 `__libc_start_main@plt` 调用 `0x12D40` | 51.426046 s | 20.952037 s |
| `nwa 0x11954`、`libnetutil 0x41252AA4`、`netdevstart` exec | 0 / 0 / 0 | 0 / 0 / 0 |
| `modprobe pvc_sdio` exec、`pvc_sdio` 模块 init、`mmc_add_host@0xC01F15C4` | 0 / 0 / 0 | 0 / 0 / 0 |
| CPU3 目标窗访存（读、写） | 0、0 | 0、0 |
| CPU3 插件覆盖的内核和模块访存／其中 I/O | 169,966,512 / 67,598 | 170,303,076 / 68,712 |
| 初末 `INFO1@0x7C304070` | `0x80 → 0x80` | `0x80 → 0x80` |
| 末态 QMP `clock-enabled`、`card-selected`、`functions-enabled` | `false / false / 0` | `false / false / 0` |

`do_execve` 在载入 `cpu_iccdrv` 时布点，覆盖后续 ICC 与脚本链。模块 init 和 MMC 入口从复位开始布点。个别 `/bin/sh` 启动记录只读到路径，从其他读点核实两轮的 `netstart`、挂载和 `net`、`psm` 入口。插件覆盖 CPU3 内核 PC `0xC0000000–0xC07FFFFF` 和模块区 `0xBF000000–0xBFDFFFFF`。两次 `INFO1` 均为客体暂停时的宿主读，独立于客体 MMIO 计数。

## 原厂分支与配置值

- **QEMU_VERIFIED**。默认 VIN 的 CPU2 比较 `[0x026D2328]=0`，先在 `0x4BC7DC` 读到 `0x0D`，36.510892 s 以 `r0=0x0F` 到达 `0x4BC7E0`。36.513030 s 到达 `0x4BC830`，实读 `r5=0x026D21FC`、`r0=u32[r5+0x1C]=0`。静态 `CBZ r0,0x4BC870` 给出跳转目标。末态模式为 1108，`0x026D2218` 和 `app_wifi_state@0x026C9408` 仍为 0。`vin=off` 的 selector 同样为 0，在 `0x4BC7DC` 的前八次样本为 `0x0D`，`0x4BC7E0` 零次，末态模式 1017、门控字 `0x0000FF0D`、无线请求字 0。
- **QEMU_VERIFIED / DISASM_VERIFIED**。同条件的独立 60 秒写点跟踪在 5.630466 s 命中 `0x4BD138: STR r1,[r3,#0x1C]`，实读 `r3=0x026D21FC, r1=0`，在 41.331934 s 的 `0x4BC830` 仍读到 0。另一次独立的 15 秒调用者跟踪在 5.570172 s 捕获 `0x4BD124` 的 `r0/r1/r2=1/0/0`、`LR=0x00403B01`。该返回点对应冷启动的 `0x403AFC → 0x4BD188 → 0x4BD124`，继而在 5.572195 s 通过 `0x4BD138` 把请求零值写入 RAM。`0x4BD188` 的请求操作数来自软件状态块 `+0x18` 或 `0x4BD1A2` 的立即数 0。
- **DISASM_VERIFIED**。进入无线初始化要求 `0x4BC830` 的请求字非零，并通过 `0x4BC848` 的返回状态分支。调用链为 `0x4BC854 → app_m_net_init@0x497C84 → 0x497CA0 → 0x41F108 → 0x41F138 → 0x52A272 → NETMW_init@0x37D910`。`0x37D95C` 提交 `0x01000002`，经 `postboot5 0x1C073EC → 0x1C07D92 → 0x1C0C54E → 0x1C39C2E`，在 `0x1C39CF0` 尝试发送 `0x5005/0`。两轮该链的监测入口均为零次。Wi-Fi 信息读取路径 `0x3800A6` 及另一发送路径 `program 0x3814DE` 的监测点同样为零次。
- **QEMU_VERIFIED / DISASM_VERIFIED**。两轮观察到的 `nwa 0x115E4` 输入都是 `0x5001/0`，`[r9+1]=u8[0x2325D]=0`。`0x115E4–0x11608` 依次要求 `(command & ~2)==0x5005`、`control==0`、`[r9+1]==0`。本轮在命令比较就跳开，控制字和状态判断未执行。`0x11954` 是正常无线的 `NETUTIL_StartNetDvice(0)` 调用，库读取 `/tmp/NETUTIL_Net_DeviceState`，`0x41252A54` 判断其字节为 0 后，`0x41252AA4` 调用 `system("/etc/init.d/netdevstart")`。库内状态字节未被该路径读取。
- **DISASM_VERIFIED**。`netdevstart` 第 23 行执行 `modprobe pvc_sdio ch=0`。`pvc_sdio.ko` 的 `.init.text+0x26C` 是 `pvcsd_probe` 对 `mmc_add_host` 的 `R_ARM_CALL`。`pvcsd` 的 `.rodata+0x1C` 没有 `get_cd` 回调，零售 DT 中无 `cd-gpios`。驱动在注册 host 后由 CMD5 枚举卡。`INFO1=0x80` 对应模型的可写位，`card-selected=false` 是协议状态。实体卡检测电平为 **UNKNOWN**。

两组均停在无线驱动加载之前。`vin=on` 在原厂请求字为 0 时主动跳过无线初始化，SDIO 时钟、供电或卡检测读值在该次分支前未参与判定。本轮提交诊断收据和文档。原厂请求为非零时的实体来源及完整冷启动触发仍为 **UNKNOWN**。默认零售正向目标 `SDIO MMIO > 0` 未达到。修前/修后数值及无线关联、数据面、真机验证均为 **NOT_RUN**。既有独立诊断中 MT6630 返回的数据属于 **SIMULATED**。

44 套回归 920/920 通过，失败、错误、跳过均为 0。重建的 MMIO catalog 与索引逐字节一致，MMIO 分类校验通过。收据中的 `git-status.txt` 列出 `.evidence/` 与本页，已跟踪文件差异为空。

[无线与 SDIO 原厂契约](re-mc892-wifi-sdio-contract.md) · [既有无线模型与独立诊断](re-mc892-wifi-sdio-model.md) · [模式 1017 的原厂路径](re-mc892-mode-and-apu-dispatch.md)
