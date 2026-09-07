"""Tests for GmailIMAPSource's incremental fetch — in particular the --limit
gap bug where taking the newest N pending UIDs permanently skipped everything
in between (see mailfetch/sources/gmail_imap.py fetch())."""
from __future__ import annotations

import pytest

from mailfetch.config import Account
from mailfetch.sources.gmail_imap import GmailIMAPSource
from mailfetch.store import Store


class FakeIMAP:
    """Minimal imaplib.IMAP4_SSL stand-in backed by an in-memory UID -> raw map."""

    def __init__(self, messages: dict[int, bytes]):
        self.messages = messages
        self.uidvalidity = "1"

    def select(self, folder, readonly=True):
        return "OK", [str(len(self.messages)).encode()]

    def response(self, key):
        if key == "UIDVALIDITY":
            return "OK", [self.uidvalidity.encode()]
        return "OK", [None]

    def uid(self, command, *args):
        if command == "search":
            _tag, *criteria = args
            if criteria[0] == "UID":
                lo = int(criteria[1].split(":")[0])
                uids = sorted(u for u in self.messages if u >= lo)
            else:
                uids = sorted(self.messages)
            return "OK", [b" ".join(str(u).encode() for u in uids)]
        if command == "fetch":
            chunk, spec = args
            requested = [int(x) for x in chunk.split(",")]
            data = []
            for uid in requested:
                if "BODY.PEEK[]" in spec:
                    prefix = f"{uid} (UID {uid} FLAGS ())".encode()
                    data.append((prefix, self.messages[uid]))
                else:
                    data.append(f"{uid} (UID {uid} FLAGS (\\Seen))".encode())
            return "OK", data
        raise AssertionError(f"unexpected uid command: {command}")

    def close(self):
        pass

    def logout(self):
        pass


def _raw_email(subject: str) -> bytes:
    return (
        f"Subject: {subject}\r\n"
        f"From: sender@example.com\r\n"
        f"Message-ID: <{subject}@example.com>\r\n"
        f"Date: Thu, 06 Aug 2026 10:00:00 +0000\r\n"
        f"\r\n"
        f"body\r\n"
    ).encode()


@pytest.fixture
def account() -> Account:
    return Account(
        name="test", type="gmail_imap", email="t@example.com", folder="INBOX",
        raw={"password": "x"},
    )


def _source(account, store, fake_conn, monkeypatch) -> GmailIMAPSource:
    source = GmailIMAPSource(account, store)
    monkeypatch.setattr(source, "_connect", lambda: fake_conn)
    return source


def test_limit_does_not_skip_messages_across_runs(tmp_path, account, monkeypatch):
    """Repeatedly fetching with a limit smaller than the backlog must eventually
    cover every pending message, with no gaps — this is the bug from the
    fix-prompt's item 1."""
    messages = {i: _raw_email(f"msg{i}") for i in range(1, 11)}  # 10 pending
    fake_conn = FakeIMAP(messages)
    store = Store(tmp_path / "mail.db")
    source = _source(account, store, fake_conn, monkeypatch)

    fetched: list = []
    for _ in range(3):  # 4 + 4 + 2 covers all 10
        batch = source.fetch(limit=4)
        store.save(batch)
        fetched.extend(batch)

    fetched_ids = {m.message_id for m in fetched}
    assert fetched_ids == {f"<msg{i}@example.com>" for i in range(1, 11)}
    store.close()


def _email_with_attachment(subject: str, filename: str, content: bytes) -> bytes:
    import base64

    encoded = base64.b64encode(content).decode()
    return (
        f"Subject: {subject}\r\n"
        "From: sender@example.com\r\n"
        f"Message-ID: <{subject}@example.com>\r\n"
        "Date: Thu, 06 Aug 2026 10:00:00 +0000\r\n"
        'Content-Type: multipart/mixed; boundary="B"\r\n'
        "\r\n"
        "--B\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        "\r\nmerhaba\r\n"
        "--B\r\n"
        "Content-Type: application/octet-stream\r\n"
        "Content-Transfer-Encoding: base64\r\n"
        f'Content-Disposition: attachment; filename="{filename}"\r\n'
        f"\r\n{encoded}\r\n"
        "--B--\r\n"
    ).encode()


