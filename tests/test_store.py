"""Tests for Store: upsert behavior, reconcile (flag refresh + tombstoning),
and the default deleted_at filtering on query()."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from mailfetch.models import Message
from mailfetch.store import Store


def _iso_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def _msg(message_id: str, source_uid: str, is_read: bool = False, days_ago: int = 1) -> Message:
    return Message(
        account="acct",
        message_id=message_id,
        source_uid=source_uid,
        date_utc=_iso_days_ago(days_ago),
        subject="s",
        is_read=is_read,
    )


def test_save_upsert_does_not_double_count_and_refreshes_is_read(tmp_path):
    store = Store(tmp_path / "mail.db")
    assert store.save([_msg("m1", "1", is_read=False)]) == 1
    assert store.save([_msg("m1", "1", is_read=True)]) == 0  # same key, not "new"

    rows = store.query(accounts=["acct"])
    assert len(rows) == 1
    assert rows[0]["is_read"] == 1
    store.close()


def test_reconcile_updates_flags_and_tombstones_missing(tmp_path):
    store = Store(tmp_path / "mail.db")
    store.save([_msg("m1", "1", is_read=False), _msg("m2", "2", is_read=False)])

    # Server now reports m1 as read; m2 is gone (deleted/moved server-side).
    result = store.reconcile("acct", days=30, seen={"1": True})
    assert result == {"updated": 1, "deleted": 1}

    visible = store.query(accounts=["acct"])
    assert {r["message_id"] for r in visible} == {"m1"}
    assert visible[0]["is_read"] == 1

    with_deleted = store.query(accounts=["acct"], include_deleted=True)
    assert {r["message_id"] for r in with_deleted} == {"m1", "m2"}
    store.close()


def test_query_and_stats_exclude_deleted_by_default(tmp_path):
    store = Store(tmp_path / "mail.db")
    store.save([_msg("m1", "1")])
    store.reconcile("acct", days=30, seen={})  # nothing seen -> m1 tombstoned

    assert store.query(accounts=["acct"]) == []
    assert len(store.query(accounts=["acct"], include_deleted=True)) == 1

    stats = {row["account"]: row for row in store.stats()}
    assert "acct" not in stats  # zero non-deleted rows -> no group
    store.close()


def test_reconcile_ignores_already_deleted_rows(tmp_path):
    """A second reconcile pass shouldn't re-tombstone or re-count what's already gone."""
    store = Store(tmp_path / "mail.db")
    store.save([_msg("m1", "1")])
    first = store.reconcile("acct", days=30, seen={})
    second = store.reconcile("acct", days=30, seen={})
    assert first == {"updated": 0, "deleted": 1}
    assert second == {"updated": 0, "deleted": 0}
    store.close()


def test_text_search_finds_words_in_full_body_not_just_snippet(tmp_path):
    """The old LIKE-on-snippet search only ever saw the first ~300 chars of a
    message; a word further into the body was unfindable. FTS5 indexes the
    full `body` column, so it must be found now."""
    store = Store(tmp_path / "mail.db")
    long_body = ("dolgu kelime " * 100) + "aranankelime" + (" dolgu kelime" * 100)
    msg = Message(
        account="acct", message_id="m1", source_uid="1",
        date_utc=_iso_days_ago(1), subject="konu", snippet="ilk 300 karakter dolgu",
        body=long_body,
    )
    store.save([msg])

    assert len(store.query(accounts=["acct"], text="aranankelime")) == 1
    assert store.query(accounts=["acct"], text="olmayankelime") == []
    store.close()


def test_dedup_keeps_only_most_recently_fetched_cross_account_copy(tmp_path):
    """Same Message-ID landing in two accounts (CC/forward) — dedup should
    collapse to one row without affecting the non-dedup default view."""
    store = Store(tmp_path / "mail.db")
    store.conn.execute(
        "INSERT INTO messages (account, message_id, source_uid, date_utc, subject, fetched_at) "
        "VALUES ('acct_a', 'same-msg', '1', ?, 's', '2026-01-01T00:00:00+00:00')",
        (_iso_days_ago(1),),
    )
    store.conn.execute(
        "INSERT INTO messages (account, message_id, source_uid, date_utc, subject, fetched_at) "
        "VALUES ('acct_b', 'same-msg', '2', ?, 's', '2026-01-02T00:00:00+00:00')",
        (_iso_days_ago(1),),
    )
    store.conn.commit()

    assert len(store.query(accounts=["acct_a", "acct_b"])) == 2
    deduped = store.query(accounts=["acct_a", "acct_b"], dedup=True)
    assert len(deduped) == 1
    assert deduped[0]["account"] == "acct_b"  # later fetched_at wins
    store.close()


def test_text_search_matches_special_characters_literally(tmp_path):
    """FTS5 query syntax treats quotes/parens/hyphens specially — user input
    must be escaped as a phrase literal so it can't crash the query."""
    store = Store(tmp_path / "mail.db")
    msg = Message(
        account="acct", message_id="m1", source_uid="1",
        date_utc=_iso_days_ago(1), subject='"weird" (subject) - here',
    )
    store.save([msg])

    assert len(store.query(accounts=["acct"], text='"weird" (subject) - here')) == 1
    store.close()
