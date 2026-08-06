"""CLI giriş noktası.

Kullanım:
    python -m mailfetch check                    # tüm hesaplara bağlantı testi
    python -m mailfetch auth hotmail              # Graph hesabı için device-code girişi
    python -m mailfetch fetch                     # tüm etkin hesapları artımlı çek
    python -m mailfetch fetch --account account2 --since-days 7
    python -m mailfetch fetch --reset --account hotmail   # o hesabı baştan tara
    python -m mailfetch list --unread --limit 20
    python -m mailfetch search "invoice" --account creative
    python -m mailfetch stats
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from .config import Account, ConfigError, DEFAULT_DB, LOG_FILE, select_accounts
from .runner import fetch_all
from .sources import build_source
from .sources.base import SourceError
from .store import Store


def _fetch_logger() -> logging.Logger:
    """File logger for `fetch` runs — independent of shell output redirection,
    so a scheduled/cron run's results are queryable even if stdout was dropped."""
    logger = logging.getLogger("mailfetch.fetch")
    if not logger.handlers:
        logger.setLevel(logging.INFO)
        handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
        logger.addHandler(handler)
    return logger


def _print_err(msg: str) -> None:
    print(f"HATA: {msg}", file=sys.stderr)


def cmd_check(args: argparse.Namespace) -> int:
    try:
        accounts = select_accounts(args.account)
    except ConfigError as exc:
        _print_err(str(exc))
        return 1

    ok_all = True
    with Store(DEFAULT_DB) as store:
        for acc in accounts:
            source = build_source(acc, store)
            try:
                status = source.check()
                print(f"[OK]   {acc.name:<12} {status}")
            except (SourceError, ConfigError) as exc:
                ok_all = False
                print(f"[FAIL] {acc.name:<12} {exc}")
    return 0 if ok_all else 1


def cmd_auth(args: argparse.Namespace) -> int:
    try:
        accounts = select_accounts([args.account])
    except ConfigError as exc:
        _print_err(str(exc))
        return 1

    acc: Account = accounts[0]
    if acc.type != "graph":
        _print_err(f"'{acc.name}' bir Graph (Hotmail/Outlook) hesabı değil, ayrı yetkilendirme gerekmiyor.")
        return 1

    with Store(DEFAULT_DB) as store:
        source = build_source(acc, store)
        try:
            print(source.authenticate())
            return 0
        except (SourceError, ConfigError) as exc:
            _print_err(str(exc))
            return 1


def cmd_fetch(args: argparse.Namespace) -> int:
    try:
        accounts = select_accounts(args.account)
    except ConfigError as exc:
        _print_err(str(exc))
        return 1

    results = fetch_all(
        accounts,
        limit=args.limit,
        since_days=args.since_days,
        reset=args.reset,
        refresh=not args.no_refresh,
        db_path=DEFAULT_DB,
        max_workers=min(len(accounts), 6),
    )

    logger = _fetch_logger()
    ok_all = True
    total_new = 0
    for r in results:
        if r.ok:
            total_new += r.new_count
            line = f"[OK]   {r.account:<12} {r.new_count} yeni / {r.total_count} çekildi"
        else:
            ok_all = False
            line = f"[FAIL] {r.account:<12} {r.error}"
        print(line)
        logger.info(line)
    summary = f"Toplam yeni mesaj: {total_new}"
    print(f"\n{summary}")
    logger.info(summary)
    return 0 if ok_all else 1


def _print_json(rows) -> None:
    print(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=2))


def cmd_list(args: argparse.Namespace) -> int:
    with Store(DEFAULT_DB) as store:
        rows = store.query(
            accounts=args.account,
            sender=args.from_addr,
            subject=args.subject,
            unread_only=args.unread,
            since=args.since,
            include_deleted=args.include_deleted,
            limit=args.limit,
        )
    if args.json:
        _print_json(rows)
        return 0
    if not rows:
        print("(sonuç yok)")
        return 0
    for row in rows:
        flag = " " if row["is_read"] else "*"
        att = "📎" if row["has_attachments"] else "  "
        print(
            f"{flag}{att} {row['date_utc'][:19]:<19} [{row['account']:<10}] "
            f"{row['from_addr']:<30} {row['subject'][:60]}"
        )
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    with Store(DEFAULT_DB) as store:
        rows = store.query(
            accounts=args.account,
            sender=args.from_addr,
            subject=args.subject,
            text=args.query,
            include_deleted=args.include_deleted,
            limit=args.limit,
        )
    if args.json:
        _print_json(rows)
        return 0
    if not rows:
        print("(sonuç yok)")
        return 0
    for row in rows:
        print(f"{row['date_utc'][:19]:<19} [{row['account']:<10}] {row['from_addr']:<30} {row['subject'][:60]}")
        if row["snippet"]:
            print(f"    {row['snippet'][:120]}")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    with Store(DEFAULT_DB) as store:
        rows = store.stats()
    if args.json:
        _print_json(rows)
        return 0
    if not rows:
        print("Henüz mesaj çekilmemiş. Önce: python -m mailfetch fetch")
        return 0
    print(f"{'hesap':<12} {'toplam':>8} {'okunmamış':>10}  en eski → en yeni")
    for row in rows:
        print(
            f"{row['account']:<12} {row['total']:>8} {row['unread'] or 0:>10}  "
            f"{(row['oldest'] or '')[:10]} → {(row['newest'] or '')[:10]}"
        )
    return 0


