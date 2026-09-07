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
        since=None, include_deleted=False, dedup=False, limit=30, json=True,
    )
    code = cli.cmd_list(args)

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["message_id"] == "<m1@x>"


def test_cmd_body_reads_stored_body_offline_without_hitting_source(tmp_path, monkeypatch, capsys):
    """If the message has a locally-stored body (fetched after the body-storage
    change), cmd_body must use it directly — no source/account lookup at all,
    so it also works for a since-purged or misconfigured account."""
    db_path = tmp_path / "mail.db"
    monkeypatch.setattr(cli, "DEFAULT_DB", db_path)
    store = Store(db_path)
    store.save([
        Message(
            account="acct", message_id="<m1@x>", source_uid="1",
            date_utc="2026-01-01T00:00:00+00:00", subject="konu",
            body="tam gövde burada",
        )
    ])
    store.close()
    row_id = Store(db_path).conn.execute("SELECT id FROM messages").fetchone()["id"]

    def _boom(*args, **kwargs):
        raise AssertionError("kaynağa hiç dönülmemeli — gövde yerelde var")

    monkeypatch.setattr(cli, "select_accounts", _boom)

    code = cli.cmd_body(argparse.Namespace(id=row_id, json=False))

    assert code == 0
    assert "tam gövde burada" in capsys.readouterr().out


def test_cmd_export_writes_mbox_file(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "mail.db"
    monkeypatch.setattr(cli, "DEFAULT_DB", db_path)
    _seed(db_path)

    out_path = tmp_path / "acct.mbox"
    code = cli.cmd_export(argparse.Namespace(
        account="acct", out=str(out_path), include_deleted=False, limit=1_000_000,
    ))

    assert code == 0
    assert out_path.exists()
    assert "1 mesaj yazıldı" in capsys.readouterr().out
