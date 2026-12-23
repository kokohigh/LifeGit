# Kagoya 云端部署

访问地址：<https://lifegit.nextspark.online>。2026-12-23 已升级多用户账号入口，最新操作见文末多用户发布记录；下面单用户布局与首次使用说明是保留的历史记录。部署不会上传或替换本机数据库。

## 运行布局

| 项目 | 位置 |
| --- | --- |
| 主机 | Kagoya Ubuntu 24.04，`133.18.184.170` |
| 应用身份 | 独立系统用户 `lifegit` |
| 代码 | `/opt/lifegit/releases/<release-id>`，`/opt/lifegit/current` 指向当前发布 |
| 虚拟环境 | 每个发布目录中的 `.venv`，Python 3.12 |
| 加密数据库 | `/var/lib/lifegit/memory.db` |
| 加密配对与托管口令 | `/var/lib/lifegit/credentials.enc` |
| systemd 主凭据 | `/etc/lifegit/master.cred`，root 专用，使用主机绑定加密 |
| 服务 | `lifegit.service`，回环监听 `127.0.0.1:8797` |
| 反代 | `/etc/nginx/sites-available/lifegit` |
| HTTPS | 独立 Let's Encrypt 证书，`certbot.timer` 自动续期 |
| 初始用户口令 | 操作者本机 `~/.ssh/lifegit-nextspark-site-login.json`，权限 `0600`，不在仓库中 |

服务器只对外提供 Nginx 的 80/443，应用端口不对公网开放。Boat 服务、数据库和证书独立，不能复用其发布脚本覆盖 LifeGit。

## 首次使用

1. 从本机私有凭据文件取得云端数据库口令，打开 HTTPS 页面解锁。
2. 创建主题，例如“电吉他”。云端和本机数据当前没有自动同步。
3. “连接 AI”选择一次配对，确定主题、读取、历史、新增、修改和异议权限，输入云端数据库口令生成配置。
4. 将生成的配置添加到本机支持 stdio 和表单确认的 MCP 客户端。
5. 以后在 Agent 中确认短期访问，已授予写权限的记忆直接保存；只有本人提出异议后才需网页审批恢复可信。

云端配置使用 `uvx --from git+https://github.com/kokohigh/LifeGit.git@main lifegit-mcp` 在客户端机器安装并启动适配器，因此客户端需安装 `uv` 并能读取该公开仓库。适配器只通过 HTTPS 访问云端，不接收服务器路径或数据库口令，不尝试启动远程服务。

网页禁止创建数据库，初始加密库由管理员离线初始化，避免公开部署时被其他访问者抢先设置口令。登录端点由 Nginx 按 IP 限流。本人会话 Cookie 使用 Secure、HttpOnly 和 SameSite=Strict。

## 凭据边界

Linux 不使用 macOS 钥匙串，而是 `ServerSecrets`：使用现成 Fernet 实现加密配对元数据和托管口令，临时文件只写密文。主密钥通过 systemd `LoadCredentialEncrypted` 注入，不写在源代码、环境变量或客户端配置里。应用以独立用户运行，只有数据目录可写。

云端资料保存在 Kagoya，不是保存在浏览器或原来的 Mac 中。这不是针对服务器管理员的端到端加密：服务器服务在本人确认后可以解锁，拥有服务器 root 权限者也属于信任边界。主题授权、客户端确认与审批沿用 [MCP 指南](mcp.md)。

## 发布与检查

代码发布目录和持久数据分离。新版本先解包到新目录，按 `uv.lock` 建立环境，运行测试，通过后切换 `current` 并重启 `lifegit`。不要覆盖 `/var/lib/lifegit` 或重新生成现有主凭据。

```sh
sudo systemctl status lifegit
sudo journalctl -u lifegit --since today
curl --fail https://lifegit.nextspark.online/healthz
sudo nginx -t
sudo systemctl reload nginx
```

配置样例在 `deploy/`。`nginx-http.conf` 只用于首次 ACME 验证，不提供应用页面；签发证书后使用 `nginx.conf`。续期通过 `/var/lib/lifegit-acme` 的 webroot 完成。共享 Nginx 修改必须先验证，再 reload，不停止其他站点。

schema v2 新增信任事件；首次解锁 v1 数据库会在事务内升级，并处理原有待审批记录。发布前应停止服务，保存数据库、配对密文及主凭据的受限备份。v1 应用不能打开已升级的 v2 数据库，因此升级后不能直接回滚到 v1 代码；需要兼容 v2 的修复版本，或在确认无新增写入后由本人决定恢复升级前备份。普通兼容版本回滚仅切换代码链接并重启 LifeGit，不回滚个人数据库。自动备份恢复仍未实现；后续备份需要同时考虑 SQLCipher 文件、配对密文和主凭据恢复，不能认为单独复制 `master.cred` 就能在另一主机恢复。

