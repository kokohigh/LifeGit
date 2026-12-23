"""All identities and messages here are local synthetic fixtures; no SMTP is used."""
import copy
import json
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from cryptography.exceptions import InvalidTag

from lifegit.accounts import Accounts, AuthenticationError
from lifegit.account_cli import OwnerClient
from lifegit.recovery import RecoveryKeys, encode, reveal
from lifegit.saas import AccountServer
from lifegit.store import Store, StoreError
from test_accounts import Browser, legacy_user
from test_web import MemoryKeychain

PASSWORD = 'synthetic account password'
NEW_PASSWORD = 'replacement account password'


@pytest.fixture
def configured(tmp_path, monkeypatch):
    keyfile = tmp_path / 'recovery.json'
    keyfile.write_text(json.dumps({'active': 'one', 'keys': {'one': encode(secrets.token_bytes(32))}}))
    keyfile.chmod(0o600)
    monkeypatch.setenv('LIFEGIT_RECOVERY_KEY_FILE', str(keyfile))
    root = tmp_path / 'accounts'
    server = AccountServer(('127.0.0.1', 0), root, keychain=MemoryKeychain())
    def run():
        try:
            server.serve_forever(poll_interval=0.01)
        finally:
            server.server_close()
    thread = threading.Thread(target=run)
    thread.start()
    yield server, keyfile
    server.shutdown()
    thread.join(10)


def register(server, email="alice@example.test"):
    browser = Browser(server)
    browser.request("/auth/session")
    invite = server.accounts.create_invite()
    result = browser.request("/auth/register", {"email": email, "password": PASSWORD, "invite": invite})
    assert result[0] == 200, result
    browser.request("/auth/session")
    return browser, invite


def test_invite_auto_unlock_and_two_user_isolation(configured):
    server, _ = configured
    a, invite = register(server)
    b, _ = register(server, 'bob@example.test')
    assert not a.request('/api/state')[1]['locked']
    a.request('/api/topics', {'title': 'alice private'})
    assert b.request('/api/state')[1]['topics'] == []
    rows = server.accounts.db.execute('SELECT * FROM users').fetchall()
    keys = [server.accounts.managed_key(row['id'], PASSWORD) for row in rows]
    assert keys[0] != keys[1]
    for row, key in zip(rows, keys):
        assert key.encode() not in (server.accounts.root/'accounts.sqlite').read_bytes()
        assert server.accounts.recovery.unwrap(row['id'], row['recovery_box']) == key
        with pytest.raises(InvalidTag):
            reveal(PASSWORD, row['pw_box'], '0'*32)
    assert server.accounts.db.execute('SELECT remaining FROM invites WHERE digest=?',
                                      (server.accounts.digest(invite),)).fetchone()[0] == 0
    assert a.request('/auth/register', {'email': 'alice@example.test', 'password': PASSWORD,
        'invite': invite})[0] == 400


def test_all_registration_entrypoints_require_invitation_and_no_mail(configured):
    server, _ = configured
    browser = Browser(server)
    browser.request("/auth/session")
    assert browser.request("/auth/register", dict(email="alice@example.test", password=PASSWORD))[0] == 400
    with pytest.raises(AuthenticationError):
        server.accounts.register("alice@example.test", PASSWORD)
    assert server.accounts.db.execute("SELECT count(*) FROM users").fetchone()[0] == 0
    assert "邀请码" in browser.request("/register-access")[1]
    for route in ("forgot", "reset", "request-verification", "verify-existing"):
        assert browser.request("/auth/"+route, {"email": "alice@example.test", "token": "invalid"})[0] == 404


def test_password_change_rewraps_same_key_and_revokes_all_sessions(configured):
    server, _ = configured
    a, _ = register(server)
    uid = server.accounts.login('alice@example.test', PASSWORD)
    before = server.accounts.managed_key(uid, PASSWORD)
    old = copy.copy(a)
    assert a.request('/auth/change-password', {'current_password': 'wrong', 'password': NEW_PASSWORD})[0] == 400
    assert a.request('/auth/change-password', {'current_password': PASSWORD, 'password': NEW_PASSWORD})[0] == 200
    assert old.request('/api/state')[0] == 401
    assert server.accounts.managed_key(uid, NEW_PASSWORD) == before
    with pytest.raises(InvalidTag):
        server.accounts.managed_key(uid, PASSWORD)


def test_expired_revoked_invite_and_failed_registration_rollback(configured, monkeypatch):
    server, _ = configured
    browser = Browser(server)
    browser.request('/auth/session')
    invite = server.accounts.create_invite()
    body = dict(email='alice@example.test', password=PASSWORD, invite=invite)
    server.accounts.revoke_invite(server.accounts.digest(invite))
    assert browser.request('/auth/register', body)[0] == 400
    body['invite'] = server.accounts.create_invite()
    server.accounts.db.execute('UPDATE invites SET expires=0 WHERE digest=?', (server.accounts.digest(body['invite']),))
    assert browser.request('/auth/register', body)[0] == 400
    body['invite'] = server.accounts.create_invite()
    original = server.accounts.audit
    def fail(event, uid=None):
        if event == 'account.registered':
            raise OSError('injected commit-path failure')
        original(event, uid)
    monkeypatch.setattr(server.accounts, 'audit', fail)
    assert browser.request('/auth/register', body)[0] == 400
    assert server.accounts.db.execute('SELECT count(*) FROM users').fetchone()[0] == 0
    assert not list(server.accounts.root.glob('*/managed.db'))
    assert server.accounts.db.execute('SELECT remaining FROM invites WHERE digest=?',
                                     (server.accounts.digest(body['invite']),)).fetchone()[0] == 1
    monkeypatch.setattr(server.accounts, 'audit', original)


