"""Local console authentication: salted Scrypt password hashing & HMAC session tokens."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path


class ConsoleAuthManager:
    """Manages the local Setup Console access token/password set on first run."""

    def __init__(self, auth_file: Path) -> None:
        self.auth_file = auth_file
        self._session_secret = secrets.token_bytes(32)

    @property
    def is_initialized(self) -> bool:
        return self.auth_file.exists()

    @staticmethod
    def _hash_secret(secret: str, salt: bytes) -> bytes:
        return hashlib.scrypt(secret.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)

    def initialize(self, access_secret: str) -> None:
        if len(access_secret) < 8:
            raise ValueError("Console access token/password must be at least 8 characters")
        salt = secrets.token_bytes(16)
        digest = self._hash_secret(access_secret, salt)
        self.auth_file.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "version": 1,
            "kdf": "scrypt",
            "salt_b64": base64.b64encode(salt).decode("ascii"),
            "hash_b64": base64.b64encode(digest).decode("ascii"),
            "session_key_b64": base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
        }
        self.auth_file.write_text(json.dumps(record, indent=2), encoding="utf-8")

    def _load(self) -> dict[str, str]:
        return json.loads(self.auth_file.read_text(encoding="utf-8"))

    def verify_secret(self, candidate: str) -> bool:
        if not self.is_initialized:
            return False
        record = self._load()
        salt = base64.b64decode(record["salt_b64"])
        expected = base64.b64decode(record["hash_b64"])
        actual = self._hash_secret(candidate, salt)
        return hmac.compare_digest(actual, expected)

    def _signing_key(self) -> bytes:
        if self.is_initialized:
            return base64.b64decode(self._load()["session_key_b64"])
        return self._session_secret

    def issue_session_token(self, ttl_seconds: int = 43200) -> str:
        exp = int(time.time()) + ttl_seconds
        nonce = secrets.token_hex(12)
        payload = f"{exp}.{nonce}".encode("ascii")
        sig = hmac.new(self._signing_key(), payload, hashlib.sha256).hexdigest()
        return f"{exp}.{nonce}.{sig}"

    def verify_session_token(self, token: str | None) -> bool:
        if not token:
            return False
        parts = token.split(".")
        if len(parts) != 3:
            return False
        exp_str, nonce, provided_sig = parts
        try:
            exp = int(exp_str)
        except ValueError:
            return False
        if exp < int(time.time()):
            return False
        payload = f"{exp_str}.{nonce}".encode("ascii")
        expected_sig = hmac.new(self._signing_key(), payload, hashlib.sha256).hexdigest()
        return hmac.compare_digest(provided_sig, expected_sig)
