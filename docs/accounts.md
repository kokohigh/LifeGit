# 多用户账号系统

2026-12-23。独立分支 `geng/feat-multi-user-account` 的应用版本 `4aa46ec` 已部署 Kagoya；线上操作见 [发布记录](kagoya.md#多用户生产发布2026-12-23)。原单用户工具和已有库保持兼容，旧云端库没有自动迁移。

## 启动与使用

```sh
uv sync
uv run lifegit-accounts --data-dir /tmp/lifegit-accounts-demo --port 8765
```

打开 `http://127.0.0.1:8765`，以邮箱和至少 12 字符的账号密码注册。登录后，另外设置至少 12 字符的数据库口令，创建个人加密库。以后先登录账号，再输入数据库口令解锁。账号密码不能用于解密数据库。请分别保管两个凭据。

页面包含退出账号、锁库、管理会话、连接 AI。会话列表可撤销自己其他设备或当前设备的登录。退出撤销当前账号会话，并保守地锁定该账号所有浏览器的库、清除活动 AI 访问和待确认请求；其他浏览器仍可保留账号登录，但需要重新解锁。不会影响其他账号。

多用户服务没有 `--db` 参数，不读取 `~/.lifegit/test.db`、已有单用户云端库或旧钥匙串项。注册只创建账号元数据；即使首个账号注册，也没有任何自动导入。原 `lifegit --db ...`、`lifegit-web --db ...` 是受信任机器所有者的单用户工具，保留用于旧数据和回退，不应作为多租户公共入口。

接入反代时传 `--origin https://memory.example`；服务仍只监听 loopback，公开 origin 必须是 HTTPS。该模式使用 `__Host-`、`Secure` cookie。纯 HTTP 模式只用于本机测试，cookie 为端口隔离且没有 Secure。生产配置见 `deploy/lifegit-accounts.service` 与 `deploy/nginx-accounts.conf`；原单用户配置继续保留作参考和回退。

## 身份、解锁和隔离

- `accounts.sqlite` 存储规范化邮箱、Argon2id 编码密码哈希、随机会话令牌的 SHA-256 摘要、独立 CSRF token、会话期限和登录限速。不会保存明文账号密码。
- 用户 ID 为服务端生成的 128 位随机值。每账号 `<data-dir>/<user-id>/vault.db` 是单独的 SQLCipher 数据库，用独立数据库口令创建。SQLCipher 负责随机盐和密钥派生；不实现自制密码算法。
- 所有业务路由在账号会话验证后选择固定的 Tenant，再复用既有 Store 和 Bridge。客户端没有选择路径或冒充账号的参数。主题、内容、版本历史、审批、争议、AI grant、MCP 配对、挑战和客户端状态全部落在对应 Tenant 或其库中。
- 每个浏览器会话还须证明数据库口令，其他浏览器已解锁不会自动授予新会话访问。进程重启后登录元数据可保留，但解锁状态与活动 AI 授权清空。库闲置 15 分钟自动锁定。
- 会话令牌随机 256 位，登录和注册成功时轮换令牌及 CSRF token，绝对期限 12 小时、闲置期限 30 分钟。Cookie 为 HttpOnly、SameSite=Strict、Path=/。账号页先通过同源 `/auth/session` 获取匿名会话和 CSRF token；所有浏览器 POST 需匹配 Origin 和 CSRF header。数据 GET 同样要求 CSRF header，不启用 CORS。Host 精确匹配配置 origin，保留 CSP 与 no-store。
- 登录与注册共享持久化 15 分钟限速窗口：单邮箱最多 10 次，源 IP 最多 30 次。错误密码与不存在邮箱走同类 Argon2 校验。匿名会话签发每 IP 每 15 分钟最多 120 次。不信任 X-Forwarded-For；反代全部归为 loopback 会更保守，规模化前应使用可信代理与边缘限速。
- MCP token 带有不可替换的账号命名空间；实际随机秘密只在对应 Bridge 内匹配，换前缀无效。配置不暴露库路径，不自动启动旧单用户服务。当前旧 MCP 客户端仍可使用原单用户服务；多用户模式需重新配对。
- 长期配对是单独的、用户明确授权的能力：退出会结束现有租约和待确认请求，但保留配对。之后客户端仍可重新请求本人确认；彻底撤销应在连接 AI 中取消配对。MCP 的本人确认依赖受信任客户端，不抵御已经持有长期 token 的恶意客户端伪造确认。
- 配对时用户显式提供的数据库口令和客户端元数据存入 `credentials.enc`，按固定用户库路径分区，使用成熟 Fernet 加密；本地服务首次启动生成 0600 的 `master.key`。未配对的口令仅存在解锁进程内存。账号目录 0700，敏感文件 0600。主密钥与密文同机存放，属于文件权限保护的服务端托管，并非端到端加密；服务器管理员可访问全部用户数据。
- 目录锁禁止同时运行第二个账号服务或离线迁移进程。当前实现为单进程串行 HTTP 服务，避免跨线程共享 SQLCipher 连接，不支持多进程横向扩展。

## CLI

CLI 通过与网页相同的账号认证和业务接口访问库，必须显式指定每账号独立的会话文件。口令用 getpass 输入，不放命令行或环境变量。

```sh
uv run lifegit-account --url http://127.0.0.1:8765 --session-file /tmp/alice-session.json register alice@example.com
uv run lifegit-account --session-file /tmp/alice-session.json unlock
uv run lifegit-account --session-file /tmp/alice-session.json state
uv run lifegit-account --session-file /tmp/alice-session.json call /api/topics --json-file topic.json
uv run lifegit-account --session-file /tmp/alice-session.json call /api/pairings
uv run lifegit-account --session-file /tmp/alice-session.json logout
```

`topic.json` 示例：`{"title":"临时测试"}`。其他设备已有账号用 `login email`。`call /api/...` 默认 GET，传 `--json-file` 则 POST。文件包含有效 cookie 和 CSRF token，权限 0600，等同登录凭据，禁止共享；退出后令牌在服务器撤销。CLI 不跟随 HTTP 重定向，不把私有请求发给环境代理，并校验会话文件的服务器 origin。`lifegit --db` 是本机所有者工具，可直接操作自己掌握路径和口令的库，不能提供给不受信任 SaaS 租户作为服务器 shell。

## 旧库显式迁移与回退

1. 正常停止旧库所有写入进程和新账号服务，先离线备份旧库及原配对凭据。不要对真实库直接试运行；先用副本演练。目标账号应已注册，但尚未在网页创建数据库。
2. 执行下面的离线命令。工具要求目标账号密码、旧数据库口令、新的独立数据库口令和二次确认；新口令至少 12 字符且必须不同于旧口令。`--confirm-offline` 是操作者对旧库已停写的明确确认，新账号目录另外有强制进程锁。

```sh
uv run lifegit-account import-legacy --data-dir /tmp/lifegit-accounts-demo --email alice@example.com --source /path/to/offline-legacy-copy.db --confirm-offline
```

3. 工具拒绝符号链接、活动 journal/WAL 和已存在的目标库；先复制到目标账号的私有临时文件，在副本中运行兼容 schema 迁移及 SQLCipher rekey，再用新口令重新打开并做完整性检查。成功后以不可覆盖的硬链接原子发布，最终移除临时文件；不会删除或修改源文件。原配对信息不导入，目标账号须重新授权 AI。
4. 重新启动账号服务，以目标账号登录并用新口令核对内容和历史。旧库另行保留为回退材料。
5. 如需回退，停止账号服务，使用旧版本命令和原路径、原口令重新打开保留的旧库。新账号目录保留供调查或重试，不自动反向覆盖旧库。迁移后的新写入不会自动同步到旧库；切回前应明确处理这些增量。不要删除旧库、备份或主密钥来实现回退。

迁移中的失败不会发布目标文件；可能在异常断电后留下隐藏的 `.import-*` 加密临时文件，核实没有迁移进程后可手动清理。必须备份整个账号目录并单独妥善保护 master.key；仅备份 vault.db 足以在掌握独立口令时通过旧 CLI 读库，但不足以恢复账号登录和长期配对。

## 验证与限制

自动测试使用 pytest 临时目录、虚构邮箱和口令，不读取真实资料或凭据。新增集成测试覆盖：账号哈希、邮箱规范化与重复注册、匿名及轮换会话、CSRF/Origin、登录限速、独立解锁、双用户数据/历史/审批/异议隔离、AI 授权及配对隔离、MCP 前缀替换拒绝、退出后旧会话/租约/挑战失效、会话到期和撤销、CLI 会话权限及复用、离线目录锁、旧库保留及副本重新加密。原 51 项 Store、CLI、Web、MCP 与部署配置测试全部继续运行。

浏览器使用临时目录与虚构账号，实际走通注册 → 独立建库 → 创建主题 → 退出回到登录页，以及重新登录 → 管理会话 → 撤销当前会话回到登录页，未接触已有账号或数据库。测试服务、浏览器页和专用临时目录已关闭清理。

最终验证：`uv run pytest -q` **62 passed in 8.35s**（原有 51 项 + 新增 11 项）；`git diff --check` 通过；`node --check src/lifegit/static/account.js` 与 `node --check src/lifegit/static/sessions.js` 通过；两个新增 CLI 的 `--help` 均可运行。额外验证了实际加密配对凭据在服务重启后的双账号隔离和重新授权。

当前不含邮箱所有权验证、密码重置/修改、MFA、账号删除、应用内邀请制、审计日志、配额、共享协作、跨设备数据库同步、生产 WSGI/ASGI 服务或外部密钥管理。注册错误会提示邮箱不可用，尚未隐藏注册枚举。生产 Nginx 在注册入口及接口增加独立管理员口令门槛，并限制认证请求；服务仍是单进程，所有反代用户共享应用 IP 限额，不能视作大规模公开 SaaS 或已经通过独立安全审计。
