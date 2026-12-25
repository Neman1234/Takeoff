"""Starts the brain process, the controller and the HUD."""

from __future__ import annotations

import ctypes
import logging
import os
import socket
import subprocess
import sys

from ..config import Config, load_settings, load_token

log = logging.getLogger("takeoff.app")


def brain_running(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def start_brain() -> subprocess.Popen:
    """The brain exits by itself when this pipe closes, even after a crash here."""
    return subprocess.Popen([sys.executable, "-m", "takeoff", "serve", "--with-client"],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW, env=os.environ.copy())


def run_client(cfg: Config, own_brain: bool = True) -> int:
    from PySide6.QtCore import QTimer
    from PySide6.QtQuickControls2 import QQuickStyle
    from PySide6.QtWidgets import QApplication

    from .companion import Companion
    from .controller import Controller
    from .hud import Bridge

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.restype = kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.SetEvent.argtypes = kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    ctypes.windll.user32.AllowSetForegroundWindow(-1)
    wake = kernel32.CreateEventW(None, False, False, "Local\\TakeoffShow")
    mutex = kernel32.CreateMutexW(None, False, "Local\\TakeoffClient")
    if ctypes.get_last_error() == 183:
        # Opened a second time: bring the window of the first one forward.
        kernel32.SetEvent(wake)
        print("Takeoff is already running; opening its window.")
        return 0

    load_token()  # make sure it exists before the brain and the client both need it
    brain = start_brain() if own_brain and not brain_running(cfg.port) else None
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Takeoff.Companion")  # its own taskbar icon
    QQuickStyle.setStyle("Basic")
    app = QApplication(sys.argv[:1])  # also makes the process per-monitor DPI aware
    app.setApplicationName("Takeoff")
    app.setQuitOnLastWindowClosed(False)
    settings = load_settings()
    bridge = Bridge()
    controller = Controller(cfg, bridge, settings["mode"], settings["speak"], settings["voice"])
    companion = Companion(app, bridge, settings, controller)
    companion.show()
    controller.start()
    knock = QTimer(interval=300)
    knock.timeout.connect(lambda: kernel32.WaitForSingleObject(wake, 0) == 0 and companion.app.expand())
    knock.start()
    try:
        return app.exec()
    finally:
        controller.close()
        companion.close()
        if brain:
            brain.stdin.close()
            try:
                brain.wait(5)
            except subprocess.TimeoutExpired:
                brain.kill()
        kernel32.CloseHandle(mutex)
