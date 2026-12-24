import asyncio
import sys

import numpy as np
import pytest

if sys.platform != "win32":
    pytest.skip("Windows client", allow_module_level=True)

from PIL import Image, ImageDraw

from takeoff.client import apps, controller as ctl, executor as ex, win32
from takeoff.client.audio import BargeIn
from takeoff.client.capture import THUMB, differs
from takeoff.grammar import parse_line
from takeoff.safety import Target


def test_change_gate():
    a = Image.new("L", THUMB, 30)
    b = a.copy()
    assert differs(None, a) and not differs(a, b)
    b.putpixel((5, 5), 250)  # a blinking caret
    assert not differs(a, b)
    ImageDraw.Draw(b).rectangle((10, 10, 15, 13), fill=200)  # a small menu
    assert differs(a, b)


def test_open_is_restricted():
    assert apps.link("github.com/x") == "https://github.com/x"
    assert apps.link("Notepad") is None
    for bad in ("file:///C:/x", "ms-settings:privacy", "javascript:alert(1)", "https://a@b.com", "C:\\x.exe"):
        with pytest.raises(apps.OpenError):
            apps.link(bad)
    installed = {"Google Chrome": "a", "Word": "b", "Uninstall Foo": "c", "Paint": "d", "Paint 3D": "e"}
    assert apps.match("chrome", installed) == ("Google Chrome", "a")
    assert apps.match("paint", installed) == ("Paint", "d")
    with pytest.raises(apps.OpenError):
        apps.match("cmd.exe /c calc", installed)


def test_echo_filter():
    assert ctl.is_echo("report is ready", "Your report is ready now")
    assert not ctl.is_echo("no open the other one", "Your report is ready now")


def test_barge_in_ignores_its_own_level(monkeypatch):
    b = BargeIn()
    monkeypatch.setattr(b, "vad", type("V", (), {"is_speech": lambda *a: True})())
    tone = lambda amp: (amp * np.sin(np.arange(480) / 5)).astype(np.int16).tobytes()  # noqa: E731
    assert not any(b.feed(tone(800)) for _ in range(100))
    events = [b.feed(tone(9000)) for _ in range(8)]
    assert "start" in events
    events = [b.feed(tone(20)) for _ in range(30)]
    assert "end" in events


@pytest.fixture
def fake_input(monkeypatch):
    """Records input instead of sending it."""
    log, pos = [], [10, 10]
    monkeypatch.setattr(win32, "move", lambda x, y: (log.append(("move", x, y)), pos.__setitem__(slice(None), [x, y])))
    monkeypatch.setattr(win32, "cursor", lambda: tuple(pos))
    monkeypatch.setattr(win32, "button", lambda b: log.append(("button", b)))
    monkeypatch.setattr(win32, "type_char", lambda c: log.append(("char", c)))
    monkeypatch.setattr(win32, "press", lambda k: log.append(("press", k)))
    monkeypatch.setattr(win32, "wheel", lambda n: log.append(("wheel", n)))
    monkeypatch.setattr(win32, "mouse", lambda *a: log.append(("mouse", *a)))
    monkeypatch.setattr(win32, "modifiers_held", lambda: False)
    monkeypatch.setattr(win32, "window_at", lambda x, y: 77)
    monkeypatch.setattr(win32, "foreground", lambda: 77)
    monkeypatch.setattr(win32, "pid", lambda h: 4242)
    return log, pos


@pytest.fixture
def actor(monkeypatch):
    monkeypatch.setattr(ex, "Apps", lambda: None)
    e = ex.Executor()
    monkeypatch.setattr(e, "inspect", lambda cmd, job: Target(name="OK"))
    return e


def job(mode="drive"):
    return ex.Job(mode, 77, ex.Halt(), bounds=(100, 200, 2020, 1280))


def test_drive_maps_grid_to_the_monitor(fake_input, actor):
    log, _ = fake_input
    actor.perform(parse_line('click 500 500 "OK"'), job(), Target(name="OK"))
    assert log[-2:] == [("move", 1060, 740), ("button", "left")]
    assert {k for k, *_ in log[:-1]} == {"move"}


