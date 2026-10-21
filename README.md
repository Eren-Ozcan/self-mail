# self-mail

![test](https://github.com/Eren-Ozcan/self-mail/actions/workflows/test.yml/badge.svg)

A CLI tool that pulls 5 Gmail + 1 Hotmail account into a single local SQLite
database. Gmail connects over IMAP with an app password; Hotmail uses the
Microsoft Graph API with OAuth (device code) — OAuth is mandatory for Hotmail
because Microsoft disabled basic auth/IMAP on personal accounts.

> The tool's own output — CLI messages, digests and notifications — is in
> Turkish, since it is written for its author. Everything else in this repo
> (documentation, code comments, docstrings) is English.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

## 1) Fill in the secrets

The `.env` file already exists (it is gitignored and never committed). The
fields to fill in:

### Gmail app passwords (5 accounts)

For each account separately:

1. https://myaccount.google.com/security → turn on **2-Step Verification** (the
   app password option is not shown while it is off).
2. https://myaccount.google.com/apppasswords → type a name (e.g. "self-mail"),
   press **Create** → copy the 16-character password.
3. Paste it into the matching line in `.env`, e.g.:
   ```
   GMAIL_PERSONAL_APP_PASSWORD=abcdxxxxwxyzqrst
   ```
4. Repeat for the other Gmail accounts in `accounts.json`.

Make sure IMAP is enabled on the account: Gmail → Settings (⚙) → **See all
settings** → **Forwarding and POP/IMAP** tab → IMAP access: Enabled.

### Hotmail (Microsoft Graph, one-off Azure registration)

1. https://portal.azure.com → **Microsoft Entra ID** → **App registrations** →
   **New registration**
   - Name: `self-mail` (any name you like)
   - Supported account types: **Personal Microsoft accounts only**
   - Redirect URI: can be left empty (we use the device-code flow)
2. Once registered, copy the **Application (client) ID** at the top and paste
   it into the `MS_CLIENT_ID=` line in `.env`.
3. Left menu → **Authentication** → **Advanced settings** → **Allow public
   client flows** → **Yes** → Save.
4. Left menu → **API permissions** → **Add a permission** → **Microsoft Graph**
   → **Delegated permissions** → add `Mail.ReadWrite` (`offline_access` and
   `User.Read` are there by default and can stay).

Then a one-off browser authorization:

```powershell
.\.venv\Scripts\python -m mailfetch auth hotmail
```

Open the code and the link shown on screen (microsoft.com/devicelogin) in a
browser, enter the code and sign in with `your-account@hotmail.com`. The token
is saved into `.tokens\hotmail.json` (gitignored) — you do not need to repeat
this step, it refreshes silently from then on.

## 2) Verify the connection

```powershell
.\.venv\Scripts\python -m mailfetch check
```

For each account you get either an `[OK]` line or a `[FAIL]` line telling you
what is missing.

## 3) Fetch mail

```powershell
# incremental fetch for every account (everything the first time, then only new mail)
.\.venv\Scripts\python -m mailfetch fetch

# limit the first scan (works only when there is no incremental state yet — see the note below)
.\.venv\Scripts\python -m mailfetch fetch --since-days 30

# rescan a single account from scratch
.\.venv\Scripts\python -m mailfetch fetch --account hotmail --reset

# download attachments too (off by default — on Graph it costs an extra call per message)
.\.venv\Scripts\python -m mailfetch fetch --with-attachments
```

Data is written into `mail.db` (SQLite, gitignored). When you run `fetch` again
each account resumes where it left off (Gmail: UID, Hotmail: last received
date) — the same message is never downloaded twice. At the end of every `fetch`
the read/unread state of the last 14 days is refreshed as well, along with mail
deleted or moved on the server within that window (`--no-refresh` turns this
off).

The full body of each message is written to `mail.db` too (not just the
snippet) — this grows `mail.db`, but it makes `body` readable offline and lets
`search` look at the full text rather than only the first ~300 characters.
Older messages fetched before this change are not backfilled; their `body`
stays empty, and `body <id>` still goes to the server for those.

