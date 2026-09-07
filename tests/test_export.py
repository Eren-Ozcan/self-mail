"""export.write_mbox: DB satırlarının mbox'a doğru yazılıp geri okunması."""
from __future__ import annotations

import mailbox
from datetime import datetime, timezone

from mailfetch.export import write_mbox
from mailfetch.models import Message
from mailfetch.store import Store


def _msg(message_id: str, subject: str, snippet: str = "") -> Message:
    return Message(
        account="acct",
        message_id=message_id,
        source_uid=message_id,
        date_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        from_addr="gonderen@example.com",
        to_addrs="alici@example.com",
        subject=subject,
        snippet=snippet,
    )


def test_write_mbox_roundtrip(tmp_path):
    store = Store(tmp_path / "mail.db")
    store.save([_msg("m1", "konu bir", snippet="ilk mesajın içeriği")])
    store.save([_msg("m2", "konu iki", snippet="ikinci mesajın içeriği")])
    rows = store.query(accounts=["acct"])
    store.close()

    out = tmp_path / "acct.mbox"
    count = write_mbox(rows, out)

    assert count == 2
    box = mailbox.mbox(str(out))
    subjects = sorted(msg["Subject"] for msg in box)
    assert subjects == ["konu bir", "konu iki"]
    bodies = {msg["Subject"]: msg.get_payload(decode=True).decode("utf-8") for msg in box}
    assert "ilk mesajın içeriği" in bodies["konu bir"]
    box.close()


def test_write_mbox_creates_parent_dir(tmp_path):
    store = Store(tmp_path / "mail.db")
    store.save([_msg("m1", "konu")])
    rows = store.query(accounts=["acct"])
    store.close()

    out = tmp_path / "nested" / "dir" / "acct.mbox"
    count = write_mbox(rows, out)

    assert count == 1
    assert out.exists()
