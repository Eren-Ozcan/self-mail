"""OutlookIMAPSource şu an tamamen GmailIMAPSource'tan miras alıyor, tek farkı
HOST/PORT — bunların doğru değerlere geçersiz kılındığını ve fetch() gibi
kalıtımlı davranışın çalıştığını doğrular."""
from __future__ import annotations

from mailfetch.config import Account
from mailfetch.sources.outlook_imap import OutlookIMAPSource
from mailfetch.store import Store

from test_gmail_imap_source import FakeIMAP, _raw_email


def test_host_and_port_overridden():
    assert OutlookIMAPSource.HOST == "outlook.office365.com"
    assert OutlookIMAPSource.PORT == 993


def test_inherits_gmail_fetch_behavior(tmp_path, monkeypatch):
    account = Account(
        name="hotmail_imap", type="outlook_imap", email="t@outlook.com", folder="INBOX",
        raw={"password": "x"},
    )
    fake = FakeIMAP({1: _raw_email("m1")})
    store = Store(tmp_path / "mail.db")
    source = OutlookIMAPSource(account, store)
    monkeypatch.setattr(source, "_connect", lambda: fake)

    msgs = source.fetch()

    assert len(msgs) == 1
    assert msgs[0].message_id == "<m1@example.com>"
    store.close()
