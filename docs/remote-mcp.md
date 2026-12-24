# 远程 MCP 与 Muse Agent

本次开发基于已发布的 `df26e00`，新增账号服务的 `/mcp`。这是本地开发功能，未随本次工作推送或部署；旧生产版本不会因文档更新而获得此入口。

## 接入方式

登录并解锁 LifeGit → **连接 AI** → **远程 MCP（URL + API Key）**。为每个 Agent 分别命名，选择主题和操作，有效期默认 15 分钟，最长 4 小时。默认只读，历史、新增、修改和异议均需另行勾选；也可不选主题，稍后通过单条记忆的“分享与权限”授权。

输入 LifeGit 账号密码（旧账号使用库口令）验证后，点击 **创建远程密钥**。界面显示远程 MCP 地址、认证方式和默认遮住的密钥，可显示或复制。密钥只在创建响应中提供一次；隐藏、关闭窗口、切换连接方式或锁库后会清空。不可在列表找回，丢失时新建连接并撤销旧连接。

给客户端的非秘密说明可以是：

> 为 LifeGit 创建自定义连接器。使用界面给出的 `/mcp` 地址，传输为 MCP Streamable HTTP，兼容协议版本 2025-11-25。认证使用 Authorization 请求头，值是 Bearer、一个空格和安全凭据表单里的 API Key。仅使用本人授权的工具和范围。

示例地址为 `https://memory.example.com/mcp`，不能把示例当作实际站点。把原始密钥交给客户端的**安全凭据表单**，不要发到聊天、网址、查询参数、Git 或日志。如果客户端支持自定义头，首选 `Authorization: Bearer <key>`；兼容 `X-API-Key: <key>`，但两者不能同时发送。不要重复添加 Bearer 前缀。

连接失败时先分清：401 为无效 / 已撤销 / 已过期密钥；403 为地址或 Origin 不允许，或本人锁库、重启、权限变更后访问暂停；429 应等待 Retry-After。工具返回 isError 表示参数或实际授权不允许，不能靠换请求编号扩大权限。

“远程 Agent 与失效管理”显示范围、密钥到期和访问状态。暂停后本人须先解锁，再点击 **启用剩余有效期内访问**；这不会延长原密钥期限。过期后新建连接。**撤销远程密钥**删除独立客户端身份，所有后续请求立即失效；不能收回已交付给客户端或模型的副本。

## 与 stdio 的区别

远程密钥是本人明确授予的、受限时段内的直接访问，不依赖客户端弹出 LifeGit 表单确认。stdio 持久配对仍使用 `LIFEGIT_CLIENT_TOKEN` 并要求 MCP elicitation；stdio 临时连接使用 `LIFEGIT_TOKEN`。这些凭据不能互换；远程密钥不能调用内部 bridge。网页密码也不是 API Key，不写入客户端配置。

云端 stdio 安装源已固定为公开提交：`git+https://github.com/kokohigh/LifeGit.git@df26e0087aa7bbc98c468812e2d35cc27258d715`。该提交已包含 v3 的搜索、单条详情与摘录工具；不再依赖旧 main 或可变分支。固定版本不包含本次远程服务实现，也不需要包含它：本机适配器通过现有安全协议访问服务器。

## 官方来源与确认边界

核查日期：2026-12-24。没有使用真实 Muse 账号，没有声称已经在 Muse 消费者产品中完成连接。