def test_recovery_rotation_and_restart(configured):
    server, keyfile = configured
    a, _ = register(server)
    uid = server.accounts.login('alice@example.test', PASSWORD)
    key = server.accounts.managed_key(uid, PASSWORD)
    ring = json.loads(keyfile.read_text())
    ring['keys']['two'] = encode(secrets.token_bytes(32))
    ring['active'] = 'two'
    keyfile.write_text(json.dumps(ring))
    server.accounts.recovery = RecoveryKeys(keyfile, server.accounts.root)
    assert server.accounts.rotate_recovery() == 1
    ring['keys'].pop('one')
    keyfile.write_text(json.dumps(ring))
    server.accounts.recovery = RecoveryKeys(keyfile, server.accounts.root)
    box = server.accounts.db.execute('SELECT recovery_box FROM users WHERE id=?', (uid,)).fetchone()[0]
    assert server.accounts.recovery.unwrap(uid, box) == key
    # Close all handles, reopen real SQLCipher and account state without an HTTP restart race.
    assert a.request('/api/lock', {})[0] == 200
    with Store(server.accounts.vault(uid), key) as vault:
        assert vault.topics() == []
    assert a.request('/auth/login', {'email': 'alice@example.test', 'password': PASSWORD})[0] == 200


def test_real_restart_preserves_wrapped_keys_and_data(tmp_path):
    keyfile = tmp_path/'external.json'
    keyfile.write_text(json.dumps({'active': 'one', 'keys': {'one': encode(secrets.token_bytes(32))}}))
    keyfile.chmod(0o600)
    root = tmp_path/'service'
    server = AccountServer(('127.0.0.1', 0), root, recovery_file=keyfile)
    uid = server.accounts.register('restart@example.test', PASSWORD, server.accounts.create_invite())
    token = server.accounts.issue(uid)
    server.unlock_account(uid, PASSWORD, server.accounts.session(token)['digest'])
    server.tenant(uid).store.create_topic('restart retained', policy_id='owner')
    server.server_close()
    restarted = AccountServer(('127.0.0.1', 0), root, recovery_file=keyfile)
    try:
        assert restarted.tenant(uid).store is None
        assert restarted.accounts.login('restart@example.test', PASSWORD) == uid
        restarted.unlock_account(uid, PASSWORD, restarted.accounts.session(token)['digest'])
        assert restarted.tenant(uid).store.topics()[0]['title'] == 'restart retained'
    finally:
        restarted.server_close()


def test_removed_migration_api_preserves_legacy_access(configured):
    server, _ = configured
    uid = legacy_user(server.accounts, 'legacy@example.test', PASSWORD)
    old = server.accounts.vault(uid)
    with Store(old, 'old legacy passphrase', create=True) as store:
        store.create_topic('legacy retained', policy_id='owner')
    original = old.read_bytes()
    browser = Browser(server)
    browser.request('/auth/session')
    assert browser.request('/auth/login', {'email': 'legacy@example.test', 'password': PASSWORD})[0] == 200
    browser.request('/auth/session')
    assert browser.request('/auth/migrate', {'password': PASSWORD, 'passphrase': 'old legacy passphrase'})[0] == 404
    assert not hasattr(server.accounts, 'migrate_legacy')
    assert old.read_bytes() == original
    assert browser.request('/api/unlock', {'passphrase': 'old legacy passphrase'})[0] == 200
    assert browser.request('/api/state')[1]['topics'][0]['title'] == 'legacy retained'


def test_simultaneous_invite_redemption_is_limited_atomically(configured):
    server, _ = configured
    invite = server.accounts.create_invite(uses=1)
    requests = []
    for index in range(2):
        email = f'concurrent-{index}@example.test'
        browser = Browser(server)
        browser.request('/auth/session')
        requests.append((browser, dict(email=email, password=PASSWORD, invite=invite)))
    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = list(executor.map(lambda pair: pair[0].request('/auth/register', pair[1])[0], requests))
    assert sorted(statuses) == [200, 400]
    assert server.accounts.db.execute('SELECT count(*) FROM users').fetchone()[0] == 1


def test_invite_cannot_take_over_an_existing_legacy_account(configured):
    server, _ = configured
    uid = legacy_user(server.accounts, 'existing@example.test', PASSWORD)
    browser = Browser(server)
    browser.request('/auth/session')
    invite = server.accounts.create_invite()
    assert browser.request('/auth/register', {'email': 'existing@example.test', 'password': NEW_PASSWORD,
                                             'invite': invite})[0] == 400
    assert server.accounts.login('existing@example.test', PASSWORD) == uid
    assert server.accounts.db.execute('SELECT remaining FROM invites WHERE digest=?',
                                     (server.accounts.digest(invite),)).fetchone()[0] == 1
    assert server.accounts.db.execute('SELECT pw_box,verified FROM users WHERE id=?', (uid,)).fetchone()[0] is None


