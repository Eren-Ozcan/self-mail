"""Hotmail/Outlook.com - IMAP + app password.

Microsoft disabled IMAP basic auth for work/school (Exchange Online) accounts,
but on consumer outlook.com/hotmail.com accounts IMAP still works with an app
password (obtained from account.live.com/proofs/AppPassword while Two-Step
Verification is on) - no Graph/OAuth needed.
"""

from __future__ import annotations

from .gmail_imap import GmailIMAPSource


class OutlookIMAPSource(GmailIMAPSource):
    HOST = "outlook.office365.com"
    PORT = 993