**What `--limit` means:** "process at most N messages in this run", not "fetch
the newest N". If the number of pending messages exceeds `limit`, the rest is
picked up by the **next** `fetch` run — you may need to run it several times in
a row. An earlier design did the opposite (taking the newest N and jumping
`last_uid` to the top), which permanently skipped everything in between; that
is why `--limit` should be used carefully, especially on a large first scan.

**`--since-days` only works when there is no incremental state** (a new
account, or after `--reset`). Passing it when there is incremental state
ignores it and prints a `[UYARI]` warning — use `--reset` in that case.

## 4) Daily automatic fetch

```powershell
.\.venv\Scripts\python -m mailfetch daily              # fetch + write digest + notify
.\.venv\Scripts\python -m mailfetch daily --no-toast   # without a notification
.\.venv\Scripts\python -m mailfetch daily --backup-to "D:\OneDrive\self-mail-yedek"
```

With `--backup-to <folder>`, a consistent gzipped copy of `mail.db` is written
to that folder at the end of the fetch (it can be a cloud-sync folder — an
off-site backup). Best effort: a backup failure does not affect `daily`'s exit
code, it only prints a warning. Encryption is not done in code — keeping the
backup folder on an already encrypted disk, or somewhere like OneDrive Personal
Vault, is left to the user.

Unlike `fetch`, `daily` routes its output to the archive and to a desktop
notification:

1. Fetches every enabled account (incremental, the same logic as `fetch`),
2. **Appends** that run's summary to `digests/YYYY-MM-DD.md` (running several
   times on the same day preserves the earlier sections): new message count per
   account, the sender/subject list of new messages, errors for failed
   accounts, and accounts whose authorization expired (separately and at the
   top — see the note below),
3. Shows a Windows toast notification ("N yeni mesaj, M okunmamış").

`digests/` is gitignored — it contains mail subjects and sender information and
is not committed. Times in the digest are local; the database keeps storing
UTC.

### Expired authorization

When an account's authorization expires (a Graph token expiring on Hotmail, or
a revoked app password on Gmail) it is reported separately from transient
network errors: a `[YETKİ]` tag in the CLI, its own section at the top of the
digest, and the whole second line of the notification. The reason for the
distinction is that it does not fix itself — until you do something, no mail
arrives from that account at all.

The fix is `python -m mailfetch auth hotmail` for Hotmail, and generating a new
app password and updating `.env` for Gmail. Because refresh tokens on personal
Microsoft accounts have a lifetime, this step has to be repeated on Hotmail
from time to time; Gmail app passwords do not expire on their own.

### Scheduled task (nightly at 02:00)

This task is registered in Windows Task Scheduler:

```powershell
Get-ScheduledTaskInfo -TaskName "self-mail daily fetch"    # last/next run
Start-ScheduledTask   -TaskName "self-mail daily fetch"    # trigger manually
Unregister-ScheduledTask -TaskName "self-mail daily fetch" # remove
```

The choices made in that setup, and why:

- **`pythonw.exe`** — so no console window opens at night and steals focus.
- **Only while the user is logged on** — a toast notification needs a session;
  with "run whether the user is logged on or not" the notification would be
  silently dropped.
- **`-StartWhenAvailable`** — if the machine is off at 02:00 the task is not
  skipped, it runs at the first opportunity after boot.
- **`-WakeToRun`** — wakes a sleeping machine for the fetch.

The task's exit code is 1 whenever any account fails (`LastTaskResult: 1` in
Task Scheduler), so a dropped token on one account is visible from the
scheduled task list.

## 5) Query

```powershell
.\.venv\Scripts\python -m mailfetch stats                       # per-account summary
.\.venv\Scripts\python -m mailfetch list --unread --limit 20    # unread
.\.venv\Scripts\python -m mailfetch list --account personal
.\.venv\Scripts\python -m mailfetch list --from "google" --subject "güvenlik"
.\.venv\Scripts\python -m mailfetch search "invoice"             # search subject/body/sender
.\.venv\Scripts\python -m mailfetch stats --json                # for piping
.\.venv\Scripts\python -m mailfetch list --dedup                # de-duplicate mail that landed in several accounts
```

### Export (mbox)

```powershell
.\.venv\Scripts\python -m mailfetch export --account personal          # writes exports/personal.mbox
.\.venv\Scripts\python -m mailfetch export --account personal --out yedek.mbox
```

