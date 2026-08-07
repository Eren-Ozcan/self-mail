"""Tam gövde çekme (`mailfetch body`) kapsamı: HTML→metin dönüşümü, IMAP ve
Graph kaynaklarının fetch_body'si, ve gövdesi olmayan/eksik satır durumları."""
from __future__ import annotations

import pytest

from mailfetch.config import Account
from mailfetch.models import Message
from mailfetch.sources.base import html_to_body_text
from mailfetch.sources.gmail_imap import GmailIMAPSource
from mailfetch.sources.graph import GraphSource
from mailfetch.store import Store

from test_gmail_imap_source import FakeIMAP


# --- html_to_body_text ---------------------------------------------------


def test_body_text_keeps_paragraph_breaks():
    """Snippet yolu (html_to_text) her şeyi tek satıra indirir; gövdede blok
    yapısı korunmalı, yoksa uzun mail okunamaz hâle gelir."""
    out = html_to_body_text("<p>Merhaba Eren,</p><p>İkinci paragraf.</p>")
    assert out == "Merhaba Eren,\n\nİkinci paragraf."


def test_body_text_drops_script_and_style_content():
    out = html_to_body_text(
        "<style>.x{color:red}</style><script>var a=1;</script><p>Gerçek metin</p>"
    )
    assert out == "Gerçek metin"
    assert "color:red" not in out and "var a" not in out


def test_body_text_unescapes_entities_and_is_not_truncated():
    long_line = "kelime " * 200  # snippet sınırı 300 karakter, gövdede sınır yok
    out = html_to_body_text(f"<div>{long_line}</div><div>Sezzle &amp; Co</div>")
    assert len(out) > 300
    assert "Sezzle & Co" in out


def test_body_text_handles_br_and_list_items():
    out = html_to_body_text("bir<br>iki<ul><li>a</li><li>b</li></ul>")
    assert out.splitlines() == ["bir", "iki", "a", "b"]


# --- Gmail IMAP ----------------------------------------------------------


def _multipart(plain: str, html: str) -> bytes:
    return (
        "Subject: test\r\n"
        "From: hr@example.com\r\n"
        "Message-ID: <b1@example.com>\r\n"
        "Date: Thu, 06 Aug 2026 10:00:00 +0000\r\n"
        'Content-Type: multipart/alternative; boundary="B"\r\n'
        "\r\n"
        "--B\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        f"\r\n{plain}\r\n"
        "--B\r\n"
        "Content-Type: text/html; charset=utf-8\r\n"
        f"\r\n{html}\r\n"
        "--B--\r\n"
    ).encode()


@pytest.fixture
def account() -> Account:
    return Account(
        name="test", type="gmail_imap", email="t@example.com", folder="INBOX",
        raw={"password": "x"},
    )


def test_imap_fetch_body_prefers_plain_text(tmp_path, account, monkeypatch):
    body = "Uzun gövde.\n\nİkinci paragraf." + " dolgu" * 100
    fake = FakeIMAP({7: _multipart(body, "<p>html sürümü</p>")})
    store = Store(tmp_path / "mail.db")
    source = GmailIMAPSource(account, store)
    monkeypatch.setattr(source, "_connect", lambda: fake)

    assert source.fetch_body("7") == body.strip()
    store.close()


def test_imap_fetch_body_falls_back_to_html(tmp_path, account, monkeypatch):
    raw = (
        "Subject: t\r\nFrom: a@b.c\r\nMessage-ID: <h@x>\r\n"
        "Date: Thu, 06 Aug 2026 10:00:00 +0000\r\n"
        "Content-Type: text/html; charset=utf-8\r\n\r\n"
        "<p>Birinci</p><p>İkinci</p>\r\n"
    ).encode()
    fake = FakeIMAP({3: raw})
    store = Store(tmp_path / "mail.db")
    source = GmailIMAPSource(account, store)
    monkeypatch.setattr(source, "_connect", lambda: fake)

    assert source.fetch_body("3") == "Birinci\n\nİkinci"
    store.close()


def test_snippet_still_truncates_after_refactor(tmp_path, account, monkeypatch):
    """_snippet ve _body_text artık aynı part yürüyüşünü paylaşıyor — snippet'in
    300 karakter sınırı bu paylaşımdan sonra da yerinde olmalı."""
    fake = FakeIMAP({1: _multipart("x" * 900, "<p>y</p>")})
    store = Store(tmp_path / "mail.db")
    source = GmailIMAPSource(account, store)
    monkeypatch.setattr(source, "_connect", lambda: fake)

    msgs = source.fetch()

    assert len(msgs[0].snippet) == 300
    store.close()


def test_imap_fetch_body_missing_uid_raises(tmp_path, account, monkeypatch):
    from mailfetch.sources.base import SourceError

    class EmptyIMAP(FakeIMAP):
        def uid(self, command, *args):
            if command == "fetch":
                return "OK", [None]
            return super().uid(command, *args)

    store = Store(tmp_path / "mail.db")
    source = GmailIMAPSource(account, store)
    monkeypatch.setattr(source, "_connect", lambda: EmptyIMAP({}))

    with pytest.raises(SourceError, match="bulunamadı"):
        source.fetch_body("99")
    store.close()


# --- Graph ---------------------------------------------------------------


class FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self) -> dict:
        return self._payload


def _graph_source(tmp_path, monkeypatch, response: FakeResponse) -> GraphSource:
    account = Account(
        name="hot", type="graph", email="t@hotmail.com", folder="inbox",
        raw={"client_id": "cid"},
    )
    source = GraphSource(account, Store(tmp_path / "mail.db"))
    monkeypatch.setattr(source, "_access_token", lambda: "tok")
    monkeypatch.setattr("mailfetch.sources.graph.requests.get", lambda *a, **k: response)
    return source


def test_graph_fetch_body_converts_html(tmp_path, monkeypatch):
    resp = FakeResponse(200, {"body": {"contentType": "html", "content": "<p>Selam</p><p>Eren</p>"}})
    source = _graph_source(tmp_path, monkeypatch, resp)

    assert source.fetch_body("AAMk123") == "Selam\n\nEren"
    source.store.close()


def test_graph_fetch_body_passes_through_plain_text(tmp_path, monkeypatch):
    resp = FakeResponse(200, {"body": {"contentType": "text", "content": "  düz metin  "}})
    source = _graph_source(tmp_path, monkeypatch, resp)

    assert source.fetch_body("AAMk123") == "düz metin"
    source.store.close()


def test_graph_fetch_body_404_raises(tmp_path, monkeypatch):
    from mailfetch.sources.base import SourceError

    source = _graph_source(tmp_path, monkeypatch, FakeResponse(404, {}))

    with pytest.raises(SourceError, match="bulunamadı"):
        source.fetch_body("yok")
    source.store.close()


# --- store.get_message ---------------------------------------------------


def test_get_message_returns_row_and_none(tmp_path):
    store = Store(tmp_path / "mail.db")
    store.save([
        Message(
            account="test", message_id="<m1@x>", source_uid="5", date_utc="2026-08-01T00:00:00+00:00",
            from_name="A", from_addr="a@b.c", to_addrs="me@x", subject="konu",
            snippet="s", has_attachments=False, is_read=True, folder="INBOX", labels="",
        )
    ])
    row_id = store.conn.execute("SELECT id FROM messages").fetchone()["id"]

    assert store.get_message(row_id)["source_uid"] == "5"
    assert store.get_message(999999) is None
    store.close()
