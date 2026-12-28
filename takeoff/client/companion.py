"""The companion window and the tray icon.

`Bridge` (in hud.py) carries updates from the controller thread; `App` is what
the QML files in ui/ see as `app`.
"""

from __future__ import annotations

import ctypes
from datetime import datetime, timedelta
from pathlib import Path

import shiboken6
from PySide6.QtCore import (Property, QAbstractListModel, QModelIndex, QObject, QPoint, Qt, QTimer, QUrl, Signal,
                            Slot)
from PySide6.QtGui import QAction, QActionGroup, QCursor, QGuiApplication, QIcon
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtWidgets import QInputDialog, QMenu, QSystemTrayIcon

from ..config import save_settings
from . import win32
from .chessgame import ChessGame
from .history import History
from .hud import COLORS, Bridge, GhostCursor, dot_icon

UI = Path(__file__).with_name("ui")
MODES = [
    {"id": "background", "name": "Own cursor", "note": "Does the task with its own blue cursor. Your mouse stays free."},
    {"id": "drive", "name": "Drive", "note": "Uses your real mouse and keyboard. Moving the mouse stops it."},
    {"id": "dry-run", "name": "Dry run", "note": "Shows the steps it would take and changes nothing."},
]
LABELS = {"Idle": "Ready", "Listening": "Listening", "Thinking": "Thinking", "Acting": "Working",
          "Paused": "Needs your OK"}
REST = "Hold Ctrl+Space and speak"


def day_name(at: float) -> str:
    day, today = datetime.fromtimestamp(at).date(), datetime.now().date()
    if day == today:
        return "Today"
    if day == today - timedelta(days=1):
        return "Yesterday"
    return f"{day:%B} {day.day}" + ("" if day.year == today.year else f", {day.year}")


def clock(at: float) -> str:
    return datetime.fromtimestamp(at).strftime("%I:%M %p").lstrip("0")


class Chats(QAbstractListModel):
    ROLES = {Qt.ItemDataRole.UserRole + i: name for i, name in
             enumerate((b"chatId", b"request", b"when", b"day", b"status"), 1)}

    def __init__(self, history: History, parent=None):
        super().__init__(parent)
        self.history = history

    def roleNames(self):
        return self.ROLES

    def rowCount(self, _parent=QModelIndex()) -> int:
        return len(self.history.entries)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.history.entries):
            return None
        e = self.history.entries[index.row()]
        match self.ROLES.get(role):
            case b"chatId":
                return e["id"]
            case b"request":
                return " ".join(e["text"].split())
            case b"when":
                return clock(e["at"])
            case b"day":
                return day_name(e["at"])
            case b"status":
                return e["status"]
        return None

    def row(self, entry_id: str) -> int:
        return next((i for i, e in enumerate(self.history.entries) if e["id"] == entry_id), -1)


