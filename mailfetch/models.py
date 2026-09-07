"""Kaynaktan bağımsız ortak mesaj modeli."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Message:
    account: str
    message_id: str  # RFC 5322 Message-ID (dedupe anahtarı)
    source_uid: str  # IMAP UID / Graph id
    date_utc: str  # ISO 8601, UTC
    from_name: str = ""
    from_addr: str = ""
    to_addrs: str = ""
    subject: str = ""
    snippet: str = ""
    body: str = ""
    has_attachments: bool = False
    is_read: bool = False
    folder: str = ""
    labels: str = ""
    extra: dict = field(default_factory=dict)

    def as_row(self) -> tuple:
        return (
            self.account,
            self.message_id,
            self.source_uid,
            self.date_utc,
            self.from_name,
            self.from_addr,
            self.to_addrs,
            self.subject,
            self.snippet,
            self.body,
            int(self.has_attachments),
            int(self.is_read),
            self.folder,
            self.labels,
        )
