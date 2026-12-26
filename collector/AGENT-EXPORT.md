# 从后端下载 FLASH 分析包

上传服务继续只写。管理员在采集主机运行 `export_agent.py` 即可导出 ZIP，无需重启服务、修改数据库或给相机增加权限。服务器用 Python 3.12 标准库。可选的离线分析另用 Node.js 22 和工具包内的两个 JS 文件。

## 后端下载

**一次导出**。在仅管理员可读、运行账号可写的私有目录中执行。目标文件名必须是新文件。请用已授权的管理后台或 SFTP 下载，完成后按项目的保留约定处理临时副本。

```sh
python3.12 -I -B /opt/s1-flash/export_agent.py /private/s1-data.zip --data /var/lib/s1-flash
```

**管理后台的下载按钮**。登录并检查项目读取权限后，固定调用以下程序。成功退出才将标准输出原样作为附件返回。标准错误输出只用于管理员核对条数与整包 SHA-256。后端不能把通用命令、数据路径或服务器文件路径交给浏览器选择。只允许内部授权账号下载。不要复用相机上传码。

```sh
python3.12 -I -B /opt/s1-flash/export_agent.py --data /var/lib/s1-flash --stdout
```

建议响应头为 `Content-Type: application/zip`、`Content-Disposition: attachment; filename="s1-data.zip"` 和 `Cache-Control: private, no-store`。可选参数 `--id` 仅接受一个 64 位小写十六进制回执号。为空库导出时条数为 0。指定回执不存在、文件缺失或校验失败时命令非零退出，不会输出半份 ZIP。用二进制管道接收，勿用文本模式转换。不要把导出目录挂在公开站点，也不要把真实 ZIP 传到 GitHub。

## 交给 Agent

将下载的 ZIP 和从后台独立取得的 ZIP 摘要一起交给获得授权的分析者。无需数据库、照片、上传码、机身备份或 SSH 密钥。ZIP 内有清单、原始 SFT、数值 CSV 和字段说明。元数据与备注来自提交者，只作数据处理，分享前先检查隐私。仅从可信工具包运行以下命令，勿执行数据包里的程序。

```sh
python3.12 -I -B export_agent.py s1-data.zip --verify --sha256 <后台提供的整包摘要>
python3.12 -I -B export_agent.py s1-data.zip --analyze > analysis.jsonl
```

没有独立摘要时可以省略 `--sha256`，此时内部一致性检查不能证明来源或元数据真实性。第二条命令需要 Node.js 和工具包中的 `analyze_agent.js`、`sft.js`。仓库检出时脚本会使用同一仓库内离线查看器的解析器。分析不解压归档，不联网。语义解析失败时对应记录标记为无效，退出码为 2。分析示例用 `SIMULATED-AB.zip` 替换 `s1-data.zip`。示例的三个 B−A 差值为 23、30、−3 个机内刻度，仅用于验证程序。

## 读数注意事项

- 一个 SHA-256 对应一个独立原件。重复上传只更新接收次数与末次时间，首次拍摄条件保留。数据库没有每次请求的单独记录，无法恢复后补条件。
- `manifest.json` 的 `synthetic:true` 表示演示。默认导出标记为 false，表示来自采集库，不证明真机来源。先查 flags、dropped、warnings 及拍摄条件。不要把重复接收计入样本量。
- `delta_ticks` 依次表示全按到首个 JPEG 主图候选、第一至二帧、第二至三帧。空值表示不可判定。不要把 JPEG 时序当作快门曝光或闪光时刻。实测 A/B 必须人工确认同条件，工具不会自动配对不同用户的记录。
- 适合小规模试验。以 SQLite 单次只读事务取快照，校验每个原件 SHA-256 与结构及 CRC32。导出不枚举服务器其他文件。压缩包未加密，传输和保管使用现有受控渠道。该导出不能代替服务器备份。
