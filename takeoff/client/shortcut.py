"""Desktop and Start menu shortcuts, so Takeoff opens without a terminal."""

from __future__ import annotations

import sys
from pathlib import Path

import comtypes.client

ROOT = Path(__file__).resolve().parents[2]  # where .env is


def create() -> list[Path]:
    shell = comtypes.client.CreateObject("WScript.Shell", dynamic=True)
    made = []
    for place in ("Desktop", "Programs"):
        path = Path(shell.SpecialFolders(place)) / "Takeoff.lnk"
        link = shell.CreateShortcut(str(path))
        link.TargetPath = str(Path(sys.executable).with_name("pythonw.exe"))
        link.Arguments = "-m takeoff"
        link.WorkingDirectory = str(ROOT)
        link.IconLocation = str(Path(__file__).with_name("ui") / "takeoff.ico")
        link.Description = "Takeoff voice companion"
        link.Save()
        made.append(path)
    return made
