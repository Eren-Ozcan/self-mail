"""Windows masaüstü bildirimi (toast).

Zamanlanmış `daily` çalıştırmasının sonucunu kullanıcıya duyurmak için. Ek
bağımlılık istemez: toast XML'i Windows PowerShell'e (WinRT erişimi olan 5.1)
boru ile verilir. Bildirim gönderilemezse (oturum yok, kilitli makine, PowerShell
politikası) sessizce False döner — digest zaten diske yazıldığı için bildirim
kaybı işin başarısı sayılmaz.
"""

from __future__ import annotations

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


def _toast_xml(title: str, lines: list[str]) -> str:
    body = "".join(f"<text>{escape(line)}</text>" for line in lines[:2])
    return (
        '<toast activationType="protocol" launch="">'
        '<visual><binding template="ToastGeneric">'
        f"<text>{escape(title)}</text>{body}"
        "</binding></visual>"
        "</toast>"
    )


def notify(title: str, lines: list[str]) -> bool:
    """Toast gönderir. Başarılıysa True. Hiçbir koşulda exception fırlatmaz."""
    if platform.system() != "Windows":
        return False
    script = _SCRIPT.format(payload=_toast_xml(title, lines), aumid=AUMID)
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "-"],
            input=script,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return proc.returncode == 0
    except Exception:
        return False
