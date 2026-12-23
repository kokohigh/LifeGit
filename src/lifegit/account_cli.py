"""Remote owner CLI with explicit per-account session file and account administration."""

import argparse
import getpass
import json
import os
from pathlib import Path
import base64
import secrets
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler
from sqlcipher3 import dbapi2 as sql

from .accounts import Accounts
from .mcp_server import NoRedirects
from .store import StoreError


class OwnerClient:
    def __init__(self, origin, session_file):
        parsed = urlsplit(origin)
        if (not (parsed.scheme == "https" and parsed.hostname or parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and parsed.port)
                or parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise ValueError("服务器地址必须是 HTTPS origin 或 http://127.0.0.1:PORT")
        self.origin = origin.rstrip("/")
        self.path = Path(session_file).expanduser()
        if self.path.is_symlink():
            raise ValueError("会话文件不能是符号链接")
        self.session = json.loads(self.path.read_text()) if self.path.exists() else {}
        if self.session and self.session["origin"] != self.origin:
            raise ValueError("会话文件属于其他服务器")
        self.opener = build_opener(ProxyHandler({}), NoRedirects())

    def call(self, route, body=None):
        headers = {"Origin": self.origin, "Content-Type": "application/json",
                   "X-LifeGit-Token": self.session.get("csrf", ""), "Cookie": self.session.get("cookie", "")}
        request = Request(self.origin + route, None if body is None else json.dumps(body).encode(), headers)
        try:
            with self.opener.open(request, timeout=30) as response:
                data = json.load(response)
                if response.headers.get("Set-Cookie"):
                    self.session["cookie"] = response.headers["Set-Cookie"].split(";", 1)[0]
                if "csrf" in data:
                    self.session["csrf"] = data["csrf"]
                return data
        except HTTPError as exc:
            if exc.code == 429:
                raise ValueError('请求过多，请稍候重试') from None
            try:
                message = json.load(exc).get('error', '请求失败')
            except (ValueError, AttributeError):
                message = f'请求失败（HTTP {exc.code}）'
            raise ValueError(message) from None

    def save(self):
        self.session["origin"] = self.origin
        fd = os.open(self.path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as output:
            json.dump(self.session, output)


def main():
    parser = argparse.ArgumentParser(description="LifeGit 账号 CLI（会话文件每个账号分别指定）")
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--session-file")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("login", "register"):
        commands.add_parser(name).add_argument("email")
    for name in ("change-password",):
        commands.add_parser(name)
    key_init = commands.add_parser('recovery-key-init', help='在数据目录外新建恢复密钥环；不会覆盖')
    key_init.add_argument('--output', required=True)
    for name in ('invite-create', 'invite-list', 'invite-revoke', 'recovery-rotate'):
        admin = commands.add_parser(name, help='停止账号服务后执行的本机管理员命令')
        admin.add_argument('--data-dir', required=True)
        if name == 'invite-create':
            admin.add_argument('--hours', type=float, default=24)
        if name == 'invite-revoke':
            admin.add_argument('--digest', required=True)
    for name in ("logout", "state", "unlock", "lock"):
        commands.add_parser(name)
    call = commands.add_parser("call", help="调用本人 /api/ 接口，默认 GET，--json-file 则 POST")
    call.add_argument("route")
    call.add_argument("--json-file")
    args = parser.parse_args()
    try:
        if args.command == 'recovery-key-init':
            target = Path(args.output).expanduser()
            fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'w') as output:
                json.dump({'active': 'v1', 'keys': {'v1': base64.b64encode(secrets.token_bytes(32)).decode()}}, output)
                output.flush()
                os.fsync(output.fileno())
            result = {'created': str(target)}
        elif args.command in {'invite-create', 'invite-list', 'invite-revoke', 'recovery-rotate'}:
            accounts = Accounts(args.data_dir)
            try:
                if args.command == 'invite-create':
                    result = {'invite': accounts.create_invite(hours=args.hours)}
                elif args.command == 'invite-list':
                    result = {'invites': [dict(row) for row in accounts.db.execute('SELECT * FROM invites')]}
                elif args.command == 'invite-revoke':
                    accounts.revoke_invite(args.digest)
                    result = {'revoked': True}
                else:
                    result = {'rotated': accounts.rotate_recovery()}
            finally:
                accounts.close()
        else:
            if not args.session_file:
                parser.error("请显式指定 --session-file，并为各账号使用不同文件")
            client = OwnerClient(args.url, args.session_file)
            if args.command in {"login", "register"}:
                client.call("/auth/session")
                body = {"email": args.email, "password": getpass.getpass("账号密码: ")}
                if args.command == 'register':
                    body.update(invite=getpass.getpass('一次性邀请码: '))
                result = client.call("/auth/"+args.command, body)
                client.call("/auth/session")
            elif args.command == "change-password":
                client.call("/auth/session")
                body = {"password": getpass.getpass("新账号密码: ")}
                if body["password"] != getpass.getpass("再次输入新密码: "):
                    raise ValueError("两次密码不一致")
                body["current_password"] = getpass.getpass("当前密码: ")
                result = client.call("/auth/change-password", body)
            elif args.command == "logout":
                result = client.call("/auth/logout", {})
                client.path.unlink(missing_ok=True)
            elif args.command == "unlock":
                state = client.call("/api/state")
                key = getpass.getpass("账号密码（旧库使用原独立口令）: ")
                if not state["exists"] and key != getpass.getpass("再次输入口令: "):
                    raise ValueError("两次口令不一致")
                result = client.call("/api/unlock", {"passphrase": key, "create": not state["exists"]})
            elif args.command == "call":
                if not args.route.startswith("/api/") or "#" in args.route:
                    raise ValueError("仅允许 /api/ 接口")
                result = client.call(args.route, json.loads(Path(args.json_file).read_text()) if args.json_file else None)
            else:
                result = client.call("/api/"+args.command, {} if args.command == "lock" else None)
            if args.command != "logout":
                client.save()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except sql.Error:
        parser.exit(1, "操作失败: 口令错误或数据库不可用\n")
    except (ValueError, OSError, StoreError) as exc:
        parser.exit(1, f"操作失败: {exc}\n")


if __name__ == "__main__":
    main()