def test_a_changed_target_is_not_clicked(fake_input, actor):
    with pytest.raises(RuntimeError, match="changed"):
        actor.perform(parse_line("click 5 5"), job(), Target(name="Cancel"))
    assert not fake_input[0]


def test_stop_interrupts_typing_and_releases_a_drag(fake_input, actor, monkeypatch):
    log, _ = fake_input
    j = job()
    monkeypatch.setattr(win32, "type_char", lambda c: (log.append(c), len(log) == 3 and j.halt.stop()))
    with pytest.raises(ex.Stopped):
        actor.perform(parse_line('type "abcdefgh"'), j, Target(name="OK"))
    assert log == ["a", "b", "c"]
    log.clear()
    j = job()
    moves = []
    monkeypatch.setattr(actor.pointer, "move", lambda x, y: (moves.append(x), len(moves) == 4 and j.halt.stop()))
    with pytest.raises(ex.Stopped):
        actor.perform(parse_line("drag 0 0 900 900"), j, Target(name="OK"))
    assert log == [("mouse", 0x2), ("mouse", 0x4)]


def test_pointer_drift_is_the_users(fake_input, actor):
    _, pos = fake_input
    actor.pointer.move(300, 300)
    assert actor.pointer.drift() == 0
    pos[0] += 40
    assert actor.pointer.drift() == 40


class FakeUi:
    def __init__(self, pressable):
        self.e = type("E", (), {"pressable": pressable, "disabled": False, "center": (1060, 740), "name": "OK"})()
        self.pressed = []

    def at(self, x, y):
        return self.e

    def invoke(self, e):
        self.pressed.append(e.name)


def test_own_cursor_presses_without_the_real_mouse(fake_input, actor):
    shown = []
    actor.ui, actor.on_point = FakeUi(True), lambda x, y: shown.append((x, y))
    actor.perform(parse_line("click 500 500"), job("background"), Target(name="OK"))
    assert actor.ui.pressed == ["OK"] and shown == [(1060, 740)] and not fake_input[0]


def test_own_cursor_borrows_the_mouse_and_puts_it_back(fake_input, actor, monkeypatch):
    log, _ = fake_input
    monkeypatch.setattr(win32, "buttons_held", lambda: False)
    actor.ui = FakeUi(False)
    actor.perform(parse_line("click 500 500"), job("background"), Target(name="OK"))
    assert log == [("move", 1060, 740), ("button", "left"), ("move", 10, 10)]


def test_own_cursor_shows_for_steps_without_a_spot(fake_input, actor, monkeypatch):
    shown, pressed = [], []
    actor.on_point = lambda x, y: shown.append((x, y))
    monkeypatch.setattr(win32.user32, "IsWindow", lambda h: True)
    monkeypatch.setattr(win32, "rect", lambda h: (100, 100, 500, 300))
    monkeypatch.setattr(win32, "press", pressed.append)
    monkeypatch.setattr(actor, "_to_front", lambda j: None)
    monkeypatch.setattr(actor, "inspect", lambda cmd, j: Target())
    for _ in range(2):  # it stays put rather than jumping back each time
        actor.perform(parse_line("press enter"), job("background"), Target())
    assert len(pressed) == 2 and shown == [(300, 200)]
    actor.shown_at = None
    actor.hover(job("drive"))
    actor.hover(job("dry-run"))
    monkeypatch.setattr(win32, "rect", lambda h: (-32000, -32000, -31840, -31972))  # minimized
    actor.hover(job("background"))
    assert shown == [(300, 200)]


def test_the_taskbar_is_never_the_target(monkeypatch):
    from takeoff.client.keys import Keys

    keys = Keys(None, lambda *a: None)
    monkeypatch.setattr(win32, "is_taskbar", lambda h: h == 1)
    monkeypatch.setattr(win32, "app_window", lambda own: 9)
    monkeypatch.setattr(win32.user32, "IsWindow", lambda h: h == 5)
    monkeypatch.setattr(win32.user32, "IsIconic", lambda h: False)
    assert keys._task_window(5) == 5
    assert keys._task_window(1) == 9  # nothing used before: the frontmost app
    keys.window = 5
    assert keys._task_window(1) == 5
    keys.window = 6  # closed since
    assert keys._task_window(1) == 9


