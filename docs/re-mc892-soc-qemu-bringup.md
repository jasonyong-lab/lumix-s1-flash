# DC-S1 MC892 V2.40 的 QEMU 板级启动

QEMU 8.2.2 的 `mc892` 机器从零地址复位，运行三段原厂 loader，用模拟 NAND 和 PL330 将 14,811,136 字节的 `program` 搬到 `0x00130000`。QMP 暂停后逐字节比较整段 RAM，SHA-256 为 `1fd2db11a58b265755a019dd4df6f0183f6d59a61c16485408d589393cca0f06`。这次冷启动使用原厂指令，镜像 shim 数为零。核 0、1、2 实际执行 `0x00130004`，核 3 写出等待标记 `0xffffffff`，停在自己的邮箱路径。

同一机器另一次启动把原厂 Linux 组件放到 `program` 指定的物理地址，让核 3 从 `zboot` 运行。真实内核执行了 `pvc_init_early`、`mount_block_root` 和 `run_init_process`。从运行时 RAM 读出的打印记录为 `VFS: Mounted root (squashfs filesystem) readonly on device 31:0.`。这一轮由宿主提供资源和入口。两次结果各有独立的验收条件。相机业务、第二分区挂载、Linux 与机身间的持续 IPC 均缺少端到端验收。[板级模型](../qemu/mc892_board.c) · [证据注册表](../registry/mc892_hw_map.json)

## 复现

