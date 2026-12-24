# 部署配置模板

这里的 .template 文件不能直接安装。所有主机、账号、端口、目录和凭据位置都必须由操作者在仓库外填入；settings.json.example 只有保留示例域和虚构目录，不能用于生产。

1. 将 settings.json.example 复制到仓库外的受限目录，设置目录 0700、文件 0600。
2. 填写模板要求的值。只填写定位参数，秘密本身不要放入 JSON；密钥应通过服务凭据文件提供。
3. 渲染到一个尚不存在、位于仓库外的目录：

```sh
python3 scripts/render_deploy.py --config /secure/settings.json --output /secure/rendered
```

渲染器只接受无空格、换行或配置控制字符的值，拒绝缺失占位符、覆写已有输出及向仓库内输出。渲染文件权限为 0600；部署时管理员需按本环境调整文件属主、组和最终位置。

- lifegit.service.template：单用户服务参考，不是多用户或 v3 权限库的回退入口。
- lifegit-accounts.service.template：多用户服务；恢复密钥源文件在账号目录外，按服务凭据注入。
- nginx-http.conf.template：仅用于首次证书验证，不提供应用页面。
- nginx.conf.template：单用户 HTTPS 参考。
- nginx-accounts.conf.template：与当前账号版本匹配的注册及登录保护。
- lifegit-proxy.conf.template：公共反代片段，其安装位置由 PROXY_SNIPPET 参数指定。

先用本环境的 systemd-analyze verify 和 nginx -t 检查渲染结果，再经维护流程安装；模板测试不代表已验证真实证书、权限或网络。配置变更不得影响其他站点。备份与版本恢复见 [通用运维指南](../docs/kagoya.md)。
## 远程 MCP 更新说明

账号服务的新版 `/mcp` 使用 Streamable HTTP JSON 响应及独立 API Key。`nginx-accounts.conf.template` 新增该路径的认证头转发、限流、禁缓存和关闭访问日志；没有为单用户服务增加远程密钥入口。协议、失效行为及 Muse 兼容边界见 [远程 MCP](../docs/remote-mcp.md)。

现网升级须先核实实际服务与代理配置并受限备份，不得用本通用模板覆盖现网。仅在批准部署后合并所需配置，执行 nginx 原生校验再 reload；保留已有证书、凭据、其他站点与数据目录。应用继续监听回环，外部仅通过 HTTPS；不要记录 Authorization、X-API-Key、请求体或含密钥的网址。密钥不作为 URL 参数或日志字段使用。
