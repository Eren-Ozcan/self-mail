"""SQLite store: messages + per-account sync state."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from .models import Message

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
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

CREATE INDEX IF NOT EXISTS idx_messages_date    ON messages(date_utc DESC);
CREATE INDEX IF NOT EXISTS idx_messages_account ON messages(account, date_utc DESC);
CREATE INDEX IF NOT EXISTS idx_messages_from    ON messages(from_addr);

CREATE TABLE IF NOT EXISTS sync_state (
    account TEXT NOT NULL,
    key     TEXT NOT NULL,
    value   TEXT,
    PRIMARY KEY (account, key)
);
"""

# Forward-only migrations, applied via PRAGMA user_version. A freshly created
# database (SCHEMA above) starts at version 0 and runs through every migration
# up to SCHEMA_VERSION, same as an old database being upgraded — so the base
# CREATE TABLE stays untouched (v1) and every schema change lives here (v2+).
SCHEMA_VERSION = 3

MIGRATIONS: dict[int, tuple[str, ...]] = {
    2: (
        "ALTER TABLE messages ADD COLUMN deleted_at TEXT",
    ),
    3: (
        "ALTER TABLE messages ADD COLUMN body TEXT",
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
            subject, body, from_addr, from_name,
            content='messages', content_rowid='id'
        )
        """,
        # Backfills the index for rows that existed before the FTS table did —
        # only the triggers below cover inserts/updates from this point on.
        """
        INSERT INTO messages_fts(rowid, subject, body, from_addr, from_name)
        SELECT id, subject, body, from_addr, from_name FROM messages
        """,
        """
        CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid, subject, body, from_addr, from_name)
            VALUES (new.id, new.subject, new.body, new.from_addr, new.from_name);
        END
        """,
        """
        CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, subject, body, from_addr, from_name)
            VALUES ('delete', old.id, old.subject, old.body, old.from_addr, old.from_name);
        END
        """,
        """
        CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, subject, body, from_addr, from_name)
            VALUES ('delete', old.id, old.subject, old.body, old.from_addr, old.from_name);
            INSERT INTO messages_fts(rowid, subject, body, from_addr, from_name)
            VALUES (new.id, new.subject, new.body, new.from_addr, new.from_name);
        END
        """,
    ),
}


def _fts_query(text: str) -> str:
    """Wraps free-text input as an FTS5 phrase literal so characters with
    special meaning in FTS5 query syntax (", -, *, (, )...) are matched
    literally instead of raising a syntax error or being misinterpreted as
    operators — arbitrary user input into `search`/`list --from` etc. must
    never crash the query."""
    return '"' + text.replace('"', '""') + '"'


def _migrate(conn: sqlite3.Connection) -> None:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for version in sorted(v for v in MIGRATIONS if v > current):
        for statement in MIGRATIONS[version]:
            try:
                conn.execute(statement)
            except sqlite3.OperationalError as exc:
                # A fresh DB or one already patched by hand may already have the
                # column; tolerate that specific failure, re-raise anything else.
                if "duplicate column" not in str(exc).lower():
                    raise
        conn.execute(f"PRAGMA user_version = {version}")
    conn.commit()


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        _migrate(self.conn)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # --- senkron durumu ------------------------------------------------

    def get_state(self, account: str, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM sync_state WHERE account = ? AND key = ?", (account, key)
        ).fetchone()
        return row["value"] if row else default

    def set_state(self, account: str, key: str, value: str | None) -> None:
        self.conn.execute(
            "INSERT INTO sync_state (account, key, value) VALUES (?, ?, ?) "
            "ON CONFLICT(account, key) DO UPDATE SET value = excluded.value",
            (account, key, value),
        )
        self.conn.commit()

    def clear_state(self, account: str) -> None:
        self.conn.execute("DELETE FROM sync_state WHERE account = ?", (account,))
        self.conn.commit()

    # --- mesajlar ------------------------------------------------------

    def save(self, messages: Iterable[Message]) -> int:
        """Writes the messages, updating when (account, message_id) already
        exists. Returns the number of newly added (previously unseen)
        messages."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        new_count = 0
        cur = self.conn.cursor()
        for msg in messages:
            exists = cur.execute(
                "SELECT 1 FROM messages WHERE account = ? AND message_id = ?",
                (msg.account, msg.message_id),
            ).fetchone()
            cur.execute(
                """
                INSERT INTO messages (
                    account, message_id, source_uid, date_utc, from_name, from_addr,
                    to_addrs, subject, snippet, body, has_attachments, is_read, folder,
                    labels, fetched_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(account, message_id) DO UPDATE SET
                    source_uid = excluded.source_uid,
                    is_read    = excluded.is_read,
                    labels     = excluded.labels,
                    folder     = excluded.folder
                """,
                msg.as_row() + (now,),
            )
            if not exists:
                new_count += 1
        self.conn.commit()
        return new_count

    def reconcile(self, account: str, days: int, seen: dict[str, bool]) -> dict[str, int]:
        """Reconciles local state against a server-side snapshot of the last `days`
        days for one account. `seen` maps source_uid -> is_read for every message
        the server currently reports in that window (from a lightweight flags-only
        fetch — no bodies). Any local, non-deleted message in the same window whose
        source_uid is absent from `seen` is tombstoned (deleted_at set); everything
        present gets its is_read flag refreshed. Returns {"updated": N, "deleted": N}."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        cur = self.conn.cursor()

        updated = 0
        for source_uid, is_read in seen.items():
            cur.execute(
                "UPDATE messages SET is_read = ? "
                "WHERE account = ? AND source_uid = ? AND deleted_at IS NULL",
                (int(is_read), account, source_uid),
            )
            updated += cur.rowcount

        local_uids = {
            row["source_uid"]
            for row in cur.execute(
                "SELECT source_uid FROM messages "
                "WHERE account = ? AND date_utc >= ? AND deleted_at IS NULL",
                (account, cutoff),
            )
        }
        deleted = 0
        for source_uid in local_uids - seen.keys():
            cur.execute(
                "UPDATE messages SET deleted_at = ? "
                "WHERE account = ? AND source_uid = ? AND deleted_at IS NULL",
                (now, account, source_uid),
            )
            deleted += cur.rowcount

        self.conn.commit()
        return {"updated": updated, "deleted": deleted}

    def fetched_since(self, ts: str, *, accounts: list[str] | None = None) -> list[sqlite3.Row]:
        """Returns messages first stored at or after `ts` (ISO UTC). `fetched_at` is
        only written on INSERT — the ON CONFLICT branch in save() deliberately leaves
        it alone — so this is exactly the set of newly-seen messages for a run that
        recorded its start timestamp, not everything the run touched."""
        sql = [
            "SELECT * FROM messages WHERE fetched_at >= ? AND deleted_at IS NULL"
        ]
        params: list = [ts]
        if accounts:
            sql.append(f"AND account IN ({','.join('?' * len(accounts))})")
            params.extend(accounts)
        sql.append("ORDER BY account, date_utc DESC")
        return self.conn.execute(" ".join(sql), params).fetchall()

    def delete_account(self, account: str) -> int:
        cur = self.conn.execute("DELETE FROM messages WHERE account = ?", (account,))
        self.conn.commit()
        return cur.rowcount

    def query(
        self,
        *,
        accounts: list[str] | None = None,
        sender: str | None = None,
        subject: str | None = None,
        text: str | None = None,
        unread_only: bool = False,
        since: str | None = None,
        include_deleted: bool = False,
        dedup: bool = False,
        limit: int | None = 50,
    ) -> list[sqlite3.Row]:
        # Free-text search (`text`) goes through the FTS5 index (covers subject +
        # full body + sender, not just the ~300-char snippet); every other filter
        # stays plain LIKE on the base table — those fields are short, an index
        # buys nothing.
        if text:
            sql = [
                "SELECT messages.* FROM messages "
                "JOIN messages_fts ON messages_fts.rowid = messages.id "
                "WHERE messages_fts MATCH ?"
            ]
            params: list = [_fts_query(text)]
        else:
            sql = ["SELECT * FROM messages WHERE 1=1"]
            params = []
        if not include_deleted:
            sql.append("AND deleted_at IS NULL")
        if accounts:
            sql.append(f"AND account IN ({','.join('?' * len(accounts))})")
            params.extend(accounts)
        if sender:
            sql.append("AND (from_addr LIKE ? OR from_name LIKE ?)")
            params.extend([f"%{sender}%", f"%{sender}%"])
        if subject:
            sql.append("AND subject LIKE ?")
            params.append(f"%{subject}%")
        if unread_only:
            sql.append("AND is_read = 0")
        if since:
            sql.append("AND date_utc >= ?")
            params.append(since)
        if dedup:
            # Same mail landing in more than one account (CC/forward) shows up
            # as one row per account; keep only the most recently fetched copy
            # so totals in `list`/`stats`-adjacent views aren't inflated. This
            # is a display-time filter only — every account's own row still
            # exists (is_read/folder are per-account and must stay intact).
            sql.append(
                "AND messages.fetched_at = ("
                "SELECT MAX(m2.fetched_at) FROM messages m2 "
                "WHERE m2.message_id = messages.message_id"
                ")"
            )
        sql.append("ORDER BY date_utc DESC LIMIT ?")
        params.append(-1 if limit is None else limit)
        return self.conn.execute(" ".join(sql), params).fetchall()

    def mark_read_local(self, account: str, source_uids: list[str]) -> None:
        """Sets is_read=1 locally for messages just marked read on the server."""
        cur = self.conn.cursor()
        for uid in source_uids:
            cur.execute(
                "UPDATE messages SET is_read = 1 "
                "WHERE account = ? AND source_uid = ? AND deleted_at IS NULL",
                (account, uid),
            )
        self.conn.commit()

    def get_message(self, message_id: int) -> sqlite3.Row | None:
        """Fetches a single message by row id. Deleted (tombstone) rows are
        returned too - the body may still be on the server, so the decision is
        left to the caller."""
        return self.conn.execute(
            "SELECT * FROM messages WHERE id = ?", (message_id,)
        ).fetchone()

    def stats(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            """
            SELECT account,
                   COUNT(*)                        AS total,
                   SUM(CASE WHEN is_read = 0 THEN 1 ELSE 0 END) AS unread,
                   MIN(date_utc)                   AS oldest,
                   MAX(date_utc)                   AS newest
            FROM messages WHERE deleted_at IS NULL GROUP BY account ORDER BY account
            """
        ).fetchall()
