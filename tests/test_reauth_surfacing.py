"""Yetki düşmesinin görünürlüğü: AuthExpiredError'ın kaynaktan digest ve
bildirime kadar ayrı bir sinyal olarak taşınması.

Neden ayrı: hotmail'in Graph yetkisi periyodik olarak düşüyor ve sıradan bir
`[FAIL]` satırı olarak yazıldığında günlerce fark edilmeden mail çekilmiyor."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from mailfetch.__main__ import _result_line
from mailfetch.config import Account
from mailfetch.digest import build_digest, toast_lines
from mailfetch.runner import FetchResult, fetch_all
from mailfetch.sources.base import AuthExpiredError, SourceError
from mailfetch.sources.graph import GraphSource
from mailfetch.store import Store


def _digest(results: list[FetchResult]) -> str:
    now = datetime.now(timezone.utc)
    return build_digest(results, [], started_at=now, finished_at=now)


def test_auth_expired_is_a_source_error():
    """runner ve CLI'daki mevcut `except SourceError` blokları yakalamaya devam
    etmeli — yeni sınıf bir alt tür, ayrı bir kaçış yolu değil."""
    assert issubclass(AuthExpiredError, SourceError)


def test_graph_silent_refresh_failure_marks_reauth(tmp_path, monkeypatch):
    account = Account(
        name="hotmail", type="graph", email="t@hotmail.com", folder="inbox",
        raw={"client_id": "cid"},
    )
    source = GraphSource(account, Store(tmp_path / "mail.db"))

    class FakeApp:
        def get_accounts(self):
            return [{"username": "t@hotmail.com"}]

        def acquire_token_silent_with_error(self, scopes, account=None):
            return {"error": "invalid_grant", "error_description": "AADSTS70000: grant is expired"}

    monkeypatch.setattr(source, "_app_instance", lambda: (FakeApp(), _NoopCache()))

    with pytest.raises(AuthExpiredError, match="mailfetch auth hotmail"):
        source._access_token()
    source.store.close()


class _NoopCache:
    has_state_changed = False


def test_graph_refresh_flags_401_raises_auth_expired(tmp_path, monkeypatch):
    """A token that dies mid-flight during the flag-refresh pass must surface as
    AuthExpiredError too, not a plain SourceError buried among ordinary [FAIL]s."""
    account = Account(
        name="hotmail", type="graph", email="t@hotmail.com", folder="inbox",
        raw={"client_id": "cid"},
    )
    source = GraphSource(account, Store(tmp_path / "mail.db"))
    monkeypatch.setattr(source, "_access_token", lambda: "tok")

    class FakeResponse:
        status_code = 401
        text = "Unauthorized"

    monkeypatch.setattr(
        "mailfetch.sources.graph.requests.get", lambda *a, **k: FakeResponse()
    )

    with pytest.raises(AuthExpiredError, match="mailfetch auth hotmail"):
        source.refresh_flags(14)
    source.store.close()


def test_runner_flags_needs_auth(tmp_path, monkeypatch):
    account = Account(
        name="hotmail", type="graph", email="t@hotmail.com", folder="inbox",
        raw={"client_id": "cid"},
    )

    def boom(*args, **kwargs):
        raise AuthExpiredError("Token reddedildi/süresi doldu.")

    monkeypatch.setattr(GraphSource, "fetch", boom)

    results = fetch_all([account], db_path=tmp_path / "mail.db", refresh=False)

    assert results[0].ok is False
    assert results[0].needs_auth is True


def test_runner_does_not_flag_ordinary_failure(tmp_path, monkeypatch):
    account = Account(
        name="hotmail", type="graph", email="t@hotmail.com", folder="inbox",
        raw={"client_id": "cid"},
    )

    def boom(*args, **kwargs):
        raise SourceError("Graph API kotası aşıldı (429).")

    monkeypatch.setattr(GraphSource, "fetch", boom)

    results = fetch_all([account], db_path=tmp_path / "mail.db", refresh=False)

    assert results[0].needs_auth is False


def test_digest_separates_reauth_from_other_failures():
    text = _digest([
        FetchResult("hotmail", False, error="Token süresi doldu.", needs_auth=True),
        FetchResult("studio", False, error="Ağ hatası."),
        FetchResult("crazything", True, 2, 2),
    ])

    assert "### ⚠ Yetkilendirme gerekiyor" in text
    assert "### Başarısız hesaplar" in text
    assert text.index("Yetkilendirme gerekiyor") < text.index("Başarısız hesaplar")
    # her hesap yalnızca kendi bölümünde
    reauth, rest = text.split("### Başarısız hesaplar")
    assert "hotmail" in reauth and "studio" not in reauth
    assert "studio" in rest


def test_digest_omits_reauth_section_when_none():
    text = _digest([FetchResult("studio", False, error="Ağ hatası.")])

    assert "Yetkilendirme gerekiyor" not in text
    assert "### Başarısız hesaplar" in text


def test_toast_prioritises_reauth_over_account_counts():
    lines = toast_lines(
        [
            FetchResult("crazything", True, 3, 3),
            FetchResult("hotmail", False, error="Token süresi doldu.", needs_auth=True),
        ],
        [],
    )

    assert len(lines) == 2
    assert "🔑" in lines[1] and "hotmail" in lines[1]


def test_toast_keeps_normal_summary_without_reauth():
    lines = toast_lines([FetchResult("crazything", True, 3, 3)], [])

    assert "🔑" not in lines[1]


def test_result_line_labels_reauth_distinctly():
    reauth = _result_line(FetchResult("hotmail", False, error="Token süresi doldu.", needs_auth=True))
    plain = _result_line(FetchResult("studio", False, error="Ağ hatası."))
    ok = _result_line(FetchResult("crazything", True, 2, 2))

    assert reauth.startswith("[YETKİ]")
    assert plain.startswith("[FAIL]")
    assert ok.startswith("[OK]")