| 官方出处 | 能确认什么 | 不能据此确认什么 |
| --- | --- | --- |
| [Meta Muse 帮助：连接器](https://www.meta.com/en-gb/help/superintelligence/1687253048996149/) | 用户可在对话里要求创建自定义连接器，凭据由其安全存储处理 | 消费者产品固定 API Key 字段的头名、前缀和任意 MCP 端点兼容性未在该页明确 |
| [Muse Connector Guidelines](https://platform.muse.ai/docs) | 接入需说明 endpoint、认证、权限、读写分类，凭据可为 API key | 不是某个版本客户端的传输或头名实测；不代表 LifeGit 获平台审核 |
| [Muse Code MCP 文档（next）](https://meta-models.github.io/muse-code-sdk/next/guides/extend/mcp-servers/) | 开发文档支持 Streamable HTTP URL 与静态 Authorization 头，静态头与 OAuth 登录有区别 | Muse Code 和 Muse Agent 消费者产品不能混同；next 页面也不保证用户安装版本行为 |
| [MCP 2025-11-25 传输规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) | JSON-RPC POST、JSON 响应、Origin 校验、可不提供 GET SSE 流、会话编号可选 | 未覆盖未来所有版本或所有客户端实现 |
| [MCP HTTP 授权规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization) | 标准 OAuth 授权方案及其适用范围 | 本实现是明确配置的静态 API Key 认证，不提供 OAuth 登录或发现，不宣称实现 OAuth 规范 |

因此，对 Muse Agent 应明确提供上述 endpoint、传输和头名说明；若其安全表单无法指定头名或自动前缀，应确认实际发送格式后再接入，不能盲填账号密码、stdio 凭据或占位字符串。需要 OAuth 的客户端不适用于本次静态密钥方式。也没有使用其他名为 Muse 的产品文档替代 Meta 的消费者产品说明。

## 协议与安全边界

账号服务支持 MCP 2025-03-26、2025-06-18、2025-11-25 的协商，采用无 MCP 会话编号的 JSON 响应型 Streamable HTTP；GET / DELETE 返回 405，不提供服务器推送、旧 HTTP+SSE、订阅、OAuth 或 2026 新协议实现。每个请求重新校验认证和当前权限，不存在可跨账号复用的会话缓存。资源、提示词及授权管理工具不对 Agent 开放。

密钥由系统随机源产生 32 个随机字节，绑定账号；仅保存摘要，摘要元数据沿用服务器加密凭据存储。客户端身份与 stdio 分开，复用同一空间 / 主题 / 单条有效授权函数，不开审批、搬运、自授权权限。锁库、服务重启和权限变更会清除访问租约，长期密钥本身不能自动解锁。临时访问不延长密钥到期时间。每账号最多 20 个远程连接，过期连接也应撤销。

生产必须使用 HTTPS，保留回环监听、Host 和 Origin 校验、CSRF 保护；非浏览器 MCP 请求可不带 Origin，带了则必须匹配本站。拒绝 Cookie 替代密钥、查询参数密钥、重复 / 冲突认证头及调用者伪造的 MCP 会话编号。服务端错误不回显密钥、来源原话或工具参数，响应 no-store，应用不记请求日志。

代理模板对 `/mcp` 设置独立限流、关闭访问日志与缓存、传递认证头；不要开启记录头或请求体的调试日志。应用还有每分钟 120 次的总限制，不信任外部伪造的转发 IP；代理后的用户可能共享应用总额度。服务器仍是串行 HTTP 服务，单请求上限 64 KiB，不能当作高并发托管平台。

## 可重复验证

`uv run pytest -q` 包含真实官方 MCP SDK ClientSession 的 Streamable HTTP 端到端，以及认证、最小权限、写入、跨账号、Origin、版本、锁库、重启、过期、撤销与限流检查；全部使用临时目录和虚构账号。

`LIFEGIT_VERIFY_PUBLISHED_ADAPTER=1 uv run pytest tests/test_remote_mcp.py::test_published_pinned_stdio_v3_adapter -q` 是需联网的独立检查，真实从公开固定提交安装 uvx 适配器，并通过 stdio 调用 v3 工具。常规全量测试不强制联网。

协议客户端验证不等于真实 Muse 验收，触控视口也不等于实体手机。未做真实 Muse、安全凭据 UI、实体软键盘、读屏或完整跨浏览器验证；后续发布应在保留上述授权限制下，用独立测试身份确认实际客户端的认证头。
