"""Gmail — IMAP + uygulama şifresi.

Neden IMAP: 5 Gmail hesabı için Google Cloud projesi / OAuth onay ekranı kurmadan
çalışır. Gereken tek şey hesapta 2 Adımlı Doğrulama açıkken üretilen 16 haneli
uygulama şifresi.

Artımlı senkron: hesap başına UIDVALIDITY + son görülen UID saklanır; sonraki
çalıştırmada sadece 'UID (son+1):*' aralığı çekilir. UIDVALIDITY değişirse
(Gmail posta kutusu yeniden oluşturulmuşsa) durum sıfırlanır ve baştan taranır.
"""

from __future__ import annotations

import email
import imaplib
import re
import socket
import sys
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.message import Message as EmailMessage
from email.utils import getaddresses, parsedate_to_datetime

from ..models import Message
from .base import Source, SourceError, clean_text, html_to_text, to_utc_iso

_UID_RE = re.compile(rb"UID\s+(\d+)")
_FLAGS_RE = re.compile(rb"FLAGS\s+\(([^)]*)\)")

BATCH = 50
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _decode_header(value: str | None) -> str:
    if not value:
        return ""
    try:
        return clean_text(str(make_header(decode_header(value))), limit=500)
    except Exception:
        return clean_text(value, limit=500)


def _quote(folder: str) -> str:
    return '"%s"' % folder.replace('"', '\\"')


def _imap_date(days_ago: int) -> str:
    d = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return f"{d.day:02d}-{MONTHS[d.month - 1]}-{d.year}"


class GmailIMAPSource(Source):
    HOST = "imap.gmail.com"
    PORT = 993

    # --- bağlantı ------------------------------------------------------

    def _connect(self) -> imaplib.IMAP4_SSL:
        password = self.account.secret.replace(" ", "")
        try:
            conn = imaplib.IMAP4_SSL(self.HOST, self.PORT, timeout=30)
        except (OSError, socket.error) as exc:
            raise SourceError(f"IMAP sunucusuna bağlanılamadı: {exc}") from exc
        try:
            conn.login(self.account.email, password)
        except imaplib.IMAP4.error as exc:
            raise SourceError(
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

    # --- çekme ---------------------------------------------------------

    def fetch(
        self,
        *,
        limit: int | None = None,
        since_days: int | None = None,
        reset: bool = False,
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

            if since_days and last_uid:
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
                return []

            messages = self._fetch_uids(conn, uids)
            self.store.set_state(self.name, "uidvalidity", uidvalidity)
            self.store.set_state(self.name, "last_uid", str(max(int(u) for u in uids)))
            self.store.set_state(
                self.name, "last_sync", datetime.now(timezone.utc).isoformat(timespec="seconds")
            )
            return messages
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
        elif since_days:
            criteria = ("SINCE", _imap_date(since_days))
        else:
            criteria = ("ALL",)

        typ, data = conn.uid("search", None, *criteria)
        if typ != "OK":
            raise SourceError(f"IMAP arama başarısız: {data}")
        uids = data[0].split() if data and data[0] else []
        # 'UID n:*' sonuç kümesi boşsa bile son mesajı döndürebilir — süz.
        return [u for u in uids if int(u) > last_uid]

    def _fetch_uids(self, conn: imaplib.IMAP4_SSL, uids: list[bytes]) -> list[Message]:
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
                messages.append(self._to_message(parsed, uid, flags))
        return messages

    # --- ayrıştırma ----------------------------------------------------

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
            has_attachments=self._has_attachments(mail),
            is_read="\\Seen" in flags,
            folder=self.account.folder,
            labels=_decode_header(mail.get("X-Gmail-Labels")),
        )

    @staticmethod
    def _snippet(mail: EmailMessage) -> str:
        html_fallback = ""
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
            if part.get_content_subtype() == "plain":
                return clean_text(text)
            if not html_fallback and part.get_content_subtype() == "html":
                html_fallback = text
        return html_to_text(html_fallback) if html_fallback else ""

    @staticmethod
    def _has_attachments(mail: EmailMessage) -> bool:
        for part in mail.walk():
            if part.get_content_disposition() == "attachment" or part.get_filename():
                return True
        return False
