"""Encrypted personal-data vault (Step 5).

Security design — boring, standard, library-provided cryptography only:

- Key derivation: PBKDF2-HMAC-SHA256, 600,000 iterations (OWASP 2023+
  guidance), 16-byte random salt per vault (re-salted on password change).
- Encryption: AES-256-GCM (``cryptography``'s ``AESGCM``) with a fresh
  random 12-byte nonce per save, associated data binding the file format.
- File format: a small JSON header (version/KDF params/salt/nonce) plus
  base64 ciphertext. Plaintext (entries incl. base64 photo bytes) never
  touches disk, logs, or environment variables.
- Master password: typed once at app start, kept only in memory as a
  zeroable bytearray key; ``lock()`` zeroes it and drops all entries.
- Idle auto-lock: after ``idle_timeout_s`` seconds without vault activity
  the vault locks itself on next access (and via ``check_idle()`` for
  timer-driven UIs).

Entry kinds: ``name``, ``email``, ``password``, ``dob``, ``photo``,
``text``. Photo entries store the file bytes (encrypted, base64 inside the
ciphertext payload) plus the original filename (metadata only).
"""
from __future__ import annotations

import base64
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

log = logging.getLogger("fastbot.vault")

_FORMAT = "fastbot-vault"
_VERSION = 1
_ASSOCIATED_DATA = b"fastbot-vault-v1"
_KDF_ITERATIONS = 600_000
_SALT_BYTES = 16
_NONCE_BYTES = 12
ENTRY_KINDS = ("name", "email", "password", "dob", "photo", "text")


class VaultError(Exception):
    """Vault usage error (never carries secret values in its message)."""


class VaultUnlockError(VaultError):
    """Wrong master password or corrupted vault file."""


class VaultLockedError(VaultError):
    """Vault is locked (never unlocked, locked, or idle-expired)."""


@dataclass
class VaultEntry:
    key: str
    kind: str
    value: str | None = None  # text-like kinds
    filename: str | None = None  # photo metadata
    photo_data: bytes | None = None  # photo bytes (decrypted, in memory only)


def _derive_key(password: str, salt: bytes, iterations: int) -> bytearray:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations)
    return bytearray(kdf.derive(password.encode("utf-8")))


