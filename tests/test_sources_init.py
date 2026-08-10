"""Tests for build_source()'un hesap tipine göre doğru sınıfı seçmesi ve
bilinmeyen tipte ConfigError fırlatması."""
from __future__ import annotations

import pytest

from mailfetch.config import Account, ConfigError
from mailfetch.sources import GmailIMAPSource, GraphSource, OutlookIMAPSource, build_source
from mailfetch.store import Store


@pytest.mark.parametrize(
    "acc_type, expected_cls",
    [
        ("gmail_imap", GmailIMAPSource),
        ("outlook_imap", OutlookIMAPSource),
        ("graph", GraphSource),
    ],
)
def test_build_source_dispatches_to_correct_class(tmp_path, acc_type, expected_cls):
    account = Account(name="t", type=acc_type, email="t@example.com", raw={"password": "x", "client_id": "x"})
    store = Store(tmp_path / "mail.db")

    source = build_source(account, store)

    assert isinstance(source, expected_cls)
    store.close()


def test_build_source_raises_config_error_for_unknown_type(tmp_path):
    account = Account(name="t", type="yahoo_imap", email="t@example.com", raw={})
    store = Store(tmp_path / "mail.db")

    with pytest.raises(ConfigError, match="Bilinmeyen hesap tipi"):
        build_source(account, store)
    store.close()
