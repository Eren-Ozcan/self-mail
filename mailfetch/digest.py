"""Günlük özet (digest) üretimi.

`daily` komutu her çalıştığında `digests/YYYY-MM-DD.md` dosyasına o çalıştırmanın
sonucunu yazar: hesap başına kaç yeni mesaj geldiği, yeni mesajların listesi ve
başarısız olan hesapların hatası. Aynı gün içinde birden çok kez çalışırsa dosya
ezilmez, altına yeni bir bölüm eklenir.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from .config import DIGEST_DIR
from .runner import FetchResult

MAX_LISTED_PER_ACCOUNT = 15


def _fmt_local(date_utc: str) -> str:
    """DB'deki ISO tarihi yerel saate çevirir. Ayrıştırılamayan değerler (boş ya da
    bozuk Date başlığı) olduğu gibi kırpılarak gösterilir — digest bir tarih yüzünden
    patlamamalı."""
    if not date_utc:
        return "(tarih yok)"
    try:
        return datetime.fromisoformat(date_utc).astimezone().strftime("%d.%m %H:%M")
    except ValueError:
        return date_utc[:16].replace("T", " ")


def _fmt_sender(row: sqlite3.Row) -> str:
    name = (row["from_name"] or "").strip()
    addr = (row["from_addr"] or "").strip()
    if name and addr:
        return f"{name} <{addr}>"
    return name or addr or "(gönderen yok)"


def build_digest(
    results: list[FetchResult],
    rows: list[sqlite3.Row],
    *,
    started_at: datetime,
    finished_at: datetime,
) -> str:
    """Bir çalıştırmanın markdown özetini üretir."""
    by_account: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        by_account.setdefault(row["account"], []).append(row)

    total_new = sum(r.new_count for r in results if r.ok)
    failed = [r for r in results if not r.ok]
    unread_new = sum(1 for row in rows if not row["is_read"])
    duration = int((finished_at - started_at).total_seconds())

    out: list[str] = []
    out.append(f"## {started_at.strftime('%H:%M')} çalıştırması")
    out.append("")
    out.append(
        f"**{total_new} yeni mesaj** ({unread_new} okunmamış) — "
        f"{len(results) - len(failed)}/{len(results)} hesap başarılı, {duration} sn."
    )
    out.append("")

    # Yetki düşmesi ayrı ve önce yazılır: kendiliğinden düzelmez, sen bir şey
    # yapana kadar o hesaptan tek mail gelmez. Sıradan bir hata satırının
    # arasında kaybolursa günler sonra fark edilir.
    needs_auth = [r for r in failed if r.needs_auth]
    other_failed = [r for r in failed if not r.needs_auth]

    if needs_auth:
        out.append("### ⚠ Yetkilendirme gerekiyor")
        out.append("")
        for r in needs_auth:
            out.append(f"- **{r.account}** — {r.error}")
        out.append("")
        out.append("_Bu hesaplar yeniden yetkilendirilene kadar mail çekmiyor._")
        out.append("")

    if other_failed:
        out.append("### Başarısız hesaplar")
        out.append("")
        for r in other_failed:
            out.append(f"- **{r.account}** — {r.error}")
        out.append("")

    if not rows:
        out.append("_Yeni mesaj yok._")
        out.append("")
        return "\n".join(out)

    out.append("### Yeni mesajlar")
    out.append("")
    for account in sorted(by_account):
        account_rows = by_account[account]
        out.append(f"#### {account} ({len(account_rows)})")
        out.append("")
        for row in account_rows[:MAX_LISTED_PER_ACCOUNT]:
            mark = "" if row["is_read"] else "**•** "
            clip = " 📎" if row["has_attachments"] else ""
            when = _fmt_local(row["date_utc"])
            subject = (row["subject"] or "(konu yok)").replace("|", "\\|")
            out.append(f"- {mark}`{when}` — {_fmt_sender(row)} — {subject}{clip}")
        extra = len(account_rows) - MAX_LISTED_PER_ACCOUNT
        if extra > 0:
            out.append(f"- _...ve {extra} mesaj daha._")
        out.append("")

    return "\n".join(out)


def write_digest(text: str, when: datetime, *, directory: Path = DIGEST_DIR) -> Path:
    """Digest'i `digests/YYYY-MM-DD.md` içine ekler (aynı günün önceki bölümlerini korur)."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{when.strftime('%Y-%m-%d')}.md"
    header = f"# {when.strftime('%Y-%m-%d')} mail özeti\n\n"
    existing = path.read_text(encoding="utf-8") if path.exists() else header
    path.write_text(f"{existing.rstrip()}\n\n{text.rstrip()}\n", encoding="utf-8")
    return path


def toast_lines(results: list[FetchResult], rows: list[sqlite3.Row]) -> list[str]:
    """Bildirimin iki satırlık gövdesi: sayılar + en aktif hesaplar / hata özeti."""
    total_new = sum(r.new_count for r in results if r.ok)
    failed = [r for r in results if not r.ok]
    unread_new = sum(1 for row in rows if not row["is_read"])

    needs_auth = [r for r in failed if r.needs_auth]

    first = f"{total_new} yeni mesaj, {unread_new} okunmamış"
    if not total_new:
        first = "Yeni mesaj yok"

    # Yetki düşen hesap varsa ikinci satırı o kapar: bildirimde sadece iki satır
    # yer var ve "hangi hesap kaç mail getirdi" bilgisi, o hesabın hiç mail
    # getiremiyor oluşunun yanında önemsiz.
    if needs_auth:
        names = ", ".join(r.account for r in needs_auth[:3])
        return [first, f"🔑 Yetkilendirme gerekiyor: {names}"]

    counts: dict[str, int] = {}
    for row in rows:
        counts[row["account"]] = counts.get(row["account"], 0) + 1
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:3]

    parts = [f"{name} {n}" for name, n in top]
    if failed:
        parts.append(f"⚠ {len(failed)} hesap hata verdi")
    second = " · ".join(parts) if parts else "Tüm hesaplar güncel"
    return [first, second]
