# FLASH 无线采集（0.2.0-beta）

## 03-Direct 机内直传实验版

支持初代 DC-S1 / MC892 V2.40 已安装兼容引导的独立测试卡。未经实机验收。先用 01-Offline 验证菜单、单拍、松开快门、短记录与导出。直传包和网页包不能混装，也不能作为机身固件刷入。

### 第一次设置

1. 完全关机后把 03 的 `sd_card` 内容复制到测试卡根目录。从电脑本地打开 03 的 `CHECK.html`，选中这张卡上的运行文件，比对通过后才能生成授权文件。
2. 确认目的地 `https://xn--29s59y3n6a.site/flash`（杨宇轩.site）。卡上符合条件的旧记录也会上传，请先移走不想分享的记录。输入专用只写上传码，阅读数据范围并同意。生成的 `FLASH.UPL` 必须在同一张卡根目录，不能带附加扩展名或序号。使用字母、数字或 `._~+/=-` 组成的上传码，最多 1,024 个字符。
3. 该文件以明文保存授权。不要共享整卡、授权文件或下载目录副本。设备上不应保存管理员或数据读取凭据。请为测试者分配可撤销的专用码，泄露时立即在服务端撤销。切换至其他卡包前请先移除配置。
4. 开启机身蓝牙并关闭飞行模式，检查日期和时间。使用 REMOTE 的“外部 Wi-Fi 设置”填写能上网的路由器或手机热点，沿用原作者的保存方式。键盘上限 23 字节。直传模式不支持引号、反斜杠或控制字符，建议使用独立测试热点。

### 拍摄、上传和停止

在 FLASH 打开“自动闪光采集并存卡”，正常拍照即可，无需手动开始或停止。松开快门后约 5 秒没有新事件，会自动存卡并继续等待下一组。

首次默认关闭。机身按 SET 开关后等“正在保存设置”消失，同卡重启保留选择。开启时会记录所有符合条件的 JPEG 主图事件，无法判断闪光灯是否实际触发。只在测试期间开启，建议使用普通 JPEG。每组最多 512 条事件，超量会标记溢出，写卡期间可能漏记。成功不弹窗，等 FLASH 中 “本次自动存卡”组数增加且写卡灯熄灭再关机。看到“等待存卡”或“存卡中”时请勿关机。关闭采集会尝试保存最后一组，写卡失败会暂停采集并保留内存记录，请关机前关闭自动采集并重试导出。“设置未保存”表示设置未存妥，重启请复核开关。

需要完整控制起止时，请改用手动模式，在 FLASH 开始记录。拍完松开快门，等写卡和回调结束，按“停止并存卡”，也可先停录回看再导出。看到文件名表示本地写入和回读成功。自动停录本身不会写卡。

在 REMOTE 打开“联网并上传闪光记录”。开机默认关闭。外部 Wi-Fi 建立后会扫描已有记录，空闲扫描间隔从 12 秒逐步延长至 48 秒。仅有合格的待传文件时，才先访问无凭据的 HTTPS 健康接口，核对后端服务及版本。每批通过后才带上传码发送。无需手机网页。机身原厂 Wi-Fi 开关和相机自建 AP 不会触发此功能。掉线或热点无外网时请保留原件，检查连接后重试。

- 只从启动卡根目录读取 `FLASH.UPL` 和符合条件的普通 `FLxxxxxx.SFT`。x 是大写十六进制数字。仅接收本版 FLASH 0.2.0 / Core 2.5 的非空记录，116–16,468 B，最多 512 个事件。不扫描 DCIM，直传组件不提供 HTTP 监听、任意文件操作或远程控制。
- SFT 包含时钟和按键事件、JPEG 回调、部分参数、测试标签以及可选的亮度统计和观察数据。不会发送照片、视频、Wi-Fi 密码、整卡或机身备份。上传码仅用于 Bearer 验证。直传不附加人工填写的设备说明。服务端通过[私有导出工具](../collector/AGENT-EXPORT.md)提供原始 SFT、事件 CSV 和清单。
- 同次连接最多 256 个候选名称。超过限制请先备份并移走已确认的文件。每条发送前回读并比对字节、Core SHA-256 和 CRC32。只认后端 v1 的完整 201 或重复 200 回执，要求状态、id、摘要、长度与重复标志相符。OK 为本次收到匹配回执的记录数，SKIP 为跳过的无效记录数。所有原件保留。同次连接按文件名记忆结果，重连会再次提交，后端按内容去重。
- 每次只发一条。断网先等约 10、30 秒，再每 120 秒重查，需保持外部 Wi-Fi 连接。每条最多尝试 3 次 POST，读卡错误最多重试两次，限流等待约 60 秒。上传码被拒、证书检查失败、缺少客户端或回执异常时停止本轮，排查后关闭再打开。关闭开关阻止后续上传，已经发出的请求可能已经入库。删除卡上配置不会删除服务端已接收的数据。

