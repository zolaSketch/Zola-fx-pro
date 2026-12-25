"""Gmail OAuth + vault token storage (Step 9).

The user connects once: Google's standard installed-app flow
(loopback redirect) requests exactly the ``gmail.readonly`` scope.
Tokens (access + refresh + client id/secret from the user's own
credentials.json) are stored as one JSON text entry inside the
encrypted vault — never in plaintext files, never logged.

Google libraries are imported lazily so the app runs fine without
them (local planner, no Gmail) and tests can fake the transport.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from fastbot.gmail.client import GMAIL_READONLY_SCOPE, GmailError, _credentials_to_dict

log = logging.getLogger("fastbot.gmail")

VAULT_KEY = "__gmail_tokens__"


# --------------------------------------------------------------------------
# Vault token storage
# --------------------------------------------------------------------------

def save_tokens(vault, tokens: dict) -> None:
    """Persist the token bundle (JSON) into the encrypted vault."""
    clean = {k: v for k, v in (tokens or {}).items() if v is not None}
    vault.set_entry(VAULT_KEY, "text", json.dumps(clean))


def vault_unlocked(vault) -> bool:
    """Vault.is_locked is a property; tolerate either shape (fakes)."""
    if vault is None:
        return False
    try:
        locked = vault.is_locked
        if callable(locked):
            locked = locked()
        return not locked
    except Exception:
        return False


def load_tokens(vault) -> dict | None:
    if vault is None:
        return None
    try:
        if not vault_unlocked(vault):
            return None
        raw = vault.get_text(VAULT_KEY)
    except Exception:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) and data.get("access_token") else None
    except (ValueError, TypeError):
        return None


def clear_tokens(vault) -> None:
    try:
        vault.delete(VAULT_KEY)
    except Exception:
        pass


def gmail_connected(vault) -> bool:
    return load_tokens(vault) is not None


# --------------------------------------------------------------------------
# Credentials construction (real client)
# --------------------------------------------------------------------------

def build_credentials(tokens: dict):
    """google.oauth2 Credentials from a vault token bundle (lazy import)."""
    from google.oauth2.credentials import Credentials

    return Credentials(
        token=tokens.get("access_token"),
        refresh_token=tokens.get("refresh_token"),
        token_uri=tokens.get("token_uri") or "https://oauth2.googleapis.com/token",
        client_id=tokens.get("client_id"),
        client_secret=tokens.get("client_secret"),
        scopes=[GMAIL_READONLY_SCOPE],
    )


def build_client_from_vault(vault):
    """GoogleGmailClient from vault tokens, or None if not connected.
    Refreshed tokens are written back into the vault automatically."""
    tokens = load_tokens(vault)
    if not tokens:
        return None
    from fastbot.gmail.client import GoogleGmailClient

    creds = build_credentials(tokens)

    def _resave(fresh: dict) -> None:
        merged = {**tokens, **{k: v for k, v in fresh.items() if v is not None}}
        save_tokens(vault, merged)

    return GoogleGmailClient(credentials=creds, on_token_saved=_resave)


# --------------------------------------------------------------------------
# Interactive connect flow (Settings -> Connect Gmail)
# --------------------------------------------------------------------------

def run_oauth_flow(secrets_path: str | Path, vault) -> str:
    """Run the installed-app OAuth flow once; store tokens in the vault;
    return the connected account's email address.

    Opens the user's browser on Google's consent page with the
    readonly scope and listens on a loopback redirect — the standard
    Google desktop-app flow. Raises GmailError with guidance on any
    problem (missing credentials.json, no refresh token granted...).
    """
    secrets_path = Path(secrets_path)
    if not secrets_path.is_file():
        raise GmailError(
            f"Google client secrets file not found: {secrets_path}. "
            "Create an OAuth 'Desktop app' client in Google Cloud Console "
            "(enable the Gmail API), download its credentials.json, and "
            "place it at that path — see USER_GUIDE.md."
        )
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:
        raise GmailError(
            "google-auth-oauthlib is not installed; run: pip install "
            "google-auth-oauthlib google-api-python-client google-auth"
        ) from exc

    flow = InstalledAppFlow.from_client_secrets_file(
        str(secrets_path), scopes=[GMAIL_READONLY_SCOPE])
    try:
        creds = flow.run_local_server(port=0)
    except Exception as exc:
        raise GmailError(f"Google sign-in did not complete: {exc}") from exc

    tokens = _credentials_to_dict(creds)
    # client_id/secret live in the secrets file; keep them with the bundle
    try:
        raw = json.loads(secrets_path.read_text())
        installed = raw.get("installed") or raw.get("web") or {}
        tokens.setdefault("client_id", installed.get("client_id"))
        tokens.setdefault("client_secret", installed.get("client_secret"))
    except Exception:
        pass
    if not tokens.get("refresh_token"):
        raise GmailError(
            "Google did not return a refresh token. Revoke FASTBOT's "
            "access at myaccount.google.com/permissions, then connect again."
        )

    from fastbot.gmail.client import GoogleGmailClient

    client = GoogleGmailClient(credentials=build_credentials(tokens))
    try:
        email = client.profile_email()
    except Exception:
        email = ""
    tokens["email"] = email or None
    save_tokens(vault, tokens)
    log.info("gmail connected (%s)", email or "address unknown")
    return email
