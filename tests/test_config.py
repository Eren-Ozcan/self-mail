"""Tests for config.load_accounts() error paths."""
from __future__ import annotations

import json

import pytest

from mailfetch.config import ConfigError, load_accounts


def _write(path, data) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def test_unknown_account_type_raises(tmp_path):
    accounts_file = tmp_path / "accounts.json"
    _write(accounts_file, {"accounts": [{"name": "a", "type": "yahoo_imap", "email": "a@x.com"}]})
    with pytest.raises(ConfigError, match="bilinmeyen 'type'"):
        load_accounts(accounts_file)


def test_duplicate_account_name_raises(tmp_path):
    accounts_file = tmp_path / "accounts.json"
    _write(accounts_file, {"accounts": [
        {"name": "a", "type": "gmail_imap", "email": "a@x.com"},
        {"name": "a", "type": "gmail_imap", "email": "b@x.com"},
    ]})
    with pytest.raises(ConfigError, match="Yinelenen hesap adı"):
        load_accounts(accounts_file)


def test_missing_name_raises(tmp_path):
    accounts_file = tmp_path / "accounts.json"
    _write(accounts_file, {"accounts": [{"type": "gmail_imap", "email": "a@x.com"}]})
    with pytest.raises(ConfigError, match="'name' alanı olmalı"):
        load_accounts(accounts_file)


def test_no_accounts_raises(tmp_path):
    accounts_file = tmp_path / "accounts.json"
    _write(accounts_file, {"accounts": []})
    with pytest.raises(ConfigError, match="hiç hesap tanımlı değil"):
        load_accounts(accounts_file)


def test_missing_env_var_raises_on_secret_access(tmp_path, monkeypatch):
    monkeypatch.delenv("MISSING_VAR_FOR_TEST", raising=False)
    accounts_file = tmp_path / "accounts.json"
    _write(accounts_file, {"accounts": [
        {"name": "a", "type": "gmail_imap", "email": "a@x.com", "password": "env:MISSING_VAR_FOR_TEST"},
    ]})
    accounts = load_accounts(accounts_file)
    with pytest.raises(ConfigError, match="tanımsız veya boş"):
        _ = accounts[0].secret