## 首次发布验证（2026-12-22）

- 发布目录 `20261222-065628`，应用源码提交 `3b459c4`；后续文档提交不改变运行代码。
- 本机和 Kagoya 均通过 36 项测试；SQLCipher、Linux 密文凭据、HTTPS Origin 与 Secure Cookie 均验证。
- DNS 权威记录和公共 DNS 指向 Kagoya；HTTPS 首页、健康检查和 HTTP 跳转通过。Let’s Encrypt 证书有效期至 2027-03-22，续期 dry-run 通过。
- 使用页面生成的 `uvx` 配置从 GitHub 实际安装适配器，完成真实 stdio MCP 初始化、本人确认、主题及时间线查询。重启服务器服务后，同一份配置再次确认后可访问。
- 验收客户端已经撤销，云端只保留空的“电吉他”主题，没有导入本机个人记录。
- 线上浏览器登录和配对界面检查通过，控制台无错误；Boat 首页及 `boat-api` / Nginx 服务状态正常。
- 新增 DNS 可能被部分设备的系统解析器暂时缓存为不存在；若浏览器可打开而 Agent 报域名解析失败，等待缓存到期或刷新该设备的 DNS 缓存后重试。

## 权限与历史快照升级

此次版本将读取、历史、新增、修改与异议分别授权，普通记忆默认直接保存。旧配对只保留原读取和历史权限；继续写入需重新配对并明确勾选。历史快照返回当时及当前的可信状态，MCP 的 `as_of` 需要历史权限。发布服务后，客户端也需重新加载新版 MCP 适配器；云端配置从 GitHub `main` 安装，更新缓存可运行 `uvx --refresh --from git+https://github.com/kokohigh/LifeGit.git@main lifegit-mcp` 或在客户端的启动参数中加入 `--refresh` 后重新连接。

## 权限与历史快照发布验证（2026-12-22）

- 应用提交 `d63dc3f`，发布目录 `/opt/lifegit/releases/20261222-d63dc3f`；`current` 已切换到此版本。
- 本机与 Kagoya 各通过 51 项测试，服务用户的模块加载验证通过。
- 切换前停止 LifeGit，在 `/var/backups/lifegit/pre-d63dc3f` 保存持久目录快照、原 systemd 主凭据及前一发布目录信息；备份目录 root 专用 `0700`，归档与主凭据为 `0600`。
- HTTPS 首页包含五项权限与历史快照界面，健康检查通过，Secure Cookie 验证通过。现有云端数据库已通过新版本正常解锁，完成 v2 升级路径。
- 使用现有主题创建短期只读测试会话，验证新增、未授权历史快照及 MCP 审批请求均拒绝；随后撤销测试会话并锁库。未创建测试记忆或更改配对配置。
- 使用 `uvx --refresh` 从 GitHub `main` 实际安装新版适配器，stdio 初始化、工具列表、五项权限参数及不暴露审批工具的检查通过。
- `lifegit.service` 正常运行，发布后自动重启次数为 0。本次未修改 Nginx 配置或其他站点服务。

## 多用户生产发布（2026-12-23）

应用源码版本 `4aa46ec94d3164c54316040941ac94eab1519dbf`，目录 `/opt/lifegit/releases/20261223-4aa46ec`。运行入口为 `python -m lifegit.saas --data-dir /var/lib/lifegit-accounts --port 8797 --origin https://lifegit.nextspark.online`。发布后的 README 与运维文档提交不改变这个运行版本。

### 注册与登录

1. 管理员从本人 Mac 的 `~/.ssh/lifegit-nextspark-registration.json` 私下读取注册门槛凭据（0600），不要贴入聊天、仓库或命令行。该凭据只控制注册入口，不是账号密码或数据库口令。
2. 打开 <https://lifegit.nextspark.online/register-access>，在浏览器 HTTP 认证提示中输入门槛凭据，再以邮箱及至少 12 字符的账号密码创建账号。仅应把门槛凭据私下交给获准注册的人；它是可轮换的共享口令，不是应用内一次性邀请码。未获凭据的注册请求返回 401，已有账号直接在首页登录。
3. 新用户登录后设置另一个至少 12 字符的个人数据库口令。两个口令分别保管；账号密码不能解密数据库。已有旧云端数据的主人先不要创建新库，按下节显式迁移。
4. 以后登录首页，再以个人数据库口令解锁；退出会锁定本人库、终止当前 AI 租约。需要彻底撤销 AI 时，在“连接 AI”里取消配对。

注册门槛的服务器验证文件为 `/etc/nginx/lifegit-registration.htpasswd`（root:www-data，0640）。账号目录 0700，`accounts.sqlite`、每账号 SQLCipher 库、配对密文与 `master.key` 为 0600。新服务无法访问旧目录及旧 systemd 主凭据。新账号版本的主密钥由应用在独立账号目录生成，与配对密文同机保存，未使用旧服务的主机绑定凭据；这是服务器托管，服务器管理员处于信任边界。