`exports/` is gitignored. The `.mbox` produced can be opened with standard
mailbox clients (Thunderbird, the `mailbox` module).

### Reading the full body

The first column of `list` and `search` output is the message number; `body`
fetches that message's full text:

```powershell
.\.venv\Scripts\python -m mailfetch search "Wonderlic"
.\.venv\Scripts\python -m mailfetch body 58          # headers + full body
.\.venv\Scripts\python -m mailfetch body 58 --json   # JSON including the body
```

For older messages the database has no stored body — the `snippet` column keeps
the first ~300 characters — so `body` reconnects to the relevant account (IMAP
for Gmail, Graph for Hotmail) and pulls the message right then. That means
`body` does not work offline for those, and errors if the message has been
deleted from the server. HTML mail is converted to readable plain text; when a
`text/plain` part exists it is preferred.

Mail deleted or moved on the server is hidden by default (a tombstone — it is
never hard-deleted); add `--include-deleted` to `list`/`search` to see it. To
permanently delete all local history for an account (irreversible):
`mailfetch purge <account-name>`.

`mail.db` is plain SQLite — you can also open and query it with a tool like DB
Browser for SQLite.

## Environment variables

- `MAILFETCH_HOME` — changes the folder where `accounts.json`/`.env`/
  `.tokens/`/`mail.db`/`fetch.log`/`attachments/` are looked up. When it is not
  set, the repo root is used (the existing behaviour, no breaking change).

## Development

```powershell
.\.venv\Scripts\pip install -e ".[dev]"
.\.venv\Scripts\python -m pytest
```

## Layout

```
mailfetch/
  config.py        # reads accounts.json + .env, resolves secrets, MAILFETCH_HOME
  models.py         # source-agnostic Message model
  store.py           # SQLite: messages, migrations, sync state, reconcile()
  runner.py          # thread pool that fetches accounts in parallel
  digest.py           # builds the daily summary markdown and writes it under digests/
  notify.py           # Windows toast notification (no extra dependency, best effort)
  export.py           # export to mbox
  backup.py           # writes a consistent, gzipped copy of mail.db to another folder
  sources/
    base.py           # Source interface + shared text helpers
    gmail_imap.py      # Gmail — IMAP + app password, UID-based incremental fetch
    outlook_imap.py    # Outlook/Hotmail IMAP attempt (Microsoft has disabled this, does not work)
    graph.py            # Hotmail — Microsoft Graph, OAuth device code + token cache
  __main__.py         # CLI (check / auth / fetch / daily / list / search / body / stats / export / purge)
tests/                # pytest — no network calls, IMAP is faked
.github/workflows/    # CI running pytest on push/PR
pyproject.toml       # package definition + the `mailfetch` console command
accounts.json       # the real account list (gitignored)
accounts.example.json  # template
.env                 # the real secrets (gitignored)
.env.example          # template
.tokens/             # Graph OAuth token cache (gitignored)
mail.db               # SQLite database — now includes full bodies too (gitignored)
fetch.log             # per-account result of every fetch run (gitignored)
digests/             # daily summaries, one .md per day (gitignored)
exports/             # .mbox files produced by the export command (gitignored)
attachments/         # attachments downloaded with --with-attachments (gitignored)
```

## Troubleshooting

**`AADSTS70000: the grant is expired`** — the Microsoft account's password may
have changed (or sessions were revoked after a security event); that
invalidates every refresh token. The fix is a one-off re-authorization:
`python -m mailfetch auth hotmail`. Since `hotmail` and `hotmail_junk` share
the same token file, one command fixes both.

**`PermissionError` in `fetch.log`** — do not redirect `fetch`/`daily` output
with `>> fetch.log`; the program already opens that same file with its own log
handler, and the second open conflicts on Windows. Just run the command without
redirection.

## When to move to the Gmail API

IMAP is enough for header/body/sender search and read state. Label management,
delta sync with `history.list`, or push notifications (Pub/Sub watch) would
require moving to the Gmail API — that needs one Google Cloud project and one
OAuth client, running the consent flow separately for each of the 5 accounts
and storing 5 token files. Note: while the consent screen is in "Testing"
state, refresh tokens for restricted scopes expire after 7 days; it would have
to be moved to production. That is why IMAP was chosen for now.
