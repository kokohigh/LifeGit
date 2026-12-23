# 多用户账号与邀请注册

当前版本以 `geng/feat-multi-user-account` 的 `2acc357` 为基线。注册只需邮箱、密码和一次性邀请码，不再出现管理员 HTTP Basic Auth 弹窗。邮箱仅是**未验证的登录名**：本版不发送邮件、不依赖 SMTP，不提供邮件验证、找回或密码重置接口。邀请码只能创建新账号，不能认领或重置已有账号。

## 使用

管理员先在账号目录外生成恢复密钥环（已有文件禁止覆盖），通过环境变量显式指定：

```sh
uv run lifegit-account recovery-key-init --output /secure/lifegit-recovery.json
export LIFEGIT_RECOVERY_KEY_FILE=/secure/lifegit-recovery.json
uv run lifegit-account invite-create --data-dir /tmp/lifegit-accounts --hours 24
uv run lifegit-accounts --data-dir /tmp/lifegit-accounts --port 8765
```

外部密钥文件必须是普通文件、权限 0600 或 0400，且位于数据目录外。systemd 运行时凭据也可为 /run/credentials 下只读挂载的 root:root 0440；其他位置仍拒绝组可读文件。邀请码是随机 256 位秘密，仅在创建时输出一次；数据库仅存 SHA-256 摘要、过期时间、剩余次数和撤销标志。每码仅用一次，默认 24 小时，最长 30 天。管理员命令需要停止账号服务取得目录锁，在受信任终端运行；邀请码通过私人渠道交付，勿贴到公开文档或 shell 历史中。

打开首页或 `/register-access`，输入邮箱、至少 12 字符的密码和邀请码。注册原子兑换邀请码并自动创建独立空库；登录自动解锁。锁库后可输入账号密码重新解锁，也可退出重登。账号安全可修改密码；成功后所有旧浏览器会话和活动 AI 租约失效，重新登录后数据保持原样。永久 AI 配对保留，彻底取消请在连接 AI 中撤销。

原本地单用户 CLI/Web/MCP 不变。多用户服务不读取默认旧库，不自动把旧云端库分配给首个注册者。

## 密钥、权限与审计

每个新账号有独立随机 256 位库秘密，SQLCipher 通过其成熟实现加密数据。库秘密不等于账号密码，改密无需重加密整库。两个独立封装均使用 cryptography AES-256-GCM，随机 96 位 nonce，AAD 绑定版本、用户 ID、用途，恢复封装额外绑定密钥版本；无法把其他账号的封装替换过来使用。密码封装使用随机 128 位盐及 scrypt（N=131072, r=8, p=1, 32 字节）；登录校验使用 Argon2id。实现依据 [cryptography AEAD 文档](https://cryptography.io/en/46.0.0/hazmat/primitives/aead/)。

恢复封装使用账号目录外的密钥环；生产由 systemd `LoadCredential` 从 root 专用文件提供只读运行时凭据。数据库备份不包含恢复主密钥。账号目录 0700，数据库及密文 0600。配对元数据仍由独立 `credentials.enc` 与既有 master.key 保护；托管账号不再往该文件复制库秘密。服务器管理员仍可解密数据，这不是端到端加密。当前没有自助找回：服务器托管恢复封装只供密钥轮换及后续经审核的运维恢复设计使用，不提供无验证的重置捷径。

审计表记录注册、登录成功/失败、邀请创建/撤销、改密和恢复密钥轮换的时间、事件及账号 ID，不保存密码、邀请码明文、密钥或记忆内容。审计和数据库在同机，不能抵御系统管理员篡改；需外部归档才能达到独立审计要求。

应用是持有独占目录锁的串行 HTTP 服务。所有注册入口（Web、CLI、直接 HTTP、Accounts 方法）都需要有效邀请码。邀请码的限次更新、用户插入和审计同一 SQLite BEGIN IMMEDIATE 事务完成；失败回滚不消耗邀请码。加密库以私有临时文件创建并用不可覆盖硬链接发布，发布目录 fsync 后提交元数据；出错撤销发布。异常断电若发生在文件发布与元数据提交之间，可能遗留不属于任何账号的随机目录/临时密文；必须核对元数据后人工清理，绝不自动认领或覆盖。

登录和注册共享持久化限速：每邮箱 10 次、源 IP 30 次/15 分钟，匿名 bootstrap 120 次/IP；配对、解锁与改密另限速。应用不信任代理头，Nginx 按真实客户端 IP 限速，应用层反代用户共享 loopback 限额，偏保守。Origin、Host、CSRF、Secure/HttpOnly/SameSite cookie 和会话轮换保持。账号 ID 固定选择 Tenant，主题、历史、审批、grants、配对、挑战和 MCP token 均隔离。

## CLI 与邀请管理

```sh
uv run lifegit-account --session-file /tmp/alice-session.json register alice@example.com
uv run lifegit-account --session-file /tmp/alice-session.json login alice@example.com
uv run lifegit-account --session-file /tmp/alice-session.json state
uv run lifegit-account --session-file /tmp/alice-session.json change-password
uv run lifegit-account --session-file /tmp/alice-session.json logout
```

远端加 `--url https://memory.example`。密码和邀请码均交互隐藏输入，不传命令行。会话文件 0600，各账号分开。默认新库自动解锁，无需额外 unlock；锁库后 unlock 输入账号密码，旧账号则输入原库口令。

离线邀请管理：`invite-list --data-dir PATH` 只显示摘要及状态；`invite-revoke --data-dir PATH --digest DIGEST` 撤销指定码。撤销不影响已注册账号。没有邀请码恢复已有账号或更改别人邮箱的接口。

## 既有账号和记忆写入

手动旧库迁移及导入功能已移除，Web、API 和 CLI 均不再提供入口。既有库和备份不被修改或删除；原有旧账号仍用原账号密码登录、原库口令解锁，已经使用托管库的账号仍自动解锁。旧账号的密码修改仍不受支持，不提供绕过现密码的重置。

新注册账号自动创建独立空库，登录后可在网页重新写入记忆，或正常配对 AI/MCP 后按授权写入。内部必要的 SQLCipher/schema 版本升级继续保留，不属于用户手动导入功能。正常备份恢复及密钥轮换保持。

## 密钥轮换、备份与回退

停止服务后，完整备份账号目录（含 accounts.sqlite、所有库、credentials.enc、master.key），记录发布目录和配置；恢复密钥环单独备份到 root 专用 0700 目录，文件 0600，并安排另一个受控介质的离线备份。只备份数据库或只备份密钥均不足。备份应实际解包校验完整性，在隔离目录用合成账号演练密码登录、自动解锁和两种封装恢复；不要在真实库上测试重置。

轮换时向密钥环 keys 添加新随机 32 字节密钥，切换 active，保留旧版本。加载包含全部旧密钥的新环，执行 `recovery-rotate --data-dir PATH`，该操作在单个事务中重封装所有库秘密并写审计，不改变 SQLCipher 文件和密码封装。验证全部恢复封装后再重启。旧备份仍需旧密钥；不得仅因线上轮换成功就销毁旧密钥。当前无自动备份调度、外部 KMS 或不可篡改审计。

当前版使用 schema v3。异常时停止服务，完整保留当前数据与密钥，使用兼容 v3 和当前权限模型的修复版本向前恢复；禁止将旧代码接到升级后的库，禁止用旧快照覆盖新增数据。不要重新启用旧库手动迁移入口。受控恢复必须另经本人明确决定并先在隔离环境验证，详见 [通用恢复指南](kagoya.md#schema-v3-安全恢复)。
