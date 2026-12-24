"""Identity-gated multi-tenant HTTP service, using the existing vault API."""

import argparse
import json
import os
import secrets
import sqlite3
from http.cookies import SimpleCookie, CookieError
from http.server import HTTPServer
from importlib.resources import files
from urllib.parse import urlsplit

from cryptography.fernet import Fernet

from .accounts import Accounts, AuthenticationError, RateLimited
from .bridge import Bridge
from .server_secrets import ServerSecrets
from .web import Handler, LocalServer
from .store import Store, StoreError
from . import remote_mcp
from cryptography.exceptions import InvalidTag


class TenantSecrets:
    available = True
    name = '账号绑定的服务端托管密钥'

    def __init__(self, parent, uid):
        self.parent, self.uid = parent, uid

    def clients(self, path):
        return self.parent.keychain.clients(path)

    def save_clients(self, path, clients):
        self.parent.keychain.save_clients(path, clients)

    def forget(self, path):
        # Remove client metadata/legacy托管项, never account-bound recovery envelopes.
        self.parent.keychain.forget(path)

    def recall(self, path):
        row = self.parent.accounts.db.execute('SELECT recovery_box FROM users WHERE id=?', (self.uid,)).fetchone()
        if row and row['recovery_box']:
            if not self.parent.accounts.recovery:
                raise StoreError('恢复密钥未配置')
            return self.parent.accounts.recovery.unwrap(self.uid, row['recovery_box'])
        return self.parent.keychain.recall(path)

    def remember(self, path, passphrase):
        row = self.parent.accounts.db.execute('SELECT pw_box FROM users WHERE id=?', (self.uid,)).fetchone()
        if row and row['pw_box']:
            if not secrets.compare_digest(self.recall(path), passphrase):
                raise StoreError('密钥不匹配')
            return
        self.parent.keychain.remember(path, passphrase)


class AccountBridge(Bridge):
    def pair(self, *, passphrase, **kwargs):
        accounts = self.server.parent.accounts
        row = accounts.db.execute('SELECT * FROM users WHERE id=?', (self.server.uid,)).fetchone()
        if row['pw_box']:
            accounts.throttle(('pair:'+self.server.uid, 10))
            accounts.login(row['email'], passphrase)
            passphrase = accounts.managed_key(self.server.uid, passphrase)
        return super().pair(passphrase=passphrase, **kwargs)

    def config(self, environment):
        environment = {key: self.server.uid + "." + value for key, value in environment.items()
                       if key in {"LIFEGIT_TOKEN", "LIFEGIT_CLIENT_TOKEN"}}
        return super().config(environment)

    def pair_call(self, token, tool, arguments):
        result = super().pair_call(token, tool, arguments)
        if "access_token" in result:
            result = {**result, "access_token": self.server.uid + "." + result["access_token"]}
        return result


class Tenant(LocalServer):
    def __init__(self, parent, uid):
        self.parent = parent
        self.uid = uid
        self.path = parent.accounts.vault(uid)
        self.keychain = TenantSecrets(parent, uid)
        self.origin, self.remote = parent.origin, parent.remote
        self.allow_create = True  # Legacy creation remains explicit; login never creates.
        self.minimum_passphrase_length = 12
        self.token = ""
        self.cookie_name = "unused_vault_cookie"
        self.store = None
        self.owner_session = None
        self.unlocked = set()
        self.bridge = AccountBridge(self)
        import time
        self.last_used = time.monotonic()

    def lock(self):
        self.unlocked.clear()
        super().lock()


