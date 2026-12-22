"""Linux service secrets encrypted with a systemd-delivered master credential."""

import hashlib
import json
import os
from pathlib import Path
import tempfile

from cryptography.fernet import Fernet, InvalidToken

from .store import StoreError


class ServerSecrets:
    available = True
    name = "服务器加密凭据库"

    def __init__(self, path, master_key_path):
        self.path = Path(path)
        if self.path.is_symlink():
            raise StoreError("凭据文件不能使用符号链接。")
        try:
            self.cipher = Fernet(Path(master_key_path).read_bytes().strip())
        except (OSError, ValueError) as exc:
            raise StoreError("无法读取 systemd 主凭据。") from exc

    @staticmethod
    def account(path):
        return hashlib.sha256(str(path.resolve()).encode()).hexdigest()

    def _read(self):
        if not self.path.exists():
            return {}
        try:
            result = json.loads(self.cipher.decrypt(self.path.read_bytes()))
            if not isinstance(result, dict):
                raise ValueError("invalid secret store")
            return result
        except (OSError, ValueError, InvalidToken) as exc:
            raise StoreError("无法读取服务器加密凭据。") from exc

    def _write(self, data):
        # The temporary file receives ciphertext only, never JSON or a passphrase.
        encrypted = self.cipher.encrypt(json.dumps(data, ensure_ascii=False).encode())
        fd, temporary = tempfile.mkstemp(prefix=".credentials-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(encrypted)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def clients(self, path):
        return self._read().get(self.account(path), {}).get("clients", {})

    def save_clients(self, path, clients):
        data = self._read()
        data.setdefault(self.account(path), {})["clients"] = clients
        self._write(data)

    def remember(self, path, passphrase):
        data = self._read()
        data.setdefault(self.account(path), {})["passphrase"] = passphrase
        self._write(data)

    def recall(self, path):
        value = self._read().get(self.account(path), {}).get("passphrase")
        if not value:
            raise StoreError("数据库口令尚未托管，请在网页完成首次配对。")
        return value

    def forget(self, path):
        data = self._read()
        data.pop(self.account(path), None)
        self._write(data)
