"""Hotmail/Outlook.com — IMAP + uygulama şifresi.

Microsoft, work/school (Exchange Online) hesaplarında IMAP basic-auth'u kapattı
ama tüketici outlook.com/hotmail.com hesaplarında (İki Aşamalı Doğrulama açıkken
account.live.com/proofs/AppPassword'den alınan) uygulama şifresiyle IMAP hâlâ
çalışıyor — Graph/OAuth'a gerek yok.
"""

from __future__ import annotations

from .gmail_imap import GmailIMAPSource


class OutlookIMAPSource(GmailIMAPSource):
    HOST = "outlook.office365.com"
    PORT = 993
