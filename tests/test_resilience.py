"""Erişimin kesintisiz kalmasını sağlayan davranışlar: günlük dosyası açılamasa
da çekimin sürmesi ve last_sync'in her başarılı taramada yazılması."""
from __future__ import annotations

import logging

import pytest

from mailfetch.__main__ import _fetch_logger
from mailfetch.config import Account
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
