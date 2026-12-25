"""What `open` may start: installed apps, known folders and safe links.

Nothing is ever passed to a shell, and a name that matches nothing (or several
apps equally well) is refused instead of guessed.
"""

from __future__ import annotations

import csv
import io
import os
import re
import subprocess
import threading
import winreg
from pathlib import Path
from urllib.parse import urlsplit

FOLDERS = {
    "downloads": "shell:Downloads", "documents": "shell:Personal", "desktop": "shell:Desktop",
    "pictures": "shell:My Pictures", "music": "shell:My Music", "videos": "shell:My Video",
    "home": "shell:Profile", "recycle bin": "shell:RecycleBinFolder", "this pc": "shell:MyComputerFolder",
}
ALIASES = {
    "chrome": "google chrome", "edge": "microsoft edge", "vs code": "visual studio code",
    "vscode": "visual studio code", "code": "visual studio code", "explorer": "file explorer",
    "files": "file explorer", "calc": "calculator", "terminal": "terminal", "cmd": "command prompt",
}
_DOMAIN = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:com|org|net|io|dev|ai|app|co|edu|gov|me|tv|gg|uk|us|ca|de|fr|es|"
    r"it|nl|in|au|jp|info|xyz|so|sh)(?:[/?#]\S*)?$", re.I)


class OpenError(ValueError):
    pass


def link(name: str) -> str | None:
    """A web or mail link to open, None if this is not a link. Refuses other schemes."""
    name = name.strip()
    if _DOMAIN.match(name):
        return "https://" + name
    if not re.match(r"^[a-z][a-z0-9+.-]*:", name, re.I):
        return None
    parts = urlsplit(name)
    if re.search(r"[\s\x00-\x1f\"<>]", name):
        raise OpenError("that address is not valid")
    if parts.scheme in ("http", "https") and parts.hostname and "@" not in parts.netloc:
        return name
    if parts.scheme == "mailto" and "attach" not in parts.query.lower():
        return name
    raise OpenError("only web pages, mail drafts, folders and installed apps can be opened")


_NEW_WINDOW = {"chrome.exe": "--new-window", "msedge.exe": "--new-window", "brave.exe": "--new-window",
               "vivaldi.exe": "--new-window", "chromium.exe": "--new-window", "firefox.exe": "-new-window"}


def browser() -> tuple[str, str] | None:
    """(program, its new-window switch) of the user's default browser, if known."""
    try:
        choice = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, choice) as key:
            kind = winreg.QueryValueEx(key, "ProgId")[0]
        command = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, kind + r"\shell\open\command")
    except OSError:
        return None
    found = re.match(r'^"([^"]+\.exe)"|^(\S+\.exe)', command, re.I)
    path = found and (found[1] or found[2])
    switch = path and _NEW_WINDOW.get(os.path.basename(path).lower())
    return (path, switch) if switch and os.path.isfile(path) else None


def open_in_new_window(url: str) -> bool:
    """Open a checked web address in a browser window of its own, not as a tab
    in the one the user has open."""
    if not url.startswith(("http://", "https://")) or not (found := browser()):
        return False
    try:
        subprocess.Popen([found[0], found[1], url], close_fds=True)
    except OSError:
        return False
    return True


def match(name: str, apps: dict[str, str]) -> tuple[str, str]:
    """(display name, AppID) for a spoken name."""
    want = re.sub(r"\s+(?:app|application|program)$", "", " ".join(name.lower().split()))
    want = ALIASES.get(want, want)
    lower = {n.lower(): n for n in apps}
    if want in lower:
        found = [lower[want]]
    else:
        squeezed = want.replace(" ", "")
        found = [n for low, n in lower.items() if low.replace(" ", "") == squeezed]
        found = found or [n for low, n in lower.items() if low.startswith(want + " ")]
        found = found or [n for low, n in lower.items() if re.search(rf"\b{re.escape(want)}\b", low)]
        # "Word" also matches "Uninstall Word" and help entries.
        found = [n for n in found if not re.search(r"uninstall|help|readme|website|manual", n, re.I)]
    if not found:
        raise OpenError(f"no installed app is called {name!r}")
    if len(found) > 1:
        raise OpenError(f"{name!r} could be: {', '.join(sorted(found)[:4])}")
    return found[0], apps[found[0]]


class Apps:
    def __init__(self):
        self._apps: dict[str, str] = {}
        self._loaded = threading.Event()
        threading.Thread(target=self._load, name="apps", daemon=True).start()

    def _load(self) -> None:
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                  "Get-StartApps | ConvertTo-Csv -NoTypeInformation")
        try:
            out = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
                                 capture_output=True, timeout=30, creationflags=0x08000000).stdout
            for row in csv.DictReader(io.StringIO(out.decode("utf-8-sig", "replace"))):
                self._apps.setdefault(row["Name"], row["AppID"])
        except (OSError, subprocess.SubprocessError, KeyError):
            pass
        finally:
            self._loaded.set()

    def resolve(self, name: str) -> tuple[str, str]:
        """(what will open, the path for ShellExecute)."""
        if url := link(name):
            return url, url
        low = re.sub(r"\s+folder$", "", name.strip().lower())
        if low in FOLDERS:
            return low, FOLDERS[low]
        self._loaded.wait(10)
        shown, app_id = match(name, self._apps)
        return shown, "shell:AppsFolder\\" + app_id
