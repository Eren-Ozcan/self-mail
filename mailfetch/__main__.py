"""CLI entry point.

Usage:
    python -m mailfetch check                    # connection test for every account
    python -m mailfetch auth hotmail              # device-code sign-in for a Graph account
    python -m mailfetch fetch                     # incremental fetch for every enabled account
    python -m mailfetch fetch --account personal --since-days 7
    python -m mailfetch fetch --reset --account hotmail   # rescan that account from scratch
    python -m mailfetch daily                      # fetch + write digest + notify
    python -m mailfetch list --unread --limit 20
    python -m mailfetch search "invoice" --account work
    python -m mailfetch body 412                   # fetch the full body of that message
    python -m mailfetch stats
    python -m mailfetch export --account personal    # exports/personal.mbox yazar
    python -m mailfetch purge old-account           # hesabın yerel geçmişini kalıcı siler
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone

from pathlib import Path

from .backup import backup_db
from .config import Account, ConfigError, DEFAULT_DB, LOG_FILE, ROOT, select_accounts
from .digest import build_digest, toast_lines, write_digest
from .export import write_mbox
from .notify import notify
from .runner import fetch_all
from .sources import build_source
from .sources.base import SourceError
from .store import Store

MAX_WORKERS = 6


def _fetch_logger() -> logging.Logger:
    """File logger for `fetch` runs — independent of shell output redirection,
    so a scheduled/cron run's results are queryable even if stdout was dropped.

    Log dosyası açılamazsa çekim yine de sürer. Windows'ta üst üste binen iki
    çalıştırmada ikincisi log dosyasını açamayıp PermissionError ile ölüyordu:
    tek bir mail bile çekilmeden, sırf günlük tutulamadığı için. Günlük yardımcı
    bir çıktıdır, işin kendisini iptal ettirmemeli."""
    logger = logging.getLogger("mailfetch.fetch")
    if not logger.handlers:
        logger.setLevel(logging.INFO)
        try:
            handler: logging.Handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
            handler.setFormatter(
                logging.Formatter("%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
            )
        except OSError as exc:
            print(
                f"[UYARI] Günlük dosyası açılamadı ({exc}); çekim günlüksüz sürüyor.",
                file=sys.stderr,
            )
            handler = logging.NullHandler()
        logger.addHandler(handler)
    return logger


def _print_err(msg: str) -> None:
    print(f"HATA: {msg}", file=sys.stderr)


def _result_line(r) -> str:
    """One-line summary of a run's result. An expired authorization gets its own
    tag so that the one line meaning "this will not fix itself" stands out in a
    pile of `[FAIL]`s."""
    if r.ok:
        return f"[OK]   {r.account:<12} {r.new_count} yeni / {r.total_count} çekildi"
    tag = "[YETKİ]" if r.needs_auth else "[FAIL] "
    return f"{tag}{r.account:<12} {r.error}"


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
            except Exception as exc:
                # A socket timeout or any other unexpected error must fail just
                # this account — otherwise one flaky connection aborts the whole
                # sweep and the remaining accounts are never tested.
                ok_all = False
                print(f"[FAIL] {acc.name:<12} beklenmeyen hata: {exc}")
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
        with_attachments=args.with_attachments,
        db_path=DEFAULT_DB,
        max_workers=min(len(accounts), MAX_WORKERS),
    )

    logger = _fetch_logger()
    ok_all = True
    total_new = 0
    for r in results:
        if r.ok:
            total_new += r.new_count
        else:
            ok_all = False
        line = _result_line(r)
        print(line)
        logger.info(line)
    summary = f"Toplam yeni mesaj: {total_new}"
    print(f"\n{summary}")
    logger.info(summary)
    return 0 if ok_all else 1


def cmd_daily(args: argparse.Namespace) -> int:
    """Scheduled daily run: fetch -> write digest -> desktop notification.

    Unlike `fetch`, the output goes to the archive and the notification rather
    than to a human. Even when the notification or the digest write fails, the
    fetch result determines the exit code - so that the scheduled task answers
    the question "was mail fetched"."""
    try:
        accounts = select_accounts(args.account)
    except ConfigError as exc:
        _print_err(str(exc))
        return 1

    started_at = datetime.now(timezone.utc)
    results = fetch_all(
        accounts,
        refresh=not args.no_refresh,
        with_attachments=args.with_attachments,
        db_path=DEFAULT_DB,
        max_workers=min(len(accounts), MAX_WORKERS),
    )
    finished_at = datetime.now(timezone.utc)

    with Store(DEFAULT_DB) as store:
        # Limit to the accounts in this run: a run narrowed with `--account`
        # must not pull what a concurrently running fetch wrote into its own
        # summary.
        rows = store.fetched_since(
            started_at.isoformat(timespec="seconds"),
            accounts=[a.name for a in accounts],
        )

    logger = _fetch_logger()
    for r in results:
        line = _result_line(r)
        print(line)
        logger.info(line)

    # Everything in the digest is shown in local time (the filename follows the
    # local day too), while the DB query uses the UTC stamp - to keep the two
    # from being mixed up, the conversion happens right here, at the
    # presentation boundary.
    local_start = started_at.astimezone()
    text = build_digest(
        results, rows, started_at=local_start, finished_at=finished_at.astimezone()
    )
    path = write_digest(text, local_start)
    print(f"\nDigest: {path}")
    logger.info(f"digest yazıldı: {path}")

    if not args.no_toast:
        total_new = sum(r.new_count for r in results if r.ok)
        notify(f"self-mail — {total_new} yeni mail", toast_lines(results, rows))

    if args.backup_to:
        # Best effort, does not affect the fetch result - the same pattern as
        # the flag refresh in item 2: a backup failure must not break the
        # scheduled task.
        try:
            backup_path = backup_db(DEFAULT_DB, Path(args.backup_to))
            print(f"Yedek: {backup_path}")
            logger.info(f"yedek yazıldı: {backup_path}")
        except Exception as exc:
            print(f"[UYARI] Yedekleme başarısız: {exc}", file=sys.stderr)
            logger.info(f"yedekleme başarısız: {exc}")

    return 0 if all(r.ok for r in results) else 1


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
            dedup=args.dedup,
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
            f"{row['id']:>6} {flag}{att} {row['date_utc'][:19]:<19} [{row['account']:<10}] "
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
        print(
            f"{row['id']:>6} {row['date_utc'][:19]:<19} [{row['account']:<10}] "
            f"{row['from_addr']:<30} {row['subject'][:60]}"
        )
        if row["snippet"]:
            print(f"       {row['snippet'][:120]}")
    return 0


def cmd_body(args: argparse.Namespace) -> int:
    """Shows the full body of a message.

    When the body is stored locally (messages fetched after this change) it is
    read straight from the database, offline; otherwise (an older message,
    fetched before this change) the source is queried and it is pulled from the
    server."""
    with Store(DEFAULT_DB) as store:
        row = store.get_message(args.id)
        if row is None:
            _print_err(f"{args.id} numaralı mesaj yerel veritabanında yok.")
            return 1

        stored_body = row["body"] if "body" in row.keys() else None
        if stored_body:
            body = stored_body
        else:
            if not row["source_uid"]:
                _print_err(
                    f"{args.id} numaralı mesajın kaynak kimliği kayıtlı değil, gövdesi çekilemiyor."
                )
                return 1
            try:
                accounts = select_accounts([row["account"]])
            except ConfigError as exc:
                _print_err(f"{exc} (mesaj '{row['account']}' hesabına ait)")
                return 1

            source = build_source(accounts[0], store)
            try:
                body = source.fetch_body(row["source_uid"])
            except (SourceError, ConfigError) as exc:
                _print_err(str(exc))
                return 1
            except NotImplementedError:
                _print_err(f"'{accounts[0].type}' hesap tipi gövde çekmeyi desteklemiyor.")
                return 1

    if args.json:
        print(json.dumps({**dict(row), "body": body}, ensure_ascii=False, indent=2))
        return 0

    print(f"Hesap  : {row['account']}")
    print(f"Tarih  : {row['date_utc']}")
    print(f"Kimden : {row['from_name']} <{row['from_addr']}>")
    print(f"Kime   : {row['to_addrs']}")
    print(f"Konu   : {row['subject']}")
    if row["deleted_at"]:
        print("Not    : bu mesaj yerelde silinmiş olarak işaretli")
    print("-" * 72)
    print(body or "(gövde boş)")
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


def cmd_export(args: argparse.Namespace) -> int:
    """Like `purge`, this does not consult accounts.json - you need to be able
    to export the local history of an account that has already been removed."""
    out_path = Path(args.out) if args.out else ROOT / "exports" / f"{args.account}.mbox"
    with Store(DEFAULT_DB) as store:
        rows = store.query(
            accounts=[args.account],
            include_deleted=args.include_deleted,
            limit=args.limit,
        )
    count = write_mbox(rows, out_path)
    print(f"{count} mesaj yazıldı: {out_path}")
    return 0


def cmd_mark_read(args: argparse.Namespace) -> int:
    try:
        accounts = select_accounts(args.account)
    except ConfigError as exc:
        _print_err(str(exc))
        return 1

    skip = set(args.exclude or [])
    ok_all = True
    with Store(DEFAULT_DB) as store:
        for acc in accounts:
            rows = store.query(accounts=[acc.name], unread_only=True, limit=None)
            rows = [r for r in rows if r["id"] not in skip and r["source_uid"]]
            if not rows:
                continue
            uids = [r["source_uid"] for r in rows]
            if args.dry_run:
                print(f"[DRY]  {acc.name:<16} {len(uids)} mesaj işaretlenecekti")
                continue
            source = build_source(acc, store)
            try:
                source.mark_read(uids)
                store.mark_read_local(acc.name, uids)
                print(f"[OK]   {acc.name:<16} {len(uids)} mesaj okundu işaretlendi")
            except (SourceError, ConfigError) as exc:
                ok_all = False
                print(f"[FAIL] {acc.name:<16} {exc}")
            except Exception as exc:
                ok_all = False
                print(f"[FAIL] {acc.name:<16} beklenmeyen hata: {exc}")
    return 0 if ok_all else 1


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
    p_auth.add_argument(
        "account",
        help="accounts.json'daki hesap adı (örn. hotmail) — sadece 'graph' tipi hesaplar için",
    )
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
    p_fetch.add_argument(
        "--with-attachments", action="store_true",
        help="Ekleri MAILFETCH_HOME/attachments/ altına indir (varsayılan: kapalı, "
        "Graph'ta mesaj başına ekstra çağrı gerektirir)",
    )
    p_fetch.set_defaults(func=cmd_fetch)

    p_daily = sub.add_parser(
        "daily",
        help="Zamanlanmış günlük çalıştırma: çeker, digests/ altına özet yazar, bildirim gösterir",
    )
    p_daily.add_argument("--account", nargs="*", help="Sadece belirtilen hesap(lar)")
    p_daily.add_argument("--no-toast", action="store_true", help="Masaüstü bildirimini atla")
    p_daily.add_argument("--no-refresh", action="store_true", help="Okundu/silinme tazelemesini atla")
    p_daily.add_argument(
        "--with-attachments", action="store_true",
        help="Ekleri MAILFETCH_HOME/attachments/ altına indir",
    )
    p_daily.add_argument(
        "--backup-to", help="mail.db'nin sıkıştırılmış bir kopyasını bu klasöre yaz (ör. bulut-senkron klasörü)"
    )
    p_daily.set_defaults(func=cmd_daily)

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
    p_list.add_argument(
        "--dedup", action="store_true",
        help="Aynı mail birden fazla hesaba düşmüşse (CC/forward) sadece en son çekileni göster",
    )
    p_list.add_argument("--json", action="store_true", help="JSON çıktısı (boru hattına vermek için)")
    p_list.add_argument("--limit", type=int, default=None, help="En fazla kaç mesaj (varsayılan: tümü)")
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
    p_search.add_argument("--limit", type=int, default=None, help="En fazla kaç mesaj (varsayılan: tümü)")
    p_search.set_defaults(func=cmd_search)

    p_body = sub.add_parser(
        "body", help="Bir mesajın tam gövdesini kaynaktan çeker (list/search çıktısındaki # numarası)"
    )
    p_body.add_argument("id", type=int, help="Mesaj numarası (list/search çıktısındaki #)")
    p_body.add_argument("--json", action="store_true", help="JSON çıktısı (gövde dâhil)")
    p_body.set_defaults(func=cmd_body)

    p_stats = sub.add_parser("stats", help="Hesap başına özet sayaçlar")
    p_stats.add_argument("--json", action="store_true", help="JSON çıktısı (boru hattına vermek için)")
    p_stats.set_defaults(func=cmd_stats)

    p_export = sub.add_parser(
        "export", help="Bir hesabın yerel mesajlarını mbox dosyasına dışa aktarır"
    )
    p_export.add_argument("--account", required=True, help="Dışa aktarılacak hesap")
    p_export.add_argument(
        "--out", help="Hedef .mbox yolu (varsayılan: exports/<hesap>.mbox)"
    )
    p_export.add_argument(
        "--include-deleted", action="store_true",
        help="Sunucudan silinmiş/taşınmış mailleri de dahil et",
    )
    p_export.add_argument(
        "--limit", type=int, default=1_000_000, help="En fazla kaç mesaj (varsayılan: tümü)"
    )
    p_export.set_defaults(func=cmd_export)

    p_mark = sub.add_parser(
        "mark-read",
        help="Okunmamış mesajları sunucuda okundu işaretler (Graph için Mail.ReadWrite gerekir)",
    )
    p_mark.add_argument("--account", nargs="*", help="Sadece belirtilen hesap(lar)")
    p_mark.add_argument(
        "--exclude", nargs="*", type=int, help="Bu # numaralı mesajlara dokunma"
    )
    p_mark.add_argument("--dry-run", action="store_true", help="Sadece sayıları göster")
    p_mark.set_defaults(func=cmd_mark_read)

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
