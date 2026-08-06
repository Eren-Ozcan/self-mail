"""Kaynak arayüzü + ortak yardımcılar."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from ..config import Account
from ..models import Message
from ..store import Store

_WS = re.compile(r"\s+")
_TAG = re.compile(r"<[^>]+>")


class SourceError(Exception):
    """Kullanıcıya gösterilebilir kaynak hatası (kimlik, ağ, kota...)."""


class Source:
    """Tüm mail kaynaklarının uyduğu sözleşme."""

    def __init__(self, account: Account, store: Store):
        self.account = account
        self.store = store

    @property
    def name(self) -> str:
        return self.account.name

    def check(self) -> str:
        """Bağlantı/kimlik testi. Kısa bir durum metni döner, hata varsa SourceError."""
        raise NotImplementedError

    def fetch(
        self,
        *,
        limit: int | None = None,
        since_days: int | None = None,
        reset: bool = False,
    ) -> list[Message]:
        """Son senkrondan bu yana gelen mesajları döner (artımlı)."""
        raise NotImplementedError

    def authenticate(self) -> str:
        """Etkileşimli yetkilendirme gerektiren kaynaklar için. Varsayılan: gereksiz."""
        return "bu hesap tipi ayrı yetkilendirme istemiyor"

    def refresh_flags(self, days: int) -> int:
        """Refreshes is_read for messages received in the last `days` days and
        tombstones any locally-stored message in that window no longer present
        server-side. Lightweight — no message bodies are downloaded. Returns the
        number of local rows affected (flag updates + tombstones)."""
        raise NotImplementedError


# --- ortak metin yardımcıları ------------------------------------------


def clean_text(value: str | None, limit: int = 300) -> str:
    if not value:
        return ""
    text = _WS.sub(" ", str(value)).strip()
    return text[:limit]


def html_to_text(html: str, limit: int = 300) -> str:
    import html as html_mod

    text = _TAG.sub(" ", html or "")
    return clean_text(html_mod.unescape(text), limit)


def to_utc_iso(dt: datetime | None) -> str:
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
