"""Birden fazla hesabı paralel çekmek için ince koordinasyon katmanı."""

from __future__ import annotations

import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Callable, TypeVar

from .config import Account, ConfigError, DEFAULT_DB
from .sources import Source, build_source
from .sources.base import AuthExpiredError, SourceError
from .store import Store

DEFAULT_REFRESH_DAYS = 14
RETRY_ATTEMPTS = 2
RETRY_DELAY_SECONDS = 3

T = TypeVar("T")


def _with_retry(fn: Callable[[], T]) -> T:
    """Runs `fn`, retrying once after a short delay on a transient failure.

    AuthExpiredError/ConfigError are permanent (need human action or fixed
    config) — retrying them wastes time and can't succeed, so they propagate
    immediately. Everything else (network blip, IMAP timeout, Graph 5xx) gets
    one extra attempt, which is enough for the kind of flakiness a scheduled
    run actually hits without turning a real outage into a long stall."""
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        try:
            return fn()
        except (AuthExpiredError, ConfigError):
            raise
        except Exception:
            if attempt == RETRY_ATTEMPTS:
                raise
            time.sleep(RETRY_DELAY_SECONDS)


@dataclass
class FetchResult:
    account: str
    ok: bool
    new_count: int = 0
    total_count: int = 0
    error: str = ""
    # Hata insan müdahalesi istiyor mu (token düştü / şifre geçersiz). Geçici ağ
    # hatasından ayrı raporlanır; bkz. AuthExpiredError.
    needs_auth: bool = False


def fetch_all(
    accounts: list[Account],
    *,
    limit: int | None = None,
    since_days: int | None = None,
    reset: bool = False,
    refresh: bool = True,
    refresh_days: int = DEFAULT_REFRESH_DAYS,
    with_attachments: bool = False,
    db_path=DEFAULT_DB,
    max_workers: int = 5,
) -> list[FetchResult]:
    """Her hesap kendi SQLite bağlantısını açar (sqlite3 thread-safe değildir)."""

    def _run(account: Account) -> FetchResult:
        store = Store(db_path)
        try:
            source: Source = build_source(account, store)
            msgs = _with_retry(
                lambda: source.fetch(
                    limit=limit, since_days=since_days, reset=reset,
                    with_attachments=with_attachments,
                )
            )
            new_count = store.save(msgs)
        except (SourceError, ConfigError) as exc:
            store.close()
            return FetchResult(
                account.name,
                False,
                error=str(exc),
                needs_auth=isinstance(exc, AuthExpiredError),
            )
        except Exception as exc:  # beklenmeyen hatalar da hesabı düşürmesin
            store.close()
            return FetchResult(account.name, False, error=f"beklenmeyen hata: {exc}")

        # Flag/tombstone refresh is best-effort: a failure here shouldn't mask an
        # otherwise-successful fetch, just get logged as a warning.
        if refresh:
            try:
                _with_retry(lambda: source.refresh_flags(refresh_days))
            except Exception as exc:
                print(f"[UYARI] {account.name}: flag tazeleme başarısız: {exc}", file=sys.stderr)

        store.close()
        return FetchResult(account.name, True, new_count, len(msgs))

    results: list[FetchResult] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_run, acc): acc for acc in accounts}
        for fut in as_completed(futures):
            results.append(fut.result())

    order = {acc.name: i for i, acc in enumerate(accounts)}
    results.sort(key=lambda r: order.get(r.account, 0))
    return results
