"""digest.py — özet metni üretimi ve dosyaya yazım."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from mailfetch.digest import build_digest, toast_lines, write_digest
from mailfetch.runner import FetchResult

START = datetime(2026, 8, 7, 2, 0, tzinfo=timezone.utc)
END = START + timedelta(seconds=42)


def _row(**kw) -> sqlite3.Row:
    """Store.query/fetched_since'ın döndürdüğü sqlite3.Row'u taklit eder."""
    defaults = {
        "account": "studio",
        "date_utc": "2026-08-07T01:30:00+00:00",
        "from_name": "Google",
        "from_addr": "no-reply@google.com",
        "subject": "Güvenlik uyarısı",
        "is_read": 0,
        "has_attachments": 0,
    }
    defaults.update(kw)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    cols = ", ".join(f'"{k}"' for k in defaults)
    placeholders = ", ".join("?" * len(defaults))
    conn.execute(f"CREATE TABLE r ({cols})")
    conn.execute(f"INSERT INTO r VALUES ({placeholders})", tuple(defaults.values()))
    return conn.execute("SELECT * FROM r").fetchone()


def test_empty_run_reports_no_messages():
    text = build_digest(
        [FetchResult("studio", True, 0, 0)], [], started_at=START, finished_at=END
    )
    assert "0 yeni mesaj" in text
    assert "Yeni mesaj yok" in text


def test_groups_messages_by_account_and_counts_unread():
    rows = [
        _row(account="studio", subject="Fatura"),
        _row(account="studio", subject="Okundu", is_read=1),
        _row(account="hotmail", subject="Bildirim"),
    ]
    results = [FetchResult("studio", True, 2, 2), FetchResult("hotmail", True, 1, 1)]
    text = build_digest(results, rows, started_at=START, finished_at=END)

    assert "**3 yeni mesaj** (2 okunmamış)" in text
    assert "#### studio (2)" in text
    assert "#### hotmail (1)" in text
    assert "Fatura" in text and "Bildirim" in text


def test_failed_account_is_listed_with_error():
    results = [FetchResult("hotmail", False, error="token süresi doldu")]
    text = build_digest(results, [], started_at=START, finished_at=END)
    assert "Başarısız hesaplar" in text
    assert "token süresi doldu" in text
    assert "0/1 hesap başarılı" in text


def test_long_account_list_is_truncated():
    rows = [_row(subject=f"Konu {i}") for i in range(20)]
    text = build_digest(
        [FetchResult("studio", True, 20, 20)], rows, started_at=START, finished_at=END
    )
    assert "ve 5 mesaj daha" in text


def test_unparseable_date_does_not_crash():
    text = build_digest(
        [FetchResult("studio", True, 1, 1)],
        [_row(date_utc="")],
        started_at=START,
        finished_at=END,
    )
    assert "(tarih yok)" in text


def test_write_digest_appends_within_same_day(tmp_path):
    day = datetime(2026, 8, 7, 2, 0)
    first = write_digest("## 02:00 çalıştırması\n\nbir", day, directory=tmp_path)
    second = write_digest("## 14:00 çalıştırması\n\niki", day, directory=tmp_path)

    assert first == second == tmp_path / "2026-08-07.md"
    content = first.read_text(encoding="utf-8")
    assert content.count("# 2026-08-07 mail özeti") == 1
    assert "bir" in content and "iki" in content


def test_toast_lines_summarise_counts_and_failures():
    # Hata veren hesap hiç satır yazamaz — sayılar sadece başarılı hesaptan gelir.
    rows = [_row(account="studio"), _row(account="studio", is_read=1)]
    results = [FetchResult("studio", True, 2, 2), FetchResult("hotmail", False, error="x")]
    lines = toast_lines(results, rows)

    assert lines[0] == "2 yeni mesaj, 1 okunmamış"
    assert "studio 2" in lines[1]
    assert "1 hesap hata verdi" in lines[1]


def test_toast_lines_when_nothing_new():
    lines = toast_lines([FetchResult("studio", True, 0, 0)], [])
    assert lines[0] == "Yeni mesaj yok"
    assert lines[1] == "Tüm hesaplar güncel"
