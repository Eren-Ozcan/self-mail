"""Kaynak arayüzü + ortak yardımcılar."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from ..config import Account
from ..models import Message
from ..store import Store

_WS = re.compile(r"\s+")
_TAG = re.compile(r"<[^>]+>")
_DROPPED = re.compile(r"(?is)<(script|style|head)[^>]*>.*?</\1\s*>")
# Blok sınırları önce işaretlenir, sonra tek seferde satır sonuna çevrilir:
# açılış ve kapanış etiketi yan yana geldiğinde (</li><li>) iki ayrı satır sonu
# üretilmesin diye. PARA bir boş satır, LINE tek satır sonu demek.
_PARA_MARK, _LINE_MARK = "\x01", "\x00"
_PARA_TAG = re.compile(r"(?i)</?(p|h[1-6]|blockquote|table)\b[^>]*>")
_LINE_TAG = re.compile(r"(?i)<br\s*/?>|</?(div|tr|li|ul|ol)\b[^>]*>")
_MARK_RUN = re.compile(r"[\x00\x01\s]*[\x00\x01][\x00\x01\s]*")
_SPACES = re.compile(r"[^\S\n]+")
_BLANK_RUN = re.compile(r"\n{3,}")


class SourceError(Exception):
    """Kullanıcıya gösterilebilir kaynak hatası (kimlik, ağ, kota...)."""


class AuthExpiredError(SourceError):
    """Yetki düştü: token'ın süresi doldu ya da uygulama şifresi geçersiz.

    Ağ/kota hatalarından ayrı tutulur çünkü çözümü bekleyip tekrar denemek
    değil, insanın müdahale etmesidir. Digest ve bildirim bu ayrımı kullanıp
    sorunu bir `[FAIL]` satırının içine gömmek yerine öne çıkarır — hotmail'in
    Graph yetkisi periyodik olarak düşüyor ve fark edilmezse günlerce mail
    çekilmeden kalınıyor."""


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
        with_attachments: bool = False,
    ) -> list[Message]:
        """Son senkrondan bu yana gelen mesajları döner (artımlı).

        `with_attachments=True` verilirse ekler `MAILFETCH_HOME/attachments/`
        altına indirilir (bkz. config.ATTACHMENTS_DIR) — varsayılan kapalı,
        çünkü mesaj başına ekstra iş/ağ çağrısı (özellikle Graph'ta) gerektirir
        ve mevcut kullanım deseni (arama/özet) ek dosyasına ihtiyaç duymuyor."""
        raise NotImplementedError

    def authenticate(self) -> str:
        """Etkileşimli yetkilendirme gerektiren kaynaklar için. Varsayılan: gereksiz."""
        return "bu hesap tipi ayrı yetkilendirme istemiyor"

    def fetch_body(self, source_uid: str) -> str:
        """Tek bir mesajın tam gövdesini sunucudan çeker (düz metin olarak).

        Gövde veritabanında saklanmıyor — `snippet` sütunu ilk ~300 karakteri
        tutuyor — bu yüzden tam metin istendiğinde kaynağa geri dönülür."""
        raise NotImplementedError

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


def html_to_body_text(html: str) -> str:
    """HTML gövdeyi okunabilir düz metne çevirir — uzunluk sınırı yok.

    html_to_text() snippet içindir: her boşluk dizisini (satır sonları dâhil)
    tek boşluğa indirir ve keser. Tam gövdede bunun tersi gerekir; aksi hâlde
    uzun bir mail tek satır hâlinde okunamaz biçimde gelir. Bu yüzden blok
    etiketleri satır sonuna çevrilir, script/style içerikleri tamamen atılır.

    Paragraf (<p>, başlık, alıntı) boş satırla ayrılır; <br> ve satır başına bir
    <div> üreten posta istemcileri tek satır sonu alır — hepsine boş satır
    verilseydi bu tarz mailler baştan sona çift aralıklı çıkardı."""
    import html as html_mod

    text = _DROPPED.sub(" ", html or "")
    text = _PARA_TAG.sub(_PARA_MARK, text)
    text = _LINE_TAG.sub(_LINE_MARK, text)
    text = _TAG.sub("", text)
    text = html_mod.unescape(text)
    text = _SPACES.sub(" ", text)
    text = _MARK_RUN.sub(
        lambda m: "\n\n" if _PARA_MARK in m.group(0) else "\n", text
    )
    text = "\n".join(line.strip() for line in text.splitlines())
    return _BLANK_RUN.sub("\n\n", text).strip()


def save_attachment(account: str, uid: str, filename: str, data: bytes) -> None:
    """Writes one attachment to MAILFETCH_HOME/attachments/<account>/<uid>/<filename>.

    Imported lazily inside the function (not at module top) to avoid a
    sources -> config -> (potential future) sources import cycle and because
    only the attachment path needs it."""
    from ..config import ATTACHMENTS_DIR

    safe_name = filename.replace("/", "_").replace("\\", "_") or "attachment"
    dest_dir = ATTACHMENTS_DIR / account / str(uid)
    dest_dir.mkdir(parents=True, exist_ok=True)
    (dest_dir / safe_name).write_bytes(data)


def extract_graph_body(body_field: dict | None) -> str:
    """Graph's `body` field is `{"contentType": "html"|"text", "content": ...}`.
    Shared between the message-list fetch (body now requested inline, no
    extra round trip) and fetch_body() (single-message lookup) so both stay
    in sync on HTML-to-text conversion."""
    body_field = body_field or {}
    content = body_field.get("content") or ""
    if (body_field.get("contentType") or "").lower() == "html":
        return html_to_body_text(content)
    return content.strip()


def to_utc_iso(dt: datetime | None) -> str:
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