def cmd_purge(args: argparse.Namespace) -> int:
    with Store(DEFAULT_DB) as store:
        removed = store.delete_account(args.account)
    print(f"{args.account}: {removed} mesaj kalıcı olarak silindi.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mailfetch", description="Çok hesaplı mail çekici")
    sub = p.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Hesaplara bağlantı/kimlik testi yapar")
    p_check.add_argument("--account", nargs="*", help="Sadece belirtilen hesap(lar)")
    p_check.set_defaults(func=cmd_check)

    p_auth = sub.add_parser("auth", help="Graph hesabı için device-code yetkilendirmesi başlatır")
    p_auth.add_argument("account", help="accounts.json'daki hesap adı (örn. hotmail)")
    p_auth.set_defaults(func=cmd_auth)

    p_fetch = sub.add_parser("fetch", help="Yeni mesajları çekip yerel veritabanına yazar")
    p_fetch.add_argument("--account", nargs="*", help="Sadece belirtilen hesap(lar)")
    p_fetch.add_argument("--limit", type=int, default=None, help="Hesap başına en fazla N mesaj")
    p_fetch.add_argument("--since-days", type=int, default=None, help="Sadece son N gün (ilk taramada)")
    p_fetch.add_argument("--reset", action="store_true", help="Artımlı durumu sıfırla, baştan tara")
    p_fetch.add_argument(
        "--no-refresh",
        action="store_true",
        help="Okundu/okunmadı + silinme tazeleme geçişini atla (varsayılan: son 14 günü tazeler)",
    )
    p_fetch.set_defaults(func=cmd_fetch)

    p_list = sub.add_parser("list", help="Yerel veritabanındaki mesajları listeler")
    p_list.add_argument("--account", nargs="*", help="Sadece belirtilen hesap(lar)")
    p_list.add_argument("--unread", action="store_true", help="Sadece okunmamışlar")
    p_list.add_argument("--since", help="ISO tarih (>=), örn. 2026-08-01")
    p_list.add_argument("--from", dest="from_addr", help="Gönderen adres/adı içinde ara")
    p_list.add_argument("--subject", help="Konu içinde ara")
    p_list.add_argument(
        "--include-deleted", action="store_true",
        help="Sunucudan silinmiş/taşınmış (tazeleme geçişinde kaybolmuş) mailleri de göster",
    )
    p_list.add_argument("--json", action="store_true", help="JSON çıktısı (boru hattına vermek için)")
    p_list.add_argument("--limit", type=int, default=30)
    p_list.set_defaults(func=cmd_list)

    p_search = sub.add_parser("search", help="Konu/gövde/gönderende metin arar")
    p_search.add_argument("query")
    p_search.add_argument("--account", nargs="*")
    p_search.add_argument("--from", dest="from_addr", help="Gönderen adres/adı içinde ara")
    p_search.add_argument("--subject", help="Konu içinde ara")
    p_search.add_argument(
        "--include-deleted", action="store_true",
        help="Sunucudan silinmiş/taşınmış (tazeleme geçişinde kaybolmuş) mailleri de göster",
    )
    p_search.add_argument("--json", action="store_true", help="JSON çıktısı (boru hattına vermek için)")
    p_search.add_argument("--limit", type=int, default=30)
    p_search.set_defaults(func=cmd_search)

    p_stats = sub.add_parser("stats", help="Hesap başına özet sayaçlar")
    p_stats.add_argument("--json", action="store_true", help="JSON çıktısı (boru hattına vermek için)")
    p_stats.set_defaults(func=cmd_stats)

    p_purge = sub.add_parser(
        "purge", help="Bir hesabın tüm yerel mesajlarını kalıcı olarak siler (geri alınamaz)"
    )
    p_purge.add_argument("account", help="Silinecek hesap adı")
    p_purge.set_defaults(func=cmd_purge)

    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
