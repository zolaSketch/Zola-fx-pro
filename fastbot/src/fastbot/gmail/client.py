"""Gmail API clients (Step 9) — read-only by construction.

``GoogleGmailClient`` talks to the official Gmail API
(googleapiclient) with credentials whose only scope is
``https://www.googleapis.com/auth/gmail.readonly``.
``FakeGmailClient`` is an in-memory mailbox with the same interface,
used by the demo, tests and benchmarks (its ``inject`` simulates a push
notification arriving).

There are deliberately NO send/delete/modify methods anywhere in this
module — with the readonly scope Google would reject them anyway, and
not having them means the app *cannot* grow such a path by accident.
"""
from __future__ import annotations

import base64
import html
import logging
import re
from dataclasses import dataclass, field
from email.utils import parseaddr

log = logging.getLogger("fastbot.gmail")

GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


class GmailError(RuntimeError):
    pass


@dataclass
class MailMessage:
    id: str
    sender: str = ""          # raw From header
    subject: str = ""
    body_text: str = ""
    snippet: str = ""
    timestamp: float = 0.0    # epoch seconds (Gmail internalDate)
    labels: tuple = ()
    thread_id: str = ""

    @property
    def sender_domain(self) -> str:
        _, addr = parseaddr(self.sender or "")
        addr = (addr or self.sender or "").strip().lower()
        return addr.rsplit("@", 1)[-1].strip("<> ") if "@" in addr else ""

    @property
    def sender_name(self) -> str:
        name, _ = parseaddr(self.sender or "")
        return (name or "").strip()


def _decode_b64url(data: str) -> str:
    if not data:
        return ""
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode(
            "utf-8", "replace")
    except Exception:
        return ""


