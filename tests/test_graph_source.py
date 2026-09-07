"""Tests for GraphSource.fetch() — a plain requests mock, no real HTTP. Exists
mainly to catch the class of bug that shipped in the same change as item 3
(converting _to_message to an instance method left a stray reference to the
old local variable name, breaking every real fetch with a NameError that no
test caught until a live `mailfetch fetch` run surfaced it)."""
from __future__ import annotations

import pytest

from mailfetch.config import Account
from mailfetch.sources.graph import GraphSource
from mailfetch.store import Store


class FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


def _item(item_id: str, subject: str, received: str, is_read: bool = False) -> dict:
    return {
        "id": item_id,
        "internetMessageId": f"<{item_id}@example.com>",
        "subject": subject,
        "from": {"emailAddress": {"name": "Sender", "address": "sender@example.com"}},
        "toRecipients": [],
        "receivedDateTime": received,
        "bodyPreview": "body",
        "body": {"contentType": "text", "content": "full body text"},
        "isRead": is_read,
        "hasAttachments": False,
    }


@pytest.fixture
def account() -> Account:
    return Account(
        name="test", type="graph", email="t@example.com", folder="inbox",
        raw={"client_id": "x"},
    )


def _source(account, store, monkeypatch, token: str = "tok") -> GraphSource:
    source = GraphSource(account, store)
    monkeypatch.setattr(source, "_access_token", lambda: token)
    return source


def test_fetch_returns_messages_tagged_with_account_and_folder(tmp_path, account, monkeypatch):
    """Regression test for the NameError that shipped when _to_message became
    an instance method: fetch() must not crash, and every returned message
    must carry the right account name and folder."""
    payload = {
        "value": [
            _item("1", "first", "2026-08-06T09:00:00Z"),
            _item("2", "second", "2026-08-06T10:00:00.1234567Z"),
        ]
    }

    def fake_get(url, headers=None, params=None, timeout=None):
        return FakeResponse(200, payload)

    store = Store(tmp_path / "mail.db")
    source = _source(account, store, monkeypatch)
    monkeypatch.setattr("mailfetch.sources.graph.requests.get", fake_get)

    messages = source.fetch()

    assert len(messages) == 2
    assert {m.account for m in messages} == {"test"}
    assert {m.folder for m in messages} == {"inbox"}
    assert store.get_state("test", "last_datetime") == "2026-08-06T10:00:00.1234567+00:00"
    assert {m.body for m in messages} == {"full body text"}
    store.close()


def test_fetch_requests_body_field_and_converts_html(tmp_path, account, monkeypatch):
    """Full body must come from the same list call (no per-message round trip);
    HTML content is converted to readable plain text like fetch_body() does."""
    item = _item("1", "s", "2026-08-06T09:00:00Z")
    item["body"] = {"contentType": "html", "content": "<p>hello</p>"}
    payload = {"value": [item]}
    seen_params = {}

    def fake_get(url, headers=None, params=None, timeout=None):
        if params:
            seen_params.update(params)
        return FakeResponse(200, payload)

    store = Store(tmp_path / "mail.db")
    source = _source(account, store, monkeypatch)
    monkeypatch.setattr("mailfetch.sources.graph.requests.get", fake_get)

    messages = source.fetch()

    assert "body" in seen_params["$select"]
    assert messages[0].body == "hello"
    store.close()


def test_fetch_with_attachments_downloads_only_when_flagged(tmp_path, account, monkeypatch):
    monkeypatch.setattr("mailfetch.config.ATTACHMENTS_DIR", tmp_path / "attachments")
    item = _item("1", "s", "2026-08-06T09:00:00Z")
    item["hasAttachments"] = True
    payload = {"value": [item]}
    attachments_payload = {
        "value": [{"name": "not.txt", "contentBytes": __import__("base64").b64encode(b"icerik").decode()}]
    }
    calls: list[str] = []

    def fake_get(url, headers=None, params=None, timeout=None):
        calls.append(url)
        if url.endswith("/attachments"):
            return FakeResponse(200, attachments_payload)
        return FakeResponse(200, payload)

    store = Store(tmp_path / "mail.db")
    source = _source(account, store, monkeypatch)
    monkeypatch.setattr("mailfetch.sources.graph.requests.get", fake_get)

    source.fetch(with_attachments=True)

    assert any(u.endswith("/messages/1/attachments") for u in calls)
    saved = tmp_path / "attachments" / "test" / "1" / "not.txt"
    assert saved.read_bytes() == b"icerik"
    store.close()


def test_fetch_without_flag_skips_attachment_call(tmp_path, account, monkeypatch):
    item = _item("1", "s", "2026-08-06T09:00:00Z")
    item["hasAttachments"] = True
    payload = {"value": [item]}
    calls: list[str] = []

    def fake_get(url, headers=None, params=None, timeout=None):
        calls.append(url)
        return FakeResponse(200, payload)

    store = Store(tmp_path / "mail.db")
    source = _source(account, store, monkeypatch)
    monkeypatch.setattr("mailfetch.sources.graph.requests.get", fake_get)

    source.fetch()

    assert not any(u.endswith("/attachments") for u in calls)
    store.close()


def test_refresh_flags_follows_pagination(tmp_path, account, monkeypatch):
    """@odata.nextLink paging must be fully consumed and merged into one seen map
    before Store.reconcile() is called — not just the first page."""
    page1 = {"value": [{"id": "a", "isRead": True}], "@odata.nextLink": "https://graph/page2"}
    page2 = {"value": [{"id": "b", "isRead": False}]}
    calls: list[str] = []

    def fake_get(url, headers=None, params=None, timeout=None):
        calls.append(url)
        return FakeResponse(200, page1 if len(calls) == 1 else page2)

    store = Store(tmp_path / "mail.db")
    source = _source(account, store, monkeypatch)
    monkeypatch.setattr("mailfetch.sources.graph.requests.get", fake_get)

    captured: dict = {}
    orig_reconcile = store.reconcile

    def spy_reconcile(acct, days, seen):
        captured["seen"] = seen
        return orig_reconcile(acct, days, seen)

    monkeypatch.setattr(store, "reconcile", spy_reconcile)

    source.refresh_flags(14)

    assert len(calls) == 2
    assert captured["seen"] == {"a": True, "b": False}
    store.close()


def test_fetch_applies_since_days_zero_instead_of_all(tmp_path, account, monkeypatch):
    """since_days=0 ("bugünden itibaren") is falsy in Python — must still add a
    $filter, not silently behave like an unset since_days (which fetches everything)."""
    seen_params: list[dict] = []

    def fake_get(url, headers=None, params=None, timeout=None):
        if params is not None:
            seen_params.append(params)
        return FakeResponse(200, {"value": []})

    store = Store(tmp_path / "mail.db")
    source = _source(account, store, monkeypatch)
    monkeypatch.setattr("mailfetch.sources.graph.requests.get", fake_get)

    source.fetch(since_days=0)

    assert "$filter" in seen_params[0]
    store.close()
