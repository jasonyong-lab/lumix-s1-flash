# FLASH 无线采集（0.2.0-beta）

## review2 复核

用户选择的记录、发送前重读的内容与回执摘要必须相同。上传按钮只在用户同意后生效。服务器仍使用原写入 API，取数由管理员使用[私有导出工具](../collector/AGENT-EXPORT.md)。通用包默认地址为空，带预设地址的私有构建在每次打开页面时优先使用构建时地址。旧会话未绑定完整路径的授权码需要重新输入。

## 目标与边界

用户把 `.SFT` 写到启动卡根目录后，不必拔卡：相机运行 Lutista+ 的 `REMOTE`/`S1_WEB.ELF`，手机或电脑浏览器打开 `http://<相机IP>:8080/flash`，页面同源读取 SFT、本地校验，由用户勾选同意并点击上传，浏览器以 HTTPS 发到项目采集端。**不会自动上传，不会删除/修改相机文件，不读取照片，不把写令牌放在 URL。**

首版选择浏览器中继，原因：

- 上游 `S1_WEB` 已有同源 `/api/status`、`/api/ls`、`/api/file`，不需要改 Core、REMOTE RPC 或 `S1_DK.BIN`；
- TLS/证书校验和重试由手机/电脑浏览器负责，不依赖相机 rootfs 的旧 curl/CA 链；相机 AP 没有互联网上联，所以只承诺浏览器中继，不承诺相机直连公网。
- 服务端只有一个仅追加/去重的采集 API，不把管理员/读取凭据放入相机页面。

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

- FLASH：真实 Core2.5 + 五个上游插件 + FLASH 六插件 Unicorn 加载 `(6,0)`、19 项 ARM 回归全过；同一二进制在真实 2.4/2.5 旧/新源码对照通过；Node/Chrome 查看器全过。
- 页面/构建：`S1_WEB.ELF` 76,260 B（staging 上限 262,144），内嵌 gzip `/flash` 约 22.8 KB；fork 的 14 项回归通过：mock 相机 + mock 采集端无头 Chrome 上传、坏 CRC/截断/超限/坏 Content-Length 拒绝、未同意不发送、401/503 可重试、幂等 duplicate、token 脱敏、超时解除 busy、session-only 且 origin 绑定（A→B 不带旧码）、反 iframe 头等。
- 采集端：47 项 stdlib HTTP 测试通过（限速/并发/坏输入/元数据/Windows 独占绑定/绝对请求 deadline/连接上限/时间戳单调性），独立红队问题已修复；并做过最终加固后的真实 `collector/server.py` 进程 + 真实 `flash.html` 无头 Chrome 跨源上传两份 340 B `.SFT`，DB 两行、文件 SHA 一致、日志无 token（本机 HTTP，非 TLS）。
- 未验证：真实相机、真实 Wi-Fi AP/STA 路由/手机浏览器、生产 HTTPS/证书/反代、真机 CORS 预检、真实域名持久化与大规模滥用压力。真机首次只验证导出、打开页面、显示校验；确认无误才上传合成/测试数据。

## 验收清单（真机）

1. 备份整卡。复核版先在独立测试卡验证 Core 2.5 + FLASH（槽 5）的普通单拍、退出和导出。再测试同次构建的 `REMOTE.S1P`（槽 3）和 `S1_WEB.ELF`，用对应包的 `CHECK.html` 核对全部卡文件。不要混用旧进程或不同构建。原六插件包中的 BACKUP 会在启动时尝试导出机身校准数据，精简复核包不含该插件。
2. 打开 REMOTE Wi-Fi（先开原厂蓝牙，关飞行模式），浏览器打开首页→点 FLASH→显示版本/无外链；验证列表只含根目录 `FLxxx.SFT`。
3. 分别测试空列表、有效合成记录、坏 CRC 文件、17KB 伪造文件：只允许有效项，不自动 POST；未勾同意按钮不可点。
4. 用测试 token 和 HTTPS 测试域名上传：检查预检 204、POST 201、回执 id/SHA 与服务器文件一致；重传 200 duplicate；401/断网/超时后页面恢复可重试且不锁死；不删除卡文件。
5. 验证断网、AP 无上联、改服务器 origin 或路径后旧 token 不带出；查看 token 不出现于 URL/日志；关标签后 sessionStorage 清除。
6. 记录真实相机固件、Core/插件版本、浏览器、链路（AP/STA）、HTTP 状态与数据 SHA，回报 Issue #1。
