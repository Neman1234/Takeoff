import pytest

from takeoff.grammar import Command, LineSplitter, Rejected, parse_keys, parse_line, quote
from takeoff.instant import Instant
from takeoff.safety import ALLOW, CONFIRM, DENY, Target, assess, playing


@pytest.mark.parametrize("line,want", [
    ("click #12", Command("click", element=12)),
    ('click 500 20 "Save"', Command("click", x=500, y=20, label="Save")),
    ('type #3 "say \\"hi\\"\\nbye"', Command("type", element=3, text='say "hi"\nbye')),
    ("press Ctrl+Shift+T", Command("press", keys=("ctrl", "shift", "t"))),
    ("press ctrl++", Command("press", keys=("ctrl", "+"))),
    ("scroll up 4 at 10 20", Command("scroll", amount=-4, x=10, y=20)),
    ("drag 1 2 3 4", Command("drag", x=1, y=2, x2=3, y2=4)),
    ('done "ok"', Command("done", text="ok")),
    ("look", Command("look")),
])
def test_parse(line, want):
    assert parse_line(line) == want


@pytest.mark.parametrize("line", ["click", "click 1200 5", "press ctrl+a+b", "press banana", 'type ""', "I will click #3",
                                  "click #3; click #4", "run calc"])
def test_reject(line):
    with pytest.raises(Rejected):
        parse_line(line)


def test_quote_roundtrip():
    text = 'a "b" \\n c\nnew\ttab'
    assert parse_line("type " + quote(text)).text == text


def test_splitter_streams_lines_and_drops_noise():
    s, out = LineSplitter(), []
    for chunk in ["<think>click #9\n", "x</think>cli", "ck #1\n```\nsay ", '"hi"\ndone']:
        out.append(s.feed(chunk))
    assert out == [[], [], ["click #1"], ['say "hi"']]
    assert s.close() == ["done"]


@pytest.mark.parametrize("text,want", [
    ("Scroll down.", "scroll down 5"), ("scroll up three times", "scroll up 3"), ("Takeoff, next tab", "press ctrl+tab"),
    ("zoom in please", "press ctrl+="), ("press control shift t", "press ctrl+shift+t"), ("hit enter", "press enter"),
    ("open Notepad", 'open "Notepad"'), ("Can you open Chrome for me?", 'open "Chrome"'), ("click", "click"), ("press page down", "press pagedown"),
    ("Type hello world", "type [11 chars]"),
])
def test_instant(text, want):
    assert Instant().parse(text).public() == want


@pytest.mark.parametrize("text", ["open the second result", "type a reply to Sam", "scroll to the bottom of the page",
                                  "click the save button", "open Notepad and write a poem", "again",
                                  "what is on my screen", "press the blue button"])
def test_not_instant(text):
    assert Instant().parse(text) is None


def test_again_repeats_only_recent():
    i = Instant()
    first = i.parse("scroll down", now=0)
    assert i.parse("again", now=5) == first
    assert i.parse("again", now=60) is None


def check(line, task="do it", risk=None, **target):
    return assess(parse_line(line), Target(**target), task, risk).action


def test_gate_asks_before_the_irreversible():
    assert check("click #1", name="Send") == CONFIRM
    assert check('click 5 5 "Delete file"') == CONFIRM
    assert check("click #1", name="Place your order") == CONFIRM
    assert check('type "hunter2"', password=True, role="edit") == CONFIRM
    assert check('type "4111"', name="Card number", role="edit") == CONFIRM
    assert check("press enter", process="slack.exe") == CONFIRM
    assert check("press ctrl+enter") == CONFIRM
    assert check("press delete", process="explorer.exe", role="listitem") == CONFIRM
    assert check("click 5 5", task="email Bob and send it") == CONFIRM
    assert check('type "dir"', process="powershell.exe") == CONFIRM


def test_gate_denies_destructive_shell_text():
    assert check('type "rm -rf /"', process="windowsterminal.exe") == DENY
    assert check('type "Remove-Item C:\\\\x -Recurse"', process="powershell.exe") == DENY


def test_gate_leaves_ordinary_steps_alone():
    assert check("click #1", name="Bold") == ALLOW
    assert check('type "cats"', name="Search", role="edit") == ALLOW
    assert check("press enter", name="Address and search bar", role="edit", task="buy milk") == ALLOW
    assert check("press delete", role="edit") == ALLOW
    assert check("scroll down") == ALLOW


def test_model_risk_only_adds_confirmation():
    assert check("click #1", name="Bold", risk=0.9) == CONFIRM
    assert check("click #1", name="Send", risk=0.0) == CONFIRM


def test_key_aliases():
    assert parse_keys("Return") == ("enter",)
    assert parse_keys("shift+ctrl+k") == ("ctrl", "shift", "k")


def test_games_are_played_without_developer_tools():
    assert playing("play 2048") and playing("keep playing")
    assert not playing("play some music") and not playing("play the video") and not playing("open 2048")
    for keys in ("ctrl+shift+i", "ctrl+shift+j", "ctrl+shift+c", "f12"):
        assert check(f"press {keys}", task="play 2048") == DENY
    assert check("press left", task="play 2048") == ALLOW


def test_developer_tools_are_blocked_in_browsers():
    for process in ("chrome.exe", "msedge.exe", "firefox.exe", "discord.exe"):
        for keys in ("ctrl+shift+i", "ctrl+shift+j", "ctrl+shift+c", "f12"):
            assert check(f"press {keys}", process=process) == DENY
    chrome = {"process": "chrome.exe"}
    assert check("click #1", name="Inspect", **chrome) == DENY
    assert check("click #1", name="Developer tools Ctrl+Shift+I", **chrome) == DENY
    assert check('type "alert(1)"', name="Console prompt", role="edit", **chrome) == DENY
    assert check('type "alert(1)"', window="DevTools - example.com", **chrome) == DENY
    assert check('type "javascript:alert(1)"', name="Address and search bar", role="edit", **chrome) == DENY


def test_the_block_leaves_other_uses_alone():
    assert check("press f12", process="winword.exe") == ALLOW
    assert check("press f5", process="chrome.exe") == ALLOW
    assert check("click #1", name="Inspector Gadget - Wikipedia", process="chrome.exe") == ALLOW
    assert check('type "javascript tutorial"', name="Search", role="edit", process="chrome.exe") == ALLOW
    assert check('type "cats"', window="DevTools tips - YouTube", name="Search", role="edit", process="chrome.exe") == ALLOW
    assert check("press ctrl+shift+m", process="discord.exe") == ALLOW  # mute
    assert check("press ctrl+shift+k", process="firefox.exe") == DENY