class Ui:
    def __init__(self):
        self.log = []

    def __getattr__(self, name):
        return lambda *a: self.log.append((name, *a))


@pytest.fixture
def control(monkeypatch, tmp_path, fake_input):
    """A controller with no threads, no devices and no speech."""
    monkeypatch.setattr("takeoff.config.HOME", tmp_path)
    monkeypatch.setattr(ex, "Apps", lambda: None)
    c = ctl.Controller(type("C", (), {"port": 1})(), Ui(), "drive", False)
    c.sent, c.ws = [], object()
    c.send = lambda kind, **d: c.sent.append((kind, d))
    c.keys.window = 77
    c.target = Target(name="Bold")

    async def call(fn, *args):
        return fn(*args)

    c.executor.call = call
    c.executor.inspect = lambda cmd, job: c.target
    c.capture.refresh = lambda timeout=1: True
    c.executor.snapshot = lambda hwnd: {"window": "", "process": "", "elements": []}
    monkeypatch.setattr(win32, "monitor_rect", lambda h: (0, 0, 1000, 1000))

    def run(coro):
        async def main():
            async with asyncio.timeout(10):
                await coro

        c.loop.run_until_complete(main())

    c.run = run
    yield c
    c.stop_all("", quiet=True)
    c.loop.run_until_complete(asyncio.sleep(0.01))
    c.loop.close()


def test_instant_command_needs_no_brain(control, fake_input):
    async def go():
        control.ws = None
        control.hear("scroll down")
        await asyncio.sleep(0.2)

    control.run(go())
    assert fake_input[0] == [("wheel", 1)] * 5 and not any(k == "task" for k, _ in control.sent)


def cmd(line, n=0, turn=1, risk=None):
    return {"type": "cmd", "task": "t1", "turn": turn, "id": n, "line": line, "risk": risk}


async def start(control, text="press things"):
    control.hear(text)
    for _ in range(100):  # a busy PC can take a while
        await asyncio.sleep(0.05)
        if control.sent:
            break
    assert control.sent[-1][0] == "task"


def test_confirmation_blocks_until_allowed(control, fake_input):
    async def go():
        await start(control)
        control.target = Target(name="Send")
        control._on_brain(cmd("click 5 5"))
        await asyncio.sleep(0.1)
        assert control.confirming and not fake_input[0]
        assert not control.keys.guard_mouse  # the mouse is free to click Allow
        control.hear("yes")
        await asyncio.sleep(0.6)

    control.run(go())
    assert ("button", "left") in fake_input[0]
    assert control.sent[-1][1]["ok"] is True


def test_declining_does_nothing(control, fake_input):
    async def go():
        await start(control)
        control.target = Target(name="Delete")
        control._on_brain(cmd("click 5 5"))
        await asyncio.sleep(0.1)
        control.hear("No.")
        await asyncio.sleep(0.1)

    control.run(go())
    assert not fake_input[0] and control.sent[-1][1]["msg"] == "declined by the user"


def test_a_failed_step_skips_the_rest_of_its_turn(control, fake_input):
    async def go():
        await start(control)

        def fail(cmd, job):
            raise RuntimeError("gone")

        control.executor.inspect = fail
        control._on_brain(cmd("click 5 5"))
        control._on_brain(cmd('type "x"', 1))
        await asyncio.sleep(0.1)

    control.run(go())
    acks = [d for k, d in control.sent if k == "ack"]
    assert [a["ok"] for a in acks] == [False, False] and "skipped" in acks[1]["msg"] and not fake_input[0]


@pytest.mark.parametrize("event", ["panic", "takeover"])
def test_emergency_stop(control, fake_input, event):
    async def go():
        await start(control)
        control._on_key(event)
        assert control.job is None and control.sent[-1][0] == "cancel"
        control._on_brain(cmd("click 5 5"))  # already on the wire when it stopped
        await asyncio.sleep(0.1)

    control.run(go())
    assert not fake_input[0]


