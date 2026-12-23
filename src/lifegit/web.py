"""Single-owner loopback test UI; no third-party frontend dependencies."""

import argparse
import json
import secrets
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from http.cookies import SimpleCookie, CookieError
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from sqlcipher3 import dbapi2 as sql

from .store import Conflict, Store, StoreError
from .bridge import AccessDenied, Bridge
from .keychain import MacKeychain
from .server_secrets import ServerSecrets
from . import spaces


class LocalServer(HTTPServer):
    def __init__(self, address, path, *, keychain=None, origin=None, allow_create=True):
        self.store = None
        self.keychain = keychain if keychain is not None else MacKeychain()
        self.bridge = Bridge(self)
        super().__init__(address, Handler)
        self.path = Path(path).expanduser().absolute()
        self.token = secrets.token_urlsafe(32)
        self.store = None
        self.last_used = time.monotonic()
        if origin is not None:
            parsed_origin = urlsplit(origin)
            if (parsed_origin.scheme != "https" or not parsed_origin.hostname
                    or parsed_origin.username or parsed_origin.password or parsed_origin.path not in {"", "/"}
                    or parsed_origin.query or parsed_origin.fragment):
                raise ValueError("public origin must be an HTTPS origin")
        self.origin = origin.rstrip("/") if origin else f"http://127.0.0.1:{self.server_port}"
        self.remote = origin is not None
        self.allow_create = bool(allow_create and not self.remote)
        self.owner_session = None
        self.cookie_name = f"lifegit_owner_{self.server_port}"

    def lock(self):
        self.bridge.clear()
        self.owner_session = None
        if self.store is not None:
            self.store.close()
            self.store = None

    def service_actions(self):
        has_paired_access = self.bridge.maintain()
        if self.store is not None and self.owner_session is None and not has_paired_access:
            self.lock()
        if time.monotonic() - self.last_used > 900:
            if has_paired_access:
                self.owner_session = None
                self.bridge.grants = {key: g for key, g in self.bridge.grants.items() if g.get("client_id")}
            else:
                self.lock()

    def server_close(self):
        self.lock()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    # A stalled local connection must not hold the single-owner server indefinitely.
    timeout = 5

    def log_message(self, *args):
        pass  # Never log query strings, records, passphrases or request bodies.

    def respond(self, value, status=200, content_type="application/json; charset=utf-8", cookie=None):
        data = json.dumps(value, ensure_ascii=False).encode() if isinstance(value, dict) else value
        self.send_response(status)
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Type", content_type)
        self.send_header("X-LifeGit-Service", "1")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def dispatch(self, post=False):
        server = self.server
        if self.headers.get("Host") != urlsplit(server.origin).netloc:
            return self.respond({"error": "仅允许通过本机地址访问"}, 403)
        origin = self.headers.get("Origin")
        if origin is not None and origin != server.origin:
            return self.respond({"error": "不允许跨站访问"}, 403)
        parsed = urlsplit(self.path)
        if not post and parsed.path == "/healthz":
            return self.respond({"ok": True})
        if not post and parsed.path in {"/", "/app.js", "/style.css"}:
            name, mime = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
                          "/style.css": ("style.css", "text/css")}[parsed.path]
            data = files("lifegit").joinpath("static", name).read_bytes()
            if name == "index.html":
                data = data.replace(b"__TOKEN__", server.token.encode())
            return self.respond(data, content_type=mime + "; charset=utf-8")
        if parsed.path == "/bridge":
            return self.bridge_request(post)
        if not secrets.compare_digest(self.headers.get("X-LifeGit-Token", ""), server.token):
            return self.respond({"error": "页面会话无效，请刷新页面"}, 403)
        server.service_actions()
        try:
            body = {}
            if post:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 1 or length > 65536:
                    return self.respond({"error": "请求大小应为 1–65536 字节"}, 400)
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError("请求必须是 JSON 对象")
            route = parsed.path
            if post and route == "/api/unlock":
                create = body.get("create") is True
                if create and not server.allow_create:
                    raise StoreError("服务器数据库由管理员初始化，禁止网页创建。")
                if create and len(body["passphrase"]) < getattr(server, "minimum_passphrase_length", 0):
                    raise ValueError("数据库口令过短")
                if create:
                    server.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                opened = Store(server.path, body["passphrase"], create=create)
                if server.store is None:
                    server.store = opened
                else:
                    opened.close()  # A second owner browser must also prove the passphrase.
                server.owner_session = secrets.token_urlsafe(32)
                server.last_used = time.monotonic()
                return self.respond({"ok": True}, cookie=f"{server.cookie_name}={server.owner_session}; Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if server.remote else ""))
            if not post and route == "/api/state":
                authenticated = server.store is not None and self.is_owner()
                return self.respond({"locked": not authenticated,
                    "exists": server.path.exists(), "path": "云端加密记忆库" if server.remote else str(server.path),
                    "pairing_available": server.keychain.available,
                    "key_storage": getattr(server.keychain, "name", "macOS 系统钥匙串"),
                    "remote": server.remote,
                    "topics": server.store.topics() if authenticated else []})
            if server.store is None or not self.is_owner():
                return self.respond({"error": "数据库已锁定或本人会话已失效，请先解锁"}, 401)
            server.last_used = time.monotonic()
            if post and route == "/api/lock":
                server.lock()
                return self.respond({"ok": True})
            store = server.store
            query = parse_qs(parsed.query)
            if not post and route == '/api/spaces':
                return self.respond({'spaces': spaces.spaces(store),
                    'topics': [{**t, 'space_id': spaces.locate(store,'topic',t['topic_id'])['space_id']} for t in store.topics()]})
            if post and route == '/api/spaces':
                sid = spaces.save_space(store, **body)
                server.bridge.policy_changed()
                return self.respond({'space_id': sid})
            if post and route == '/api/move':
                # Freeze access conservatively during reclassification. Owner
                # can explicitly grant again after reviewing the destination.
                with store._transaction():
                    spaces.move(store, **body)
                    for client in server.bridge.clients().values():
                        spaces.set_rule(store, client_id=client['client_id'], kind=body['kind'], target=body['target'], mode='hidden')
                server.bridge.policy_changed()
                return self.respond({'ok': True})
            if route == '/api/permissions':
                if post:
                    if body.get('client_id') not in {c['client_id'] for c in server.bridge.clients().values()}:
                        raise ValueError('unknown client')
                    spaces.set_rule(store, **body)
                    server.bridge.policy_changed()
                    return self.respond({'ok': True})
                client = next((c for c in server.bridge.clients().values() if c['client_id'] == query['client_id'][0]), None)
                if client is None:
                    raise ValueError('unknown client')
                kind, target = query['kind'][0], query['target'][0]
                space = spaces.locate(store, kind, target)
                tid = store.record_topic(target) if kind == 'record' else target
                if kind == 'space':
                    tids = [t['topic_id'] for t in store.topics() if spaces.locate(store,'topic',t['topic_id'])['space_id'] == target]
                    actual = {t: {p: spaces.effective(store,client,t,p) for p in spaces.POWERS} for t in tids}
                else:
                    actual = {p: spaces.effective(store,client,tid,p,target if kind == 'record' else None) for p in spaces.POWERS}
                rule = store.db.execute('SELECT mode FROM access_rules WHERE client_id=? AND kind=? AND target=?',(client['client_id'],kind,target)).fetchone()
                return self.respond({'mode': rule[0] if rule else 'inherit', 'effective':actual, 'space': space})
            if not post and route == "/api/pairings":
                return self.respond({"clients": server.bridge.paired_clients()})
            if post and route == "/api/pairings":
                return self.respond(server.bridge.pair(**body))
            if post and route == "/api/unpair":
                server.bridge.unpair(body["client_id"])
                return self.respond({"ok": True})
            if not post and route == "/api/grants":
                return self.respond({"grants": server.bridge.active()})
            if post and route == "/api/grants":
                return self.respond(server.bridge.create(**body))
            if post and route == "/api/revoke":
                server.bridge.revoke(body["grant_id"])
                return self.respond({"ok": True})
            if not post and route == "/api/topic":
                topic = query["id"][0]
                cutoff = query.get("as_of", [None])[0]
                timeline = store.timeline(topic,
                    start=query.get("start", [None])[0], end=query.get("end", [None])[0],
                    as_of=datetime.fromisoformat(cutoff) if cutoff else None)
                for row in timeline:
                    row['visibility'] = server.bridge.read_visibility(topic, row['record_id'])
                return self.respond({"timeline": timeline,
                    "pending": store.pending(topic), "reviewed": store.reviewed(topic),
                    "disputed": store.disputed(topic)})
            if not post and route == "/api/history":
                return self.respond({"history": store.history(query["id"][0]),
                    "trust_history": store.trust_history(query["id"][0])})
            if post and route == "/api/topics":
                with store._transaction():
                    topic_id = store.create_topic(body["title"], policy_id="local-owner")
                    if body.get('space_id'):
                        spaces.move(store,kind='topic',target=topic_id,destination=body['space_id'])
                server.bridge.policy_changed()
                return self.respond({"topic_id": topic_id})
            if post and route == "/api/proposals":
                revision_id = store.save_owner(**body)
                return self.respond({"revision_id": revision_id,
                    "trust_status": store.revision(revision_id)["trust_status"]})
            if post and route == "/api/disputes":
                store.flag_untrusted(body["record_id"], revision_id=body["revision_id"],
                    reason=body["reason"], actor="local-owner")
                return self.respond({"ok": True})
            if post and route == "/api/trust":
                store.review_trust(body["record_id"], revision_id=body["revision_id"],
                    expected_head=body["expected_head"], expected_objection=body["expected_objection"],
                    reason=body.get("reason", ""))
                return self.respond({"ok": True})
            if post and route == "/api/decisions":
                if type(body["approve"]) is not bool:
                    raise ValueError("审批操作无效")
                store.decide(body["revision_id"], approve=body["approve"], actor="local-owner",
                             reason=body.get("reason", ""))
                return self.respond({"ok": True})
            return self.respond({"error": "接口不存在"}, 404)
        except Conflict:
            return self.respond({"error": "版本发生冲突或提案已处理。请刷新列表，以当前获批版本重新提交；原提案仍保留。"}, 409)
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.respond({"error": "请检查必填字段、日期范围和时区；纠正记录时需填写原因。"}, 400)
        except (StoreError, sql.Error, OSError):
            return self.respond({"error": "操作未完成。请检查口令、文件路径或数据库状态；创建数据库时请选择尚不存在的文件。"}, 400)

    def is_owner(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            supplied = cookie.get(self.server.cookie_name)
            return bool(self.server.owner_session and supplied and
                        secrets.compare_digest(supplied.value, self.server.owner_session))
        except CookieError:
            return False

    def bridge_request(self, post):
        self.server.service_actions()
        try:
            if not post:
                raise AccessDenied("仅支持工具调用。")
            authorization = self.headers.get("Authorization", "")
            token = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
            pair_tool = self.headers.get("X-LifeGit-Pairing") == "1"
            if pair_tool:
                self.server.bridge.identify(token)
            else:
                self.server.bridge.authenticate(token)
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 65536:
                raise ValueError("invalid request size")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict) or set(body) != {"tool", "arguments"} or not isinstance(body["arguments"], dict):
                raise ValueError("invalid request")
            if pair_tool:
                return self.respond(self.server.bridge.pair_call(token, body["tool"], body["arguments"]))
            return self.respond(self.server.bridge.call(token, body["tool"], body["arguments"]))
        except AccessDenied as exc:
            return self.respond({"error": str(exc)}, 403)
        except Conflict:
            return self.respond({"error": "请求编号重复或父版本冲突。相同请求重试请保持内容不变；新内容使用新编号。"}, 409)
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.respond({"error": "提案参数无效，请检查必填字段、日期精度及修订原因。"}, 400)
        except StoreError as exc:
            return self.respond({"error": str(exc)}, 400)
        except sql.Error:
            return self.respond({"error": "操作不可用，请检查已授权主题及父版本。"}, 400)

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch(post=True)


def main():
    parser = argparse.ArgumentParser(description="LifeGit 本地测试界面")
    parser.add_argument("--db", default="~/.lifegit/test.db")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--origin", help="反代公开 HTTPS 地址；启用后禁止网页创建数据库")
    parser.add_argument("--secrets-file", help="Linux 加密凭据文件")
    parser.add_argument("--master-key-file", help="systemd 提供的主凭据路径")
    args = parser.parse_args()
    try:
        if bool(args.secrets_file) != bool(args.master_key_file):
            parser.error("--secrets-file 和 --master-key-file 必须同时提供")
        keychain = ServerSecrets(args.secrets_file, args.master_key_file) if args.secrets_file else None
        server = LocalServer(("127.0.0.1", args.port), args.db, keychain=keychain, origin=args.origin)
    except (OSError, OverflowError, ValueError, StoreError):
        parser.exit(1, "无法启动服务，请检查端口是否可用，或用 --port 指定其他端口。\n")
    with server:
        print(f"LifeGit: {server.origin}\n数据库: {server.path}\n按 Ctrl+C 停止。", flush=True)
        try:
            server.serve_forever(poll_interval=0.5)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
