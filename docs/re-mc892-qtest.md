# MC892 QEMU qtest 外设回归

## 范围与运行环境

这些用例只验证板模中已经实现的 MMIO 和 IRQ 行为，不加载 NAND、固件或 shim，也不属于 S1–S4 启动验证，更不代表实机测量。每个用例启动独立 QEMU 进程，通过临时 Unix qtest socket 发送 MMIO/虚拟时钟命令；测试结束后关闭 socket、回收进程并清理临时目录。

本次使用板模 QEMU：

```text
../build/mc892-qemu/obj/qemu-system-arm --version
QEMU emulator version 8.2.2
```

qtest 启动时使用 `-accel qtest`。该加速器不执行 guest CPU；保留虚拟时钟推进能力以验证 timer。qtest 是逐行请求/响应协议，启动连接没有 greeting；IRQ 通知是可能插入响应之间的异步行，测试客户端会暂存 IRQ 行并继续读取，直到收到当前命令的响应。

## 已验证步骤

以下命令均从仓库根目录执行，均以 `../.venv/bin/python -B` 运行。每项都是独立进程；结果记录为本次实际运行结果。

### ADC 与配置窗口

命令：

```text
../.venv/bin/python -B -m unittest -v test_re_soc_qemu.QemuPeripherals.test_qemu_82_qtest_adc_and_configuration_windows
```

结果：`Ran 1 test ... OK`。验证 ADC0 通道 11 启动后锁存默认合成值 `0x350`；未选通、错误通道、未启动和其他 ADC 实例不返回该采样。另验证 pipeline-config 首尾地址可读写，body-config 的 `+0` 与 `+0x3e` 半字访问及首字读回。

### ADC 取值范围与无效配置

命令：

```text
../.venv/bin/python -B -m unittest -v test_re_soc_qemu.QemuPeripherals.test_qemu_82_qtest_adc_range_and_invalid_value
```

结果：`Ran 1 test ... OK`。`battery-adc=0` 与 `battery-adc=1023` 均可采样；`battery-adc=1024` 启动失败并报告 10-bit 范围限制。

### SSP3 GPIO 片选与三字节寄存器事务

命令：

```text
../.venv/bin/python -B -m unittest -v test_re_soc_qemu.QemuPeripherals.test_qemu_82_qtest_ssp3_gpio_selected_three_byte_transactions
```

结果：`Ran 1 test ... OK`。GPIO 片选未激活时的写入不改变寄存器；片选激活时，三字节写事务 `0x04, 0x24, 0xa6` 后，独立三字节读事务 `0x04, 0x25, 0xff` 返回 `0xa6`。中断片选的单字节截断事务后，再读仍从新事务起点解析并返回原寄存器值。

### I²C IRQ

命令：

```text
../.venv/bin/python -B -m unittest -v test_re_soc_qemu.QemuPeripherals.test_qemu_82_qtest_i2c_irq_wiring
```

结果：`Ran 1 test ... OK`。I²C master-TX START 置位 I2CCON pending，并在 GIC qtest 输入观察到 `IRQ raise 250`；停止传输使 IRQ 降低，清 I2CCON[4] 后 pending 清零。

### Timer 单次 LOAD 重装、CONTROL[4] 脉冲及标准电平

命令：

```text
../.venv/bin/python -B -m unittest -v test_re_soc_qemu.QemuPeripherals.test_qemu_82_qtest_timer_reload_edge_and_level_irq
```

结果：`Ran 1 test ... OK`。单次计数器在 CONTROL[4] 置位时产生 GIC 输入 `raise/lower` 脉冲，RIS 随 INTCLR 清零；到期后只重写 LOAD 会重新启动单次计数，并再次产生脉冲。CONTROL[4] 清零时则验证标准电平行为：RIS 与 IRQ 保持置位，写 INTCLR 后才降低。

### 外设套件汇总

命令：

```text
../.venv/bin/python -B -m unittest -v test_re_soc_qemu.QemuPeripherals
```

首轮 `Ran 5 tests ... OK`，五项均单独复跑通过。另在全新的仓外 `build/mc892-clean.9LPCPxdF` 构建 QEMU 8.2.2，以该二进制复跑五项全部通过；构建脚本显式选择编入兼容 I²C 控制器的 `EXYNOS4` 配置。

新增的 `test_qemu_82_qtest_sparse_table_registers` 独立运行通过。它向 `0x7f0e0000` 下的 17 个已知寄存器写入不同值，再全部读回；向 `+0x0c` 等六处空洞写入不能保存。全部结果仅限板模。
