# 本地数据库与版本管理

当前模块是供本机用户调用的存储基础，使用 Python 3.12+ 和 SQLCipher。数据库必须用口令打开；不会降级到明文 SQLite。依赖版本通过 `uv.lock` 锁定。

## 安装与初始化

```sh
uv sync --python 3.12
mkdir -m 700 -p "$HOME/.lifegit"
uv run lifegit --db "$HOME/.lifegit/general.db" init
uv run lifegit --db "$HOME/.lifegit/private.db" init
```

命令交互式读取口令，初始化时输入两次。普通库和私密库应分别使用独立口令；口令不写入配置或命令行参数。数据库文件以 `0600` 权限创建，父目录由用户管理。每次命令完成后关闭数据库连接。

创建操作不会覆盖已有文件。打开操作不会隐式创建数据库。当前仅有 schema v1；遇到未知版本会拒绝打开，不会自动修改文件。

## 创建主题与记录

```sh
uv run lifegit --db "$HOME/.lifegit/general.db" topic "虚构恢复期" --policy local-owner
```

将返回的 `topic_id` 填入 `examples/observation.json` 的副本，然后提交：

```sh
uv run lifegit --db "$HOME/.lifegit/general.db" propose /path/to/observation.json
```

返回 `revision_id`。记录提交后处于 `pending` 状态，尚不出现在时间线；由本人批准或驳回：

```sh
uv run lifegit --db "$HOME/.lifegit/general.db" decide REVISION_ID --action approve
uv run lifegit --db "$HOME/.lifegit/general.db" decide REVISION_ID --action reject --reason "来源需要核对"
```

同一 `(author, request_id)` 的相同请求返回原修订编号；更换请求内容但沿用该编号会报冲突。审批只能进行一次。请求编号的作用域是单个数据库。

## 查询与纠正

```sh
uv run lifegit --db "$HOME/.lifegit/general.db" timeline TOPIC_ID
uv run lifegit --db "$HOME/.lifegit/general.db" timeline TOPIC_ID --start 2026-04-01 --end 2026-04-12
uv run lifegit --db "$HOME/.lifegit/general.db" timeline TOPIC_ID --as-of 2026-04-09T23:59:59+09:00
uv run lifegit --db "$HOME/.lifegit/general.db" history RECORD_ID
```

时间线每条记录只返回截至查询时点最新获批的一版，然后按发生区间筛选。区间两端均包含在查询内。尚未批准、被驳回的提案不参与时间线，但保留在版本历史中。

纠正时提交完整快照：沿用 `record_id`，将 `parent_id` 设为当前获批的 `revision_id`，填写 `reason`，并使用新的 `request_id`。新经历不填 `record_id` 和 `parent_id`。

并发纠正可引用同一父版本。审批事务使用 `BEGIN IMMEDIATE` 串行检查当前获批版本；父版本过期会报冲突，提案仍为待处理。用户可以驳回旧提案，或基于当前版本提交新的提案。撤销也通过提交新提案实现：复制目标历史版本的内容，以当前获批版本为父版本，填写撤销原因，再批准。

`history` 返回原文、来源、版本、审批状态和审批者。应用可比较各版本字段展示差异；当前 CLI 返回 JSON，本地浏览器界面提供当前版本与提案的日期、内容对照，参见 [界面测试指南](web.md)。

## 时间与来源约定

- `precision=day`：`valid_from` 为 `YYYY-MM-DD`，结束日期自动等于开始日期。
- `precision=month`：`valid_from` 为 `YYYY-MM`，不传结束日期，存储时展开为当月起止日期并保留月精度。
- `precision=range`：提供开始日期及可选结束日期；结束未知表示开放区间。查询匹配表示区间相交，不表示确认发生在具体某一天。
- `recorded_at` 与审批时间由本地服务时钟生成，统一用 UTC 排序，并另外保留带原始时区偏移的时间字符串。发生日期目前按日历日期表示，暂不支持日内时刻和 IANA 时区名称。
- 审批拒绝时钟倒退造成的历史回填。测试可注入时钟，助手接入时不能提供系统时间。
- `source_type` 为 `self_report`、`document` 或 `inference`；`source_quote` 必填，`source_ref` 可保存文档定位信息。修订保存完整快照，不自动继承省略字段。

## 当前边界

`Store` 和 CLI 是可信本地用户接口，不提供助手身份认证或授权校验。`actor` 仅为审批事件归属，`policy_id` 仅保存规则引用，均不构成权限控制。不要直接把存储 API 或审批命令暴露给助手；本地测试界面仅供本人使用；MCP 通过本地服务校验独立助手凭证与主题权限后调用此模块，参见 [AI 接入指南](mcp.md)。

持久配对模式已使用 macOS 钥匙串托管数据库口令和客户端身份。当前尚未实现沙箱、访问审计、备份恢复、删除清单、摘要失效和语义索引。数据库触发器阻止直接更新或删除修订与审批事件；未来专用删除流程需处理这些约束。本模块尚不满足完整第一版的所有验收条件，验证仍应使用虚构数据。

SQLCipher 使用上游默认加密参数。驱动安装参考 [sqlcipher3 项目说明](https://pypi.org/project/sqlcipher3/)。口令强度和恢复凭据由用户管理。手动模式不托管口令；持久配对模式需本人显式选择，将口令存入 macOS 系统钥匙串。

## 验证

```sh
uv run pytest -q
```

测试覆盖双时间查询、纠正后的次数、先选版本再筛选日期、请求幂等、并发审批、过期提案、驳回与撤销、父版本归属、时间精度、加密重开、错误口令和库间隔离。测试创建的数据库仅位于临时目录。