def test_managed_mcp_namespace_and_change_password_invalidate_access(configured):
    server, _ = configured
    a, _ = register(server)
    b, _ = register(server, 'bob@example.test')
    topic = a.request('/api/topics', {'title': 'private managed topic'})[1]['topic_id']
    assert a.request('/api/pairings', {'label': 'test', 'topic_ids': [topic], 'passphrase': 'wrong'})[0] == 400
    pairing = a.request('/api/pairings', {'label': 'test', 'topic_ids': [topic], 'passphrase': PASSWORD})
    assert pairing[0] == 200
    token = pairing[1]['config']['mcpServers']['lifegit']['env']['LIFEGIT_CLIENT_TOKEN']
    headers = {'Authorization': 'Bearer '+token, 'X-LifeGit-Pairing': '1'}
    challenge = a.request('/bridge', {'tool': 'begin_access', 'arguments': {}}, headers)[1]['challenge']
    lease = a.request('/bridge', {'tool': 'complete_access', 'arguments': {'challenge': challenge}}, headers)[1]['access_token']
    assert a.request('/bridge', {'tool': 'list_topics', 'arguments': {}}, {'Authorization': 'Bearer '+lease})[0] == 200
    bob = server.accounts.login('bob@example.test', PASSWORD)
    assert b.request('/bridge', {'tool': 'list_topics', 'arguments': {}},
                     {'Authorization': 'Bearer '+bob+'.'+lease.partition('.')[2]})[0] == 403
    assert a.request('/auth/change-password', {'current_password': PASSWORD, 'password': NEW_PASSWORD})[0] == 200
    assert b.request('/bridge', {'tool': 'list_topics', 'arguments': {}}, {'Authorization': 'Bearer '+lease})[0] == 403
    assert not b.request('/api/state')[1]['locked']


def test_missing_or_insecure_recovery_key_fails_closed(tmp_path, monkeypatch):
    monkeypatch.delenv('LIFEGIT_RECOVERY_KEY_FILE', raising=False)
    accounts = Accounts(tmp_path/'accounts')
    try:
        with pytest.raises(AuthenticationError, match='恢复密钥未配置'):
            accounts.register('test@example.test', PASSWORD, accounts.create_invite())
    finally:
        accounts.close()
    keyfile = tmp_path/'key.json'
    keyfile.write_text(json.dumps({'active': 'one', 'keys': {'one': encode(secrets.token_bytes(32))}}))
    keyfile.chmod(0o644)
    with pytest.raises(ValueError, match='权限'):
        RecoveryKeys(keyfile, tmp_path/'accounts')
    keyfile.chmod(0o440)
    with pytest.raises(ValueError, match='权限'):
        RecoveryKeys(keyfile, tmp_path/'accounts')
    keyfile.chmod(0o600)
    with pytest.raises(ValueError, match='目录之外'):
        RecoveryKeys(keyfile, tmp_path)


def test_owner_cli_handles_proxy_html_rate_limit(tmp_path, monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError
    client = OwnerClient('https://memory.example.test', tmp_path/'session')
    def limited(*args, **kwargs):
        raise HTTPError('https://memory.example.test', 429, 'Too Many Requests', {}, BytesIO(b'<html>429</html>'))
    monkeypatch.setattr(client.opener, 'open', limited)
    with pytest.raises(ValueError, match='请求过多'):
        client.call('/auth/register', {})


@pytest.mark.parametrize('command', ['migrate', 'import-legacy'])
def test_removed_migration_cli_commands(command):
    import subprocess
    import sys
    result = subprocess.run([sys.executable, '-m', 'lifegit.account_cli', command], capture_output=True, text=True)
    assert result.returncode == 2
    assert 'invalid choice' in result.stderr


def test_registered_account_can_relogin_and_rewrite_memories(configured):
    server, _ = configured
    browser, _ = register(server)
    assert not browser.request('/api/state')[1]['locked']
    browser.request('/auth/logout', {})
    browser.request('/auth/session')
    assert browser.request('/auth/login', {'email': 'alice@example.test', 'password': PASSWORD})[0] == 200
    browser.request('/auth/session')
    topic = browser.request('/api/topics', {'title': 'rewritten memories'})[1]['topic_id']
    result = browser.request('/api/proposals', {'topic_id': topic, 'kind': 'event', 'content': 'new memory',
        'valid_from': '2026-12-23', 'source_type': 'self_report', 'source_quote': 'new memory', 'request_id': 'rewrite'})
    assert result[0] == 200
    assert browser.request('/api/topic?id='+topic)[1]['timeline'][0]['content'] == 'new memory'
    app = browser.request('/app.js')[1]
    assert '/auth/migrate' not in app and '迁移当前旧库' not in app
