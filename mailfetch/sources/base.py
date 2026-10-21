"""Source interface + shared helpers."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from ..config import Account
from ..models import Message
from ..store import Store

_WS = re.compile(r"\s+")
_TAG = re.compile(r"<[^>]+>")
_DROPPED = re.compile(r"(?is)<(script|style|head)[^>]*>.*?</\1\s*>")
# Block boundaries are marked first and converted to line breaks in one pass,
# so that an opening and closing tag next to each other (</li><li>) does not
# produce two separate breaks. PARA means a blank line, LINE a single break.
_PARA_MARK, _LINE_MARK = "\x01", "\x00"
_PARA_TAG = re.compile(r"(?i)</?(p|h[1-6]|blockquote|table)\b[^>]*>")
_LINE_TAG = re.compile(r"(?i)<br\s*/?>|</?(div|tr|li|ul|ol)\b[^>]*>")
_MARK_RUN = re.compile(r"[\x00\x01\s]*[\x00\x01][\x00\x01\s]*")
_SPACES = re.compile(r"[^\S\n]+")
_BLANK_RUN = re.compile(r"\n{3,}")


class SourceError(Exception):
    """A source error that can be shown to the user (auth, network, quota...)."""


class AuthExpiredError(SourceError):
    """Authorization expired: the token has expired or the app password is invalid.

    Kept separate from network/quota errors because the fix is not waiting and
    retrying but a human intervening. The digest and the notification use that
    distinction to surface the problem instead of burying it in a `[FAIL]`
    line - Hotmail's Graph authorization expires periodically, and if that goes
    unnoticed no mail is fetched for days."""


class Source:
    """The contract every mail source implements."""

    def __init__(self, account: Account, store: Store):
        self.account = account
        self.store = store

    @property
    def name(self) -> str:
        return self.account.name

    def check(self) -> str:
        """Connection/auth test. Returns a short status string, or raises SourceError."""
        raise NotImplementedError

    def fetch(
        self,
        *,
        limit: int | None = None,
        since_days: int | None = None,
        reset: bool = False,
        with_attachments: bool = False,
    ) -> list[Message]:
        """Returns the messages that arrived since the last sync (incremental).

        With `with_attachments=True`, attachments are downloaded under
        `MAILFETCH_HOME/attachments/`
        (see config.ATTACHMENTS_DIR) - off by default, because it costs an
        extra round trip per message (especially on Graph) and the current usage
        pattern (search/summary) does not need the attachment files."""
        raise NotImplementedError

    def authenticate(self) -> str:
        """For sources that need interactive authorization. Default: not needed."""
        return "bu hesap tipi ayrı yetkilendirme istemiyor"

    def fetch_body(self, source_uid: str) -> str:
        """Fetches the full body of a single message from the server (as plain text).

        The body is not stored in the database - the `snippet` column keeps the
        first ~300 characters - so the source is queried again when the full
        text is wanted."""
        raise NotImplementedError

    def mark_read(self, source_uids: list[str]) -> int:
        """Marks the given messages as read on the server. Returns how many were
        sent. Writes to the mailbox, so it needs write access (Gmail: normal
        IMAP login; Graph: the Mail.ReadWrite scope)."""
        raise NotImplementedError

    def refresh_flags(self, days: int) -> int:
        """Refreshes is_read for messages received in the last `days` days and
        tombstones any locally-stored message in that window no longer present
        server-side. Lightweight — no message bodies are downloaded. Returns the
        number of local rows affected (flag updates + tombstones)."""
        raise NotImplementedError


# --- shared text helpers -----------------------------------------------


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
    """Converts an HTML body to readable plain text - no length limit.

    html_to_text() is for the snippet: it collapses every run of whitespace
    (line breaks included) into a single space and truncates. A full body needs
    the opposite; otherwise a long mail arrives as one unreadable line. So block
    tags are turned into line breaks and script/style contents are dropped
    entirely.

    Paragraphs (<p>, headings, quotes) are separated by a blank line; <br> and
    the mail clients that emit one <div> per line get a single break - giving
    all of them a blank line would render such mail double-spaced throughout."""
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