### 运行边界与实机验收

直传使用原作者的 STA、DHCP 与配对加载能力。Linux 侧调用 `/usr/bin/curl`，固定 HTTPS 端点和 [ISRG Root X1](https://letsencrypt.org/certificates/)，使用 [curl 的证书与主机名校验](https://curl.se/docs/sslcerts.html)，不跟随重定向。需要可用的 DNS、系统时间、TLS 1.2 和 `/proc/self/fd`。证书链变化后可能需要更新配套文件。不能直传时请使用独立 02 卡或离线导出。

仓库测试实际运行两侧编译产物，并在模拟系统调用边界接入本机 curl、临时证书及回环 HTTPS 采集器。真实相机上的驱动、时钟、DNS、原厂 curl 和拍摄负载仍待实测。实机首测请仅用一份无敏感信息的短记录，观察机内 OK、服务器回执和下载包内的 SHA-256，随后断线重连确认去重。异常时停用联网，等待写卡结束后完全关机，恢复原卡。

## 02-WiFi 浏览器中继

公开版预填同一项目地址。地址变更时必须重新输入上传码。网页只在用户同意并勾选记录后发送，适合手动挑选或附加灯具信息。手机或电脑需能同时连接相机与公网。网页服务使用未认证的局域网 HTTP，请仅在可信隔离网络使用，不要在卡上存放 `FLASH.UPL`。以下网页说明仅适用于 02。

## 组件与数据流

1. **相机页面**：`s1-flash-release` 对应的 fork [`jasonyong-lab/s1-mod-lutista-plus`](https://github.com/jasonyong-lab/s1-mod-lutista-plus) 的 `firmware/linux/web/flash.html`，构建时 gzip 嵌入 `S1_WEB.ELF`；`GET /flash`（以及 `/flash.html`）返回页面，并带 `X-Frame-Options: DENY`、`frame-ancestors 'none'`、`Referrer-Policy: no-referrer`。REMOTE 首页顶栏有入口。
2. **读取/校验**：只列 `dir===0`、名称 `^FL[0-9A-F]{6}\.SFT$`、目录大小数值 84..16,468 的普通文件；从启动盘（`/api/status.drive` 的 A 或 B）读取。所有相机/采集请求有 AbortController 超时（状态/目录/文件 8s，上传 20s），响应体流式设硬上限（SFT ≤16,468 B，回执/错误 ≤4096 B，目录 JSON ≤1 MiB）；超时/超限可重试且 finally 恢复页面状态。校验 SFT1 magic/version/header_size/row_size/count/精确长度/尾 CRC32 以及 `flags≤0xFF`、`options≤0x0F`。坏文件显示原因且禁止上传。初始列表校验只保留元数据不缓存 bytes；上传前重读并验证将要发送的同一份字节。
3. **凭证/隐私**：服务器地址只接受 HTTPS（仅 `http://127.0.0.1`/`localhost` 用于本机开发）；拒绝用户名/密码、query、fragment、控制字符。上传授权码是项目分发的只写 Bearer，也是必填项，不当作身份/管理员凭据；只存当前标签页 `sessionStorage` 的 `{origin,base,token}` 并绑定采集地址及路径；初始化发现旧版 localStorage token 会删除；修改到另一个 origin 会清空旧码，绝不发给新主机；上传中禁用改设置/清除。请求 `credentials:"omit"`、`redirect:"error"`、`referrerPolicy:"no-referrer"`。元数据是可选白名单字段（schema、匿名代号、灯/引闪器型号、功率、ISO、备注），在 `X-Flash-Meta` 中 UTF-8 JSON→base64url；不建议/不要求真实姓名或序列号。
4. **采集服务器** [`collector/server.py`](../collector/server.py)：独立服务，默认只监听 `127.0.0.1:8787`，必须经 Caddy/nginx 的 HTTPS 反代对外；只有 health 与写 session 接口，无公开读取/列表/删除。启动必须配置至少一个写入 token（环境变量/参数，不写日志）。见 [collector/README.md](../collector/README.md)。

## HTTP 契约

### `GET /api/flash/v1/health`

200 JSON：`{"ok":true,"service":"s1-flash-collector","api":1}`，无敏感内容。

### `POST /api/flash/v1/sessions`

- `Authorization: Bearer <upload-token>` 必填（页面要求上传码非空）；常数时间比较；缺失/错误 401。
- `Content-Type: application/vnd.s1.sft`（或 `application/octet-stream`）；`Content-Length` 唯一且 ≤16,468；拒绝 Transfer-Encoding/chunked。
- Body 为原始 SFT 字节。服务端独立校验底层长度、整数和 CRC，不信任客户端“已校验”。`flags>0xFF`、`options>0x0F` 或任何格式错误 → 4xx，不落盘。
- 可选 `X-Flash-Meta`：base64url（有/无 padding 均可），解码 ≤4096 字节，严格 UTF-8 JSON object，深度≤4，拒绝重复 key/NaN/Infinity；无效 → 400 不落盘；只存首份。
- 新 SHA-256 → `201 {"ok":true,"id":"<sha256>","sha256":"<sha256>","size":N,"duplicate":false,"received_at":"..."}`；同内容重复 → `200`、`duplicate:true`、同 id，不写第二份原始文件，`seen_count` 递增。
- 所有响应含 CORS（`Access-Control-Allow-Origin: *`，无 credentials；allow headers `Content-Type, Authorization, X-Flash-Meta`；OPTIONS 204）。页面只向所配置的采集 origin 发 token。

## 服务端存储与运行安全

- 原始文件 `<data>/files/<sha[:2]>/<sha>.sft`，同文件系统临时文件 + fsync + `os.replace` 后再 SQLite 提交；`uploads` 以 SHA-256 为主键。重复上传从已提交行更新计数；内容修复需先通过本次完整校验。数据目录应为私有，不能放在 Web 根目录；Windows 用专用账号/ACL，POSIX 受限权限。
- 每连接有总 deadline（不是仅空闲超时）、header 大小/行数上限、请求体上限、连接并发上限；HTTPS 反代还要加连接/体大小/总读时限和按真实 IP 的网关限速（应用内限速仅 MVP 层）。
- Windows 绑定端口使用 `SO_EXCLUSIVEADDRUSE`，端口被其他进程占用时启动失败；Linux/POSIX 可保留常规地址复用。日志只有方法/路由/状态码，不含 token、metadata、body、query 或堆栈。
- 反代/证书/备份/轮换/保留期见 [collector/README.md](../collector/README.md)。**仓库没有域名、正式 token 或已部署实例**，不得把示例占位符当生产地址。

## 已验证与未验证

已在本机离线/仿真中验证：

- Core 2.5 与全部插件在 Unicorn 同时加载。27 项 ARM 测试和 2 项旧版兼容对照通过。直传的独立测试涵盖最大 512 条事件、读取范围、变动文件、取消、配置隔离、HTTPS 拒绝和成功回执。
- 页面/构建：`S1_WEB.ELF` 76,196 B（staging 上限 262,144），内嵌 gzip `/flash` 约 23.9 KB；fork 的 14 项回归通过：mock 相机 + mock 采集端无头 Chrome 上传、坏 CRC/截断/超限/坏 Content-Length 拒绝、未同意不发送、401/503 可重试、幂等 duplicate、token 脱敏、超时解除 busy、session-only 且 origin 绑定（A→B 不带旧码）、反 iframe 头等。
- 采集端的 53 项测试覆盖校验、限流、并发、存储、管理导出等。两条合成记录经真实本地 HTTPS 上传并去重，导出的 Agent 包已逐字节检查。
- 从开发机访问已部署的健康检查返回 200，写入路径的 CORS 预检返回 204。正式域名上的授权上传、真机 DNS、Wi-Fi、TLS 和现场浏览器仍需实测。合成记录只用于本地测试。

## 验收清单（真机）

1. 备份整卡。复核版先在独立测试卡验证 Core 2.5 + FLASH（槽 5）的普通单拍、退出和导出。再测试同次构建的 `REMOTE.S1P`（槽 3）和 `S1_WEB.ELF`，用对应包的 `CHECK.html` 核对全部卡文件。不要混用旧进程或不同构建。原六插件包中的 BACKUP 会在启动时尝试导出机身校准数据，精简复核包不含该插件。
2. 打开 REMOTE Wi-Fi（先开原厂蓝牙，关飞行模式），浏览器打开首页→点 FLASH→显示版本/无外链；验证列表只含根目录 `FLxxx.SFT`。
3. 分别测试空列表、有效合成记录、坏 CRC 文件、17KB 伪造文件：只允许有效项，不自动 POST；未勾同意按钮不可点。
4. 用测试 token 和 HTTPS 测试域名上传：检查预检 204、POST 201、回执 id/SHA 与服务器文件一致；重传 200 duplicate；401/断网/超时后页面恢复可重试且不锁死；不删除卡文件。
5. 验证断网、AP 无上联、改服务器 origin 或路径后旧 token 不带出；查看 token 不出现于 URL/日志；关标签后 sessionStorage 清除。
6. 记录真实相机固件、Core/插件版本、浏览器、链路（AP/STA）、HTTP 状态与数据 SHA，回报 Issue #1。
