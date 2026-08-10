"""Mail kaynakları: Gmail (IMAP), Outlook/Hotmail (IMAP) ve Microsoft Graph."""

from __future__ import annotations

from ..config import Account, ConfigError
from .base import Source
from .gmail_imap import GmailIMAPSource
from .graph import GraphSource
from .outlook_imap import OutlookIMAPSource

SOURCES: dict[str, type[Source]] = {
    "gmail_imap": GmailIMAPSource,
    "outlook_imap": OutlookIMAPSource,
    "graph": GraphSource,
}


def build_source(account: Account, store) -> Source:
    cls = SOURCES.get(account.type)
    if cls is None:
        raise ConfigError(f"Bilinmeyen hesap tipi: {account.type}")
    return cls(account, store)


__all__ = ["Source", "GmailIMAPSource", "OutlookIMAPSource", "GraphSource", "SOURCES", "build_source"]
