# 脱机 SD LUT 目录

1. 实现 `fs_hal_t` 的目录、文件及字节读写回调，将原生 EOF、路径不存在与介质 I/O 错误映射为对应状态。HAL 允许短读短写，每个回调通过 `ctx` 接收适配器上下文。
2. 静态分配一个 `sd_lut_catalog_t`，用 `sd_lut_catalog_init` 绑定 HAL、资产目录及 LUT 输出回调。冷启动调用 `sd_lut_state_restore`，它会刷新目录并恢复已保存的选择。也可通过 `sd_lut_catalog_refresh` 单独刷新。
3. 用 `sd_lut_catalog_count` 和 `sd_lut_catalog_name` 列出资产，用零基索引调用 `sd_lut_catalog_load`。选择成功后由调用方调用 `sd_lut_state_save`，并指定独立的状态文件路径。
4. 由同一个事件循环串行调用模块。在目录变动后刷新，在拔卡或换卡事件中调用 `sd_lut_catalog_invalidate`。输出端的 `begin` 和 `write` 只暂存数据，`bypass` 应立即恢复恒等输出并清除暂存，`commit` 根据强度及启用标志生效。

目录按 ASCII 大小写折叠后的字节字典序排列，保留原文件名并接受大小写不同的 `.binlut` 扩展名。每次全目录扫描取得排序后的下一页，每页 16 个文件名，所以刷新所需的目录扫描次数随页数线性增长。刷新逐个打开候选文件校验头部。截断头、非法头、重名及介质错误会使整个索引失效。空目录提供 0 项并保持恒等输出。目录路径和单个文件名各支持 255 字节。

按 [LUT Wire v1](../../contracts/lut_wire_v1.h) 解码 32 字节小端头，支持 17³ 和 33³ 网格。RGB12_PAD16 与 RGB16 每格点 6 字节，RGB10_PACKED 按每格点 1 个 32 位字处理。保留字段原样交给暂存回调。载荷用 512 字节块提交给暂存回调，CRC32 使用 IEEE 多项式。模块在载荷长度、EOF、CRC32 及文件关闭均成功后调用 `commit`。文件头 flags 作为元数据传给输出端，运行时启用及强度由加载参数或持久化状态决定。

状态格式为 `SLS1`、32 位 FNV-1a 文件名哈希、16 位千分比强度、1 字节启用标志、1 字节文件名长度、原样文件名、32 位 IEEE CRC32。整数为小端，CRC32 覆盖此前所有字节。恢复时核对文件名和哈希，避免选中文件删除后恢复到哈希相同的另一项。状态文件使用覆盖写，写入中断时拒绝残缺记录并回退到恒等输出。

模块没有堆分配。宿主机单实例常驻 4,696 字节，Cortex-A7 单实例常驻 4,656 字节。ARM 构建的所有模块函数静态栈帧合计 2,932 字节。实例与模块栈的保守上界为 7,588 字节，HAL、C 库和 LUT 输出端的内存由接入方提供。

从仓库根目录运行以下命令。

```sh
make -C firmware/sd_catalog test
make -C firmware/sd_catalog sanitize
make -C firmware/sd_catalog arm-check
```

`sanitize` 启用 AddressSanitizer 和 UndefinedBehaviorSanitizer。`arm-check` 使用 `arm-none-eabi-gcc` 编译 Cortex-A7 Thumb 目标对象并生成 `.su` 栈用量记录。宿主机测试使用注入的 Mock-FS，按独立字节向量核对载荷 CRC32 和持久化记录。
