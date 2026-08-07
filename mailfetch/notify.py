"""Windows masaüstü bildirimi (toast).

Zamanlanmış `daily` çalıştırmasının sonucunu kullanıcıya duyurmak için. Ek
bağımlılık istemez: toast XML'i Windows PowerShell'e (WinRT erişimi olan 5.1)
boru ile verilir. Bildirim gönderilemezse (oturum yok, kilitli makine, PowerShell
politikası) sessizce False döner — digest zaten diske yazıldığı için bildirim
kaybı işin başarısı sayılmaz.
"""

from __future__ import annotations

import base64
import platform
import subprocess
from xml.sax.saxutils import escape

# Başlangıç menüsünde kayıtlı, her Windows kurulumunda bulunan bir AppUserModelID.
# Toast'ın bir "gönderen uygulamaya" ihtiyacı var; mailfetch kendi AUMID'sini
# kaydetmediği için PowerShell'inkine iliştiriliyor.
AUMID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime] | Out-Null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml(@'
{payload}
'@)
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{aumid}').Show($toast)
"""


def _sanitize(text: str) -> str:
    """XML'e güvenli hale getirir. Satır sonları ayrıca temizlenir: betik payload'ı
    PowerShell here-string'inin içine gömülüyor ve satır başındaki bir `'@`
    dizisi here-string'i erkenden kapatır — mail konusundan gelen metin bunu
    tetikleyebilmemeli."""
    return escape(text.replace("\r", " ").replace("\n", " "))


def _toast_xml(title: str, lines: list[str]) -> str:
    body = "".join(f"<text>{_sanitize(line)}</text>" for line in lines[:2])
    return (
        '<toast activationType="protocol" launch="">'
        '<visual><binding template="ToastGeneric">'
        f"<text>{_sanitize(title)}</text>{body}"
        "</binding></visual>"
        "</toast>"
    )


def notify(title: str, lines: list[str]) -> bool:
    """Toast gönderir. Başarılıysa True. Hiçbir koşulda exception fırlatmaz."""
    if platform.system() != "Windows":
        return False
    script = _SCRIPT.format(payload=_toast_xml(title, lines), aumid=AUMID)
    # Betik -EncodedCommand ile (UTF-16LE + base64) geçilir. Komut satırından ya
    # da stdin'den düz metin vermek, Türkçe karakterleri ve emojiyi konsolun
    # yerel kod sayfasından (cp1254) geçirmeye çalışıp UnicodeEncodeError'a
    # düşüyordu; base64 bu katmanı tamamen atlar ve alıntılama sorununu da çözer.
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True,
            timeout=30,
        )
        return proc.returncode == 0
    except Exception:
        return False
