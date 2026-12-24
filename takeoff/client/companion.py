"""The companion window, the mini pill and the tray icon.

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
PILL_H = 76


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
    expanded_changed = Signal()
    chats_changed = Signal()
    quit_asked = Signal()
    menu_asked = Signal()

    def __init__(self, bridge: Bridge, settings: dict, controller, history: History):
        super().__init__()
        self.settings, self.controller, self.history, self.bridge = settings, controller, history, bridge
        self._state, self._message, self._error, self._question = "Idle", "Starting", False, ""
        self._level, self._expanded, self._revision = 0.0, False, 0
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
    expanded = Property(bool, lambda s: s._expanded, notify=expanded_changed)
    mode = Property(str, lambda s: s.settings["mode"], notify=settings_changed)
    modeName = Property(str, lambda s: next(m["name"] for m in MODES if m["id"] == s.settings["mode"]),
                        notify=settings_changed)
    modes = Property("QVariantList", lambda s: MODES, constant=True)
    driveOk = Property(bool, lambda s: s.settings["drive_ok"], notify=settings_changed)
    speak = Property(bool, lambda s: s.settings["speak"], notify=settings_changed)
    saveChats = Property(bool, lambda s: s.settings["history"], notify=settings_changed)
    chats = Property(QObject, lambda s: s.model, constant=True)
    count = Property(int, lambda s: len(s.history.entries), notify=chats_changed)
    revision = Property(int, lambda s: s._revision, notify=chats_changed)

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
        self._expanded = True
        self.expanded_changed.emit()  # also when open: it may be minimized or behind something

    @Slot()
    def shrink(self) -> None:
        self._set_expanded(False)

    def _set_expanded(self, on: bool) -> None:
        if on != self._expanded:
            self._expanded = on
            self.expanded_changed.emit()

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

    @Slot(bool)
    def setSpeak(self, on: bool) -> None:
        self._save("speak", on)
        self.controller.post(self.controller.set_speak, on)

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

    @Slot(int, int)
    def pillMoved(self, x: int, y: int) -> None:
        self._save("pos", [x, y])

    @Slot()
    def openMenu(self) -> None:
        self.menu_asked.emit()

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
        self.engine.rootContext().setContextProperty("calmMotion", animations_off())
        self.main, self.pill = self._load("Main.qml"), self._load("Pill.qml")

        self.main_at: QPoint | None = None  # where the user left the window
        self.app.expanded_changed.connect(self._swap)
        # Each window fades out before it is hidden.
        self.hide_main = QTimer(singleShot=True, interval=200)
        self.hide_main.timeout.connect(lambda: self.app.expanded or self.main.hide())
        self.hide_pill = QTimer(singleShot=True, interval=200)
        self.hide_pill.timeout.connect(lambda: self.app.expanded and self.pill.hide())

        icon = QIcon(str(UI / "takeoff.ico"))
        qt.setWindowIcon(icon)
        self.main.setIcon(icon)
        self.icons = {name: dot_icon(color) for name, color in COLORS.items()}
        self.tray = QSystemTrayIcon(self.icons["Idle"], qt)
        self.tray.setToolTip("Takeoff")
        self.tray.activated.connect(
            lambda why: self.app.expand() if why == QSystemTrayIcon.ActivationReason.Trigger else None)
        self._menu()
        self.app.menu_asked.connect(lambda: self.menu.popup(QCursor.pos()))
        self.app.quit_asked.connect(qt.quit)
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

    def show(self, expanded: bool = True) -> None:
        self.app._set_expanded(expanded)
        if not expanded:
            self._show_pill()
        self.tray.show()

    def _swap(self) -> None:
        if self.app.expanded:
            self.hide_main.stop()
            if self.main.windowState() == Qt.WindowState.WindowMinimized:
                self.main.showNormal()
            self.main.show()
            if self.main_at is None:  # the first time: the middle of the screen in use
                area = (QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()).availableGeometry()
                self.main_at = area.center() - QPoint(self.main.width() // 2, self.main.height() // 2)
            if self.main.windowState() == Qt.WindowState.WindowNoState:
                self.main.setPosition(self.main_at)  # Windows may pick another screen after a hide
            self.bridge.window = int(self.main.winId())
            self.main.raise_()
            self.main.requestActivate()
            self._cover()
            self.hide_pill.start()
        else:
            self.hide_pill.stop()
            self.bridge.window = 0
            if self.main.windowState() == Qt.WindowState.WindowNoState:
                self.main_at = self.main.position()
            self._show_pill()
            self.hide_main.start()

    def _show_pill(self) -> None:
        if not self.pill.isVisible():
            self._place()
            self.pill.show()
        hwnd = int(self.pill.winId())
        win32.never_activate(hwnd)
        win32.hide_from_capture(hwnd)  # never in screenshots, never triggers the change gate

    def _place(self) -> None:
        """Where it was left, if that is still on a screen; else low in the middle."""
        width, pos = self.pill.width(), self.settings["pos"]
        if isinstance(pos, list) and len(pos) == 2 and all(isinstance(v, int) for v in pos):
            for screen in QGuiApplication.screens():
                area = screen.availableGeometry()
                if area.contains(QPoint(pos[0] + width // 2, pos[1] + 20)):
                    x = max(area.left(), min(pos[0], area.right() - width))
                    y = max(area.top(), min(pos[1], area.bottom() - PILL_H))
                    self.pill.setPosition(x, y + PILL_H - self.pill.height())
                    return
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.pill.setPosition(area.center().x() - width // 2, area.bottom() - self.pill.height() - 24)

    def close(self) -> None:
        """The windows go before the data they show."""
        self.tray.hide()
        self.ghost.close()
        self.main = self.pill = None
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