class AccountServer(HTTPServer):
    def __init__(self, address, root, *, origin=None, keychain=None, recovery_file=None):
        if origin:
            parsed = urlsplit(origin)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                    or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
                raise ValueError("public origin must be HTTPS")
        self.tenants = {}
        super().__init__(address, AccountHandler)
        self.origin = origin.rstrip("/") if origin else f"http://127.0.0.1:{self.server_port}"
        self.remote = bool(origin)
        self.cookie_name = "__Host-lifegit_session" if origin else f"lifegit_session_{self.server_port}"
        self.accounts = Accounts(root, recovery_file=recovery_file)
        if keychain is None:
            master = self.accounts.root / "master.key"
            if master.is_symlink():
                raise ValueError("master key must not be a symlink")
            if not master.exists():
                fd = os.open(master, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(fd, "wb") as output:
                    output.write(Fernet.generate_key())
            keychain = ServerSecrets(self.accounts.root / "credentials.enc", master)
        self.keychain = keychain

    def unlock_account(self, uid, password, digest):
        key = self.accounts.managed_key(uid, password)
        if key is None:
            return
        tenant = self.tenant(uid)
        opened = Store(tenant.path, key)
        if tenant.store is None:
            tenant.store = opened
        else:
            opened.close()
        tenant.unlocked.add(digest)
        tenant.owner_session = digest
        import time
        tenant.last_used = time.monotonic()

    def tenant(self, uid):
        if uid not in self.tenants:
            self.tenants[uid] = Tenant(self, uid)
        return self.tenants[uid]

    def service_actions(self):
        import time
        now = time.time()
        live = {row[0] for row in self.accounts.db.execute(
            "SELECT digest FROM sessions WHERE user_id IS NOT NULL AND expires>? AND touched>?", (now, now-1800))}
        for tenant in self.tenants.values():
            tenant.unlocked.intersection_update(live)
            if not tenant.unlocked:
                tenant.owner_session = None
            tenant.service_actions()

    def server_close(self):
        for tenant in self.tenants.values():
            tenant.lock()
        self.accounts.close()
        super().server_close()


class AccountHandler(Handler):
    def cookie(self, token, *, clear=False):
        return (f"{self.server.cookie_name}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age="
                + ("0" if clear else "43200") + ("; Secure" if self.server.remote else ""))

    def current(self):
        try:
            jar = SimpleCookie(self.headers.get("Cookie", ""))
            morsel = jar.get(self.server.cookie_name)
            return self.server.accounts.session(morsel.value) if morsel else None
        except CookieError:
            return None

    def is_owner(self):
        return self.session["digest"] in self.server.unlocked

    def respond(self, value, status=200, content_type="application/json; charset=utf-8", cookie=None):
        if isinstance(self.server, Tenant):
            cookie = None  # Account session is the only browser credential.
            if isinstance(value, dict) and "locked" in value:
                managed = self.server.parent.accounts.db.execute('SELECT pw_box FROM users WHERE id=?',
                                                                 (self.server.uid,)).fetchone()['pw_box'] is not None
                value = {**value, "path": "此账号的独立加密记忆库", "account_mode": True,
                         "managed": managed,
                         "email": self.session["email"]}
        return super().respond(value, status, content_type, cookie)

    def dispatch(self, post=False):
        parent = self.server
        route = urlsplit(self.path).path
        if route == '/mcp':
            try:return remote_mcp.handle(self)
            except (BrokenPipeError,ConnectionResetError):return
            except Exception:return remote_mcp.wire(self,{'error':'远程服务暂时不可用'},503)
        if self.headers.get("Host") != urlsplit(parent.origin).netloc:
            return self.respond({"error": "访问地址无效"}, 403)
        origin = self.headers.get("Origin")
        if (origin is not None and origin != parent.origin) or (post and route != "/bridge" and origin != parent.origin):
            return self.respond({"error": "不允许跨站访问"}, 403)
        if not post and route == "/healthz":
            return self.respond({"ok": True})
        self.session = self.current()
        try:
            if route.startswith("/auth/"):
                return self.auth(route, post)
            if route == "/bridge":
                # Token carries its immutable tenant namespace; no caller-selected DB path.
                supplied = self.headers.get("Authorization", "").removeprefix("Bearer ")
                uid, separator, token = supplied.partition(".")
                if not separator or not parent.accounts.db.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
                    return self.respond({"error": "授权无效"}, 403)
                tenant = parent.tenant(uid)
                self.headers.replace_header("Authorization", "Bearer " + token)
                self.server = tenant
                return super().bridge_request(post)
            if not post and route in {"/account", "/register-access", "/account.js", "/style.css"}:
                name, mime = {"/account": ("account.html", "text/html"), '/register-access': ('account.html', 'text/html'),
                              "/account.js": ("account.js", "text/javascript"),
                              "/style.css": ("style.css", "text/css")}[route]
                return self.respond(files("lifegit").joinpath("static", name).read_bytes(), content_type=mime+"; charset=utf-8")
            if not self.session or not self.session["user_id"]:
                if not post and route == "/":
                    return self.respond(files("lifegit").joinpath("static", "account.html").read_bytes(), content_type="text/html; charset=utf-8")
                return self.respond({"error": "请先登录账号"}, 401)
            tenant = parent.tenant(self.session["user_id"])
            if route == '/api/remote-keys' or route == '/api/remote-enable':
                parent.service_actions()
                if not self.is_owner_for(tenant) or not secrets.compare_digest(self.headers.get('X-LifeGit-Token',''),self.session['csrf']):
                    return self.respond({'error':'请先解锁记忆库'},401)
                import time
                tenant.last_used=time.monotonic()
                if not post:return self.respond({'keys':remote_mcp.describe(tenant),'url':parent.origin+'/mcp'})
                length=int(self.headers.get('Content-Length','0'))
                if not 1<=length<=8192:raise ValueError('invalid request size')
                body=json.loads(self.rfile.read(length))
                if route == '/api/remote-enable':
                    remote_mcp.enable(tenant,body['client_id'])
                    return self.respond({'ok':True})
                return self.respond(remote_mcp.issue(tenant,body))
            tenant.token = self.session["csrf"]
            if post and not secrets.compare_digest(self.headers.get("X-LifeGit-Token", ""), tenant.token):
                return self.respond({"error": "页面会话无效"}, 403)
            if not post and route == "/app.js":
                data = files("lifegit").joinpath("static", "app.js").read_text()
                data = data.replace("if (response.status === 401) await loadState();", "if (response.status === 401) { location.href='/account'; throw new Error('请重新登录'); }")
                data = data.replace("const result = await response.json(); if (result.locked)", "if(response.status===401){clearMemory();location.replace('/account');return;} const result = await response.json(); if (result.locked)")
                data = data.replace("if (state.locked) {", "document.title='LifeGit · 我的记忆库'; $('#location-label').textContent=state.email; if (state.locked) {")
                data = data.replace("创建测试记忆库", "创建独立记忆库")
                data = data.replace("设置口令后创建一个空的加密库", "设置至少 12 字符的独立口令后创建一个空的加密库")
                data += "\nconst logout=button('退出账号',async()=>{await api('/auth/logout',{});location.href='/account';});document.querySelector('#account-menu .account-menu-items').append(logout);\n"
                data += files("lifegit").joinpath("static", "sessions.js").read_text()
                data += files('lifegit').joinpath('static', 'security.js').read_text()
                data = data.replace("$('#pairing-password-label').hidden = !paired;", "$('#pairing-password-label').firstChild.textContent='账号密码（旧账号使用库口令）'; $('#pairing-password-label').hidden = !paired;")
                return self.respond(data.encode(), content_type="text/javascript; charset=utf-8")
            if post and route == "/api/unlock":
                row = parent.accounts.db.execute('SELECT pw_box FROM users WHERE id=?', (self.session['user_id'],)).fetchone()
                if row['pw_box']:
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 1 <= length <= 8192:
                        raise ValueError('invalid body size')
                    body = json.loads(self.rfile.read(length))
                    parent.accounts.throttle(('unlock:'+self.session['user_id'], 10))
                    user = parent.accounts.db.execute('SELECT email FROM users WHERE id=?', (self.session['user_id'],)).fetchone()
                    parent.accounts.login(user['email'], body['passphrase'])
                    parent.unlock_account(self.session['user_id'], body['passphrase'], self.session['digest'])
                    return self.respond({'ok': True})
                # Original handler validates passphrase before assigning owner_session.
                previous = tenant.owner_session
                self.server = tenant
                super().dispatch(post)
                if tenant.owner_session and tenant.owner_session != previous:
                    tenant.unlocked.add(self.session["digest"])
                return
            self.server = tenant
            return super().dispatch(post)
        except RateLimited as exc:
            return self.respond({"error": str(exc)}, 429)
        except AuthenticationError as exc:
            return self.respond({"error": str(exc)}, 400)
        except (InvalidTag, StoreError):
            return self.respond({'error': '密钥或数据库不可用，请联系管理员'}, 400)
        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error):
            return self.respond({"error": "请求参数无效或操作不可用"}, 400)
        finally:
            self.server = parent

    def is_owner_for(self,tenant):
        return tenant.store is not None and tenant.owner_session is not None and self.session['digest'] in tenant.unlocked

    def do_DELETE(self):
        if urlsplit(self.path).path=='/mcp':return self.dispatch()
        return self.respond({'error':'不支持的方法'},405)

    do_OPTIONS = do_DELETE
    do_PUT = do_DELETE
    do_PATCH = do_DELETE
    do_HEAD = do_DELETE

    def auth(self, route, post):
        accounts = self.server.accounts
        session = self.session
        if not post and route == "/auth/sessions":
            if not session or not session["user_id"]:
                return self.respond({"error": "请先登录"}, 401)
            if not secrets.compare_digest(self.headers.get("X-LifeGit-Token", ""), session["csrf"]):
                return self.respond({"error": "页面会话无效"}, 403)
            import time
            rows = accounts.db.execute("SELECT digest, expires FROM sessions WHERE user_id=? AND expires>? AND touched>?",
                                       (session["user_id"], time.time(), time.time()-1800))
            return self.respond({"sessions": [{"id": row["digest"], "expires": row["expires"],
                                  "current": row["digest"] == session["digest"]} for row in rows]})
        if not post and route == "/auth/session":
            cookie = None
            if not session:
                accounts.throttle(("bootstrap:"+self.client_address[0], 120))
                token = accounts.issue()
                session = accounts.session(token)
                cookie = self.cookie(token)
            return self.respond({"email": session["email"], "csrf": session["csrf"]}, cookie=cookie)
        if not post:
            return self.respond({"error": "接口不存在"}, 404)
        if not session or not secrets.compare_digest(self.headers.get("X-LifeGit-Token", ""), session["csrf"]):
            return self.respond({"error": "请刷新页面后重试"}, 403)
        length = int(self.headers.get("Content-Length", "0"))
        if not 1 <= length <= 8192:
            raise ValueError("invalid body size")
        body = json.loads(self.rfile.read(length))
        if not isinstance(body, dict):
            raise ValueError("invalid body")
        if route == "/auth/logout":
            accounts.revoke(session["digest"])
            if session["user_id"]:
                self.server.tenant(session["user_id"]).lock()
            return self.respond({"ok": True}, cookie=self.cookie("", clear=True))
        if route == "/auth/revoke":
            if not session["user_id"]:
                return self.respond({"error": "请先登录"}, 401)
            if not isinstance(body["session_id"], str):
                raise ValueError("invalid session id")
            target = accounts.db.execute("SELECT digest FROM sessions WHERE digest=? AND user_id=?",
                                         (body["session_id"], session["user_id"])).fetchone()
            if not target:
                return self.respond({"error": "会话不存在"}, 404)
            accounts.revoke(target["digest"])
            self.server.tenant(session["user_id"]).lock()
            return self.respond({"ok": True, "current": target["digest"] == session["digest"]})
        if route == "/auth/change-password":
            if not session["user_id"]:
                return self.respond({"error": "请先登录"}, 401)
            uid = session["user_id"]
            accounts.throttle(("security:"+uid, 10))
            accounts.change_password(uid, body["current_password"], body["password"])
            self.server.tenant(uid).lock()
            return self.respond({"ok": True}, cookie=self.cookie("", clear=True))
        if route not in {"/auth/register", "/auth/login"}:
            return self.respond({"error": "接口不存在"}, 404)
        email = accounts.email(body["email"])
        accounts.throttle(("ip:"+self.client_address[0], 30), ("email:"+email, 10))
        if route.endswith('register'):
            uid = accounts.register(email, body['password'], body.get('invite'))
        else:
            uid = accounts.login(email, body['password'])
        # Verify data can open before rotating the login session.
        key = accounts.managed_key(uid, body['password'])
        if key:
            with Store(accounts.vault(uid), key):
                pass
        accounts.revoke(session["digest"])
        token = accounts.issue(uid)  # Rotate session and CSRF on identity changes.
        self.server.unlock_account(uid, body['password'], accounts.session(token)['digest'])
        return self.respond({"ok": True}, cookie=self.cookie(token))


def main():
    parser = argparse.ArgumentParser(description="LifeGit 多用户账号服务")
    parser.add_argument("--data-dir", required=True, help="独立账号目录；不会读取旧的默认数据库")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--origin", help="公开 HTTPS origin；通过本机反代提供 TLS")
    args = parser.parse_args()
    with AccountServer(("127.0.0.1", args.port), args.data_dir, origin=args.origin) as server:
        print(f"LifeGit accounts: {server.origin}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