class App(QObject):
    changed = Signal()
    level_changed = Signal()
    settings_changed = Signal()
    open_asked = Signal()
    chats_changed = Signal()
    quit_asked = Signal()
    stay_asked = Signal()
    connectors_changed = Signal()
    tokenNeeded = Signal(str)

    def __init__(self, bridge: Bridge, settings: dict, controller, history: History):
        super().__init__()
        self.settings, self.controller, self.history, self.bridge = settings, controller, history, bridge
        self._state, self._message, self._error, self._question = "Idle", "Starting", False, ""
        self._level, self._revision = 0.0, 0
        self._connector_error = ""
        self._current: dict | None = None
        self.model = Chats(history, self)
        self.quiet = QTimer(self, singleShot=True, interval=8000)
        self.quiet.timeout.connect(lambda: self.on_message(REST, False))
        bridge.state_changed.connect(self.on_state)
        bridge.message_changed.connect(self.on_message)
        bridge.confirm_changed.connect(self.on_confirm)
        bridge.level_changed.connect(self.on_level)
        bridge.began_changed.connect(self.on_began)
        bridge.step_changed.connect(self.on_step)
        bridge.ended_changed.connect(self.on_ended)
        bridge.connectors_changed.connect(self.on_connectors)

    # --- from the controller -------------------------------------------------

    def on_state(self, name: str) -> None:
        self._state = name
        if name != "Listening":
            self._level = 0.0
            self.level_changed.emit()
        if name == "Idle":
            self.quiet.start()
        else:
            self.quiet.stop()
        self.changed.emit()

    def on_message(self, text: str, error: bool) -> None:
        text = " ".join(text.split())
        self._message, self._error = text if len(text) <= 220 else text[:217] + "...", error
        if error:
            self.quiet.stop()
        self.changed.emit()

    def on_confirm(self, text: str) -> None:
        self._question = f"Allow Takeoff to {text}?" if text else ""
        self.changed.emit()

    def on_level(self, value: float) -> None:
        self._level = value
        self.level_changed.emit()

    def on_began(self, text: str) -> None:
        if not self.settings["history"]:
            return
        full = len(self.history.entries)
        self.model.beginResetModel() if full >= 500 else self.model.beginInsertRows(QModelIndex(), 0, 0)
        self._current = self.history.begin(text)
        self.model.endResetModel() if full >= 500 else self.model.endInsertRows()
        self._touch()

    def on_step(self, verb: str, text: str, ok: bool) -> None:
        if self._current:
            self.history.step(self._current, verb, text, ok)

    def on_ended(self, result: str, status: str) -> None:
        entry, self._current = self._current, None
        if entry and (row := self.model.row(entry["id"])) >= 0:  # not deleted meanwhile
            self.history.end(entry, result, status)
            self.model.dataChanged.emit(self.model.index(row), self.model.index(row))
            self._touch()

    def on_connectors(self, error: str, needs_token: str) -> None:
        self._connector_error = error
        self.connectors_changed.emit()
        if needs_token:
            self.tokenNeeded.emit(needs_token)

    def _touch(self) -> None:
        self._revision += 1
        self.chats_changed.emit()

    # --- what QML reads --------------------------------------------------------

    state = Property(str, lambda s: s._state, notify=changed)
    stateLabel = Property(str, lambda s: "Paused" if s._state == "Paused" and not s._question else LABELS[s._state],
                          notify=changed)
    message = Property(str, lambda s: s._message, notify=changed)
    resting = Property(bool, lambda s: s._message == REST, notify=changed)
    isError = Property(bool, lambda s: s._error, notify=changed)
    question = Property(str, lambda s: s._question, notify=changed)
    level = Property(float, lambda s: s._level, notify=level_changed)
    mode = Property(str, lambda s: s.settings["mode"], notify=settings_changed)
    modeName = Property(str, lambda s: next(m["name"] for m in MODES if m["id"] == s.settings["mode"]),
                        notify=settings_changed)
    modes = Property("QVariantList", lambda s: MODES, constant=True)
    driveOk = Property(bool, lambda s: s.settings["drive_ok"], notify=settings_changed)
    speak = Property(bool, lambda s: s.settings["speak"], notify=settings_changed)
    voice = Property(str, lambda s: s.settings["voice"], notify=settings_changed)
    voices = Property("QVariantList", lambda s: s.controller.voices, constant=True)
    saveChats = Property(bool, lambda s: s.settings["history"], notify=settings_changed)
    chats = Property(QObject, lambda s: s.model, constant=True)
    count = Property(int, lambda s: len(s.history.entries), notify=chats_changed)
    revision = Property(int, lambda s: s._revision, notify=chats_changed)

    connectors = Property("QVariantList", lambda s: s.controller.connectors.cards(), notify=connectors_changed)
    connectorError = Property(str, lambda s: s._connector_error, notify=connectors_changed)

    @Slot(str, result="QVariantMap")
    def chat(self, entry_id: str) -> dict:
        row = self.model.row(entry_id)
        if row < 0:
            return {}
        e = self.history.entries[row]
        return {"id": e["id"], "text": e["text"], "result": e["result"], "status": e["status"],
                "stamp": f"{day_name(e['at'])}, {clock(e['at'])}", "steps": [dict(s) for s in e["steps"]]}

    # --- what QML does ---------------------------------------------------------

    @Slot()
    def stop(self) -> None:
        self.controller.post(self.controller.stop_all, "Stopped")

    @Slot(bool)
    def answer(self, allowed: bool) -> None:
        self.controller.post(self.controller.answer, allowed)

    @Slot()
    def expand(self) -> None:
        self.open_asked.emit()

    def _save(self, key: str, value) -> None:
        self.settings[key] = value
        save_settings(self.settings)
        self.settings_changed.emit()

    @Slot(str)
    def setMode(self, mode: str) -> None:
        if mode == "drive":
            self.settings["drive_ok"] = True  # asked by the window first
        self._save("mode", mode)
        self.controller.post(self.controller.set_mode, mode)

    @Slot(str, str)
    def connectTo(self, key: str, secret: str) -> None:
        self.controller.post(self.controller.connect_to, key, secret)

    @Slot()
    def leaveCall(self) -> None:
        self.controller.post(self.controller.leave_call)

    @Slot(str)
    def disconnectFrom(self, key: str) -> None:
        self.controller.post(self.controller.disconnect_from, key)

    @Slot(bool)
    def setSpeak(self, on: bool) -> None:
        self._save("speak", on)
        self.controller.post(self.controller.set_speak, on)

    @Slot(str)
    def setVoice(self, name: str) -> None:
        self._save("voice", name)
        self.controller.post(self.controller.set_voice, name)

    @Slot(bool)
    def setSaveChats(self, on: bool) -> None:
        self._save("history", on)

    @Slot(str)
    def deleteChat(self, entry_id: str) -> None:
        row = self.model.row(entry_id)
        if row < 0:
            return
        self.model.beginRemoveRows(QModelIndex(), row, row)
        self.history.delete(entry_id)
        self.model.endRemoveRows()
        self._touch()

    @Slot()
    def deleteAll(self) -> None:
        self.model.beginResetModel()
        self.history.clear()
        self.model.endResetModel()
        self._touch()

    @Slot(str)
    def runAgain(self, entry_id: str) -> None:
        row = self.model.row(entry_id)
        if row >= 0:
            self.request(self.history.entries[row]["text"])

    def request(self, text: str) -> None:
        self.controller.post(self.controller.type_request, text)

    @Slot()
    def showBrowser(self) -> None:
        self.controller.post(self.controller.show_browser)

    @Slot()
    def signInBrowser(self) -> None:
        self.controller.post(self.controller.sign_in_browser)

    @Slot(result=bool)
    def inCall(self) -> bool:
        return self.controller.connectors.all["teams"].live

    @Slot()
    def stayInCall(self) -> None:
        self.stay_asked.emit()

    @Slot()
    def quit(self) -> None:
        self.quit_asked.emit()


