"""Invite-gated identity, revocable sessions and independently wrapped vault keys."""

import hashlib
import fcntl
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
import tempfile

from .recovery import RecoveryKeys, protect, reveal
from .store import Store

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError


class AuthenticationError(ValueError):
    pass


class RateLimited(AuthenticationError):
    pass


class Accounts:
    def __init__(self, root, *, recovery_file=None):
        self.root = Path(root).expanduser().absolute()
        if self.root.is_symlink():
            raise ValueError("账号目录不能是符号链接")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700)
        lock_path = self.root / "service.lock"
        if lock_path.is_symlink():
            raise ValueError("锁文件不能是符号链接")
        self.lockfile = open(lock_path, "a+b")
        os.chmod(lock_path, 0o600)
        try:
            fcntl.flock(self.lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lockfile.close()
            raise ValueError("账号目录正被使用；离线管理前请停止账号服务") from None
        path = self.root / "accounts.sqlite"
        if path.is_symlink():
            raise ValueError("账号文件不能是符号链接")
        fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        os.chmod(path, 0o600)
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=DELETE;
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, password TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions (
                digest TEXT PRIMARY KEY, user_id TEXT REFERENCES users(id), csrf TEXT NOT NULL,
                expires REAL NOT NULL, touched REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS attempts (
                bucket TEXT PRIMARY KEY, count INTEGER NOT NULL, until REAL NOT NULL);
        """)
        self.hasher = PasswordHasher()  # Argon2id library defaults, encoded parameters and salt.
        self.dummy = self.hasher.hash(secrets.token_urlsafe(32))
        columns = {row[1] for row in self.db.execute('PRAGMA table_info(users)')}
        for name, definition in [('verified', 'INTEGER NOT NULL DEFAULT 0'),
                                 ('pw_box', 'TEXT'), ('recovery_box', 'TEXT')]:
            if name not in columns:
                self.db.execute(f'ALTER TABLE users ADD COLUMN {name} {definition}')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS invites (
                digest TEXT PRIMARY KEY, expires REAL NOT NULL, remaining INTEGER NOT NULL,
                revoked INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS audit (
                id INTEGER PRIMARY KEY, at REAL NOT NULL, event TEXT NOT NULL, user_id TEXT);
        ''')
        recovery_file = recovery_file or os.environ.get('LIFEGIT_RECOVERY_KEY_FILE')
        self.recovery = RecoveryKeys(recovery_file, self.root) if recovery_file else None

    @contextmanager
    def transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK')
            raise

    def audit(self, event, uid=None):
        self.db.execute('INSERT INTO audit(at,event,user_id) VALUES (?,?,?)', (time.time(), event, uid))

    @staticmethod
    def sync_directory(directory):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @staticmethod
    def digest(token):
        if not isinstance(token, str) or not 1 <= len(token) <= 512:
            raise AuthenticationError('凭据无效或已过期')
        return hashlib.sha256(token.encode()).hexdigest()

    def create_invite(self, *, uses=1, hours=24):
        if type(uses) is not int or uses != 1 or not 0 < hours <= 720:
            raise ValueError('邀请码仅限使用一次，期限须为 0–720 小时')
        token = secrets.token_urlsafe(32)
        with self.transaction():
            self.db.execute('INSERT INTO invites VALUES (?,?,?,0)',
                            (self.digest(token), time.time()+hours*3600, uses))
            self.audit('invite.created')
        return token

    def revoke_invite(self, digest):
        with self.transaction():
            self.db.execute('UPDATE invites SET revoked=1 WHERE digest=?', (digest,))
            self.audit('invite.revoked')

    @staticmethod
    def validate_password(password):
        if not isinstance(password, str) or not 12 <= len(password) <= 1024:
            raise AuthenticationError('账号密码需要 12–1024 个字符')

    def managed_key(self, uid, password):
        row = self.db.execute('SELECT pw_box FROM users WHERE id=?', (uid,)).fetchone()
        return reveal(password, row['pw_box'], uid) if row and row['pw_box'] else None

    @staticmethod
    def email(value):
        if not isinstance(value, str) or len(value) > 254:
            raise AuthenticationError("请输入有效邮箱")
        value = value.strip().casefold()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise AuthenticationError("请输入有效邮箱")
        return value

    def throttle(self, *buckets):
        now = time.time()
        self.db.execute("DELETE FROM attempts WHERE until <= ?", (now,))
        for bucket, limit in buckets:
            row = self.db.execute("SELECT count FROM attempts WHERE bucket=?", (bucket,)).fetchone()
            if row and row[0] >= limit:
                raise RateLimited("请求过多，请在 15 分钟后重试")
        for bucket, limit in buckets:
            self.db.execute("INSERT INTO attempts VALUES (?,1,?) ON CONFLICT(bucket) DO UPDATE SET count=count+1",
                            (bucket, now + 900))

    def register(self, email, password, invite=None):
        email = self.email(email)
        self.validate_password(password)
        if not self.recovery:
            raise AuthenticationError('恢复密钥未配置，禁止注册')
        uid = secrets.token_hex(16)
        key = secrets.token_urlsafe(32)
        pw_box, recovery_box = protect(password, key, uid), self.recovery.wrap(uid, key)
        temporary, published = None, False
        try:
            with self.transaction():
                changed = self.db.execute('UPDATE invites SET remaining=remaining-1 WHERE digest=? AND '
                    'revoked=0 AND remaining>0 AND expires>?', (self.digest(invite), time.time()))
                if changed.rowcount != 1:
                    raise AuthenticationError('无法注册，请检查邀请码或尝试登录')
                self.db.execute('INSERT INTO users(id,email,password,verified,pw_box,recovery_box) VALUES (?,?,?,0,?,?)',
                                (uid, email, self.hasher.hash(password), pw_box, recovery_box))
                target = self.vault(uid)
                fd, temporary = tempfile.mkstemp(prefix='.register-', dir=target.parent)
                os.close(fd)
                Path(temporary).unlink()
                with Store(temporary, key, create=True):
                    pass
                os.link(temporary, target)
                published = True
                self.sync_directory(target.parent)
                self.audit('account.registered', uid)
        except BaseException as exc:
            if published:
                target.unlink(missing_ok=True)
            if isinstance(exc, sqlite3.IntegrityError):
                raise AuthenticationError('无法注册，请检查邀请码或尝试登录') from None
            raise
        finally:
            if temporary:
                Path(temporary).unlink(missing_ok=True)
        return uid

    def change_password(self, uid, current, password):
        self.validate_password(password)
        row = self.db.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
        self.login(row['email'], current)
        key = self.managed_key(uid, current)
        if not key:
            raise AuthenticationError('此旧账号暂不支持修改密码，请保管原有凭据')
        with self.transaction():
            self.db.execute('UPDATE users SET password=?,pw_box=? WHERE id=?',
                            (self.hasher.hash(password), protect(password, key, uid), uid))
            self.db.execute('DELETE FROM sessions WHERE user_id=?', (uid,))
            self.audit('password.changed', uid)

    def rotate_recovery(self):
        if not self.recovery:
            raise ValueError('恢复密钥未配置')
        with self.transaction():
            rows = self.db.execute('SELECT id,recovery_box FROM users WHERE recovery_box IS NOT NULL').fetchall()
            for row in rows:
                key = self.recovery.unwrap(row['id'], row['recovery_box'])
                self.db.execute('UPDATE users SET recovery_box=? WHERE id=?',
                                (self.recovery.wrap(row['id'], key), row['id']))
            self.audit('recovery.rotated')
        return len(rows)

    def login(self, email, password):
        email = self.email(email)
        if not isinstance(password, str) or len(password) > 1024:
            raise AuthenticationError("邮箱或密码错误")
        user = self.db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        try:
            self.hasher.verify(user["password"] if user else self.dummy, password)
        except VerificationError:
            self.audit('account.login_failed', user['id'] if user else None)
            raise AuthenticationError("邮箱或密码错误") from None
        if not user:
            raise AuthenticationError("邮箱或密码错误")
        if self.hasher.check_needs_rehash(user["password"]):
            self.db.execute("UPDATE users SET password=? WHERE id=?", (self.hasher.hash(password), user["id"]))
        self.audit('account.login', user['id'])
        return user["id"]

    def session(self, token):
        digest = hashlib.sha256(token.encode()).hexdigest()
        now = time.time()
        self.db.execute("DELETE FROM sessions WHERE expires <= ? OR touched <= ?", (now, now-1800))
        row = self.db.execute("SELECT sessions.*, users.email FROM sessions LEFT JOIN users ON users.id=user_id WHERE digest=?", (digest,)).fetchone()
        if row:
            self.db.execute("UPDATE sessions SET touched=? WHERE digest=?", (now, digest))
        return dict(row) if row else None

    def issue(self, uid=None):
        token = secrets.token_urlsafe(32)
        self.db.execute("INSERT INTO sessions VALUES (?,?,?,?,?)", (
            hashlib.sha256(token.encode()).hexdigest(), uid, secrets.token_urlsafe(32), time.time()+43200, time.time()))
        return token

    def revoke(self, digest):
        self.db.execute("DELETE FROM sessions WHERE digest=?", (digest,))

    def vault(self, uid):
        if not re.fullmatch(r"[0-9a-f]{32}", uid):
            raise ValueError("invalid account id")
        directory = self.root / uid
        if directory.is_symlink():
            raise ValueError("账号目录不能是符号链接")
        directory.mkdir(mode=0o700, exist_ok=True)
        row = self.db.execute('SELECT pw_box FROM users WHERE id=?', (uid,)).fetchone()
        return directory / ('managed.db' if row and row['pw_box'] else 'vault.db')

    def close(self):
        self.db.close()
        self.lockfile.close()
