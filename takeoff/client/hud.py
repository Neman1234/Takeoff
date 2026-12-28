"""The link from the controller thread to the window, Takeoff's own cursor and the tray icon."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QObject, QPointF, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QWidget

from . import win32
from .executor import GLIDE_S

COLORS = {"Idle": "#8b93a1", "Listening": "#ff6b5e", "Thinking": "#f5b83d", "Acting": "#4c9dff", "Paused": "#c08bff"}


class Bridge(QObject):
    """Carries updates from the controller thread to the Qt thread."""

    state_changed = Signal(str)
    message_changed = Signal(str, bool)
    latency_changed = Signal(int)
    confirm_changed = Signal(str)
    point_changed = Signal(int, int)
    level_changed = Signal(float)
    began_changed = Signal(str)
    step_changed = Signal(str, str, bool)
    ended_changed = Signal(str, str)
    connectors_changed = Signal(str, str)
    chess_changed = Signal(str)
    chess_open = False  # the Chess page is showing; only the Qt thread writes it
    window = 0  # the handle of the big window while it is open; only the Qt thread writes it

    def state(self, name: str) -> None:
        self.state_changed.emit(name)

    def message(self, text: str, error: bool = False) -> None:
        self.message_changed.emit(text, error)

    def latency(self, ms: int) -> None:
        self.latency_changed.emit(ms)

    def point(self, x: int, y: int) -> None:
        self.point_changed.emit(x, y)

    def confirm(self, text: str) -> None:
        self.confirm_changed.emit(text)

    def level(self, value: float) -> None:
        self.level_changed.emit(value)

    def began(self, text: str) -> None:
        self.began_changed.emit(text)

    def step(self, verb: str, text: str, ok: bool) -> None:
        self.step_changed.emit(verb, text, ok)

    def ended(self, result: str, status: str) -> None:
        self.ended_changed.emit(result, status)

    def connectors(self, error: str, needs_token: str) -> None:
        self.connectors_changed.emit(error, needs_token)

    def chess(self, text: str) -> None:
        self.chess_changed.emit(text)

    def make_way(self, hwnd: int) -> bool:
        return win32.step_behind(self.window, hwnd)


class GhostCursor(QWidget):
    """Takeoff's own cursor: drawn on top, never clickable, not in screenshots."""

    def __init__(self):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(110, 60)
        self.at: tuple[int, int] | None = None
        self.start = self.end = (0, 0)
        self.ripple = 0.0
        self.move_anim = QVariantAnimation(self, duration=int(GLIDE_S * 1000) - 20, startValue=0.0, endValue=1.0)
        self.move_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.move_anim.valueChanged.connect(self._step)
        self.move_anim.finished.connect(lambda: self.ripple_anim.start())
        self.ripple_anim = QVariantAnimation(self, duration=320, startValue=0.0, endValue=1.0)
        self.ripple_anim.valueChanged.connect(self._ripple)
        self.gone = QTimer(self, singleShot=True, interval=2500)
        self.gone.timeout.connect(self.hide)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        hwnd = int(self.winId())
        win32.click_through(hwnd)
        win32.hide_from_capture(hwnd)

    def go(self, x: int, y: int) -> None:
        self.gone.stop()
        # Set off from the user's pointer the first time, then from the last spot.
        self.start = self.at if self.at and self.isVisible() else win32.cursor()
        self.end = (x, y)
        self.move_anim.stop()
        self.ripple_anim.stop()
        self.ripple = 0.0
        if not self.isVisible():
            self.show()
        self._step(0.0)
        self.move_anim.start()

    def _step(self, t: float) -> None:
        self.at = tuple(round(a + (b - a) * t) for a, b in zip(self.start, self.end))
        tip = round(20 * self.devicePixelRatioF())  # the arrow's tip inside this window
        win32.place_overlay(int(self.winId()), self.at[0] - tip, self.at[1] - tip)

    def _ripple(self, t: float) -> None:
        self.ripple = t
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if 0 < self.ripple < 1:
            ring = QColor("#4c9dff")
            ring.setAlphaF(1 - self.ripple)
            p.setPen(QPen(ring, 2.5))
            p.drawEllipse(QPointF(20, 20), 4 + 14 * self.ripple, 4 + 14 * self.ripple)
        p.setPen(QPen(QColor("#ffffff"), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(QColor("#2f6fd6"))
        p.drawPolygon(QPolygonF([QPointF(20, 20), QPointF(25.5, 39), QPointF(29.5, 31.5), QPointF(37.5, 28)]))
        p.drawRoundedRect(36, 38, 60, 19, 9, 9)
        p.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
        p.drawText(36, 38, 60, 19, Qt.AlignmentFlag.AlignCenter, "Takeoff")


def dot_icon(color: str) -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor("#ffffff"), 5))
    p.setBrush(QColor(color))
    p.drawEllipse(10, 10, 44, 44)
    p.end()
    return QIcon(pixmap)
