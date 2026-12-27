# S1 FLASH Collector（MVP）

面向 LUMIX S1 FLASH `.SFT` 导出的最小写入型采集端。它是**单个 Python 3.12 文件**，只用标准库，无第三方包；提供健康检查、写入型 Bearer token、SFT1/CRC 校验、可选元数据校验、SHA-256 去重、SQLite 元数据、内容寻址原始文件和两层滑动窗口限速，并限制慢速连接的总生存期、header 预算和全局/每 IP 并发连接数。没有读取/管理/下载接口，管理只能由有数据目录权限的运维在本机完成。

## 管理员取数

[下载分析包与 Agent 交接](AGENT-EXPORT.md) 提供本机只读导出、单回执导出和已授权后台的 ZIP 下载流。服务端仅需 `export_agent.py`，不改现有 HTTP 路由。下载工具和演示包见 [review6 测试版](https://github.com/jasonyong-lab/lumix-s1-flash/releases/tag/v0.2.0-beta.6)。

网页与相机直传共用原写入接口。直传只提交经验证的 SFT 原件和 Bearer 认证，不附加 `X-Flash-Meta`。请按内容摘要而非请求次数统计独立记录。下载和读取权限只授予后台管理员。[相机配置和验收](../docs/flash-wifi-upload.md)

## 1. 启动

从仓库根目录运行（`--data` 不能指向 Web 根目录或公开共享目录）：

```powershell
# 推荐：令牌只放进程环境变量，不放命令行。请用密码管理器或 secrets.token_urlsafe(32) 生成。
$env:FLASH_COLLECT_TOKEN = "<替换为随机写入令牌>"
python collector/server.py --host 127.0.0.1 --port 8787 --data collector/data
```

等价的显式参数形式如下；命令行参数可能出现在进程列表/Shell 历史里，生产环境优先用上面的环境变量：

```text
python collector/server.py --host 127.0.0.1 --port 8787 --data <dir> --token <ingest-token>
```

* `--token` 省略时读取 `FLASH_COLLECT_TOKEN`；显式传入 `--token` 时以它为准（包括显式空值，空值会启动失败）。二者都未配置、值为空或格式非法时，进程在创建数据目录前退出，stderr 只说明配置问题并返回非零码，不回显令牌。服务不会启用默认令牌。
* 多个令牌用英文逗号分隔：`--token NEW_TOKEN,OLD_TOKEN`，或环境变量 `FLASH_COLLECT_TOKEN=NEW_TOKEN,OLD_TOKEN`。周围空白会去掉；每个令牌须为 1–1024 个可见 ASCII 字符，不含空白/逗号。建议至少 32 字节随机值。重复项会合并。
* 令牌只保存在内存中；增删/轮换后要重启。鉴权使用 `hmac.compare_digest`，所有响应和访问日志均不含令牌。进程正常输出只有 stderr 的启动行和最小访问日志。
* 默认绑定 `127.0.0.1:8787`。`--port 0` 可让系统选空闲端口（启动行会给出真实端口）。

| 选项 | 默认 | 说明 |
|---|---:|---|
| `--host` | `127.0.0.1` | 监听地址；对外服务请保持回环并放在 TLS 反向代理后 |
| `--port` | `8787` | TCP 端口 |
| `--data` | 必填 | 私有数据目录；保存 SQLite 与原始 `.sft` |
| `--token` | 环境变量 | `TOKEN[,TOKEN...]`，见上 |
| `--rate-limit N` | `120` | 每个来源 IP 对 `POST /sessions` 的尝试上限 / 滑动 60 秒 |
| `--global-rate-limit N` | `120` | 全进程所有 IP 的 `POST /sessions` 尝试上限 / 滑动 60 秒 |
| `--timeout SECONDS` | `15` | **从 accept 起每个连接的绝对总 deadline**，不是逐次空闲超时；覆盖请求行、全部 header 与 body 的接收 |
| `--max-connections N` | `32` | 同时处理的连接总数上限（每连接一个 daemon worker）；超出立即 `503`+`Retry-After: 1` |
| `--max-connections-per-ip N` | `32` | 同一来源 IP 的同时活动连接上限；超出同样 `503`，不创建 worker |
| `--max-header-lines N` | `64` | 请求行之后的 header 字段行数上限（不含结束空行；标准库每行 65536 字节上限仍在） |
| `--max-header-bytes N` | `16384` | 请求行 + 所有 header 字段行 + 结束空行的总接收字节上限 |

需要较长的启动测试或本地批处理时，可显式提高相应限额。默认两个 120 是保守的 MVP 配额；并发连接计数和限速计数都只在进程内存，重启/多实例不共享。`max-connections-per-ip` 可以和 `max-connections` 相同，也可设更小隔离单 IP；反代部署时来源是代理地址，应在网关按真实客户端限制连接。

## 2. HTTP 契约

所有响应（含 4xx/5xx）都有：

```http
Access-Control-Allow-Origin: *
Access-Control-Allow-Methods: POST, OPTIONS, GET
Access-Control-Allow-Headers: Content-Type, Authorization, X-Flash-Meta
Access-Control-Max-Age: 600
Content-Length: <n>
Connection: close
```

不发送 `Access-Control-Allow-Credentials`，服务不使用 cookie。JSON 错误统一为：

```json
{"ok":false,"error":"machine_code","message":"静态的、不反射输入的说明"}
```

### 端点

**`GET /api/flash/v1/health`** — 无需令牌，不访问数据库/磁盘，响应恰为：

```json
{"ok":true,"service":"s1-flash-collector","api":1}
```

**`OPTIONS /api/flash/v1/sessions`** — 无 body、`204`、`Content-Length: 0`，带上述 CORS 头。无需令牌，不消耗上传限额。

**`POST /api/flash/v1/sessions`** — 请求 body 为原始 `.SFT` 字节，不是 multipart。

| 请求要求 | 说明 |
|---|---|
| `Authorization: Bearer <token>` | 必须是一个已配置令牌；缺失/错误/重复头均 `401`，带 `WWW-Authenticate: Bearer` |
| `Content-Type` | `application/vnd.s1.sft` 或 `application/octet-stream`；忽略大小写并允许 `;` 参数；缺失/其它为 `415` |
| `Content-Length` | 必须恰好一个非负十进制整数；缺失/负数/非数字/多值为 `400`；大于 `16468` 为 `413`，不读 body |
| `Transfer-Encoding` | 任何值都拒绝（含 chunked），`400`；必须使用有上限的 `Content-Length` |
| `X-Flash-Meta` | 可选，最多一个；见 §2.2；无效为 `400` |
| body | 必须有完整 `Content-Length` 字节；早断为 `400`，读超时为 `408`，上限 `16468` |

处理顺序：限速 → Bearer → Content-Type / 传输编码 / Content-Length → 按声明长度读取（最多 16,468 字节，循环至读完或 EOF/超时）→ 解码元数据 → 校验 SFT1 → 存储。任何失败都不会进入存储路径，非法输入不会落盘。`Connection: close`，不读超过声明长度的字节，不支持管道化复用。

成功响应键固定为 `ok,id,sha256,size,duplicate,received_at`，`id == sha256`（小写十六进制）。`received_at` 是首次接收的 UTC ISO-8601 时间（`...Z`）；重复响应仍返回这一次的 `received_at`。

```json
{"ok":true,"id":"<sha256>","sha256":"<sha256>","size":16468,"duplicate":false,"received_at":"2026-12-26T12:34:56.123456Z"}
```

* 首次见到该 SHA-256：`201`，`duplicate:false`。
* 再次收到相同 SHA-256：`200`，`duplicate:true`，同一 `id`/`sha256`/`size`/`received_at`；不写第二份原始文件。
* 其它状态：未知路径 `404`（即使带 query 也不匹配）；已知路径错误方法 `405` + `Allow`；BaseHTTPRequestHandler 不支持的动词 `501`（仍是 JSON+CORS）；请求 header 超行数/总字节或不可解析为 `431`（解析前过大的请求行也会返回带 CORS 的 JSON `431`）；活动连接超限为 `503 {"ok":false,"error":"connection_limit",...}` + `Retry-After: 1`；速率超限 `429` + `Retry-After: <整数秒>`；未预期异常只返回静态 `500 {"ok":false,"error":"internal_error",...}`，不打印堆栈、异常文本、令牌或路径。所有错误尽量写完并 flush；过载拒绝在 accept 线程用非阻塞小响应直接 `503`，不占 worker。

### 2.1 SFT1 校验

依据 [`plugins/flash_s1p/flash.h`](../plugins/flash_s1p/flash.h) 和 [`export.c`](../plugins/flash_s1p/export.c)：所有整数为小端，格式为 80 字节头（`<20I`）+ `count` 个 32 字节事件（每个 `<8I`）+ 4 字节 CRC。Python 端按固定偏移拆包，**不使用任何上传文件名或路径输入**。

* 长度 `84..16468`；`magic == 0x31544653`（字节 `SFT1`）、`version == 1`、`header_size == 80`、`row_size == 32`。
* `count <= 512`，且 `len(body) == 84 + 32 * count`（`count == 0` 且长度/CRC 正确时按契约接受）。
* 尾 4 字节解为小端 u32，必须等于 `zlib.crc32(body[:-4]) & 0xffffffff`。
* `flags` 仅低 8 位有定义（`0..255`）；`options` 仅低 4 位有定义（`0..15`）；更大的数值拒绝，不忽略未知高位。其余统计/保留字段不做超出格式契约的语义猜测。
* magic/version/header_size/row_size/count/长度/CRC/flags/options 任一失败：`422 {"ok":false,"error":"invalid_sft",...}`。

### 2.2 可选 `X-Flash-Meta`

* 请求头值是 URL-safe Base64（字符集 `A-Z a-z 0-9 _ -`），可带可不带 `=` padding；必须规范编码，不得含空白或标准 Base64 的 `+` `/`。
* 解码后 `1..4096` 字节（缺省头表示没有元数据，存储为 SQL `NULL`；空头/空串无效），必须是严格 UTF-8 的 JSON，顶层必须是 object。
* 仅接受标准 JSON 值：object、array、string、有限 number、boolean、null；拒绝 `NaN`/`Infinity`、重复键、孤立 UTF-16 代理项和非法 JSON。容器嵌套最多 4 层（顶层 object 算第 1 层）。
* 非信任输入：只解码/解析/校验，从不 `eval`、执行或渲染。入库前规范化为紧凑、key 排序、非 ASCII 原样保留的 JSON 文本。第一份元数据保存在 `uploads.meta_json`；相同 SHA 的后续请求不新增行、不覆盖已有元数据（即使第一次是 `NULL`）；只更新 `last_seen` 和 `seen_count`。
* 元数据解码失败、重复头等均为 `400 invalid_metadata`，不落盘。不要放邮箱、设备序列号、令牌等秘密；`X-Flash-Meta` 不进日志。

### 2.3 CORS 与浏览器

允许 `http://127.0.0.1:<另一个端口>` 的页面向本机采集端发起带 `Authorization`、`X-Flash-Meta`、`Content-Type` 的跨源 POST：Chrome 会先发 `OPTIONS`（不带 Authorization），本服务对 `/sessions` 的预检返回 `204` 且列出全部三个请求头；实际请求要求 `Access-Control-Allow-Origin: *`。因为不带 cookie，浏览器必须使用无凭据模式（例如 `fetch(..., {credentials: "omit"})`，跨源默认的 `same-origin` 也不会发凭据）。**不要**改成 `credentials: "include"`：通配符 Origin 与凭据不兼容，本服务也不发 `Allow-Credentials`。

本实现已由 `test_options_preflight...` 验证协议头，并用本机 headless Google Chrome 159 从另一个 `127.0.0.1` 端口实际 fetch（Authorization + X-Flash-Meta + 原始字节）验证预检和 `201`。生产页面仍应经 HTTPS 提供；不要把只读/管理权限或长期秘密塞进前端，浏览器端可见的只能是专用写令牌。

## 3. 存储与一致性

```text
<data>/
  collector.sqlite3              # SQLite（WAL 模式；运行时有 -wal/-shm）
  files/<sha 前 2 位>/<sha256>.sft  # 唯一原始文件，字节原样，不执行、不放 Web 根
```

```sql
CREATE TABLE uploads (
  sha256 TEXT PRIMARY KEY,
  size INTEGER NOT NULL CHECK (size >= 84 AND size <= 16468),
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  seen_count INTEGER NOT NULL DEFAULT 1 CHECK (seen_count >= 1),
  meta_json TEXT
) STRICT;
```

`PRAGMA user_version = 1`。没有原始文件名列，也没有存储上传路径/IP/令牌。限速计数仅在内存。

写入顺序和并发：

1. 同一进程内用互斥锁串行化提交；每个请求用自己的 SQLite 连接执行 `BEGIN IMMEDIATE`（WAL、`synchronous=FULL`、`busy_timeout=30000`）。数据库写事务也串行化跨进程写入。
2. 事务内按 SHA 查询。新 SHA：在同分片的同文件系统目录用 `tempfile.mkstemp` 写临时文件（默认 0600）→ `flush` + `fsync` → `os.chmod(0600)` → `os.replace` 到最终路径 → 目录 fsync（POSIX）→ `INSERT` → `COMMIT`。**文件先持久化，数据库后提交**；普通写/校验失败清理临时文件并回滚，无数据库行。
3. 重复 SHA：此时才看见已提交行；校验现有文件内容是否仍匹配 SHA（缺失/被外部损坏则用本次已验证内容重新原子修复），然后 `UPDATE uploads SET last_seen=MAX(last_seen,?), seen_count=seen_count+1` 并提交。并发相同 SHA 的请求由同一事务序列化，恰有一个得到 `201`，其余得到 `200 duplicate:true`；不会出现重复行、重复文件或未处理异常。
   `now` 只在持有写锁并进入 `BEGIN IMMEDIATE` 后采样；首次插入时 `first_seen=last_seen=now`，重复时 `last_seen` 永不倒退（墙钟回拨也保持 `last_seen >= first_seen`）。
4. 提交点是 SQLite `COMMIT`。若进程在文件改名后、提交前被强杀，可能留下一个**未被数据库引用**的同内容文件（不是可见上传，不会被计数或读取）；下一次同内容上传会原子覆盖并正常提交。若运维在服务外删坏原始文件，下一次同 SHA 上传会修复它。建议同一数据目录只跑一个服务实例。

权限：POSIX 上新建/使用的数据目录、`files/` 和分片目录尝试 `0700`，原始 `.sft` 和 SQLite 文件尝试 `0600`；主程序设置 `umask 077`。Windows 的 `chmod` 不能表达 POSIX ACL，必须用专用低权限服务账号 + `icacls`/服务管理器限制整个数据目录（仅服务账号和管理员可读写），不能依赖 `0700/0600` 字样。无论哪个平台，都不要把 `<data>` 放到静态 Web 目录、同步盘公开链接或世界可写临时目录。

## 4. 反向代理、TLS 与防滥用

**本服务自己只提供 HTTP，不终止 TLS。默认只监听回环。不要把 `--host 0.0.0.0` 的明文端口直接暴露公网或交给普通浏览器远程访问。** 部署时：

1. 采集服务保持 `127.0.0.1:8787`，与 Caddy/nginx 同机（或只让代理所在主机经防火墙访问该端口）。
2. 反代用真实可签发证书的域名终止 HTTPS（自动续证/浏览器受信证书），只路由 `/api/flash/v1/health` 与 `/api/flash/v1/sessions`；其它路径可在外层再拒。HTTP 跳 HTTPS。
3. 代理必须原样转发 `Authorization`、`Content-Type`、`Content-Length`、`X-Flash-Meta`、`Origin` 和请求方法；不要再叠加重复 CORS 头。开启 TLS 后不要缓存 API 响应，也不要让代理自身返回不带 CORS 的 HTML 错误页给浏览器。
4. [Caddyfile.example](Caddyfile.example) 是只做 TLS+回环反代的最小示例，域名为保留的占位符，通过 `FLASH_COLLECT_DOMAIN` 提供真实域名。Caddy 核心不自带通用限流时，应在前面/插件层加限流；也可用 nginx 的 `limit_req_zone`/`limit_req`。**网关再加一层按真实客户端 IP 的限流、连接数/并发上限、请求体上限（建议约 17 KB，或至少 16468 字节加余量）和超时。** 仅靠应用内限速不足以抗 DDoS。
5. 应用内默认每源 IP 120 次/分钟 + 全局 120 次/分钟，滑动窗口、线程安全、超限 `429` 带 `Retry-After`，拒绝的尝试不消耗配额；只统计 `/sessions` 的 `POST`（包括坏令牌/坏类型/超大等尝试，认证校验之前计数，防 token 猜测），`GET health` 与 `OPTIONS` 不计。计数重启清空，不持久、不跨实例共享。按 `client_address[0]` 统计，**不信任可伪造的 `X-Forwarded-For`**；放在反代后所有客户端通常表现为代理地址，所以要在网关做真实客户端限流。
6. `--timeout` 默认 15 秒是**从 accept 时间起算的固定总 deadline**。实现不用标准库 `BufferedReader.readline` 的逐次 socket 超时（逐字节慢速发送会不断刷新空闲计时），而是在每个实际 `socket.recv` 前重新按 `deadline - monotonic()` 设置剩余超时，请求行、header 和 body 共享同一预算；先到 deadline 的连接立即关闭释放 worker。header 行数/总字节预算在到达时检查，超限返回 `431` 或立即关闭；不等待慢速行结束。接收 body 时超时通常写回 `408 request_timeout`（best effort；对端已断则直接关闭），绝不校验/提交不完整 body。
7. 并发连接默认全局 32、每源 IP 32；边界是 accept 后、worker 启动前，释放发生在 socket 关闭后（异常路径在 `finally` 中释放）。达到上限时在 accept 线程直接发小 JSON `503` 并关闭，**不创建新线程**；正常请求完成、超时、断连都会回收名额。header/body 大小上限、deadline 与连接名额都是在网关限流之外的保护层，仍不能替代网关的并发/连接速率/DDoS 防护。
8. 端口独占：Windows 上 `allow_reuse_address=False`，并在 `bind()` 前设置 `SO_EXCLUSIVEADDRUSE`。因此端口已被别的监听/预绑定 socket（即使它使用 `SO_REUSEADDR`）占用时启动抛 `OSError`；本服务监听后，本机其它 socket 不能靠 `SO_REUSEADDR` 再绑同一端口截获 Bearer/上传。POSIX 保留 `SO_REUSEADDR` 以方便重启；不在 Windows 使用宽松复用。

## 5. 令牌、数据用途、保留与备份

**令牌特性**：仅是写令牌，只能 `POST /sessions`；没有列出/下载/删除 API。但它不是用户身份系统，凡拿到 token 的页面/人都可上传；浏览器端 token 对用户可见。只分发低权限写 token，绝不复用管理员、SSH、数据库、邮件等凭据；泄漏时按写滥用处理。

**轮换/撤销**：

1. 用密码管理器/`secrets.token_urlsafe(32)` 生成新随机值。
2. 把设置改为 `新token,旧token`，重启服务（环境变量推荐；不要写进仓库/截图/日志）。
3. 更新采集页配置，确认新 token 可用后，从配置移除旧 token，再次重启。旧 token 立即失效；内存 token 无热加载。轮换期间不要删除/重建 `<data>`。

**数据用途与保留**：FLASH 原始记录是相机曝光/时序测量数据，元数据可能是用户自由填写（可能含个人信息，尽管请求中要求不放序列号/邮箱）。仅用于获授权的项目分析；访问权限限制到运维/研究负责人，传输只走 TLS，备份同等保护。保留期限由项目负责人/告知同意的范围决定（例如固定到期日或“研究结束后 X 个月”，不要无限期默认保留）；本 MVP **不会自动过期/清理**。到期时停写或停服，先备份如需归档，再删除对应行的原始文件与 SQLite 记录（必要时 `VACUUM`/重建库）；恢复服务前确认没有指向已删文件的数据库行。处理删除/主体请求时同时检查 `meta_json`。

**备份/恢复**：

* 最简单可靠：停服务 → 复制整个 `<data>`（包括 `collector.sqlite3`、仍存在的 `-wal`/`-shm` 和整个 `files/`）→ 恢复时保留目录权限。不要把 SQLite 和 WAL 分开只备份主文件，运行中直接拷 `.sqlite3` 可能丢已提交 WAL 页。
* 在线备份：用 Python `sqlite3.Connection.backup` 把数据库备份到新文件，然后把 `<data>/files` 一并复制到备份（在数据库备份之后开始复制文件更稳妥：提交行前文件必已存在，多余无引用文件无害）。备份后运行 `PRAGMA integrity_check;`，并抽查原始文件 SHA-256；脚本/只读备份账号也须有权限，备份仍是敏感数据。
* 恢复前停服务；把备份的数据库与完整的 `files/` 放回私有目录并核对权限，启动后查 health 与数据库。定期做恢复演练。

## 6. curl 示例（占位变量，不含真实令牌）

以下为 Bash 风格；PowerShell 的 `curl` 别名可能不是真 curl，可用 `curl.exe`。先在当前 shell 设置 `BASE` 与 `FLASH_COLLECT_TOKEN`（令牌来自密码管理器/环境变量，不要把真值写进脚本或聊天）。

```bash
BASE=http://127.0.0.1:8787
curl -sS "$BASE/api/flash/v1/health"

# 模拟浏览器的跨源预检（应 204，无 body）
curl -i -X OPTIONS "$BASE/api/flash/v1/sessions" \
  -H "Origin: http://127.0.0.1:3000" \
  -H "Access-Control-Request-Method: POST" \
  -H "Access-Control-Request-Headers: authorization,content-type,x-flash-meta"

# 原始 SFT 字节；此文件来自 FLASH“导出到卡”，不要把请求做成 multipart/form-data。
curl -i -X POST "$BASE/api/flash/v1/sessions" \
  -H "Authorization: Bearer $FLASH_COLLECT_TOKEN" \
  -H "Content-Type: application/vnd.s1.sft" \
  --data-binary @FL000001.SFT
```

带可选元数据时，把它编码成 URL-safe Base64（去掉 padding）再放请求头：

```bash
META="$(printf '%s' '{"light":"example","power_w":200,"note":"test"}' | base64 | tr '+/' '-_' | tr -d '=\n')"
curl -i -X POST "$BASE/api/flash/v1/sessions" \
  -H "Authorization: Bearer $FLASH_COLLECT_TOKEN" \
  -H "Content-Type: application/vnd.s1.sft" \
  -H "X-Flash-Meta: $META" \
  --data-binary @FL000001.SFT
```

命令回显里只有回执，不会由服务打印 token；Shell 的 `set -x`/代理日志若配置不当仍可能记录请求头，生产排障要脱敏。经反代部署时把 `BASE` 换成 HTTPS 域名，本地直连示例仅用于回环调试。

## 7. 查看数据库、测试与限制

查看（默认数据库 `<data>/collector.sqlite3`；运行中读 WAL 没问题）：

```bash
sqlite3 collector/data/collector.sqlite3 \
  "SELECT sha256,size,first_seen,last_seen,seen_count,meta_json FROM uploads ORDER BY first_seen DESC LIMIT 20;"
sqlite3 collector/data/collector.sqlite3 "SELECT COUNT(*) AS files,COALESCE(SUM(seen_count),0) AS receipts FROM uploads;"
sqlite3 collector/data/collector.sqlite3 "PRAGMA integrity_check;"
```

没有 `sqlite3` CLI 时用标准库：

```bash
python -c "import sqlite3; c=sqlite3.connect(r'collector/data/collector.sqlite3'); print(c.execute('SELECT sha256,size,first_seen,last_seen,seen_count,meta_json FROM uploads ORDER BY first_seen DESC LIMIT 20').fetchall()); c.close()"
```

原始文件核对：`sha256sum <data>/files/<前两位>/<sha>.sft`（Windows：`certutil -hashfile ... SHA256`）应等于 `<sha>`，字节应与相机导出一致。数据库 `meta_json` 是 JSON 文本或 `NULL`，可用 `json.loads` 查看，不要执行其中的内容。

测试（仅标准库 `unittest`，每个用例使用临时目录，服务绑定 `127.0.0.1:0`）：

```powershell
python collector/test_collector.py -v
# 等价发现方式：
python -m unittest discover -s collector -p "test_*.py" -v
```

本次交付实际运行 **53 个测试通过**（含 6 项私有导出测试）（Python 3.12.10）；覆盖 health、预检 CORS、缺失/错误/重复 token、201/重复 200、原始字节/权限/SQLite、全部 SFT 坏格式、长度/传输编码/类型、元数据合法边界与非法矩阵、解析层坏请求、404/405/501/500、每 IP 与全局 429、并发同 SHA 与并发不同 SHA、真实子进程下 stderr/响应不泄密。安全回归还覆盖：Windows 预占端口启动失败与监听后不可被 `SO_REUSEADDR` 劫持；请求行/头/body 逐字节 trickle 的绝对总时长受限、慢速连接不超出全局/每 IP worker 名额且超限快速 `503`；header 行数/总字节超限 `431`；并发/墙钟回拨下 `last_seen >= first_seen`（含锁门确定性探针）。

**已知边界**：单机单库 MVP，不支持多节点共享数据目录/对象存储、读取后台、用户级配额、自动保留清理或持久化限速；限速和连接名额是每进程内存状态。SQLite 文件损坏/磁盘满等基础设施故障应由监控告警和备份恢复流程处理。没有内置 TLS、WAF 或 DDoS 防护，必须按 §4 部署。
