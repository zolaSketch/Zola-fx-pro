"""Gmail connection (Step 9): read-only mailbox access for verification
codes/links and client-message drafts.

Safety shape: the only OAuth scope ever requested is
``gmail.readonly`` — Google itself makes it impossible for this app to
send, delete or modify mail. The client classes deliberately expose no
send/delete/modify methods at all. Access tokens live in the encrypted
vault (Step 5), never in plaintext.
"""
from fastbot.gmail.client import (
    GMAIL_READONLY_SCOPE,
    FakeGmailClient,
    GmailError,
    GoogleGmailClient,
    MailMessage,
)
from fastbot.gmail.mailbox import (
    MailRouter,
    detect_email_need,
    extract_codes,
    extract_links,
    find_code_field,
    instruction_needs_email,
)

__all__ = [
    "GMAIL_READONLY_SCOPE",
    "FakeGmailClient",
    "GmailError",
    "GoogleGmailClient",
    "MailMessage",
    "MailRouter",
    "detect_email_need",
    "extract_codes",
    "extract_links",
    "find_code_field",
    "instruction_needs_email",
]
