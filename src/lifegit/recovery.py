"""Versioned account-bound envelopes using cryptography's AES-GCM and scrypt."""

import base64
import json
import os
from pathlib import Path
import stat

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt


def encode(value):
    return base64.b64encode(value).decode('ascii')


def decode(value):
    return base64.b64decode(value, validate=True)


def password_key(password, salt):
    return Scrypt(salt=salt, length=32, n=2**17, r=8, p=1).derive(password.encode())


def seal(key, secret, uid, purpose):
    nonce = os.urandom(12)
    aad = f'lifegit:v1:{uid}:{purpose}'.encode()
    return encode(nonce + AESGCM(key).encrypt(nonce, secret.encode(), aad))


def unseal(key, envelope, uid, purpose):
    raw = decode(envelope)
    return AESGCM(key).decrypt(raw[:12], raw[12:], f'lifegit:v1:{uid}:{purpose}'.encode()).decode()


def protect(password, secret, uid):
    salt = os.urandom(16)
    return json.dumps({'v': 1, 'salt': encode(salt),
                       'box': seal(password_key(password, salt), secret, uid, 'password')})


def reveal(password, envelope, uid):
    data = json.loads(envelope)
    if data['v'] != 1 or len(decode(data['salt'])) != 16:
        raise ValueError('unsupported password envelope')
    return unseal(password_key(password, decode(data['salt'])), data['box'], uid, 'password')


class RecoveryKeys:
    """An explicit external 0600 keyring; never create a key beside user databases."""

    def __init__(self, path, root):
        path = Path(path).expanduser().absolute()
        root = Path(root).resolve()
        if path.is_symlink() or path.resolve().is_relative_to(root):
            raise ValueError('恢复密钥必须位于账号数据目录之外且不能是符号链接')
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as source:
            mode = os.fstat(source.fileno())
            # systemd may expose credentials as root:root 0440 on a read-only mount.
            systemd_credential = (path.is_relative_to(Path('/run/credentials'))
                and mode.st_uid == 0 and mode.st_gid == 0 and stat.S_IMODE(mode.st_mode) == 0o440
                and bool(os.fstatvfs(source.fileno()).f_flag & os.ST_RDONLY))
            if not stat.S_ISREG(mode.st_mode) or mode.st_mode & 0o077 and not systemd_credential:
                raise ValueError('恢复密钥文件权限必须为 0600 或 0400')
            data = json.load(source)
        self.active = data['active']
        self.keys = {name: decode(value) for name, value in data['keys'].items()}
        if self.active not in self.keys or any(len(k) != 32 for k in self.keys.values()):
            raise ValueError('无效恢复密钥环')

    def wrap(self, uid, secret):
        return json.dumps({'v': 1, 'kid': self.active,
                           'box': seal(self.keys[self.active], secret, uid, 'recovery:'+self.active)})

    def unwrap(self, uid, envelope):
        data = json.loads(envelope)
        if data['v'] != 1:
            raise ValueError('unsupported recovery envelope')
        return unseal(self.keys[data['kid']], data['box'], uid, 'recovery:'+data['kid'])
