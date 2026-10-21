"""Hotmail/Outlook.com — Microsoft Graph API (OAuth2, device-code flow).

OAuth is mandatory because Microsoft disabled IMAP basic auth on personal
accounts. msal's device-code flow is used: on the first run a short code is
entered in the browser, after which tokens are refreshed silently from the
cache (.tokens/<account>.json).
"""

from __future__ import annotations

import base64
import sys
from datetime import datetime, timedelta, timezone

import msal
import requests

from ..models import Message
from .base import (
    AuthExpiredError,
    Source,
    SourceError,
    clean_text,
    extract_graph_body,
    html_to_text,
    save_attachment,
)


def _parse_dt(value: str) -> datetime | None:
    """Parses Graph's receivedDateTime ISO string for correct chronological
    comparison - comparing the raw strings gives wrong results when the
    fractional-second precision varies between responses (Graph sometimes
    returns 7 fractional digits)."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


GRAPH_ROOT = "https://graph.microsoft.com/v1.0"
AUTHORITY = "https://login.microsoftonline.com/consumers"
SCOPES = ["Mail.Read"]
# Marking mail as read needs write access; ReadWrite also covers everything
# SCOPES does, so `auth` requests it and fetching keeps working on the same token.
WRITE_SCOPES = ["Mail.ReadWrite"]
BATCH_SIZE = 20  # Graph $batch limit
PAGE_SIZE = 50


class GraphSource(Source):
    def __init__(self, account, store):
        super().__init__(account, store)
        self._app: msal.PublicClientApplication | None = None

    # --- authentication --------------------------------------------------

    def _cache(self) -> msal.SerializableTokenCache:
        cache = msal.SerializableTokenCache()
        path = self.account.token_path
        if path.exists():
            cache.deserialize(path.read_text(encoding="utf-8"))
        return cache

    def _save_cache(self, cache: msal.SerializableTokenCache) -> None:
        if cache.has_state_changed:
            path = self.account.token_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(cache.serialize(), encoding="utf-8")

    def _app_instance(self) -> tuple[msal.PublicClientApplication, msal.SerializableTokenCache]:
        cache = self._cache()
        app = msal.PublicClientApplication(
            self.account.secret,  # client_id
            authority=AUTHORITY,
            token_cache=cache,
        )
        return app, cache

    def authenticate(self) -> str:
        """Interactive device-code sign-in. Run once; after that tokens refresh from the cache."""
        app, cache = self._app_instance()
        flow = app.initiate_device_flow(scopes=WRITE_SCOPES)
        if "user_code" not in flow:
            raise SourceError(f"Device-code akışı başlatılamadı: {flow}")
        # flush is required: when stdout is not attached to a TTY (a pipe, a log
        # file, a scheduled task) it is block buffered, and the device code never
        # reaches the screen even though the flow is already waiting for it.
        print(flow["message"], flush=True)  # kullanıcıya kod ve URL gösterir
        result = app.acquire_token_by_device_flow(flow)
        self._save_cache(cache)
        if "access_token" not in result:
            raise SourceError(
                f"Yetkilendirme başarısız: {result.get('error_description', result)}"
            )
        return "yetkilendirme tamamlandı, token önbelleğe alındı"

    def _access_token(self, scopes: list[str] = SCOPES) -> str:
        app, cache = self._app_instance()
        accounts = app.get_accounts()
        result = None
        if accounts:
            # ..._with_error surfaces *why* the silent refresh failed (expired
            # refresh token vs. revoked consent vs. network); the plain
            # acquire_token_silent collapses all of those to None.
            result = app.acquire_token_silent_with_error(scopes, account=accounts[0])
        self._save_cache(cache)
        if not result or "access_token" not in result:
            if not accounts:
                detail = "token önbelleğinde hesap yok"
            elif result:
                detail = result.get("error_description") or result.get("error") or str(result)
            else:
                detail = "sessiz yenileme sonuç döndürmedi"
            raise AuthExpiredError(
                f"Bu hesap için geçerli token alınamadı ({detail.splitlines()[0][:200]}). "
                f"Yeniden yetkilendir: `python -m mailfetch auth {self.name}`"
            )
        return result["access_token"]

    def check(self) -> str:
        token = self._access_token()
        r = requests.get(
            f"{GRAPH_ROOT}/me/mailFolders/{self.account.folder}",
            headers={"Authorization": f"Bearer {token}"},
            params={"$select": "displayName,totalItemCount"},
            timeout=30,
        )
        if r.status_code != 200:
            raise SourceError(
                f"Graph mailFolders çağrısı başarısız ({r.status_code}): {r.text[:200]}"
            )
        data = r.json()
        return f"bağlantı OK — '{data.get('displayName')}' içinde {data.get('totalItemCount')} mesaj"

    # --- fetching ----------------------------------------------------------

    def fetch(
        self,
        *,
        limit: int | None = None,
        since_days: int | None = None,
        reset: bool = False,
        with_attachments: bool = False,
    ) -> list[Message]:
        token = self._access_token()
        headers = {"Authorization": f"Bearer {token}"}

        last_datetime = None if reset else self.store.get_state(self.name, "last_datetime")
        params = {
            "$top": min(limit, PAGE_SIZE) if limit else PAGE_SIZE,
            "$select": "id,internetMessageId,subject,from,toRecipients,receivedDateTime,"
            "bodyPreview,isRead,hasAttachments,body",
            "$orderby": "receivedDateTime desc",
        }
        if since_days is not None and last_datetime:
            print(
                f"[UYARI] {self.name}: --since-days yok sayıldı (artımlı durum mevcut). "
                f"Baştan taramak için --reset kullan.",
                file=sys.stderr,
            )

        if last_datetime:
            params["$filter"] = f"receivedDateTime gt {last_datetime}"
            # Sort ascending (oldest pending first) so a `limit` cutoff takes a
            # contiguous prefix of the backlog instead of the newest N — see the
            # matching Gmail fix for why "newest N" leaves a permanent gap.
            params["$orderby"] = "receivedDateTime asc"
        elif since_days is not None:
            since = (
                datetime.now(timezone.utc).replace(microsecond=0)
                - timedelta(days=since_days)
            ).isoformat().replace("+00:00", "Z")
            params["$filter"] = f"receivedDateTime ge {since}"
            params["$orderby"] = "receivedDateTime asc"

        url = f"{GRAPH_ROOT}/me/mailFolders/{self.account.folder}/messages"
        messages: list[Message] = []
        newest_seen = last_datetime
        newest_seen_dt = _parse_dt(last_datetime) if last_datetime else None

        while url:
            r = requests.get(url, headers=headers, params=params, timeout=30)
            params = None  # later pages are already encoded in @odata.nextLink
            if r.status_code == 401:
                raise AuthExpiredError(
                f"Token reddedildi/süresi doldu. "
                f"Yeniden yetkilendir: `python -m mailfetch auth {self.name}`"
            )
            if r.status_code == 429:
                raise SourceError("Graph API kotası aşıldı (429). Birazdan tekrar dene.")
            if r.status_code != 200:
                raise SourceError(f"Graph mesaj listesi hata verdi ({r.status_code}): {r.text[:200]}")

            payload = r.json()
            for item in payload.get("value", []):
                msg = self._to_message(item)
                messages.append(msg)
                if with_attachments and item.get("hasAttachments"):
                    self._save_attachments(headers, item["id"])
                msg_dt = _parse_dt(msg.date_utc)
                if msg_dt and (newest_seen_dt is None or msg_dt > newest_seen_dt):
                    newest_seen_dt = msg_dt
                    newest_seen = msg.date_utc
                if limit and len(messages) >= limit:
                    url = None
                    break
            else:
                url = payload.get("@odata.nextLink")
                if limit and len(messages) >= limit:
                    url = None
                continue
            break

        if newest_seen:
            self.store.set_state(self.name, "last_datetime", newest_seen)
        self.store.set_state(
            self.name, "last_sync", datetime.now(timezone.utc).isoformat(timespec="seconds")
        )
        return messages

    def _save_attachments(self, headers: dict, message_id: str) -> None:
        """One extra Graph call per message with attachments — only ever made
        when --with-attachments is passed, so the default fetch path pays
        nothing for this."""
        r = requests.get(
            f"{GRAPH_ROOT}/me/messages/{message_id}/attachments",
            headers=headers,
            timeout=30,
        )
        if r.status_code != 200:
            return  # best-effort — a failed attachment fetch shouldn't fail the whole run
        for att in r.json().get("value", []):
            content_bytes = att.get("contentBytes")
            if not content_bytes:
                continue  # not a fileAttachment (e.g. itemAttachment) — skip
            try:
                data = base64.b64decode(content_bytes)
            except Exception:
                continue
            save_attachment(self.name, message_id, att.get("name") or "attachment", data)

    def fetch_body(self, source_uid: str) -> str:
        token = self._access_token()
        r = requests.get(
            f"{GRAPH_ROOT}/me/messages/{source_uid}",
            headers={"Authorization": f"Bearer {token}"},
            params={"$select": "body"},
            timeout=30,
        )
        if r.status_code == 404:
            raise SourceError(
                "Mesaj sunucuda bulunamadı — silinmiş ya da taşınmış olabilir."
            )
        if r.status_code == 401:
            raise AuthExpiredError(
                f"Token reddedildi/süresi doldu. "
                f"Yeniden yetkilendir: `python -m mailfetch auth {self.name}`"
            )
        if r.status_code == 429:
            raise SourceError("Graph API kotası aşıldı (429). Birazdan tekrar dene.")
        if r.status_code != 200:
            raise SourceError(f"Graph gövde çağrısı başarısız ({r.status_code}): {r.text[:200]}")

        return extract_graph_body(r.json().get("body"))

    def mark_read(self, source_uids: list[str]) -> int:
        token = self._access_token(WRITE_SCOPES)
        headers = {"Authorization": f"Bearer {token}"}
        done = 0
        for i in range(0, len(source_uids), BATCH_SIZE):
            chunk = source_uids[i : i + BATCH_SIZE]
            body = {
                "requests": [
                    {
                        "id": str(n),
                        "method": "PATCH",
                        "url": f"/me/messages/{uid}",
                        "headers": {"Content-Type": "application/json"},
                        "body": {"isRead": True},
                    }
                    for n, uid in enumerate(chunk)
                ]
            }
            r = requests.post(f"{GRAPH_ROOT}/$batch", headers=headers, json=body, timeout=60)
            if r.status_code == 401:
                raise AuthExpiredError(
                    f"Token reddedildi/süresi doldu. "
                    f"Yeniden yetkilendir: `python -m mailfetch auth {self.name}`"
                )
            if r.status_code != 200:
                raise SourceError(f"Graph $batch başarısız ({r.status_code}): {r.text[:200]}")
            for resp in r.json().get("responses", []):
                status = resp.get("status")
                if status == 403:
                    raise AuthExpiredError(
                        "Okundu işaretleme için Mail.ReadWrite yetkisi yok. "
                        f"Yeniden yetkilendir: `python -m mailfetch auth {self.name}`"
                    )
                if status == 404:
                    continue  # moved/deleted on the server since the last sync
                if status != 200:
                    raise SourceError(f"Graph okundu işaretleme başarısız ({status}): {resp}")
                done += 1
        return done

    def refresh_flags(self, days: int) -> int:
        token = self._access_token()
        headers = {"Authorization": f"Bearer {token}"}
        since = (
            datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=days)
        ).isoformat().replace("+00:00", "Z")
        params = {
            "$filter": f"receivedDateTime ge {since}",
            "$select": "id,isRead",
            "$top": PAGE_SIZE,
        }
        url = f"{GRAPH_ROOT}/me/mailFolders/{self.account.folder}/messages"

        seen: dict[str, bool] = {}
        while url:
            r = requests.get(url, headers=headers, params=params, timeout=30)
            params = None
            if r.status_code == 401:
                raise AuthExpiredError(
                    f"Token reddedildi/süresi doldu. "
                    f"Yeniden yetkilendir: `python -m mailfetch auth {self.name}`"
                )
            if r.status_code != 200:
                raise SourceError(
                    f"Graph flag tazeleme başarısız ({r.status_code}): {r.text[:200]}"
                )
            payload = r.json()
            for item in payload.get("value", []):
                seen[item["id"]] = bool(item.get("isRead"))
            url = payload.get("@odata.nextLink")

        result = self.store.reconcile(self.name, days, seen)
        return result["updated"] + result["deleted"]

    def _to_message(self, item: dict) -> Message:
        frm = item.get("from", {}).get("emailAddress", {}) or {}
        to = ", ".join(
            r.get("emailAddress", {}).get("address", "")
            for r in item.get("toRecipients", []) or []
        )
        date_raw = item.get("receivedDateTime", "")
        date_utc = date_raw.replace("Z", "+00:00") if date_raw else ""

        return Message(
            account=self.name,
            message_id=item.get("internetMessageId") or f"graph-id:{item.get('id', '')}",
            source_uid=item.get("id", ""),
            date_utc=date_utc,
            from_name=clean_text(frm.get("name", "")),
            from_addr=frm.get("address", ""),
            to_addrs=clean_text(to, 500),
            subject=clean_text(item.get("subject", "")),
            snippet=html_to_text(item.get("bodyPreview", "")),
            body=extract_graph_body(item.get("body")),
            has_attachments=bool(item.get("hasAttachments")),
            is_read=bool(item.get("isRead")),
            folder=self.account.folder,
            labels="",
        )
