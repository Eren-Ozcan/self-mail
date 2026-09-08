"""Windows desktop notification (toast).

Announces the result of a scheduled `daily` run to the user. Needs no extra
dependency: the toast XML is piped to Windows PowerShell (5.1, which has WinRT
access). When the notification cannot be sent (no session, locked machine,
PowerShell policy) it silently returns False - the digest has already been
written to disk, so a lost notification does not count as a failed run.
"""

from __future__ import annotations

import base64
import platform
import subprocess
from xml.sax.saxutils import escape

# An AppUserModelID registered in the Start menu and present on every Windows
# install. A toast needs a "sending application"; since mailfetch does not
# register its own AUMID, it piggybacks on PowerShell's.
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
    """Makes the text safe for XML. Line breaks are stripped as well: the script
    payload is embedded inside a PowerShell here-string, and a `'@` sequence at
    the start of a line closes that here-string early - text coming from a mail
    subject must not be able to trigger that."""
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
    """Sends a toast. True on success. Never raises under any circumstances."""
    if platform.system() != "Windows":
        return False
    script = _SCRIPT.format(payload=_toast_xml(title, lines), aumid=AUMID)
    # The script is passed with -EncodedCommand (UTF-16LE + base64). Passing
    # plain text on the command line or over stdin tried to push Turkish
    # characters and emoji through the console's local code page (cp1254) and
    # ended in a UnicodeEncodeError; base64 bypasses that layer entirely and
    # solves the quoting problem too.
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
