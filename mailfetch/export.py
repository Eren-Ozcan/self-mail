"""Exports messages from the local database to mbox format."""

from __future__ import annotations

import mailbox
import sqlite3
from datetime import datetime
from email.utils import format_datetime
from pathlib import Path
from typing import Iterable


def _row_body(row: sqlite3.Row) -> str:
    """Falls back to the best text available when the `body` column does not
    exist yet (older schema) or is empty for that message: the snippet, or an
    empty string."""
    if "body" in row.keys() and row["body"]:
        return row["body"]
    return row["snippet"] or ""


def write_mbox(rows: Iterable[sqlite3.Row], path: Path) -> int:
    """Writes the rows to the mbox file at `path` (creating it if needed).
    Returns the number of messages written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    box = mailbox.mbox(str(path))
    box.lock()
    try:
        count = 0
        for row in rows:
            msg = mailbox.mboxMessage()
            msg["From"] = row["from_addr"] or ""
            msg["To"] = row["to_addrs"] or ""
            msg["Subject"] = row["subject"] or ""
            try:
                msg["Date"] = format_datetime(datetime.fromisoformat(row["date_utc"]))
            except (ValueError, TypeError):
                msg["Date"] = row["date_utc"] or ""
            msg["Message-ID"] = row["message_id"] or ""
            msg.set_payload(_row_body(row), charset="utf-8")
            box.add(msg)
            count += 1
        return count
    finally:
        box.unlock()
        box.close()
