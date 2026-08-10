"""Doğrudan Store'a bağlanan CLI komut fonksiyonları (cmd_*) için kapsam —
argparse ayrıştırmasını atlayıp Namespace'i elle kurar."""
from __future__ import annotations

import argparse
import json

from mailfetch import __main__ as cli
from mailfetch.models import Message
from mailfetch.store import Store


def _seed(db_path, account: str = "acct") -> None:
    store = Store(db_path)
    store.save([
        Message(
            account=account, message_id="<m1@x>", source_uid="1",
            date_utc="2026-01-01T00:00:00+00:00", subject="konu",
        )
    ])
    store.close()


def test_cmd_purge_deletes_account_messages(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "mail.db"
    monkeypatch.setattr(cli, "DEFAULT_DB", db_path)
    _seed(db_path)

    code = cli.cmd_purge(argparse.Namespace(account="acct"))

    assert code == 0
    assert "1 mesaj kalıcı olarak silindi" in capsys.readouterr().out
    store = Store(db_path)
    assert store.query(accounts=["acct"]) == []
    store.close()


def test_cmd_purge_reports_zero_for_unknown_account(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "mail.db"
    monkeypatch.setattr(cli, "DEFAULT_DB", db_path)
    _seed(db_path)

    code = cli.cmd_purge(argparse.Namespace(account="baska-hesap"))

    assert code == 0
    assert "0 mesaj kalıcı olarak silindi" in capsys.readouterr().out


def test_cmd_stats_json_output_is_valid_json(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "mail.db"
    monkeypatch.setattr(cli, "DEFAULT_DB", db_path)
    _seed(db_path)

    code = cli.cmd_stats(argparse.Namespace(json=True))

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["account"] == "acct"
    assert payload[0]["total"] == 1


def test_cmd_list_json_output_is_valid_json(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "mail.db"
    monkeypatch.setattr(cli, "DEFAULT_DB", db_path)
    _seed(db_path)

    args = argparse.Namespace(
        account=None, from_addr=None, subject=None, unread=False,
        since=None, include_deleted=False, limit=30, json=True,
    )
    code = cli.cmd_list(args)

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["message_id"] == "<m1@x>"
