import copy
import hashlib
import http.client
import json
import threading
import time
from importlib.resources import files

import pytest

from lifegit.accounts import Accounts, AuthenticationError
from lifegit.account_cli import OwnerClient, import_legacy
from lifegit.saas import AccountServer
from lifegit.store import Store, StoreError
from test_web import MemoryKeychain


class Browser:
    def __init__(self, server):
        self.server = server
        self.cookie = ""
        self.csrf = ""

    def request(self, route, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        actual = {"Origin": self.server.origin, "Cookie": self.cookie,
                  "X-LifeGit-Token": self.csrf, "Content-Type": "application/json"}
        actual.update(headers or {})
        conn.request("GET" if body is None else "POST", route,
                     None if body is None else json.dumps(body), actual)
        response = conn.getresponse()
        raw = response.read()
        cookie = response.getheader("Set-Cookie")
        if cookie:
            self.cookie = cookie.split(";", 1)[0]
        status = response.status
        mime = response.getheader("Content-Type")
        conn.close()
        value = json.loads(raw) if "json" in mime else raw.decode()
        if isinstance(value, dict) and "csrf" in value:
            self.csrf = value["csrf"]
        return status, value

    def register(self, email):
        assert self.request("/auth/session")[0] == 200
        old = self.cookie
        assert self.request("/auth/register", {"email": email, "password": "account secret 12345"})[0] == 200
        assert old != self.cookie
        assert self.request("/auth/session")[0] == 200

    def unlock(self, key="separate vault key", create=True):
        assert self.request("/api/unlock", {"passphrase": key, "create": create})[0] == 200


@pytest.fixture
def saas(tmp_path):
    server = AccountServer(("127.0.0.1", 0), tmp_path / "accounts", keychain=MemoryKeychain())
    def run():
        try:
            server.serve_forever(poll_interval=0.01)
        finally:
            server.server_close()
    thread = threading.Thread(target=run)
    thread.start()
    yield server
    server.shutdown()
    thread.join(10)


def test_identity_csrf_rotation_and_logout(saas):
    a, b = Browser(saas), Browser(saas)
    assert a.request("/api/state")[0] == 401
    assert "account-form" in a.request("/")[1]
    a.register("A@Example.com")
    assert a.request("/api/state")[1]["locked"]
    assert a.request("/api/unlock", {"passphrase": "key", "create": True}, {"X-LifeGit-Token": "wrong"})[0] == 403
    assert a.request("/api/unlock", {"passphrase": "key", "create": True}, {"Origin": "https://evil.example"})[0] == 403
    a.unlock()
    before = copy.copy(a)
    assert a.request("/auth/logout", {})[0] == 200
    assert before.request("/api/state")[0] == 401
    assert before.request("/api/topics", {"title": "stolen session"})[0] == 401
    b.request("/auth/session")
    assert b.request("/auth/login", {"email": "a@example.com", "password": "account secret 12345"})[0] == 200
    b.request("/auth/session")
    assert b.request("/api/state")[1]["locked"]
    assert b.request("/api/unlock", {"passphrase": "account secret 12345"})[0] == 400
    b.unlock(create=False)
    assert not b.request("/api/state")[1]["locked"]


def test_two_users_every_data_and_capability_boundary(saas):
    a, b = Browser(saas), Browser(saas)
    a.register("a@example.com")
    b.register("b@example.com")
    a.unlock("alice vault secret")
    b.unlock("bob vault secret")
    topic = a.request("/api/topics", {"title": "alice private"})[1]["topic_id"]
    proposal = {"topic_id": topic, "kind": "event", "content": "secret alice", "valid_from": "2026-01-01",
                "source_type": "self_report", "source_quote": "secret alice", "request_id": "one"}
    result = a.request("/api/proposals", proposal)
    assert result[0] == 200
    revision = result[1]["revision_id"]
    record = a.request("/api/topic?id="+topic)[1]["timeline"][0]["record_id"]
    assert b.request("/api/state")[1]["topics"] == []
    assert "secret alice" not in json.dumps(b.request("/api/topic?id="+topic))
    assert "secret alice" not in json.dumps(b.request("/api/history?id="+record))
    assert b.request("/api/decisions", {"revision_id": revision, "approve": True})[0] == 400
    assert b.request("/api/disputes", {"record_id": record, "revision_id": revision, "reason": "attack"})[0] in {400, 409}
    assert b.request("/api/proposals", proposal)[0] == 400
    assert b.request("/api/grants", {"label": "attack", "topic_ids": [topic]})[0] == 400
    grant = a.request("/api/grants", {"label": "alice assistant", "topic_ids": [topic]})[1]
    assert b.request("/api/grants")[1]["grants"] == []
    token = grant["config"]["mcpServers"]["lifegit"]["env"]["LIFEGIT_TOKEN"]
    assert a.request("/bridge", {"tool": "list_topics", "arguments": {}}, {"Authorization": "Bearer "+token})[1]["topics"][0]["title"] == "alice private"
    b_uid = saas.accounts.db.execute("SELECT id FROM users WHERE email='b@example.com'").fetchone()[0]
    stolen_namespace = b_uid + "." + token.partition(".")[2]
    assert a.request("/bridge", {"tool": "list_topics", "arguments": {}}, {"Authorization": "Bearer "+stolen_namespace})[0] == 403
    pairing = a.request("/api/pairings", {"label": "alice paired", "topic_ids": [topic], "passphrase": "alice vault secret"})[1]
    env = pairing["config"]["mcpServers"]["lifegit"]["env"]
    assert "LIFEGIT_START_SERVICE" not in env
    assert b.request("/api/pairings")[1]["clients"] == []
    pair_token = env["LIFEGIT_CLIENT_TOKEN"]
    pair_headers = {"Authorization": "Bearer "+pair_token, "X-LifeGit-Pairing": "1"}
    challenge = a.request("/bridge", {"tool": "begin_access", "arguments": {}}, pair_headers)[1]["challenge"]
    lease = a.request("/bridge", {"tool": "complete_access", "arguments": {"challenge": challenge}}, pair_headers)[1]["access_token"]
    assert a.request("/bridge", {"tool": "list_topics", "arguments": {}}, {"Authorization": "Bearer "+lease})[0] == 200
    challenge = a.request("/bridge", {"tool": "begin_access", "arguments": {}}, pair_headers)[1]["challenge"]
    a.request("/auth/logout", {})
    assert b.request("/bridge", {"tool": "list_topics", "arguments": {}}, {"Authorization": "Bearer "+token})[0] == 403
    assert b.request("/bridge", {"tool": "list_topics", "arguments": {}}, {"Authorization": "Bearer "+lease})[0] == 403
    assert b.request("/bridge", {"tool": "complete_access", "arguments": {"challenge": challenge}}, pair_headers)[0] == 403
    assert not b.request("/api/state")[1]["locked"]
    assert len(list(saas.accounts.root.glob("*/vault.db"))) == 2


def test_session_expiry_and_second_browser_requires_unlock(saas):
    a, b = Browser(saas), Browser(saas)
    a.register("same@example.com")
    a.unlock()
    b.request("/auth/session")
    b.request("/auth/login", {"email": "same@example.com", "password": "account secret 12345"})
    b.request("/auth/session")
    assert b.request("/api/state")[1]["locked"]
    assert b.request("/api/topics", {"title": "cannot until unlock"})[0] == 401
    digest = hashlib.sha256(a.cookie.split("=", 1)[1].encode()).hexdigest()
    saas.accounts.db.execute("UPDATE sessions SET expires=? WHERE digest=?", (time.time()-1, digest))
    assert a.request("/api/state")[0] == 401


def test_rate_limit_and_bad_login(saas):
    a = Browser(saas)
    a.request("/auth/session")
    for _ in range(10):
        assert a.request("/auth/login", {"email": "none@example.com", "password": "wrong"})[0] == 400
    assert a.request("/auth/login", {"email": "none@example.com", "password": "wrong"})[0] == 429
    assert a.request("/auth/register", {"email": "none@example.com", "password": "account secret 12345"})[0] == 429


def test_session_management_cannot_revoke_other_account(saas):
    a, b, other = Browser(saas), Browser(saas), Browser(saas)
    a.register("sessions@example.com")
    b.request("/auth/session")
    b.request("/auth/login", {"email": "sessions@example.com", "password": "account secret 12345"})
    b.request("/auth/session")
    other.register("unrelated@example.com")
    sessions = a.request("/auth/sessions")[1]["sessions"]
    assert len(sessions) == 2
    target = next(session["id"] for session in sessions if not session["current"])
    assert a.request("/auth/revoke", {"session_id": {}})[0] == 400
    assert other.request("/auth/revoke", {"session_id": target})[0] == 404
    assert a.request("/auth/revoke", {"session_id": target})[0] == 200
    assert b.request("/api/state")[0] == 401
    assert a.request("/api/state")[0] == 200


def test_remote_secure_cookie(tmp_path):
    server = AccountServer(("127.0.0.1", 0), tmp_path, origin="https://memory.example")
    try:
        from lifegit.saas import AccountHandler
        handler = AccountHandler.__new__(AccountHandler)
        handler.server = server
        assert handler.cookie("secret").startswith("__Host-lifegit_session=")
        assert "; Secure" in handler.cookie("secret")
        assert "HttpOnly; SameSite=Strict" in handler.cookie("secret")
    finally:
        server.server_close()


def test_cli_account_sessions(saas, tmp_path):
    a = OwnerClient(saas.origin, tmp_path / "session.json")
    a.call("/auth/session")
    a.call("/auth/register", {"email": "cli@example.com", "password": "account secret 12345"})
    a.call("/auth/session")
    a.save()
    assert (a.path.stat().st_mode & 0o777) == 0o600
    restored = OwnerClient(saas.origin, a.path)
    restored.call("/api/unlock", {"passphrase": "cli separate vault", "create": True})
    restored.call("/api/topics", {"title": "CLI topic"})
    assert restored.call("/api/state")["topics"][0]["title"] == "CLI topic"
    restored.call("/auth/logout", {})
    with pytest.raises(ValueError):
        a.call("/api/state")


def test_explicit_legacy_import_preserves_source_and_rekeys(tmp_path):
    old = tmp_path / "legacy.db"
    with Store(old, "old vault secret", create=True) as store:
        topic = store.create_topic("old topic", policy_id="owner")
        store.save_owner(topic_id=topic, kind="event", content="retained original", valid_from="2026-01-01",
                         source_type="self_report", source_quote="retained original", request_id="legacy")
    original = old.read_bytes()
    root = tmp_path / "accounts"
    accounts = Accounts(root)
    uid = accounts.register("migrate@example.com", "account secret 12345")
    accounts.close()
    result = import_legacy(root, "migrate@example.com", "account secret 12345", old, "old vault secret", "new independent secret")
    assert result["account_id"] == uid
    assert old.read_bytes() == original
    with Store(root / uid / "vault.db", "new independent secret") as migrated:
        assert migrated.timeline(topic)[0]["content"] == "retained original"
    with Store(old, "old vault secret") as legacy:
        assert legacy.timeline(topic)[0]["content"] == "retained original"
    with pytest.raises(StoreError):
        Store(root / uid / "vault.db", "old vault secret")
    with pytest.raises(ValueError, match="已有数据库"):
        import_legacy(root, "migrate@example.com", "account secret 12345", old, "old vault secret", "new independent secret")
    assert old.read_bytes() == original


def test_directory_lock_and_account_hash(tmp_path):
    accounts = Accounts(tmp_path)
    try:
        accounts.register("me@example.com", "account secret 12345")
        assert accounts.db.execute("SELECT password FROM users").fetchone()[0].startswith("$argon2id$")
        with pytest.raises(ValueError, match="正被使用"):
            Accounts(tmp_path)
        with pytest.raises(AuthenticationError):
            accounts.register("ME@example.com", "account secret 12345")
    finally:
        accounts.close()


def test_v1_import_migrates_only_copy_and_failed_import_is_retryable(tmp_path):
    from sqlcipher3 import dbapi2 as sql
    old = tmp_path / "v1.db"
    schema = files("lifegit").joinpath("schema.sql").read_text().split("CREATE TABLE trust_events")[0]
    db = sql.connect(str(old), isolation_level=None)
    db.execute("PRAGMA key='v1 original key'")
    db.executescript(schema + "PRAGMA user_version=1;")
    db.close()
    original = old.read_bytes()
    root = tmp_path / "accounts"
    accounts = Accounts(root)
    uid = accounts.register("v1@example.com", "account secret 12345")
    accounts.close()
    with pytest.raises(StoreError):
        import_legacy(root, "v1@example.com", "account secret 12345", old, "wrong key", "new independent key")
    assert not (root / uid / "vault.db").exists()
    assert not list((root / uid).glob(".import-*"))
    import_legacy(root, "v1@example.com", "account secret 12345", old, "v1 original key", "new independent key")
    assert original == old.read_bytes()
    with Store(root / uid / "vault.db", "new independent key") as migrated:
        assert migrated.db.execute("PRAGMA user_version").fetchone()[0] == 2
    db = sql.connect(str(old))
    db.execute("PRAGMA key='v1 original key'")
    assert db.execute("PRAGMA user_version").fetchone()[0] == 1
    db.close()


def test_encrypted_pairing_credentials_survive_restart_per_account(tmp_path):
    from lifegit.bridge import AccessDenied
    root = tmp_path / "service"
    server = AccountServer(("127.0.0.1", 0), root)
    try:
        users = []
        for name in ("alice", "bob"):
            uid = server.accounts.register(name+"@example.com", "account secret 12345")
            tenant = server.tenant(uid)
            key = name+" separate vault key"
            tenant.store = Store(tenant.path, key, create=True)
            topic = tenant.store.create_topic(name+" private", policy_id="owner")
            config = tenant.bridge.pair(label=name, topic_ids=[topic], passphrase=key)["config"]
            token = config["mcpServers"]["lifegit"]["env"]["LIFEGIT_CLIENT_TOKEN"]
            users.append((uid, token.partition(".")[2], key))
        assert all(key.encode() not in (root / "credentials.enc").read_bytes() for _, _, key in users)
    finally:
        server.server_close()
    restarted = AccountServer(("127.0.0.1", 0), root)
    try:
        for uid, token, key in users:
            tenant = restarted.tenant(uid)
            assert tenant.store is None
            assert tenant.keychain.recall(tenant.path) == key
            challenge = tenant.bridge.pair_call(token, "begin_access", {})["challenge"]
            lease = tenant.bridge.pair_call(token, "complete_access", {"challenge": challenge})["access_token"]
            assert lease.startswith(uid+".")
            assert len(tenant.store.topics()) == 1
        with pytest.raises(AccessDenied):
            restarted.tenant(users[1][0]).bridge.identify(users[0][1])
    finally:
        restarted.server_close()