### 主人取回旧数据

旧 `/var/lib/lifegit/memory.db`、`credentials.enc` 和 `/etc/lifegit/master.cred` 保留原位，数据库与配对密文在部署及验收后均与停服备份哈希一致。任何注册者都不会取得旧库，旧口令也不自动成为账号密码。主人仍可用本人 Mac 的 `~/.ssh/lifegit-nextspark-site-login.json` 取得原数据库口令。

如需把旧库导入主人账号：先注册并保持该账号未创建个人库，由管理员在维护窗口停止 `lifegit.service`，另存旧库的离线副本，然后在受信任的交互终端执行：

```sh
sudo systemctl stop lifegit
sudo install -d -m 700 -o lifegit -g lifegit /var/lib/lifegit-import
sudo install -m 600 -o lifegit -g lifegit /var/lib/lifegit/memory.db /var/lib/lifegit-import/legacy-copy.db
sudo -u lifegit /opt/lifegit/current/.venv/bin/lifegit-account import-legacy --data-dir /var/lib/lifegit-accounts --email OWNER_EMAIL --source /var/lib/lifegit-import/legacy-copy.db --confirm-offline
sudo systemctl start lifegit
```

将 `OWNER_EMAIL` 换成主人注册邮箱。工具交互索取账号密码、旧库口令、不同于旧口令的新库口令及二次确认；不通过聊天、参数或环境变量传入口令。工具只迁移副本，原库和原凭据保留；若失败也应重新启动服务，再调查原因。登录后用新库口令核对主题、内容与历史，重新授权 AI，原配对不会自动导入。若主人已误建新库，工具会拒绝覆盖；须另行制定保留两份数据的迁移方案，不能删除库强行重试。

也可暂不迁移，继续保留旧库，安排管理员在受信任的离线终端通过旧单用户 CLI 和原口令读取。新账号的写入不会同步到旧库；本次没有代主人迁移或读取真实内容。

### 备份与回滚

切换前停止旧服务，在 `/var/backups/lifegit/pre-4aa46ec-20261223` 保存整个旧数据目录归档、原服务及 Nginx 配置、主凭据和原发布路径。目录 0700、备份文件 0600；归档已解包验证，旧数据库和配对密文与原文件 SHA-256 相同，主凭据副本逐字节一致。前一版本 `/opt/lifegit/releases/20261222-d63dc3f` 及其环境保留。

管理员可运行 `sudo /var/backups/lifegit/pre-4aa46ec-20261223/rollback.sh` 切回原服务和反代配置。脚本已通过 shell 语法检查；回退过程中不恢复、覆盖或删除任何数据库，新账号目录完整保留供恢复上线。旧库没有被新服务迁移，因此可以使用旧版本；回退后新账号内容在旧界面不可见，需保留并处理新增数据后再决定后续操作。未在验收中实际切回旧生产入口。备份仅验证了本机恢复材料，不代表跨主机主凭据恢复已经验证；仍需单独制定备份保留和异机恢复流程。

### 验收与限制

- 本机和 Kagoya 均运行全部 62 项测试通过；服务用户实际导入新模块通过。按锁文件建立独立环境，再切换 `current`。
- 公网 HTTPS 证书验证、HTTP → HTTPS 301、健康检查、HSTS、no-store、`__Host-` / Secure / HttpOnly / SameSite=Strict Cookie 通过。
- 两个隔离虚构账号在真实 HTTPS 上完成注册、独立空库、登录与退出、重登录后再次解锁；数据、主题、历史、审批、异议、写入及 grant、配对隔离通过。跨账号 MCP 命名空间替换、未授权写入和历史读取被拒绝；退出后旧登录、AI grant 与租约失效；其他账号不受影响。CSRF 与跨 Origin 写入拒绝通过。
- 浏览器实际登录、解锁查看虚构主题、退出回登录页通过，控制台无错误。专用账号、会话、库与托管配对秘密已定点清理；没有导入或改动原个人库。
- Nginx 认证接口按 IP 限流 6 次/分钟（burst 3），匿名会话另用 60 次/分钟窗口；注册入口及注册 API 均需管理员门槛口令。限流可能返回 429，应稍候重试。应用不信任代理头，所有用户仍共享 loopback 的应用级 15 分钟限额，这是当前限制。
- 服务仅监听 loopback，保留 systemd 512M 内存和 64 任务限制；LifeGit、Nginx、Boat API 均运行正常，LifeGit 自动重启数为 0。
- 仍无邮箱验证、密码重置/修改、MFA、应用内邀请码、账号删除、配额、完整审计和自动备份；不宜无门槛开放注册。配对确认依赖受信任 MCP 客户端；串行 HTTP 服务、服务器托管密钥及同机备份均不等于独立安全审计或完整 SaaS 灾备方案。
