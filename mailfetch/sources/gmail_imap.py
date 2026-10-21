"""Gmail - IMAP + app password.

Why IMAP: it works for 5 Gmail accounts without setting up a Google Cloud
project or an OAuth consent screen. All it needs is the 16-character app
password generated while 2-Step Verification is on for the account.

Incremental sync: UIDVALIDITY + the last seen UID are stored per account, and
the next run fetches only the 'UID (last+1):*' range. If UIDVALIDITY changes
(the Gmail mailbox was recreated) the state is reset and everything is scanned
from scratch.
"""

from __future__ import annotations

import email
import imaplib
import logging
import re
import socket
import sys
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.message import Message as EmailMessage
from email.utils import getaddresses, parsedate_to_datetime

from ..models import Message
from .base import (
    AuthExpiredError,
    Source,
    SourceError,
    clean_text,
    html_to_body_text,
    html_to_text,
    save_attachment,
    to_utc_iso,
)

_UID_RE = re.compile(rb"UID\s+(\d+)")
_FLAGS_RE = re.compile(rb"FLAGS\s+\(([^)]*)\)")

BATCH = 50
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

_log = logging.getLogger(__name__)


def _decode_header(value: str | None) -> str:
    if not value:
        return ""
    try:
        return clean_text(str(make_header(decode_header(value))), limit=500)
    except Exception:
        # Mis-encoded Subject/From header (rare). Fall back to the raw value —
        # but log it, otherwise a garbled header is silently impossible to diagnose.
        _log.debug("could not parse header, falling back to the raw value: %r", value)
        return clean_text(value, limit=500)


def _quote(folder: str) -> str:
    return '"%s"' % folder.replace('"', '\\"')


def _imap_date(days_ago: int) -> str:
    d = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return f"{d.day:02d}-{MONTHS[d.month - 1]}-{d.year}"


