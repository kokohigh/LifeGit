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
- lifegit-accounts.service.template：旧多用户服务，只使用该分支匹配的元数据与库。
- nginx-http.conf.template：仅用于首次证书验证，不提供应用页面。
- nginx.conf.template：单用户 HTTPS 参考。
- nginx-accounts.conf.template：旧多用户版本的注册门槛与登录保护；禁止单独移除认证门槛。
- lifegit-proxy.conf.template：公共反代片段，其安装位置由 PROXY_SNIPPET 参数指定。

先用本环境的 systemd-analyze verify 和 nginx -t 检查渲染结果，再经维护流程安装；模板测试不代表已验证真实证书、权限或网络。配置变更不得影响其他站点。备份与版本恢复见 [通用运维指南](../docs/kagoya.md)。