工作目录取本仓根目录。脚本先查 `firmware/S1___V24.zip`，再查 `/home/user/github-project/lumix/s1/lumix-s1/firmware/S1___V24.zip`。成员 UPD SHA-256 为 `1c54dd84bddb4ebf041713eb47a1d37b6996162479055153a4699459b21ee0bd`。沿用 `inspect_container.py` 的内存解密接口，按清单核对 53 个组件。准备 GNU ARM binutils、C 编译器、Ninja、pkg-config 和 GLib、libfdt、pixman、Capstone 开发文件。下面的 `src` 指向已解开的 QEMU 8.2.2 源码。官方 `qemu-8.2.2.tar.xz` 本次 SHA-256 为 `847346c1b82c1a54b2c38f6edbd85549edeb17430b7d4d3da12620e2962bc4f3`。构建脚本在私有副本中注册机器，并构建 TCG 观测插件。构建用 Python 缺少兼容的 distlib 时会把校验过的 0.3.9 安装到私有构建目录。[QEMU 8.2.2 源码包](https://download.qemu.org/qemu-8.2.2.tar.xz)

```sh
py=/home/user/github-project/lumix/s1/.venv/bin/python
work=$(mktemp -d)
src=/path/to/qemu-8.2.2
qemu/build_qemu_mc892.sh "$src" "$work/build"
board="$work/build/obj/qemu-system-arm"
"$py" -B qemu/mk_mc892_flash.py -o "$work/nand.img"
"$py" -B research/probes/s1_soc_re.py inspect > "$work/inspection.json"
"$py" -B research/probes/s1_soc_re.py verify
"$py" -B research/probes/s1_soc_re.py board --qemu "$board" --nand "$work/nand.img" --audit-out "$work/cold.tsv" --timeout 60
"$py" -B research/probes/s1_soc_re.py board --qemu "$board" --nand "$work/nand.img" --power-off --timeout 60
"$py" -B research/probes/s1_soc_re.py linux --qemu "$board" --timeout 45
MC892_BOARD_QEMU="$board" "$py" -B research/probes/test_re_soc_qemu.py
```

直接运行机器可用 `"$board" -M mc892 -smp 4 -accel tcg,thread=single -bios "$work/nand.img" -display none -serial stdio -monitor none`。命令行的 `-bios` 接收物理 NAND 镜像。模型只读取宿主文件，复位时用第 0、1 页的数据区提供 loader1 复位向量。芯片内置 ROM 的指令不在 UPD 中。生成器拒绝覆盖已有文件及符号链接，成功校验并生成全部页后才发布输出。[生成器](../qemu/mk_mc892_flash.py) · [构建脚本](../qemu/build_qemu_mc892.sh)

## 从指令追到物理地址

注册表 `cold_trace_rows` 保存一次冷启动中各核实际经过的基本块边和 MMIO 访问，同样覆盖同步槽及核 3 邮箱。每条含阶段、核号、guest PC、实际目标或物理地址、宽度、次数、原始机器码和该执行状态下的反汇编。`B` 是基本块末指令到下一已观测块的边，包括条件跳转的实际落点及分块产生的顺序边。`R/W` 是访存。重复轮询的次数与 TCG 调度有关。`check_registry` 把这些指令的字节逐行核回原厂 loader。SRAM `0x70029d00..0x70029e93` 对应 loader1 `+0x6ac` 起的副本，`0x7b100000..0x7b107fff` 对应 loader2 `+0x1800` 起的主体。

三个 loader 分别有 4,096、38,912、49,152 字节。以下为生成全部字节的 A32 和 T32 两种反汇编视图的命令。线性列表会同时显示指令、常量池与填充。核号、运行时 ISA 与物理访问以执行行及其原始字节为准。对于热复位、坏块降级、训练失败等冷启动未取的路径，可用两个视图检查比较、条件分支及其两端，执行覆盖以已记录的边为限。

```sh
for layer in loader1 loader2 loader3; do
  for isa in arm thumb; do
    "$py" -B research/probes/s1_soc_re.py disasm --component "$layer" --isa "$isa" > "$work/$layer.$isa"
  done
done
"$py" -B research/probes/s1_soc_re.py disasm --component kernel --start 0xc049fa60 --stop 0xc049faa4
```

| 启动环节 | MC892 的指令与硬件行为 |
|---|---|
| loader1 | `+0x4c` 清旧映射、屏蔽 IRQ/FIQ，读 MPIDR 分核。主核复制 404 B 到 SRAM，`+0x124..130` 从页 8 读 `0x1800` B 至 `0x70028000`。`+0x672` 检查 C9，`+0x69c` 起把备用区字节 `203:202` 合成小端引导行字段。SRAM 副本写启动窗 `0x7c148000` 为 `0x102`，对低 12 位读回做相等比较，零地址随后访问 SRAM。 |
| loader2 | 核 0 在 `+0xa0` 等待同步掩码 `0x02020200`。向 `0x7c015010` 写 `0x101100ef` 后等待 `0x7c015210 == 0xef`，后面再读 bit 7。页 11 起的 `0x8000` B 搬到 `0x7b100000`。在该处执行的主体写窗值 `0x116`，`+0x193c..194c` 比较低 12 位，零地址转到低 DRAM。`0x70029cf4` 的字节等于 1 时，`+0x1960` 跳过页 27 起的 `0xc000` B 读取。 |
| DDR PHY、ADC 与时钟 | PHY 位于 `0x7c3c0000..0x7c3fffff`。`+0x170` 的启动位 0/1 分别对应完成位 2/3。训练使用 `+0x124/+0x128` 调整 tap，从 `+0x148` 取结果，另外等待 `+0x160`、`+0x8c18` 等状态。模型给出有限的通过区间，使原厂搜索循环执行。`0x7f038000` 是 syscon。loader2 `+0x7a98` 选择 `0x7f030000/31000/32000`，`+0x7b4e` 起轮询 `+0/+0x58` 的 bit 0，含计数 1000 的退出条件。读取时延与合成训练窗口均属于模型参数。 |
| loader3 | `+0x90` 等 `0x08080800`，低 SRAM 中有 `0x70029ce0/e4/e8/ec` 四个目标槽和 `0x70029cf0` 的四个同步字节。建立映射，清 BSS、复制 `.data`，扫描 NAND，`+0x330` 按 MPIDR 分派。核 0–2 经 `+0x3d4..3e0` 跳往 `program+4`。核 3 经 `+0x370` 关闭缓存和旧映射，写 `0xffffffff` 至 `0x80008000`，`+0x39c` 执行 WFI，收到新目标后 `+0x3d0` 跳转。`+0x4c` 的 IRQ 向量另走 `program+0`。 |
| 热启动与装载检查 | `program` 的 `0x384ae4` 获取 `0x40d80000` 处长 `0x1800` 的 `dram_sleep`，`0x384c76` 附近将代码搬入 `0x70028000`，栈切换到 `0x7002a3f0`。在断电拨杆条件的一次 QEMU 运行中，整段 SRAM 与原厂 `dram_sleep` 的 SHA-256 同为 `d5c37c55ea995f6d41cab827990e87196b90954451d4b81ccb2f70cc711a8c2b`。本次走过的 loader3 装载路径检查 NAND ID、OOB、坏块/错误状态，随后进入 `program`。这段轨迹中没有公钥验签调用。芯片 ROM 和机身更新授权策略属于独立边界。 |

## NAND、FTL 与临时 shim

物理页是 `4 × 512` B 数据加 64 B spare，四段数据起点依次为 `0, 534, 1060, 1586`。第一段后有 22 B、后三段各有 14 B。固件面向 FIFO 每次消费 512 B 数据与 8 B 用户备用区。每块 64 页，每页 2,112 B，共 65,536 页，文件恰为 138,412,032 B。工厂坏块、实际 ECC 校验字节和磨损记录没有随更新包分发。

| 位置 | 编码及验证 |
|---|---|
| boot 页 0–127 | loader1 有四份两页副本。页 8–26 为 loader2，27–50 为 loader3。启动链以 C9 标识。构造器提供读链、分区边界和两份 BBT 指针。 |
| 物理块 2、3 | 首页面向 loader3 的合成 BBT 以 BB 标识，`+0x5b82/+0x5c00/+0x5c18` 检查 C9、BB、BB。宿主镜像中其余擦除区为 `ff`。 |
| 物理块 4–116 | 113 个程序块的标记为 59，`+0x202/+0x203` 是大端逻辑块号。`loader3+0x5d8a..5dac` 还原它并计算 `0x130000 + 逻辑块号 × 0x20000`。主核对 `0x7f000d04` 提交了 **28,928 笔**实际 DMA，正好对应原厂 `program` 的全部 512 B 扇区。 |
| 资源区从物理块 146 起 | `storage` 和 `postboot1` 的 UPD `p14=0x01240000`，每块 `0x20000` B。区域用 DD 和相对该边界的大端块号。`program 0x264faa..26500c` 从 C9 读取边界。`0x2667f0..2667fa` 在 59 与 DD 之间选择。普通资源的位置可用 `物理数据偏移 = p14(postboot1) + (逻辑源 − 0x40000000)` 复核。上述 `dram_sleep` 的回读是资源区内的实际整段样本。 |

控制器 `0x70021000` 用半字访问。`+0x02` 设置长度，`+0x04` 发命令并轮询完成，`+0x06` 含 ready 和驱动置位，`+0x08` 读 ID/状态。`+0x10/+0x18` 提供操作码，`+0x12/+0x14/+0x16` 给出列和低/高行。`+0x1c` 是 FIFO，`+0x22` 表示双缓冲可读，`+0x40/+0x42` 供复位、缓冲推进和错误检查，`+0x6c` 选择页几何。`loader3+0x5c8c` 对几何 1 选 `0x840` B，`+0x5cfa` 读取 `EC/DA`。模型不计算真实 NAND BCH。模拟 PL330 解释客体生成的 DMA 程序，同一条 FIFO 提供 PIO 与 DMA 数据。客体最终读取 8 B spare 的动作见 `loader3+0x5f14`。

Luminol 的 S5 参考脚本在其拼接图像内用了三处 shim。MC892 的默认运行使用硬件响应。两个可选开关在内存中校验原指令，只将改动写入新建测试镜像。[S5 参考脚本的固定版本](https://github.com/LumiMod/Luminol/blob/626d3726b6c11e99c771e5d3a40b7c74633e6ce0/qemu/mk_flash_from_upd.py)

| 参考点 | MC892 的处理 |
|---|---|
| 强制重新读第三段 | `--shim cold-read` 仅将 MC892 loader2 `+0x1960` 的 A32 `beq 0x1974` 换成 NOP，临时测试时强制走页 27 读取。 |
| 平台模拟失败 | `--shim phy-result` 只在 MC892 loader2 `+0x2932` 把校准返回后的 `cbz r0,0x2950` 改为 `b 0x2950`。真实训练指令仍执行。`+0x294e` 位于诊断调用之后，单独去掉末端死循环不能覆盖诊断路径。 |
| NAND 识别 | 模型在 `0x8006` 命令后返回 MC892 条件表接受的 `EC/DA`。保留 loader3 `+0x5f58` 整个函数，该函数还负责坏块表和程序块扫描。对照所用 Luminol 提交为 `626d3726b6c11e99c771e5d3a40b7c74633e6ce0`。 |

## `program` 的外围设备与核 3 唤醒路径

`program` 的链接基址为 `0x00130000`。散布装载记录 `0x1300fc` 指明 `0xdb50c4 → 0x026b0000`，长度 `0x40f3c`。下表区分固件中表的链接地址、实际驱动读取的 RAM 地址和寄存器物理地址。注册表中的 `expected` 可直接与相应分段核对。[逐项原始字节及设备表](../registry/mc892_hw_map.json)

| 设备 | MC892 实证 |
|---|---|
| RTOS 系统 tick | `0x298d74..298d94` 将 27,000 写入参数栈，对通道 0 调用 `0x37a648` 配置、`0x37a67a` 启动、`0x37a698` 使能中断。按 27 MHz 计为 1 ms。`0xdee998` 的 26 项按双定时器排列，相邻两个通道差 `0x20`，相邻设备差 `0x1000`。`0xdeea00` 给 RTOS 号 `0x58..0x71`，`0xd183e8` 的映射给 INTID `36..61`。通道 0 是 `0x7f020000`、INTID 36。 |
| GIC | GICD 为 `0x70001000`，GICC 为 `0x70002000`。两个入口均按 `cpu × 0x8000` 分窗。DTB 的 `cpu-offset=0x8000` 与 RTOS 根据 MPIDR 左移 15 位寻址一致。`program 0x297634` 写 `GICD + 0xf00`。板模型接四个 Cortex-A7 的 IRQ/FIQ。 |
| PL011 | 五个通道始于 `0x7f050000`，步长 `0x1000`。固件表 `0xdce5c0` 搬至 `0x26c94fc`。发送路径 `0x2d5510` 对 DR 写半字，`0x2d5526` 读 `FR + 0x18`，时钟及线路配置见 `0x2d556e..2d5580`。 |
| SSP 与 I²C | 七个 SSP 的表 `0xddc010 → 0x26d6f4c` 给出 `0x7f040000..0x7f046000`，步长 `0x1000`。loader2 实际对 `0x7f043004/008/00c` 读写。五个 I²C 控制器的表 `0xdeeea0 → 0x26e9ddc` 给出 `0x7f058000..0x7f058400`，步长 `0x100`。现板模使用 PL022（SSP3 接三字节电源寄存器接口）和带 IRQ 的兼容 I²C 控制器，未装接相机外部 I²C 从设备。原 6,210 行冷启动审计是平面 I²C 窗口下的历史采集；更换控制器后的逐项差异和已达冷启动节点见[端到端记录](re-mc892-e2e-coldboot.md)。 |
| ADC 与按键 GPIO | RTOS 的 `0x2769f4..276a00` 地址池包含 syscon 和三组 ADC。`0xc10840` 起是焊盘编号和寄存器地址的成对表。`0x2e2a2a..2e2a38` 经 `0x2e2c2c` 指向 `0x7f081c2c`，读半字并取 bit 4。`0x2e3448` 的按键判定读取阈值，地址池 `0x2e3484` 指向 `0x026d725c`。电源拨杆路径 `0x3816f0..381706` 从 `0x7f081000` 取 bit 4 并取反，`-M mc892,power-off=on` 选择断电输入。其余按键的机身标签及模拟电压未做实机标定。 |
| NAND 与 DMA | `0x266462..26646a` 把 `0x7002101c` 和 512 B 送至 RTOS 传输例程 `0x266dce`。`0x3243b8` 是 PL330 调试寄存器基址的字面量，三路为 `0x7f000d00/1d00/2d00`。loader3 `+0x64e6/+0x64f8/+0x64fa` 对第一路的 `+8/+c/+4` 写指令、描述符地址和执行命令，尾部轮询通道状态。这个接口和 Linux 的 `cpu_iccdrv` 分别有独立的物理映射。 |
| DMP GPU | `0x3693bc` 从 `0x369418` 的字面量取得 `0x7c168000` 并写入调用方指针。板模型提供此寄存器窗口。渲染命令及画面输出没有验收。 |

`program 0x2969f6` 的资源读取覆盖 zboot、DTB、zImage、rootfs1，`0x296a50` 有 rootfs2 的独立条件分支。成功路径在 `0x296b38` 选择 zboot，`0x296bf8` 将目标写入 `0x80008000`，以 `r0=2, r1=3` 请求软件中断。`0x34498c` 将目标核变成 `1 << 3`，用表把事件 2 映成 SGI 2。`0x297634` 写入 `0x00080002`。loader3 的核 3 等待段负责读取邮箱并跳转。发送例程与等待段的指令链已定位。预装载验收直接从核 3 执行 zboot，覆盖该交接之后的内核路径。

## Linux 3.18.18、设备树和根文件系统

零售 zImage 分段占 2,621,440 B。解开 gzip 后的 ARM `Image` 恰为 5,187,520 B，SHA-256 为 `f6a11cac6f92a813cd4fad67488f941b49fb416eccc494e9a4b4b8f698519c1c`。读取 31,120 条 kallsyms，验证 122 个分组标记、256 个压缩 token 的索引及地址排序。machine descriptor 的 VA 是 `0xc04b5c68`，兼容字符串指针数组在 `0xc037c5c4`，字符串为 `panasonic,pvc03v`。

| 内核或模块 | 驱动使用的寄存器、入口及运行期观察 |
|---|---|
| 板早期初始化 | `pvc_map_io=0xc049fa84` 使用 `0xc04b7110` 的三条映射记录，其中一条的 PFN 在运行时回填。`pvc_init_early=0xc049fa60` 对 `0xfe00107c` 写 3，对 `0xfe001078` 写 `0xf`。该静态页对应物理 `0x7f038000`。核 3 的指令轨迹命中该回调。 |
| Linux SP804 | DTB 启用 `0x7f02a000`、27 MHz、两路 SPI 24/25，对应 INTID 56/57。`sp804_read=0xc0018bdc` 读 `VALUE +4` 后逐位取反。`sp804_timer_interrupt=0xc0018bf8` 向 `INTCLR +0xc` 写 1。`sp804_set_next_event=0xc0018c64` 写 LOAD，在 CONTROL `+8` 设置 bit 7。Linux 使用的通道由 DTB 单独指定。 |
| GIC 与串口 | `gic_of_init=0xc04ac4a4`、`gic_init_bases=0xc04ac14c`。`gic_handle_irq` 在 `0xc0008590` 读 CPU 接口 `IAR +0xc`，取低 10 位。`gic_eoi_irq` 写 `EOIR +0x10`。五路 PL011 在 DTB 中的 SPI 为 `53,54,262,263,264`，仅第 0 路为 `okay`，PCLK 13.5 MHz。bootargs 原文指定 `console=ttyAMA,115200`。此次 kallsyms 对 `pl011` 和 `uart` 的名称查找均为 0。根挂载证据取自运行时 printk。 |
| RAM、LPAE 与 slram | DTB 只列 `/cpus/cpu@3`，声明 LPAE。普通内存为 `0x82000000 + 32 MiB`、`0x1f0000000 + 128 MiB`。bootargs 指定 `root=/dev/mtdblock0`，并给出 `slram0=0x80400000 + 3 MiB`、`slram1=0x80700000 + 10 MiB`。内核符号 `mtd_slram_setup=0xc04aead8`、`init_slram=0xc04aeaec`、`slram_read=0xc01e0c14`。两份 SquashFS 实际分别使用 2,950,869 B 和 9,775,976 B，各有 566 与 451 个 inode。 |
| 核间通信 | rootfs1 的 `cpu_iccdrv.ko` 在 `.data` 给出 `0x80001000 + 0x1000` 和 `0x70000000 + 0x20000`。`.init.text+0x138` 的 ELF 调用重定位指向 `__arm_ioremap`。`+0x1b4` 发布每核状态，`+0x1c4` 选择 IRQ 14，`+0x1f4` 的重定位指向 `request_threaded_irq`，flags `0x20`。`cpu_icsmdrv.ko` 的窗口为 `0x80002000 + 0x2000`，`.init.text+0xe0` 调用 `__arm_ioremap`。两个模块的完整 SHA-256 和调用重定位均保存在注册表。 |
| PCIe 的启动依赖 | 原厂 DTB 的 ELB、PHY、BLK、DBI 分别为 `0x7c30c000/0x7f0f0000/0x7c015000/0x7c1c0000`。Linux 的 `pvc03v_pcie_link_up` 从 ELB `+0x464` 读 bit 8。训练代码向 `+0x47c` 写 `0x41`。复现根挂载的配置在这个请求后给出 link-up，未挂载真实 PCIe 端点。 |

## 三种板级验收与三个单核切片

| 板级试验 | 输入、读回和通过条件 |
|---|---|
| NAND 冷启动 | 零售 NAND 复位。核 0、1、2 命中 `0x00130004`，核 3 在 `0x80008000` 发布 `0xffffffff`。暂停客体，回读 `0x00130000` 起的全部 14,811,136 B，与零售 `program` 逐字节相同。归档的 **6,210 条**不同记录由 **3,223 条基本块边、628 条读访问、2,359 条写访问**组成。`count` 列记录重复执行次数。`0x64fa → 0x7f000d04` 的 28,928 次扇区提交与完整镜像回读相互校验。 |
| 断电拨杆 | 使用同一 NAND，加 `--power-off`。核 0 命中 `0x384ae4 → 0x384c76 → 0x70028038`，回读 `0x70028000..0x700297ff`，逐字节比对完整 6,144 B 的 `dram_sleep`。这次覆盖 RTOS 从资源区到 SRAM 的实际读取，终点为休眠入口。 |
| 核 3 Linux 预装载 | 核 0–2 停在测试等待指令。宿主向核 3 提供原厂组件。核 3 的执行地址依次覆盖 zboot `0x80000000`、zImage `0x83c00000`、解压后入口 `0x82008000`、`start_kernel 0xc0499898`、`pvc_init_early 0xc049fa60`、`mount_block_root 0xc049a054` 和 `run_init_process 0xc0008788`。通过条件还要求在 printk RAM 中读到根文件系统以只读方式挂载到 `31:0` 的实际消息。 |

| 核 3 的资源 | RTOS 逻辑源 | 预装载物理目的 | 本试验供给字节数 |
|---|---:|---:|---:|
| zboot | `0x42760000` | `0x80000000` | `0x800`，RTOS 的读窗为 `0x1000` |
| DTB | `0x42760800` | `0x83fff000` | `0x1000` |
| zImage | `0x42780000` | `0x83c00000` | `0x280000` |
| rootfs1 | `0x42a00000` | `0x80400000` | `0x300000` |
| rootfs2 | `0x42e00000` | `0x80700000` | `0xa00000` |

在 QEMU **11.1.3** 的 `-M none -cpu cortex-a7` 上，三个新增切片均为 `QEMU_VERIFIED`。每个切片启动独立 QEMU 进程，核对原始指令翻译地址和客体输出。`loader3_relocate` 从带保护字的脏 RAM 开始，核对 72 B 已初始化数据、4,352 B BSS 及两侧保护字，共 4,432 B。`program_mode_stacks` 执行原始 MPIDR 和模式切换，读回四个栈指针，共 16 B。`zboot_to_zimage` 从核号判定之后进入，给单核客体设置该分支输入并运行到 zImage `+0xa0`，核对 20 B 的寄存器和同步字。四核板上运行的预装载试验另外覆盖了真实 MPIDR 判断。[切片与板级执行器](../research/probes/s1_soc_re.py) · [固件与合成回归](../research/probes/test_re_soc_qemu.py)

## 本次验收

在重新构建的 QEMU 8.2.2 上复采，6,210 个记录键与断点保留的记录逐一对应。53 个键的轮询或执行次数有变化，扇区提交仍为 28,928 次。注册表保留新采集的指令与计数，以及可重建上一轮 TSV 的计数差异和 SHA-256。`inspect` 核验了 122 处静态证据和全部 6,210 条动态指令编码。未加 shim 的 132 MiB 镜像 SHA-256 为 `3ab2d9b2f8d18ec97d5ed0e3ec05011eb884df4bf61fc29e320871d53f1fa414`。

`test_re_soc_qemu` 全部 15 项通过，跳过 0 项。覆盖 53 个原厂组件、65,536 页、三段单核切片、NAND 冷启动、断电拨杆的 SRAM 回读、核 3 预装载后的根挂载，以及对七个交付文件的密钥材料检查。自然冷启动从 RTOS 连续运行到 Linux 根挂载的状态为 `NOT_VERIFIED`。
