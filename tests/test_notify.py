"""notify.py — toast payload'ının güvenli üretimi.

Bildirimin gerçekten gösterilmesi Windows'a bağlı olduğu için burada sadece
payload üretimi ve hata yutma davranışı test edilir; PowerShell çağrılmaz.
"""

from __future__ import annotations

from mailfetch import notify as notify_mod
from mailfetch.notify import _toast_xml, notify


def test_xml_escapes_markup_from_mail_content():
    xml = _toast_xml("başlık", ["<script>alert(1)</script> & 'tırnak'"])
    assert "&lt;script&gt;" in xml
    assert "&amp;" in xml
    assert "<script>" not in xml


def test_newlines_are_flattened():
    # Satır başındaki `'@`, payload'ı saran PowerShell here-string'ini erken
    # kapatabilirdi; satır sonları bu yüzden düzleştiriliyor.
    xml = _toast_xml("başlık", ["ilk satır\r\n'@\nikinci"])
    assert "\n" not in xml
    assert "\r" not in xml


def test_only_first_two_lines_are_used():
    xml = _toast_xml("t", ["bir", "iki", "üç"])
    assert "bir" in xml and "iki" in xml
    assert "üç" not in xml


def test_turkish_characters_survive():
    xml = _toast_xml("self-mail — özet", ["3 okunmamış ileti"])
    assert "özet" in xml and "okunmamış" in xml


def test_notify_never_raises(monkeypatch):
    def boom(*a, **kw):
        raise OSError("powershell yok")

    monkeypatch.setattr(notify_mod.subprocess, "run", boom)
    monkeypatch.setattr(notify_mod.platform, "system", lambda: "Windows")
    assert notify("başlık", ["gövde"]) is False


def test_notify_is_noop_off_windows(monkeypatch):
    monkeypatch.setattr(notify_mod.platform, "system", lambda: "Linux")
    assert notify("başlık", ["gövde"]) is False