def test_talking_pauses_and_silence_resumes(control, fake_input):
    async def go():
        control._mic = lambda action: asyncio.sleep(0)
        await start(control)
        control._on_key("talk")
        control._on_brain(cmd("click 5 5"))
        await asyncio.sleep(0.4)
        assert not fake_input[0]
        control._on_key("release")
        control._on_transcript({"error": "", "text": "", "ms": 1, "engine": "local"})
        await asyncio.sleep(0.2)

    control.run(go())
    assert ("button", "left") in fake_input[0]


def test_game_moves_are_fast_and_still_stop(control, fake_input, monkeypatch):
    pressed = []
    monkeypatch.setattr(win32, "press", pressed.append)
    control.executor._ensure_front = lambda job: None

    async def go():
        await start(control, "play 2048")
        control.executor.inspect = None  # not needed for arrow keys
        for n, key in enumerate(("down", "left")):
            control._on_brain(cmd(f"press {key}", n))
        for _ in range(60):
            await asyncio.sleep(0.05)
            if len(pressed) == 2:
                break
        job = control.job
        control.stop_all("")
        with pytest.raises(ex.Stopped):
            control.executor.move_key(parse_line("press up"), job)

    control.run(go())
    assert pressed == [("down",), ("left",)]


@pytest.fixture(scope="module")
def qt():
    from PySide6.QtQuickControls2 import QQuickStyle
    from PySide6.QtWidgets import QApplication

    QQuickStyle.setStyle("Basic")
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def companion(qt, monkeypatch, tmp_path):
    """The real windows, with a controller that only notes what it is asked."""
    from takeoff.client import companion as cp
    from takeoff.client.hud import Bridge

    monkeypatch.setattr("takeoff.config.HOME", tmp_path)
    monkeypatch.setattr(cp, "save_settings", lambda s: None)
    posted = []
    fake = type("C", (), {n: n for n in ("stop_all", "answer", "set_mode", "set_speak", "type_request")})()
    fake.post = lambda fn, *a: posted.append((fn, *a))
    fake.keys = type("K", (), {"window": 0})()
    bridge = Bridge()
    settings = {"mode": "background", "drive_ok": False, "speak": False, "history": True}
    c = cp.Companion(qt, bridge, settings, fake)
    c.posted, c.bridge = posted, bridge
    yield c
    c.close()


def find(window, name):
    from PySide6.QtQuick import QQuickItem

    return window.findChild(QQuickItem, name)


def test_stop_is_always_there_and_works_on_press(qt, companion):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtTest import QTest

    companion.show()
    stop = find(companion.main, "mainStop")
    assert stop.isVisible() and not stop.isEnabled()
    for state in ("Listening", "Thinking", "Acting", "Paused"):
        companion.bridge.state(state)
        assert stop.isEnabled()
    QTest.qWait(50)
    spot = stop.mapToScene(QPointF(stop.width() / 2, stop.height() / 2)).toPoint()
    QTest.mousePress(companion.main, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, spot)
    assert companion.posted == [("stop_all", "Stopped")]  # before the button is released
    QTest.mouseRelease(companion.main, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, spot)
    assert len(companion.posted) == 1


def test_closing_quits_and_minimizing_does_not(qt, companion):
    from PySide6.QtTest import QTest

    quits = []
    companion.app.quit_asked.disconnect()
    companion.app.quit_asked.connect(lambda: quits.append(1))
    companion.show()
    companion.main.showMinimized()
    QTest.qWait(200)
    assert quits == []
    companion.app.expand()  # the taskbar, the tray or the desktop icon
    QTest.qWait(200)
    assert not win32.user32.IsIconic(int(companion.main.winId()))
    companion.main.close()
    assert quits == [1]


