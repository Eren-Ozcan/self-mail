"""Erişimin kesintisiz kalmasını sağlayan davranışlar: günlük dosyası açılamasa
da çekimin sürmesi ve last_sync'in her başarılı taramada yazılması."""
from __future__ import annotations

import logging

import pytest

from mailfetch.__main__ import _fetch_logger
from mailfetch.config import Account, ConfigError
from mailfetch.runner import fetch_all
from mailfetch.sources.base import AuthExpiredError, SourceError
from mailfetch.sources.gmail_imap import GmailIMAPSource
from mailfetch.store import Store

from test_gmail_imap_source import FakeIMAP, _raw_email


@pytest.fixture
def account() -> Account:
    return Account(
        name="test", type="gmail_imap", email="t@example.com", folder="INBOX",
        raw={"password": "x"},
    )


@pytest.fixture(autouse=True)
def _clean_logger():
    """_fetch_logger handler'ları modül düzeyinde önbelleğe alıyor; testler
    birbirinin kurulumunu görmesin."""
    logger = logging.getLogger("mailfetch.fetch")
    logger.handlers.clear()
    yield
    logger.handlers.clear()


def test_fetch_logger_survives_unopenable_log_file(monkeypatch, capsys):
    """Kilitli/erişilemez günlük dosyası çekimi iptal ettirmemeli — üst üste
    binen iki çalıştırmada ikincisi tam olarak böyle ölüyordu."""
    def boom(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(logging, "FileHandler", boom)

    logger = _fetch_logger()

    assert isinstance(logger.handlers[0], logging.NullHandler)
    assert "[UYARI]" in capsys.readouterr().err
    logger.info("bu satır sessizce yutulmalı, hata fırlatmamalı")


def test_fetch_logger_uses_file_handler_when_available(monkeypatch, tmp_path):
    monkeypatch.setattr("mailfetch.__main__.LOG_FILE", tmp_path / "fetch.log")

    logger = _fetch_logger()

    assert isinstance(logger.handlers[0], logging.FileHandler)
    logger.handlers[0].close()


def test_last_sync_written_when_no_new_messages(tmp_path, account, monkeypatch):
    """Sessiz hesap da 'tarandı' damgası almalı; aksi hâlde sağlıklı bir hesap
    senkronu durmuş gibi görünür."""
    store = Store(tmp_path / "mail.db")
    store.set_state(account.name, "last_uid", "5")
    fake = FakeIMAP({})  # bekleyen mesaj yok
    source = GmailIMAPSource(account, store)
    monkeypatch.setattr(source, "_connect", lambda: fake)

    assert source.fetch() == []
    assert store.get_state(account.name, "last_sync") is not None
    store.close()


def test_last_sync_advances_on_later_run(tmp_path, account, monkeypatch):
    store = Store(tmp_path / "mail.db")
    fake = FakeIMAP({1: _raw_email("m1")})
    source = GmailIMAPSource(account, store)
    monkeypatch.setattr(source, "_connect", lambda: fake)

    source.fetch()
    first = store.get_state(account.name, "last_sync")
    store.set_state(account.name, "last_sync", "2000-01-01T00:00:00+00:00")
    source.fetch()  # bu kez yeni mesaj yok
    second = store.get_state(account.name, "last_sync")

    assert first is not None
    assert second > "2000-01-01T00:00:00+00:00"
    store.close()


class _FlakyThenOkSource:
    """First fetch() call raises, second succeeds — models a transient blip."""

    def __init__(self, account, store):
        self.account = account
        self.calls = 0

    def fetch(self, **kwargs):
        self.calls += 1
        if self.calls == 1:
            raise SourceError("geçici ağ hatası")
        return []

    def refresh_flags(self, days):
        return 0


class _AlwaysAuthExpiredSource:
    def __init__(self, account, store):
        self.account = account
        self.calls = 0

    def fetch(self, **kwargs):
        self.calls += 1
        raise AuthExpiredError("token düştü")

    def refresh_flags(self, days):
        return 0


def test_fetch_all_retries_once_on_transient_error(tmp_path, account, monkeypatch):
    monkeypatch.setattr("mailfetch.runner.RETRY_DELAY_SECONDS", 0)
    monkeypatch.setattr("mailfetch.runner.build_source", lambda acc, store: _FlakyThenOkSource(acc, store))

    results = fetch_all([account], db_path=tmp_path / "mail.db", max_workers=1)

    assert results[0].ok is True


def test_fetch_all_does_not_retry_auth_expired(tmp_path, account, monkeypatch):
    monkeypatch.setattr("mailfetch.runner.RETRY_DELAY_SECONDS", 0)
    calls = []

    def build(acc, store):
        source = _AlwaysAuthExpiredSource(acc, store)
        calls.append(source)
        return source

    monkeypatch.setattr("mailfetch.runner.build_source", build)

    results = fetch_all([account], db_path=tmp_path / "mail.db", max_workers=1)

    assert results[0].ok is False
    assert results[0].needs_auth is True
    assert calls[0].calls == 1  # no retry — permanent failure, single attempt
