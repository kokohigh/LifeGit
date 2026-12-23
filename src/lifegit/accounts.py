"""Account identity and revocable sessions; vault passwords are never login passwords."""

import hashlib
import fcntl
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError


class AuthenticationError(ValueError):
    pass


class RateLimited(AuthenticationError):
    pass


class Accounts:
    def __init__(self, root):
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
            raise ValueError("账号目录正被使用；离线迁移前请停止账号服务") from None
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

    def register(self, email, password):
        email = self.email(email)
        if not isinstance(password, str) or not 12 <= len(password) <= 1024:
            raise AuthenticationError("账号密码需要 12–1024 个字符")
        uid = secrets.token_hex(16)
        try:
            self.db.execute("INSERT INTO users VALUES (?,?,?)", (uid, email, self.hasher.hash(password)))
        except sqlite3.IntegrityError:
            raise AuthenticationError("无法注册此邮箱，请尝试登录") from None
        return uid

    def login(self, email, password):
        email = self.email(email)
        if not isinstance(password, str) or len(password) > 1024:
            raise AuthenticationError("邮箱或密码错误")
        user = self.db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        try:
            self.hasher.verify(user["password"] if user else self.dummy, password)
        except VerificationError:
            raise AuthenticationError("邮箱或密码错误") from None
        if not user:
            raise AuthenticationError("邮箱或密码错误")
        if self.hasher.check_needs_rehash(user["password"]):
            self.db.execute("UPDATE users SET password=? WHERE id=?", (self.hasher.hash(password), user["id"]))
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
        return directory / "vault.db"

    def close(self):
        self.db.close()
        self.lockfile.close()
