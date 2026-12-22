# Kagoya 单用户云端部署

访问地址：<https://lifegit.nextspark.online>。云端使用独立空库；部署不会上传或替换本机数据库。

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
3. “连接 AI”选择一次配对，确定主题、读取及历史权限，输入云端数据库口令生成配置。
4. 将生成的配置添加到本机支持 stdio 和表单确认的 MCP 客户端。
5. 以后在 Agent 中确认短期访问，AI 提交的内容仍在网页审批。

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

回滚仅切换代码链接并重启 LifeGit；不回滚个人数据库。自动备份恢复仍未实现；后续备份需要同时考虑 SQLCipher 文件、配对密文和主凭据恢复，不能认为单独复制 `master.cred` 就能在另一主机恢复。

## 首次发布验证（2026-12-22）

- 发布目录 `20261222-065628`，应用源码提交 `3b459c4`；后续文档提交不改变运行代码。
- 本机和 Kagoya 均通过 36 项测试；SQLCipher、Linux 密文凭据、HTTPS Origin 与 Secure Cookie 均验证。
- DNS 权威记录和公共 DNS 指向 Kagoya；HTTPS 首页、健康检查和 HTTP 跳转通过。Let’s Encrypt 证书有效期至 2027-03-22，续期 dry-run 通过。
- 使用页面生成的 `uvx` 配置从 GitHub 实际安装适配器，完成真实 stdio MCP 初始化、本人确认、主题及时间线查询。重启服务器服务后，同一份配置再次确认后可访问。
- 验收客户端已经撤销，云端只保留空的“电吉他”主题，没有导入本机个人记录。
- 线上浏览器登录和配对界面检查通过，控制台无错误；Boat 首页及 `boat-api` / Nginx 服务状态正常。
- 新增 DNS 可能被部分设备的系统解析器暂时缓存为不存在；若浏览器可打开而 Agent 报域名解析失败，等待缓存到期或刷新该设备的 DNS 缓存后重试。
