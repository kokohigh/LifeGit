"""Explicit macOS Keychain backend. Never fall back to files or model input."""

import hashlib
import json
import sys

from .store import StoreError


class MacKeychain:
    @property
    def available(self):
        return sys.platform == "darwin"

    @staticmethod
    def account(path):
        return hashlib.sha256(str(path.resolve()).encode()).hexdigest()

    def _backend(self):
        if not self.available:
            raise StoreError("持久配对目前需要 macOS 钥匙串。")
        from keyring.backends.macOS import Keyring
        return Keyring()

    def clients(self, path):
        try:
            raw = self._backend().get_password("LifeGit.clients.v1", self.account(path))
            return json.loads(raw) if raw else {}
        except Exception as exc:
            raise StoreError("无法读取系统钥匙串中的客户端身份。") from exc

    def save_clients(self, path, clients):
        try:
            self._backend().set_password("LifeGit.clients.v1", self.account(path),
                                         json.dumps(clients, ensure_ascii=False))
        except Exception as exc:
            raise StoreError("无法保存客户端身份到系统钥匙串。") from exc

    def remember(self, path, passphrase):
        try:
            self._backend().set_password("LifeGit.vault.v1", self.account(path), passphrase)
        except Exception as exc:
            raise StoreError("无法将数据库口令保存到系统钥匙串。") from exc

    def recall(self, path):
        try:
            value = self._backend().get_password("LifeGit.vault.v1", self.account(path))
            if not value:
                raise ValueError("missing key")
            return value
        except Exception as exc:
            raise StoreError("无法从系统钥匙串解锁数据库。请在本地界面重新配对。") from exc

    def forget(self, path):
        try:
            backend = self._backend()
            for service in ("LifeGit.vault.v1", "LifeGit.clients.v1"):
                if backend.get_password(service, self.account(path)) is not None:
                    backend.delete_password(service, self.account(path))
        except Exception as exc:
            raise StoreError("无法删除钥匙串配对信息。") from exc