def test_a_question_brings_the_window_forward(qt, companion):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QWidget

    companion.show()
    companion.main.setProperty("page", "settings")
    other = QWidget()
    other.setGeometry(companion.main.geometry())
    other.show()
    QTest.qWait(200)
    hwnd, main = int(other.winId()), int(companion.main.winId())
    companion.bridge.make_way(hwnd)
    QTest.qWait(100)
    order = win32.top_windows()
    assert order.index(main) > order.index(hwnd)
    companion.bridge.confirm("send it")
    QTest.qWait(150)
    order = win32.top_windows()
    assert order.index(main) < order.index(hwnd) and companion.main.property("page") == "home"
    companion.main.showMinimized()
    QTest.qWait(200)
    companion.bridge.confirm("send it")
    QTest.qWait(150)
    assert not win32.user32.IsIconic(main)
    other.close()


def test_window_stays_full_size_while_working(qt, companion):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QWidget

    companion.show()
    size = companion.main.size()
    other = QWidget()  # stands in for the app being worked in
    other.setGeometry(companion.main.geometry())
    other.show()
    companion.app.expand()
    QTest.qWait(300)
    hwnd, main = int(other.winId()), int(companion.main.winId())
    order = win32.top_windows()
    assert order.index(main) < order.index(hwnd)
    assert companion.bridge.make_way(hwnd) is True
    for state in ("Thinking", "Acting", "Idle"):
        companion.bridge.state(state)
        QTest.qWait(80)
        assert companion.main.isVisible() and companion.main.size() == size
    order = win32.top_windows()
    assert order.index(main) > order.index(hwnd)
    assert companion.bridge.make_way(hwnd) is False  # already out of the way
    other.close()


def test_chats_are_kept_deleted_and_run_again(qt, companion, tmp_path):
    from PySide6.QtTest import QTest

    from takeoff.client.history import History

    b, app = companion.bridge, companion.app
    b.began("play 2048")
    b.step("open", "Opened play2048.co", True)
    for _ in range(300):
        b.step("press", "Pressed left", True)
    b.ended("Game over", "done")
    b.began("open YouTube")
    b.ended("", "stopped")
    saved = History().entries
    assert [(e["text"], e["status"]) for e in saved] == [("open YouTube", "stopped"), ("play 2048", "done")]
    assert [s["text"] for s in saved[1]["steps"]] == ["Opened play2048.co", "Pressed keys 300 times"]
    app.runAgain(saved[1]["id"])
    QTest.qWait(250)
    assert companion.posted == [("type_request", "play 2048")]

    # Deleting asks first: nothing goes until Delete is pressed.
    dialog = find(companion.main, "dialog")
    companion.main.askDelete(saved[0]["id"], saved[0]["text"])
    assert dialog.property("open") and app.count == 2
    find(companion.main, "dialogYes").fired.emit()
    assert not dialog.property("open") and [e["text"] for e in History().entries] == ["play 2048"]
    app.deleteAll()
    assert app.count == 0 and "2048" not in (tmp_path / "history.json").read_text("utf-8")

    app.setSaveChats(False)
    b.began("a private thing")
    b.ended("", "done")
    assert app.count == 0


def test_damaged_history_is_set_aside(monkeypatch, tmp_path):
    from takeoff.client.history import History

    monkeypatch.setattr("takeoff.config.HOME", tmp_path)
    (tmp_path / "history.json").write_text("{not json", "utf-8")
    assert History().entries == [] and (tmp_path / "history.unreadable.json").read_text("utf-8") == "{not json"


def test_a_task_is_recorded_without_typed_text(control, fake_input):
    control.executor.perform = lambda *a: ""

    async def go():
        await start(control)
        control._on_brain(cmd('type "my secret"', 0))
        control._on_brain({"type": "done", "task": "t1", "summary": "Finished"})
        await asyncio.sleep(0.3)

    control.run(go())
    log = [e for e in control.ui.log if e[0] in ("began", "step", "ended")]
    assert log == [("began", "press things"), ("step", "type", "Typed 9 characters in Bold", True),
                   ("ended", "Finished", "done")]


def test_dry_run_sends_no_input(control, fake_input):
    async def go():
        control.mode = "dry-run"
        await start(control)
        control._on_brain(cmd("click 5 5"))
        await asyncio.sleep(0.1)

    control.run(go())
    assert not fake_input[0] and control.sent[-1][1]["ok"]