class GmailIMAPSource(Source):
    HOST = "imap.gmail.com"
    PORT = 993
    TIMEOUT = 30

    # --- connection ----------------------------------------------------

    def _connect(self) -> imaplib.IMAP4_SSL:
        password = self.account.secret.replace(" ", "")
        try:
            conn = imaplib.IMAP4_SSL(self.HOST, self.PORT, timeout=self.TIMEOUT)
        except (OSError, socket.error) as exc:
            raise SourceError(f"IMAP sunucusuna bağlanılamadı: {exc}") from exc
        try:
            conn.login(self.account.email, password)
        except imaplib.IMAP4.error as exc:
            raise AuthExpiredError(
                f"Giriş reddedildi ({exc}). Kontrol et: 2 Adımlı Doğrulama açık mı, "
                f"uygulama şifresi bu hesaba mı ait, IMAP Gmail ayarlarından etkin mi."
            ) from exc
        return conn

    def check(self) -> str:
        conn = self._connect()
        try:
            typ, data = conn.select(_quote(self.account.folder), readonly=True)
            if typ != "OK":
                raise SourceError(
                    f"Klasör açılamadı: '{self.account.folder}' "
                    f"({data[0].decode(errors='replace') if data else '?'})"
                )
            total = int(data[0])
            return f"bağlantı OK — '{self.account.folder}' içinde {total} mesaj"
        finally:
            self._logout(conn)

    @staticmethod
    def _logout(conn: imaplib.IMAP4_SSL) -> None:
        try:
            conn.close()
        except Exception:
            pass
        try:
            conn.logout()
        except Exception:
            pass

    # --- fetching ------------------------------------------------------

    def fetch(
        self,
        *,
        limit: int | None = None,
        since_days: int | None = None,
        reset: bool = False,
        with_attachments: bool = False,
    ) -> list[Message]:
        conn = self._connect()
        try:
            typ, data = conn.select(_quote(self.account.folder), readonly=True)
            if typ != "OK":
                raise SourceError(f"Klasör açılamadı: '{self.account.folder}'")

            uidvalidity = self._uidvalidity(conn)
            stored_validity = self.store.get_state(self.name, "uidvalidity")
            last_uid = int(self.store.get_state(self.name, "last_uid") or 0)

            if reset or (stored_validity and stored_validity != uidvalidity):
                last_uid = 0

            if since_days is not None and last_uid:
                print(
                    f"[UYARI] {self.name}: --since-days yok sayıldı (artımlı durum mevcut). "
                    f"Baştan taramak için --reset kullan.",
                    file=sys.stderr,
                )

            uids = self._search(conn, last_uid, since_days)
            if limit:
                # Take the OLDEST pending N, not the newest — otherwise last_uid
                # jumps straight to the top of the range and everything between
                # the old last_uid and this batch's start is skipped forever.
                # Leaving the remainder unprocessed means the next run picks up
                # right where this one left off (UID last_uid+1:*), no gap.
                uids = uids[:limit]
            if not uids:
                self.store.set_state(self.name, "uidvalidity", uidvalidity)
                self._mark_synced()
                return []

            messages = self._fetch_uids(conn, uids, with_attachments=with_attachments)
            self.store.set_state(self.name, "uidvalidity", uidvalidity)
            self.store.set_state(self.name, "last_uid", str(max(int(u) for u in uids)))
            self._mark_synced()
            return messages
        finally:
            self._logout(conn)

    def _mark_synced(self) -> None:
        """Writes last_sync on every successful scan - even when no new message turned up.

        It used to be written only when messages were found, so a quiet account
        looked like it had "not synced for days" while it was actually being
        scanned fine; that was the one signal that sent you looking in the wrong
        place when hunting a fault."""
        self.store.set_state(
            self.name, "last_sync", datetime.now(timezone.utc).isoformat(timespec="seconds")
        )

    def fetch_body(self, source_uid: str) -> str:
        conn = self._connect()
        try:
            typ, _ = conn.select(_quote(self.account.folder), readonly=True)
            if typ != "OK":
                raise SourceError(f"Klasör açılamadı: '{self.account.folder}'")
            typ, data = conn.uid("fetch", str(source_uid), "(BODY.PEEK[])")
            if typ != "OK":
                raise SourceError(f"IMAP fetch başarısız: {data}")
            raw = next(
                (item[1] for item in data or [] if isinstance(item, tuple) and len(item) > 1),
                None,
            )
            if raw is None:
                raise SourceError(
                    f"UID {source_uid} '{self.account.folder}' içinde bulunamadı — "
                    f"mesaj silinmiş ya da başka klasöre taşınmış olabilir."
                )
            try:
                parsed = email.message_from_bytes(raw)
            except Exception as exc:
                raise SourceError(f"Mesaj ayrıştırılamadı: {exc}") from exc
            return self._body_text(parsed)
        finally:
            self._logout(conn)

    def mark_read(self, source_uids: list[str]) -> int:
        conn = self._connect()
        try:
            typ, _ = conn.select(_quote(self.account.folder))  # read-write
            if typ != "OK":
                raise SourceError(f"Klasör açılamadı: '{self.account.folder}'")
            for i in range(0, len(source_uids), BATCH):
                chunk = ",".join(source_uids[i : i + BATCH])
                typ, data = conn.uid("store", chunk, "+FLAGS.SILENT", r"(\Seen)")
                if typ != "OK":
                    raise SourceError(f"IMAP store başarısız: {data}")
            return len(source_uids)
        finally:
            self._logout(conn)

    def refresh_flags(self, days: int) -> int:
        conn = self._connect()
        try:
            typ, data = conn.select(_quote(self.account.folder), readonly=True)
            if typ != "OK":
                raise SourceError(f"Klasör açılamadı: '{self.account.folder}'")
            typ, data = conn.uid("search", None, "SINCE", _imap_date(days))
            if typ != "OK":
                raise SourceError(f"IMAP arama başarısız: {data}")
            uids = data[0].split() if data and data[0] else []

            seen: dict[str, bool] = {}
            for i in range(0, len(uids), BATCH):
                chunk = b",".join(uids[i : i + BATCH]).decode()
                typ, fdata = conn.uid("fetch", chunk, "(FLAGS)")
                if typ != "OK":
                    raise SourceError(f"IMAP fetch başarısız: {fdata}")
                for line in fdata:
                    if not isinstance(line, bytes):
                        continue
                    uid_m = _UID_RE.search(line)
                    if not uid_m:
                        continue
                    flags_m = _FLAGS_RE.search(line)
                    flags = flags_m.group(1).decode() if flags_m else ""
                    seen[uid_m.group(1).decode()] = "\\Seen" in flags

            result = self.store.reconcile(self.name, days, seen)
            return result["updated"] + result["deleted"]
        finally:
            self._logout(conn)

    @staticmethod
    def _uidvalidity(conn: imaplib.IMAP4_SSL) -> str:
        typ, data = conn.response("UIDVALIDITY")
        if data and data[0]:
            return data[0].decode() if isinstance(data[0], bytes) else str(data[0])
        return "0"

    def _search(self, conn: imaplib.IMAP4_SSL, last_uid: int, since_days: int | None) -> list[bytes]:
        if last_uid:
            criteria = ("UID", f"{last_uid + 1}:*")
        elif since_days is not None:
            criteria = ("SINCE", _imap_date(since_days))
        else:
            criteria = ("ALL",)

        typ, data = conn.uid("search", None, *criteria)
        if typ != "OK":
            raise SourceError(f"IMAP arama başarısız: {data}")
        uids = data[0].split() if data and data[0] else []
        # 'UID n:*' can return the last message even when the result set is empty - filter it.
        return [u for u in uids if int(u) > last_uid]

    def _fetch_uids(
        self, conn: imaplib.IMAP4_SSL, uids: list[bytes], *, with_attachments: bool = False
    ) -> list[Message]:
        messages: list[Message] = []
        for i in range(0, len(uids), BATCH):
            chunk = b",".join(uids[i : i + BATCH]).decode()
            typ, data = conn.uid("fetch", chunk, "(FLAGS BODY.PEEK[])")
            if typ != "OK":
                raise SourceError(f"IMAP fetch başarısız: {data}")
            for item in data:
                if not isinstance(item, tuple) or len(item) < 2:
                    continue
                prefix, raw = item[0], item[1]
                uid_m = _UID_RE.search(prefix or b"")
                flags_m = _FLAGS_RE.search(prefix or b"")
                uid = uid_m.group(1).decode() if uid_m else ""
                flags = flags_m.group(1).decode() if flags_m else ""
                try:
                    parsed = email.message_from_bytes(raw)
                except Exception:
                    continue
                if with_attachments:
                    self._save_attachments(parsed, uid)
                messages.append(self._to_message(parsed, uid, flags))
        return messages

    def _save_attachments(self, mail: EmailMessage, uid: str) -> None:
        for part in mail.walk():
            if part.get_content_disposition() != "attachment" and not part.get_filename():
                continue
            filename = _decode_header(part.get_filename()) or "attachment"
            try:
                payload = part.get_payload(decode=True)
            except Exception:
                continue
            if payload is None:
                continue
            save_attachment(self.name, uid, filename, payload)

    # --- parsing -------------------------------------------------------

    def _to_message(self, mail: EmailMessage, uid: str, flags: str) -> Message:
        subject = _decode_header(mail.get("Subject"))
        from_name, from_addr = "", ""
        parsed_from = getaddresses([mail.get("From", "")])
        if parsed_from:
            from_name = _decode_header(parsed_from[0][0])
            from_addr = parsed_from[0][1]

        to_addrs = ", ".join(
            addr for _, addr in getaddresses([mail.get("To", ""), mail.get("Cc", "")]) if addr
        )

        try:
            date_utc = to_utc_iso(parsedate_to_datetime(mail.get("Date", "")))
        except Exception:
            date_utc = ""

        message_id = (mail.get("Message-ID") or "").strip() or f"imap-uid:{uid}"

        return Message(
            account=self.name,
            message_id=message_id,
            source_uid=uid,
            date_utc=date_utc,
            from_name=from_name,
            from_addr=from_addr,
            to_addrs=clean_text(to_addrs, 500),
            subject=subject,
            snippet=self._snippet(mail),
            body=self._body_text(mail),
            has_attachments=self._has_attachments(mail),
            is_read="\\Seen" in flags,
            folder=self.account.folder,
            labels=_decode_header(mail.get("X-Gmail-Labels")),
        )

    @staticmethod
    def _text_parts(mail: EmailMessage) -> tuple[str, str]:
        """(first text/plain, first text/html) - empty strings when neither exists."""
        plain, html_part = "", ""
        for part in mail.walk():
            if part.get_content_maintype() != "text":
                continue
            if part.get_content_disposition() == "attachment":
                continue
            try:
                payload = part.get_payload(decode=True)
                if payload is None:
                    continue
                charset = part.get_content_charset() or "utf-8"
                text = payload.decode(charset, errors="replace")
            except Exception:
                continue
            subtype = part.get_content_subtype()
            if subtype == "plain" and not plain:
                plain = text
            elif subtype == "html" and not html_part:
                html_part = text
            if plain and html_part:
                break
        return plain, html_part

    @classmethod
    def _snippet(cls, mail: EmailMessage) -> str:
        plain, html_part = cls._text_parts(mail)
        if plain:
            return clean_text(plain)
        return html_to_text(html_part) if html_part else ""

    @classmethod
    def _body_text(cls, mail: EmailMessage) -> str:
        plain, html_part = cls._text_parts(mail)
        if plain:
            return plain.strip()
        return html_to_body_text(html_part) if html_part else ""

    @staticmethod
    def _has_attachments(mail: EmailMessage) -> bool:
        for part in mail.walk():
            if part.get_content_disposition() == "attachment" or part.get_filename():
                return True
        return False
