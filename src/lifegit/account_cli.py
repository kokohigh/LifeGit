"""Remote owner CLI with explicit per-account session file and offline legacy import."""

import argparse
import getpass
import json
import os
from pathlib import Path
import shutil
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler
from sqlcipher3 import dbapi2 as sql

from .accounts import Accounts
from .mcp_server import NoRedirects
from .store import Store, StoreError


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
            raise ValueError(json.load(exc).get("error", "请求失败")) from None

    def save(self):
        self.session["origin"] = self.origin
        fd = os.open(self.path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as output:
            json.dump(self.session, output)


def import_legacy(root, email, password, source, old_key, new_key):
    """Copy then migrate/rekey the copy; exclusive publish never overwrites a vault."""
    if not isinstance(new_key, str) or len(new_key) < 12 or new_key == old_key:
        raise ValueError("请为迁移库设置至少 12 字符且不同于旧口令的新口令")
    source = Path(source).expanduser().absolute()
    if source.is_symlink() or not source.is_file():
        raise ValueError("旧库必须是现有普通文件")
    if any(Path(str(source)+suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("旧库存在活动日志，请先停止写入并正常关闭")
    accounts = Accounts(root)
    temporary = None
    try:
        uid = accounts.login(email, password)
        target = accounts.vault(uid)
        if target.exists() or target.is_symlink():
            raise ValueError("账号已有数据库，拒绝覆盖；请选择未创建数据库的账号")
        fd, temporary = tempfile.mkstemp(prefix=".import-", dir=target.parent)
        os.close(fd)
        shutil.copyfile(source, temporary)
        with Store(temporary, old_key) as store:
            store.db.execute("PRAGMA rekey = '" + new_key.replace("'", "''") + "'")
        with Store(temporary, new_key) as verified:
            if verified.db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise StoreError("迁移库完整性检查未通过")
        os.link(temporary, target)  # Exclusive publication: no existing user data replaced.
        return {"imported": True, "account_id": uid}
    finally:
        if temporary:
            for suffix in ("", "-journal", "-wal", "-shm"):
                Path(temporary+suffix).unlink(missing_ok=True)
        accounts.close()


def main():
    parser = argparse.ArgumentParser(description="LifeGit 账号 CLI（会话文件每个账号分别指定）")
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--session-file")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("login", "register"):
        commands.add_parser(name).add_argument("email")
    for name in ("logout", "state", "unlock", "lock"):
        commands.add_parser(name)
    call = commands.add_parser("call", help="调用本人 /api/ 接口，默认 GET，--json-file 则 POST")
    call.add_argument("route")
    call.add_argument("--json-file")
    migrate = commands.add_parser("import-legacy", help="停止两端服务后显式迁移旧库副本")
    migrate.add_argument("--data-dir", required=True)
    migrate.add_argument("--email", required=True)
    migrate.add_argument("--source", required=True)
    migrate.add_argument("--confirm-offline", action="store_true", required=True)
    args = parser.parse_args()
    try:
        if args.command == "import-legacy":
            password = getpass.getpass("目标账号密码: ")
            old_key = getpass.getpass("旧库口令: ")
            new_key = getpass.getpass("新的独立数据库口令: ")
            if new_key != getpass.getpass("再次输入新口令: "):
                raise ValueError("两次口令不一致")
            result = import_legacy(args.data_dir, args.email, password, args.source, old_key, new_key)
        else:
            if not args.session_file:
                parser.error("请显式指定 --session-file，并为各账号使用不同文件")
            client = OwnerClient(args.url, args.session_file)
            if args.command in {"login", "register"}:
                client.call("/auth/session")
                result = client.call("/auth/"+args.command, {"email": args.email, "password": getpass.getpass("账号密码: ")})
                client.call("/auth/session")
            elif args.command == "logout":
                result = client.call("/auth/logout", {})
                client.path.unlink(missing_ok=True)
            elif args.command == "unlock":
                state = client.call("/api/state")
                key = getpass.getpass("独立数据库口令: ")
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
