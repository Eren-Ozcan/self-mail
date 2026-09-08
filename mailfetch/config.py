"""Account configuration and .env loading."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_home_override = os.environ.get("MAILFETCH_HOME")
ROOT = Path(_home_override).expanduser().resolve() if _home_override else Path(__file__).resolve().parent.parent
ACCOUNTS_FILE = ROOT / "accounts.json"
ENV_FILE = ROOT / ".env"
TOKEN_DIR = ROOT / ".tokens"
DEFAULT_DB = ROOT / "mail.db"
LOG_FILE = ROOT / "fetch.log"
DIGEST_DIR = ROOT / "digests"
ATTACHMENTS_DIR = ROOT / "attachments"


class ConfigError(Exception):
    pass


def load_env(path: Path = ENV_FILE) -> None:
    """Loads the .env file into os.environ. Does not overwrite existing variables."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def resolve_secret(value: Any, *, field_name: str, account: str) -> str:
    """Resolves values of the form 'env:VAR' from the environment."""
    if not isinstance(value, str) or not value:
        raise ConfigError(f"[{account}] '{field_name}' alanı boş.")
    if value.startswith("env:"):
        var = value[4:].strip()
        resolved = os.environ.get(var, "")
        if not resolved:
            raise ConfigError(
                f"[{account}] '{field_name}' → ortam değişkeni '{var}' tanımsız veya boş. "
                f".env dosyasını kontrol et."
            )
        return resolved
    return value


@dataclass
class Account:
    name: str
    type: str  # "gmail_imap" | "outlook_imap" | "graph"
    email: str
    enabled: bool = True
    folder: str = ""
    raw: dict = field(default_factory=dict)

    @property
    def secret(self) -> str:
        """The app password for IMAP accounts, the client_id for Graph."""
        key = "client_id" if self.type == "graph" else "password"
        return resolve_secret(self.raw.get(key), field_name=key, account=self.name)

    @property
    def token_path(self) -> Path:
        """Keyed by e-mail address: different folder entries of the same account
        (e.g. inbox/junk) share a single OAuth token cache instead of each
        asking for authorization separately."""
        return TOKEN_DIR / f"{self.email}.json"


def _default_folder(account_type: str) -> str:
    return "INBOX" if account_type in ("gmail_imap", "outlook_imap") else "inbox"


def load_accounts(path: Path = ACCOUNTS_FILE) -> list[Account]:
    load_env()
    if not path.exists():
        raise ConfigError(
            f"'{path.name}' bulunamadı. 'accounts.example.json' dosyasını "
            f"'accounts.json' olarak kopyalayıp doldur."
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"'{path.name}' geçerli JSON değil: {exc}") from exc

    accounts: list[Account] = []
    seen: set[str] = set()
    for entry in data.get("accounts", []):
        name = entry.get("name", "")
        if not name:
            raise ConfigError("Her hesabın bir 'name' alanı olmalı.")
        if name in seen:
            raise ConfigError(f"Yinelenen hesap adı: '{name}'")
        seen.add(name)
        acc_type = entry.get("type", "")
        if acc_type not in ("gmail_imap", "outlook_imap", "graph"):
            raise ConfigError(
                f"[{name}] bilinmeyen 'type': '{acc_type}' "
                f"(geçerli: gmail_imap, outlook_imap, graph)"
            )
        accounts.append(
            Account(
                name=name,
                type=acc_type,
                email=entry.get("email", ""),
                enabled=bool(entry.get("enabled", True)),
                folder=entry.get("folder") or _default_folder(acc_type),
                raw=entry,
            )
        )
    if not accounts:
        raise ConfigError("accounts.json içinde hiç hesap tanımlı değil.")
    return accounts


def select_accounts(names: list[str] | None, *, include_disabled: bool = False) -> list[Account]:
    accounts = load_accounts()
    if names:
        by_name = {a.name: a for a in accounts}
        missing = [n for n in names if n not in by_name]
        if missing:
            raise ConfigError(
                f"Tanımsız hesap: {', '.join(missing)}. "
                f"Mevcut: {', '.join(by_name)}"
            )
        return [by_name[n] for n in names]
    return [a for a in accounts if a.enabled or include_disabled]