def test_fetch_with_attachments_saves_files_to_disk(tmp_path, account, monkeypatch):
    monkeypatch.setattr("mailfetch.config.ATTACHMENTS_DIR", tmp_path / "attachments")
    raw = _email_with_attachment("att-mail", "not.txt", b"dosya icerigi")
    fake_conn = FakeIMAP({1: raw})
    store = Store(tmp_path / "mail.db")
    source = _source(account, store, fake_conn, monkeypatch)

    msgs = source.fetch(with_attachments=True)

    assert len(msgs) == 1
    saved = tmp_path / "attachments" / account.name / "1" / "not.txt"
    assert saved.read_bytes() == b"dosya icerigi"
    store.close()


def test_fetch_without_flag_does_not_save_attachments(tmp_path, account, monkeypatch):
    monkeypatch.setattr("mailfetch.config.ATTACHMENTS_DIR", tmp_path / "attachments")
    raw = _email_with_attachment("att-mail2", "not.txt", b"dosya icerigi")
    fake_conn = FakeIMAP({1: raw})
    store = Store(tmp_path / "mail.db")
    source = _source(account, store, fake_conn, monkeypatch)

    source.fetch()

    assert not (tmp_path / "attachments").exists()
    store.close()


def test_fetch_populates_full_body_not_just_snippet(tmp_path, account, monkeypatch):
    """Body is stored locally now (no extra IMAP round trip — the full raw
    message is already downloaded for parsing), enabling offline `body` and
    full-text search over more than the ~300-char snippet."""
    fake_conn = FakeIMAP({1: _raw_email("m1")})
    store = Store(tmp_path / "mail.db")
    source = _source(account, store, fake_conn, monkeypatch)

    msgs = source.fetch()

    assert len(msgs) == 1
    assert msgs[0].body == "body"
    store.close()


def test_since_days_warning_when_incremental_state_exists(
    tmp_path, account, monkeypatch, capsys
):
    fake_conn = FakeIMAP({1: _raw_email("m1")})
    store = Store(tmp_path / "mail.db")
    store.set_state(account.name, "last_uid", "1")
    store.set_state(account.name, "uidvalidity", fake_conn.uidvalidity)
    source = _source(account, store, fake_conn, monkeypatch)

    source.fetch(since_days=7)

    captured = capsys.readouterr()
    assert "[UYARI]" in captured.err
    assert "--since-days" in captured.err
    store.close()


def test_since_days_used_when_no_incremental_state(tmp_path, account, monkeypatch, capsys):
    """No prior last_uid -> since_days should actually apply, no warning."""
    fake_conn = FakeIMAP({1: _raw_email("m1")})
    store = Store(tmp_path / "mail.db")
    source = _source(account, store, fake_conn, monkeypatch)

    msgs = source.fetch(since_days=7)

    captured = capsys.readouterr()
    assert "[UYARI]" not in captured.err
    assert len(msgs) == 1
    store.close()


def test_refresh_flags_parses_seen_flags_correctly(tmp_path, account, monkeypatch):
    """Exercises _UID_RE/_FLAGS_RE directly: refresh_flags() must hand Store.reconcile
    a {uid: is_read} mapping that matches the raw IMAP FLAGS response."""

    class FlagsIMAP(FakeIMAP):
        def uid(self, command, *args):
            if command == "search":
                return "OK", [b"1 2"]
            if command == "fetch":
                return "OK", [
                    b"1 (UID 1 FLAGS (\\Seen))",
                    b"2 (UID 2 FLAGS ())",
                ]
            return super().uid(command, *args)

    fake = FlagsIMAP({})
    store = Store(tmp_path / "mail.db")
    source = _source(account, store, fake, monkeypatch)

    captured: dict = {}
    orig_reconcile = store.reconcile

    def spy_reconcile(acct, days, seen):
        captured["seen"] = seen
        return orig_reconcile(acct, days, seen)

    monkeypatch.setattr(store, "reconcile", spy_reconcile)

    source.refresh_flags(14)

    assert captured["seen"] == {"1": True, "2": False}
    store.close()


def test_search_applies_since_days_zero_instead_of_all(tmp_path, account, monkeypatch):
    """since_days=0 ("bugünden itibaren") is falsy in Python — must still build
    a SINCE search, not silently fall through to ALL like an unset since_days."""
    fake_conn = FakeIMAP({})
    calls: list[tuple] = []
    orig_uid = fake_conn.uid

    def spy_uid(command, *args):
        if command == "search":
            calls.append(args)
        return orig_uid(command, *args)

    monkeypatch.setattr(fake_conn, "uid", spy_uid)
    store = Store(tmp_path / "mail.db")
    source = _source(account, store, fake_conn, monkeypatch)

    source._search(fake_conn, last_uid=0, since_days=0)

    assert calls[0][1] == "SINCE"
    store.close()
