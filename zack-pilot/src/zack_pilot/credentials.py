# credentials.py — API keys live in Windows Credential Manager, never in plain settings files.
"""Resolution order: environment variable → Windows Credential Manager
(pure ctypes CredWrite/CredRead) → `keyring` library if installed → a
dev-only fallback file (mode 0600, loud warning) for non-Windows testing.
Settings JSON never contains keys."""
from __future__ import annotations

import contextlib
import ctypes
import json
import os
import sys
import threading

SERVICE = "ZackPilot"

PROVIDERS = ("anthropic", "openai", "google", "openrouter", "ollama", "lmstudio", "opencode")


def env_var_name(provider: str) -> str:
    return f"ZACKPILOT_{provider.upper()}_API_KEY"


class CredentialStore:
    def __init__(self, fallback_dir: str | None = None):
        self._lock = threading.Lock()
        self._fallback_dir = fallback_dir or os.path.join(
            os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.local/share"),
            "ZackPilot")
        self.backend = self._detect_backend()
        self.warnings: list[str] = []

    def _detect_backend(self) -> str:
        if sys.platform == "win32":
            return "windows-credential-manager"
        try:
            import keyring  # noqa: F401
            return "keyring"
        except Exception:
            return "dev-fallback-file"

    # ---------- public API ----------
    def set(self, provider: str, key: str) -> None:
        provider = provider.lower()
        if not key or not key.strip():
            raise ValueError("empty key")
        with self._lock:
            if self.backend == "windows-credential-manager":
                self._win_write(provider, key.strip())
            elif self.backend == "keyring":
                import keyring
                keyring.set_password(SERVICE, provider, key.strip())
            else:
                data = self._read_fallback()
                data[provider] = key.strip()
                self._write_fallback(data)
                self.warnings.append(
                    "DEV fallback storage used (not Windows Credential Manager). "
                    "On Windows keys are stored in Credential Manager.")

    def get(self, provider: str) -> str | None:
        provider = provider.lower()
        env = os.environ.get(env_var_name(provider))
        if env:
            return env
        with self._lock:
            try:
                if self.backend == "windows-credential-manager":
                    return self._win_read(provider)
                if self.backend == "keyring":
                    import keyring
                    return keyring.get_password(SERVICE, provider)
                return self._read_fallback().get(provider)
            except Exception:
                return None

    def delete(self, provider: str) -> bool:
        provider = provider.lower()
        with self._lock:
            if self.backend == "windows-credential-manager":
                return self._win_delete(provider)
            if self.backend == "keyring":
                import keyring
                try:
                    keyring.delete_password(SERVICE, provider)
                    return True
                except Exception:
                    return False
            data = self._read_fallback()
            existed = provider in data
            data.pop(provider, None)
            self._write_fallback(data)
            return existed

    def present_providers(self) -> list[str]:
        out = []
        for p in PROVIDERS:
            if self.get(p):
                out.append(p)
        return out

    # ---------- Windows Credential Manager (ctypes) ----------
    def _target(self, provider: str) -> str:
        return f"{SERVICE}/{provider}"

    def _win_write(self, provider: str, key: str) -> None:
        advapi = ctypes.windll.advapi32  # type: ignore[attr-defined]
        blob = key.encode("utf-16-le")

        class CREDENTIAL(ctypes.Structure):
            _fields_ = [("Flags", ctypes.c_ulong), ("Type", ctypes.c_ulong),
                        ("TargetName", ctypes.c_wchar_p), ("Comment", ctypes.c_wchar_p),
                        ("LastWritten", ctypes.c_ulonglong),
                        ("CredentialBlobSize", ctypes.c_ulong),
                        ("CredentialBlob", ctypes.c_void_p),
                        ("Persist", ctypes.c_ulong), ("AttributeCount", ctypes.c_ulong),
                        ("Credentials", ctypes.c_void_p), ("UserName", ctypes.c_wchar_p),
                        ("TargetAlias", ctypes.c_wchar_p), ("TargetType", ctypes.c_ulong),
                        ("CredentialType", ctypes.c_ulong)]

        buf = ctypes.create_string_buffer(blob, len(blob))
        cred = CREDENTIAL()
        cred.Type = 1  # CRED_TYPE_GENERIC
        cred.TargetName = self._target(provider)
        cred.UserName = "api-key"
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = ctypes.cast(buf, ctypes.c_void_p)
        cred.Persist = 2  # CRED_PERSIST_LOCAL_MACHINE
        if not advapi.CredWriteW(ctypes.byref(cred), 0):
            raise OSError(f"CredWriteW failed, Windows error {ctypes.get_last_error()}")
        self._keepalive = buf  # buffer must outlive the call only; write is synchronous

    def _win_read(self, provider: str) -> str | None:
        advapi = ctypes.windll.advapi32  # type: ignore[attr-defined]

        class CREDENTIAL(ctypes.Structure):
            _fields_ = [("Flags", ctypes.c_ulong), ("Type", ctypes.c_ulong),
                        ("TargetName", ctypes.c_wchar_p), ("Comment", ctypes.c_wchar_p),
                        ("LastWritten", ctypes.c_ulonglong),
                        ("CredentialBlobSize", ctypes.c_ulong),
                        ("CredentialBlob", ctypes.c_void_p),
                        ("Persist", ctypes.c_ulong), ("AttributeCount", ctypes.c_ulong),
                        ("Credentials", ctypes.c_void_p), ("UserName", ctypes.c_wchar_p),
                        ("TargetAlias", ctypes.c_wchar_p), ("TargetType", ctypes.c_ulong),
                        ("CredentialType", ctypes.c_ulong)]

        ptr = ctypes.c_void_p()
        if not advapi.CredReadW(self._target(provider), 1, 0, ctypes.byref(ptr)):
            return None
        try:
            cred = ctypes.cast(ptr, ctypes.POINTER(CREDENTIAL)).contents
            raw = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
            return raw.decode("utf-16-le", errors="ignore") or None
        finally:
            advapi.CredFree(ptr)

    def _win_delete(self, provider: str) -> bool:
        advapi = ctypes.windll.advapi32  # type: ignore[attr-defined]
        return bool(advapi.CredDeleteW(self._target(provider), 1, 0))

    # ---------- dev fallback (non-Windows tests only) ----------
    def _fallback_path(self) -> str:
        return os.path.join(self._fallback_dir, "credentials.dev.json")

    def _read_fallback(self) -> dict:
        try:
            with open(self._fallback_path(), encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _write_fallback(self, data: dict) -> None:
        os.makedirs(self._fallback_dir, exist_ok=True)
        path = self._fallback_path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        with contextlib.suppress(Exception):
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