class Vault:
    def __init__(self, path: str | Path, idle_timeout_s: float | None = None) -> None:
        self.path = Path(path)
        self.idle_timeout_s = idle_timeout_s
        self._salt: bytes | None = None
        self._iterations: int = _KDF_ITERATIONS
        self._key: bytearray | None = None
        self._entries: dict[str, VaultEntry] | None = None
        self._last_activity: float | None = None

    # -- lifecycle -----------------------------------------------------------

    @classmethod
    def create(
        cls,
        path: str | Path,
        master_password: str,
        idle_timeout_s: float | None = None,
        overwrite: bool = False,
    ) -> "Vault":
        if not master_password:
            raise VaultError("master password must not be empty")
        vault = cls(path, idle_timeout_s=idle_timeout_s)
        if vault.path.exists() and not overwrite:
            raise VaultError("vault file already exists (open it instead of creating)")
        vault._salt = os.urandom(_SALT_BYTES)
        vault._iterations = _KDF_ITERATIONS
        vault._key = _derive_key(master_password, vault._salt, vault._iterations)
        vault._entries = {}
        vault._touch_activity()
        vault.save()
        log.info("vault created")
        return vault

    @classmethod
    def open(cls, path: str | Path, idle_timeout_s: float | None = None) -> "Vault":
        """Load vault *metadata* (unlocked=False until :meth:`unlock`)."""
        vault = cls(path, idle_timeout_s=idle_timeout_s)
        if not vault.path.is_file():
            raise VaultError("vault file does not exist (create it first)")
        try:
            header = json.loads(vault.path.read_text(encoding="utf-8"))
            vault._salt = base64.b64decode(header["salt"])
            vault._iterations = int(header["iterations"])
        except (KeyError, ValueError, TypeError) as exc:
            raise VaultUnlockError("vault file is corrupted or not a FASTBOT vault") from exc
        return vault

    def unlock(self, master_password: str) -> None:
        if self._salt is None:
            raise VaultError("vault was not opened/created before unlock")
        if not master_password:
            raise VaultUnlockError("empty master password")
        key = _derive_key(master_password, self._salt, self._iterations)
        try:
            header = json.loads(self.path.read_text(encoding="utf-8"))
            nonce = base64.b64decode(header["nonce"])
            ciphertext = base64.b64decode(header["ciphertext"])
            plaintext = AESGCM(bytes(key)).decrypt(nonce, ciphertext, _ASSOCIATED_DATA)
            payload = json.loads(plaintext.decode("utf-8"))
        except (InvalidTag, KeyError, ValueError):
            for i in range(len(key)):
                key[i] = 0
            raise VaultUnlockError("wrong master password or corrupted vault") from None
        self._key = key
        self._entries = {}
        for entry_key, raw in payload.get("entries", {}).items():
            photo_b64 = raw.get("photo_b64")
            self._entries[entry_key] = VaultEntry(
                key=entry_key,
                kind=raw.get("kind", "text"),
                value=raw.get("value"),
                filename=raw.get("filename"),
                photo_data=base64.b64decode(photo_b64) if photo_b64 else None,
            )
        self._touch_activity()
        log.info("vault unlocked")

    def lock(self) -> None:
        if self._key is not None:
            for i in range(len(self._key)):
                self._key[i] = 0
        self._key = None
        self._entries = None
        self._last_activity = None
        log.info("vault locked")

    @property
    def is_locked(self) -> bool:
        return self._key is None or self._entries is None

    # -- idle handling ---------------------------------------------------------

    def _touch_activity(self) -> None:
        self._last_activity = time.monotonic()

    def touch(self) -> None:
        """Register activity (entries access does this automatically)."""
        self._require_unlocked()
        self._touch_activity()

    def check_idle(self) -> bool:
        """Lock if idle-expired. Returns True if this call locked the vault."""
        if self.is_locked or not self.idle_timeout_s:
            return False
        if self._last_activity is not None and (time.monotonic() - self._last_activity) > self.idle_timeout_s:
            self.lock()
            return True
        return False

    def _require_unlocked(self) -> dict[str, VaultEntry]:
        if self.is_locked:
            raise VaultLockedError("vault is locked (unlock with the master password first)")
        if self.check_idle():
            raise VaultLockedError("vault auto-locked after idle timeout")
        self._touch_activity()
        assert self._entries is not None
        return self._entries

    # -- persistence -----------------------------------------------------------

    def save(self) -> None:
        entries = self._require_unlocked()
        if self._salt is None or self._key is None:  # pragma: no cover - defensive
            raise VaultLockedError("vault is locked")
        payload = {
            "entries": {
                key: {
                    "kind": entry.kind,
                    "value": entry.value,
                    "filename": entry.filename,
                    "photo_b64": base64.b64encode(entry.photo_data).decode("ascii") if entry.photo_data else None,
                }
                for key, entry in entries.items()
            }
        }
        plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        nonce = os.urandom(_NONCE_BYTES)
        ciphertext = AESGCM(bytes(self._key)).encrypt(nonce, plaintext, _ASSOCIATED_DATA)
        header = {
            "format": _FORMAT,
            "version": _VERSION,
            "kdf": "PBKDF2-HMAC-SHA256",
            "iterations": self._iterations,
            "salt": base64.b64encode(self._salt).decode("ascii"),
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(header, indent=2), encoding="utf-8")
        os.replace(tmp_path, self.path)

    def change_password(self, new_master_password: str) -> None:
        self._require_unlocked()
        if not new_master_password:
            raise VaultError("master password must not be empty")
        self._salt = os.urandom(_SALT_BYTES)
        self._key = _derive_key(new_master_password, self._salt, self._iterations)
        self.save()
        log.info("vault master password changed")

    # -- entries ---------------------------------------------------------------

    def list_entries(self) -> list[dict]:
        """Metadata only ({key, kind, filename}) — never values."""
        entries = self._require_unlocked()
        return [
            {"key": e.key, "kind": e.kind, "filename": e.filename}
            for e in sorted(entries.values(), key=lambda item: item.key)
        ]

    def keys(self) -> list[str]:
        return [meta["key"] for meta in self.list_entries()]

    def get(self, key: str) -> str | bytes:
        """Secret value for a text kind, or photo bytes for kind=photo."""
        entries = self._require_unlocked()
        try:
            entry = entries[key]
        except KeyError:
            raise VaultError(f"no vault entry named {key!r}") from None
        if entry.kind == "photo":
            return entry.photo_data or b""
        return entry.value or ""

    def get_text(self, key: str) -> str:
        entries = self._require_unlocked()
        try:
            entry = entries[key]
        except KeyError:
            raise VaultError(f"no vault entry named {key!r}") from None
        if entry.kind == "photo":
            raise VaultError(f"vault entry {key!r} is a photo, not text")
        return entry.value or ""

    def set_entry(
        self,
        key: str,
        kind: str,
        value: str | None = None,
        photo_bytes: bytes | None = None,
        filename: str | None = None,
    ) -> None:
        entries = self._require_unlocked()
        if not key or not key.strip():
            raise VaultError("entry key must not be empty")
        if kind not in ENTRY_KINDS:
            raise VaultError(f"unknown entry kind {kind!r} (expected one of {ENTRY_KINDS})")
        if kind == "photo" and photo_bytes is None:
            raise VaultError("photo entries require photo_bytes")
        entries[key] = VaultEntry(
            key=key,
            kind=kind,
            value=None if kind == "photo" else (value or ""),
            filename=filename,
            photo_data=photo_bytes if kind == "photo" else None,
        )
        self.save()
        log.info("vault entry saved")  # key name/value deliberately not logged

    def add_photo_file(self, key: str, file_path: str | Path) -> None:
        path = Path(file_path)
        data = path.read_bytes()
        self.set_entry(key, "photo", photo_bytes=data, filename=path.name)

    def delete(self, key: str) -> None:
        entries = self._require_unlocked()
        if key not in entries:
            raise VaultError(f"no vault entry named {key!r}")
        del entries[key]
        self.save()
        log.info("vault entry deleted")


def unlock_vault_at_start(
    path: str | Path, master_password: str, idle_timeout_s: float | None = None
) -> Vault:
    """App-start flow: open+unlock an existing vault, or create a new one
    on first run. The password is prompted once by the caller and never
    stored anywhere."""
    if Path(path).is_file():
        vault = Vault.open(path, idle_timeout_s=idle_timeout_s)
        vault.unlock(master_password)
        return vault
    return Vault.create(path, master_password, idle_timeout_s=idle_timeout_s)