def _strip_html(text: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _walk_payload(payload: dict, bodies: dict) -> None:
    mime = (payload.get("mimeType") or "").lower()
    data = ((payload.get("body") or {}).get("data")) or ""
    if data:
        if mime == "text/plain":
            bodies.setdefault("plain", _decode_b64url(data))
        elif mime == "text/html":
            bodies.setdefault("html", _decode_b64url(data))
    for part in payload.get("parts") or []:
        _walk_payload(part, bodies)


def parse_gmail_message(raw: dict) -> MailMessage:
    """Gmail API message resource (format=full) -> MailMessage (pure)."""
    payload = raw.get("payload") or {}
    headers = {h.get("name", "").lower(): h.get("value", "")
               for h in payload.get("headers") or []}
    bodies: dict = {}
    _walk_payload(payload, bodies)
    body = bodies.get("plain") or _strip_html(bodies.get("html", ""))
    try:
        ts = int(raw.get("internalDate") or 0) / 1000.0
    except (TypeError, ValueError):
        ts = 0.0
    return MailMessage(
        id=str(raw.get("id") or ""),
        sender=headers.get("from", ""),
        subject=headers.get("subject", ""),
        body_text=body,
        snippet=raw.get("snippet", "") or "",
        timestamp=ts,
        labels=tuple(raw.get("labelIds") or ()),
        thread_id=str(raw.get("threadId") or ""),
    )


class FakeGmailClient:
    """In-memory mailbox for demo/tests/benchmarks.

    ``inject`` simulates a Gmail push notification: listeners are called
    immediately (with ``notify=False`` the message is only findable via
    polling, which exercises the watcher fallback).
    """

    def __init__(self) -> None:
        self._messages: list[MailMessage] = []
        self._listeners: list = []
        self._counter = 0
        self.sent_count = 0  # always 0: this client cannot send (by design)

    # -- test/demo surface ---------------------------------------------------
    def add_listener(self, callback) -> None:
        self._listeners.append(callback)

    def inject(self, sender: str, subject: str, body: str = "", *,
               timestamp: float | None = None, notify: bool = True) -> MailMessage:
        import time

        self._counter += 1
        msg = MailMessage(
            id=f"fake-{self._counter}",
            sender=sender,
            subject=subject,
            body_text=body,
            snippet=body[:120],
            timestamp=time.time() if timestamp is None else timestamp,
            labels=("INBOX",),
            thread_id=f"fake-t{self._counter}",
        )
        self._messages.append(msg)
        if notify:
            for cb in list(self._listeners):
                cb(msg)
        return msg

    # -- GmailClient interface ------------------------------------------------
    def list_messages(self, since_ts: float = 0.0, limit: int = 20,
                      query: str | None = None) -> list[MailMessage]:
        msgs = [m for m in self._messages if m.timestamp >= since_ts]
        return list(reversed(msgs[-limit:]))

    def get_message(self, message_id: str) -> MailMessage | None:
        for m in self._messages:
            if m.id == message_id:
                return m
        return None

    def latest_history_id(self) -> str:
        return str(len(self._messages))

    def history_since(self, history_id: str) -> tuple[list[MailMessage], str]:
        try:
            start = int(history_id or 0)
        except ValueError:
            start = 0
        return list(self._messages[start:]), str(len(self._messages))

    def watch(self, topic: str, webhook_url: str):
        return None  # fake push is delivered via listeners instead

    def unwatch(self) -> None:
        pass

    def profile_email(self) -> str:
        return "demo.user@example.com"


class GoogleGmailClient:
    """Real Gmail API client (readonly). All network calls are sync
    googleapiclient calls — callers in async code use asyncio.to_thread.

    ``service`` may be injected (tests pass a fake service object with
    the same users().messages()... shape); otherwise it is built from
    ``credentials`` lazily on first use.
    """

    def __init__(self, credentials=None, service=None, on_token_saved=None) -> None:
        self._credentials = credentials
        self._service = service
        self._on_token_saved = on_token_saved  # callable(credentials_dict)

    # -- internals ------------------------------------------------------------
    def _svc(self):
        if self._service is None:
            if self._credentials is None:
                raise GmailError("no Google credentials configured")
            from googleapiclient.discovery import build

            self._service = build("gmail", "v1", credentials=self._credentials,
                                  cache_discovery=False)
        return self._service

    def _ensure_fresh_token(self) -> None:
        creds = self._credentials
        if creds is None:
            return
        try:
            expired = getattr(creds, "expired", False)
        except Exception:
            expired = False
        if expired and getattr(creds, "refresh_token", None):
            from google.auth.transport.requests import Request

            creds.refresh(Request())
            if self._on_token_saved is not None:
                try:
                    self._on_token_saved(_credentials_to_dict(creds))
                except Exception:
                    log.warning("gmail token re-save failed", exc_info=True)

    # -- GmailClient interface --------------------------------------------------
    def list_messages(self, since_ts: float = 0.0, limit: int = 20,
                      query: str | None = None) -> list[MailMessage]:
        self._ensure_fresh_token()
        q = f"after:{int(since_ts)}" if since_ts else ""
        if query:
            q = f"{q} {query}".strip()
        resp = (self._svc().users().messages()
                .list(userId="me", labelIds=["INBOX"], q=q or None,
                      maxResults=int(limit))
                .execute())
        out: list[MailMessage] = []
        for ref in resp.get("messages") or []:
            msg = self.get_message(ref.get("id", ""))
            if msg is not None:
                out.append(msg)
        return out

    def get_message(self, message_id: str) -> MailMessage | None:
        if not message_id:
            return None
        self._ensure_fresh_token()
        raw = (self._svc().users().messages()
               .get(userId="me", id=message_id, format="full")
               .execute())
        return parse_gmail_message(raw)

    def latest_history_id(self) -> str:
        self._ensure_fresh_token()
        profile = self._svc().users().getProfile(userId="me").execute()
        return str(profile.get("historyId") or "0")

    def history_since(self, history_id: str) -> tuple[list[MailMessage], str]:
        self._ensure_fresh_token()
        resp = (self._svc().users().history()
                .list(userId="me", startHistoryId=str(history_id),
                      labelId="INBOX", maxResults=100)
                .execute())
        msgs: list[MailMessage] = []
        seen: set[str] = set()
        for record in resp.get("history") or []:
            for ref in record.get("messages") or []:
                mid = ref.get("id", "")
                if mid and mid not in seen:
                    seen.add(mid)
                    msg = self.get_message(mid)
                    if msg is not None:
                        msgs.append(msg)
        return msgs, str(resp.get("historyId") or history_id)

    def watch(self, topic: str, webhook_url: str):
        """Register a Pub/Sub push subscription (users.watch). Returns
        the expiration epoch ms. Requires `topic` like
        'projects/<proj>/topics/<topic>' and a reachable webhook_url."""
        self._ensure_fresh_token()
        resp = (self._svc().users()
                .watch(userId="me", body={"topicName": topic,
                                          "labelIds": ["INBOX"]})
                .execute())
        return resp

    def unwatch(self) -> None:
        self._ensure_fresh_token()
        try:
            self._svc().users().stop(userId="me").execute()
        except Exception:
            log.debug("gmail unwatch failed (already stopped?)", exc_info=True)

    def profile_email(self) -> str:
        self._ensure_fresh_token()
        profile = self._svc().users().getProfile(userId="me").execute()
        return str(profile.get("emailAddress") or "")


def _credentials_to_dict(creds) -> dict:
    expiry = getattr(creds, "expiry", None)
    return {
        "access_token": getattr(creds, "token", None),
        "refresh_token": getattr(creds, "refresh_token", None),
        "token_uri": getattr(creds, "token_uri", None),
        "client_id": getattr(creds, "client_id", None),
        "client_secret": getattr(creds, "client_secret", None),
        "expiry": expiry.isoformat() if expiry is not None else None,
        "scopes": list(getattr(creds, "scopes", None) or [GMAIL_READONLY_SCOPE]),
    }
