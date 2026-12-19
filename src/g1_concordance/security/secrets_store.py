"""Encrypted local secrets store with passphrase, OS keyring, and explicit headless unlock."""

from __future__ import annotations

import base64
import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

KEYRING_SERVICE = "g1-concordance"


@dataclass(frozen=True)
class UnlockMetadata:
    mode: str  # interactive_passphrase | os_keyring | headless_env | headless_file
    source_description: str


class SecretsStoreError(RuntimeError):
    """Raised when the encrypted secrets store cannot be unlocked or read."""


class LocalSecretsStore:
    """AES-256-GCM encrypted local secrets store.

    Target-system credentials and provider keys are encrypted at rest with a key
    derived via Scrypt from a master passphrase (entered interactively, loaded
    from OS keyring, or supplied explicitly for headless runs). Never stores
    decryption material beside the encrypted file.
    """

    def __init__(self, store_path: Path) -> None:
        self.store_path = store_path
        self._key: bytes | None = None
        self._salt: bytes | None = None
        self._secrets: dict[str, str] = {}
        self.unlock_metadata: UnlockMetadata | None = None

    @property
    def is_unlocked(self) -> bool:
        return self._key is not None

    @staticmethod
    def _derive_key(passphrase: str, salt: bytes) -> bytes:
        kdf = Scrypt(salt=salt, length=32, n=2**14, r=8, p=1)
        return kdf.derive(passphrase.encode("utf-8"))

    def initialize(
        self,
        passphrase: str,
        *,
        save_to_keyring: bool = False,
        keyring_account: str = "default",
    ) -> UnlockMetadata:
        if len(passphrase) < 8:
            raise SecretsStoreError("Master passphrase must be at least 8 characters")
        self._salt = secrets.token_bytes(16)
        self._key = self._derive_key(passphrase, self._salt)
        self._secrets = {}
        self._persist()
        mode = "interactive_passphrase"
        desc = "Initialized with master passphrase"
        if save_to_keyring:
            try:
                import keyring

                keyring.set_password(KEYRING_SERVICE, keyring_account, passphrase)
                mode = "os_keyring"
                desc = f"Stored passphrase in OS keyring ({keyring_account})"
            except Exception:
                # Keyring may be unavailable in headless containers; continue safely
                pass
        self.unlock_metadata = UnlockMetadata(mode=mode, source_description=desc)
        return self.unlock_metadata

    def unlock(self, passphrase: str, *, mode: str = "interactive_passphrase") -> UnlockMetadata:
        if not self.store_path.exists():
            return self.initialize(passphrase)
        envelope = json.loads(self.store_path.read_text(encoding="utf-8"))
        salt = base64.b64decode(envelope["salt_b64"])
        nonce = base64.b64decode(envelope["nonce_b64"])
        ciphertext = base64.b64decode(envelope["ciphertext_b64"])
        key = self._derive_key(passphrase, salt)
        try:
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, None)
        except InvalidTag as exc:
            raise SecretsStoreError("Invalid passphrase or corrupted secrets store") from exc
        self._salt = salt
        self._key = key
        self._secrets = json.loads(plaintext.decode("utf-8"))
        self.unlock_metadata = UnlockMetadata(mode=mode, source_description=f"Unlocked via {mode}")
        return self.unlock_metadata

    def unlock_from_keyring(self, keyring_account: str = "default") -> UnlockMetadata:
        try:
            import keyring

            passphrase = keyring.get_password(KEYRING_SERVICE, keyring_account)
        except Exception as exc:
            raise SecretsStoreError(f"OS keyring unavailable: {exc}") from exc
        if not passphrase:
            raise SecretsStoreError("No passphrase stored in OS keyring")
        return self.unlock(passphrase, mode="os_keyring")

    def unlock_headless(self) -> UnlockMetadata:
        """Explicit opt-in non-interactive unlock for scheduled CLI / container runs."""
        env_pass = os.environ.get("G1C_SECRETS_PASSPHRASE")
        if env_pass:
            return self.unlock(env_pass, mode="headless_env")
        pass_file = os.environ.get("G1C_SECRETS_PASSPHRASE_FILE")
        if pass_file:
            path = Path(pass_file)
            if not path.exists():
                raise SecretsStoreError(f"Headless passphrase file not found: {pass_file}")
            content = path.read_text(encoding="utf-8").strip()
            return self.unlock(content, mode="headless_file")
        raise SecretsStoreError(
            "Headless unlock requested but neither G1C_SECRETS_PASSPHRASE nor "
            "G1C_SECRETS_PASSPHRASE_FILE is set"
        )

    def _persist(self) -> None:
        if self._key is None or self._salt is None:
            raise SecretsStoreError("Secrets store is locked")
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        nonce = secrets.token_bytes(12)
        plaintext = json.dumps(self._secrets, sort_keys=True).encode("utf-8")
        ciphertext = AESGCM(self._key).encrypt(nonce, plaintext, None)
        envelope = {
            "version": 1,
            "kdf": "scrypt",
            "cipher": "AES-256-GCM",
            "salt_b64": base64.b64encode(self._salt).decode("ascii"),
            "nonce_b64": base64.b64encode(nonce).decode("ascii"),
            "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
        }
        self.store_path.write_text(json.dumps(envelope, indent=2), encoding="utf-8")

    def set_secret(self, name: str, value: str) -> None:
        if not self.is_unlocked:
            raise SecretsStoreError("Secrets store is locked")
        self._secrets[name] = value
        self._persist()

    def delete_secret(self, name: str) -> bool:
        if not self.is_unlocked:
            raise SecretsStoreError("Secrets store is locked")
        existed = name in self._secrets
        self._secrets.pop(name, None)
        if existed:
            self._persist()
        return existed

    def list_keys(self) -> list[dict[str, object]]:
        """Write-only metadata listing — never returns plaintext values."""
        if not self.is_unlocked:
            raise SecretsStoreError("Secrets store is locked")
        return [{"name": k, "configured": True} for k in sorted(self._secrets.keys())]

    def resolve(self, secret_ref: str | None) -> str | None:
        """Resolve a secret reference safely.

        Supported formats:
        - ``env:VAR_NAME`` — reads from process environment
        - ``file:/path/to/secret`` — reads trimmed content from secret file
        - ``store:key_name`` or bare ``key_name`` — reads from unlocked local store
        """
        if not secret_ref:
            return None
        if secret_ref.startswith("env:"):
            return os.environ.get(secret_ref[4:])
        if secret_ref.startswith("file:"):
            p = Path(secret_ref[5:])
            return p.read_text(encoding="utf-8").strip() if p.exists() else None
        key_name = secret_ref[6:] if secret_ref.startswith("store:") else secret_ref
        if not self.is_unlocked:
            raise SecretsStoreError(f"Cannot resolve '{secret_ref}': secrets store is locked")
        return self._secrets.get(key_name)