def animations_off() -> bool:
    on = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)
    return not on.value


class Companion:
    def __init__(self, qt, bridge: Bridge, settings: dict, controller, history: History | None = None):
        self.qt, self.settings, self.controller, self.bridge = qt, settings, controller, bridge
        self.app = App(bridge, settings, controller, history or History())
        self.ghost = GhostCursor()
        bridge.point_changed.connect(self.ghost.go)
        bridge.state_changed.connect(self._state)

        self.engine = QQmlApplicationEngine()
        self.engine.rootContext().setContextProperty("app", self.app)
        self.chess = ChessGame()
        self.engine.rootContext().setContextProperty("chess", self.chess)
        self.engine.rootContext().setContextProperty("calmMotion", animations_off())
        self.main = self._load("Main.qml")

        bridge.chess_changed.connect(self.chess.hear)
        self.chess.asked.connect(self._show_chess)
        self.main.pageChanged.connect(self._page)
        self.main.visibleChanged.connect(self._page)

        self.app.open_asked.connect(self._forward)
        bridge.confirm_changed.connect(self._asked)

        icon = QIcon(str(UI / "takeoff.ico"))
        qt.setWindowIcon(icon)
        self.main.setIcon(icon)
        self.icons = {name: dot_icon(color) for name, color in COLORS.items()}
        self.tray = QSystemTrayIcon(self.icons["Idle"], qt)
        self.tray.setToolTip("Takeoff")
        self.tray.activated.connect(
            lambda why: self.app.expand() if why == QSystemTrayIcon.ActivationReason.Trigger else None)
        self._menu()
        self.app.quit_asked.connect(qt.quit)
        self.app.stay_asked.connect(self._stay)
        self.staying = False  # closed during a call: turn off when the call ends
        self.last = QTimer(self.app, singleShot=True, interval=8000)  # time to say that the call is over
        self.last.timeout.connect(self._call_over)
        bridge.connectors_changed.connect(
            lambda *_: self.last.start() if self.staying and not self.app.inCall() and not self.last.isActive() else None)
        self.app.settings_changed.connect(self._sync_menu)

    def _load(self, name: str):
        before = len(self.engine.rootObjects())
        self.engine.load(QUrl.fromLocalFile(str(UI / name)))
        if len(self.engine.rootObjects()) == before:
            raise RuntimeError(f"could not load {name}")
        return self.engine.rootObjects()[-1]

    def _menu(self) -> None:
        self.menu = QMenu()
        self.menu.addAction("Open Takeoff", self.app.expand)
        self.menu.addAction("Type a request...", self._type)
        self.menu.addAction("Stop everything (Esc twice)", self.app.stop)
        self.menu.addSeparator()
        self.modes = {}
        group = QActionGroup(self.menu)
        for mode in MODES:
            action = QAction(mode["name"], self.menu, checkable=True)
            action.triggered.connect(lambda _=False, m=mode["id"]: self._mode(m))
            group.addAction(action)
            self.menu.addAction(action)
            self.modes[mode["id"]] = action
        self.menu.addSeparator()
        self.menu.addAction("Quit Takeoff", self.app.quit)
        self._sync_menu()
        self.tray.setContextMenu(self.menu)

    def _sync_menu(self) -> None:
        self.modes[self.settings["mode"]].setChecked(True)

    def _mode(self, mode: str) -> None:
        if mode == "drive" and not self.settings["drive_ok"]:
            self._sync_menu()
            self.main.setProperty("page", "settings")  # it explains Drive and asks there
            self.app.expand()
            return
        self.app.setMode(mode)

    def show(self) -> None:
        area = (QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()).availableGeometry()
        self.main.setPosition(area.center() - QPoint(self.main.width() // 2, self.main.height() // 2))
        self._forward()
        self.tray.show()

    def _stay(self) -> None:
        self.staying = True
        text = "I'm staying in the call, and I'll turn off when it ends."
        self.tray.showMessage("Takeoff", text + " Press Esc twice to leave now.")
        self.controller.post(self.controller._say, text)

    def _call_over(self) -> None:
        if self.staying and not self.app.inCall():  # not opened again, and no new call
            self.app.quit()

    def _forward(self) -> None:
        self.staying = False
        if self.main.windowState() == Qt.WindowState.WindowMinimized:
            self.main.showNormal()
        self.main.show()
        self.bridge.window = int(self.main.winId())
        self.main.raise_()
        self.main.requestActivate()
        self._cover()

    def _page(self, *_) -> None:
        """Moves can be spoken while the board is open."""
        if self.main:
            self.bridge.chess_open = self.main.isVisible() and self.main.property("page") == "chess"

    def _show_chess(self) -> None:
        self.main.setProperty("page", "chess")
        self._forward()

    def _asked(self, text: str) -> None:
        """A question must not wait unseen behind the app Takeoff is working in."""
        if text:
            self.main.setProperty("page", "home")
            if not self.main.isVisible():  # closed during a call
                self._forward()
            win32.step_forward(int(self.main.winId()))

    def close(self) -> None:
        """The window goes before the data it shows."""
        self.tray.hide()
        self.ghost.close()
        self.bridge.window, self.bridge.chess_open = 0, False
        self.chess.close()
        self.main = None
        shiboken6.delete(self.engine)

    def _cover(self) -> None:
        """Keep the window out of Takeoff's own screenshots while it is busy, and
        in the user's the rest of the time."""
        if self.main.isVisible():
            win32.hide_from_capture(int(self.main.winId()), self.app._state != "Idle")

    def _state(self, name: str) -> None:
        self._cover()
        if name == "Idle" and self.ghost.isVisible():
            self.ghost.gone.start()
        self.tray.setIcon(self.icons[name])
        self.tray.setToolTip(f"Takeoff: {LABELS[name]}")

    def _type(self) -> None:
        text, ok = QInputDialog.getText(None, "Takeoff", "What should Takeoff do?")
        if ok and text.strip():
            self.app.request(text)
