"""A v1-schema database (pre-deleted_at) must upgrade to the current schema
on open, without losing any rows."""
from __future__ import annotations

import sqlite3

from mailfetch.store import SCHEMA_VERSION, Store


def _create_v1_db(path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE messages (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            account       TEXT NOT NULL,
            message_id    TEXT NOT NULL,
            source_uid    TEXT,
            date_utc      TEXT,
            from_name     TEXT,
            from_addr     TEXT,
            to_addrs      TEXT,
            subject       TEXT,
            snippet       TEXT,
            has_attachments INTEGER DEFAULT 0,
            is_read       INTEGER DEFAULT 0,
            folder        TEXT,
            labels        TEXT,
            fetched_at    TEXT NOT NULL,
            UNIQUE(account, message_id)
        );
        """
    )
    conn.execute(
        "INSERT INTO messages (account, message_id, source_uid, date_utc, folder, fetched_at) "
        "VALUES ('acct1', 'm1', '1', '2026-08-01T00:00:00+00:00', 'INBOX', '2026-08-01T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO messages (account, message_id, source_uid, date_utc, folder, fetched_at) "
        "VALUES ('acct2', 'm2', '2', '2026-08-01T00:00:00+00:00', 'Junk', '2026-08-01T00:00:00+00:00')"
    )
    conn.commit()
    conn.close()


def test_v1_db_upgrades_to_current_schema_without_data_loss(tmp_path):
    db_path = tmp_path / "mail.db"
    _create_v1_db(db_path)

    store = Store(db_path)
    rows = {
        r["message_id"]: r
        for r in store.query(accounts=["acct1", "acct2"], include_deleted=True)
    }
    assert len(rows) == 2
    assert rows["m1"]["folder"] == "INBOX"
    assert rows["m2"]["folder"] == "Junk"

    assert store.conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    store.close()


def test_opening_a_fresh_db_also_lands_on_current_schema(tmp_path):
    store = Store(tmp_path / "fresh.db")
    assert store.conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    # deleted_at must exist and be usable
    store.conn.execute("SELECT deleted_at FROM messages LIMIT 1")
    store.close()


def _create_v2_db(path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE messages (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            account       TEXT NOT NULL,
            message_id    TEXT NOT NULL,
            source_uid    TEXT,
            date_utc      TEXT,
            from_name     TEXT,
            from_addr     TEXT,
            to_addrs      TEXT,
            subject       TEXT,
            snippet       TEXT,
            has_attachments INTEGER DEFAULT 0,
            is_read       INTEGER DEFAULT 0,
            folder        TEXT,
            labels        TEXT,
            fetched_at    TEXT NOT NULL,
            deleted_at    TEXT,
            UNIQUE(account, message_id)
        );
        """
    )
    conn.execute(
        "INSERT INTO messages (account, message_id, source_uid, date_utc, subject, folder, fetched_at) "
        "VALUES ('acct1', 'm1', '1', '2026-08-01T00:00:00+00:00', 'hello world', 'INBOX', '2026-08-01T00:00:00+00:00')"
    )
    conn.commit()
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()


def test_v2_db_upgrades_to_v3_with_body_column_and_fts(tmp_path):
    db_path = tmp_path / "mail.db"
    _create_v2_db(db_path)

    store = Store(db_path)
    assert store.conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION

    rows = store.query(accounts=["acct1"])
    assert len(rows) == 1
    assert rows[0]["subject"] == "hello world"
    assert rows[0]["body"] is None  # no backfill — pre-migration messages stay empty

    # FTS index must exist and already cover the pre-existing row.
    matches = store.query(accounts=["acct1"], text="hello")
    assert len(matches) == 1
    store.close()
