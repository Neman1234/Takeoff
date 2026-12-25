import asyncio
import base64
import random
import sys

import numpy as np
import pytest

if sys.platform != "win32":
    pytest.skip("Windows client", allow_module_level=True)

from PIL import Image, ImageDraw

from takeoff.client import board2048, controller as ctl, play2048, solver2048
from takeoff.client.shapes2048 import SHAPES
from test_client import control, fake_input, start  # noqa: F401  (fixtures)

EVERY = (1, 2, 3, 4, 8, 7, 6, 5, 9, 10, 11, 12, 0, 13, 14, 15)


def draw(board, size=460, at=(150, 90), kind=0):
    """A board like the one of the site (kind 0) or of the classic game (1)."""
    frame, empty = (((156, 138, 122), (190, 173, 152)), ((187, 173, 160), (205, 193, 180)))[kind]
    image = Image.new("RGB", (size + 400, size + 250), (251, 248, 239))
    d = ImageDraw.Draw(image)
    d.rectangle((at[0] + size, 20, at[0] + size + 90, 60), frame)  # a button in the same colour
    d.rounded_rectangle((*at, at[0] + size, at[1] + size), size * 0.03, frame)
    pitch, half = size * board2048.PITCH, size * 0.113
    for i, tile in enumerate(board):
        x, y = at[0] + size / 2 + (i % 4 - 1.5) * pitch, at[1] + size / 2 + (i // 4 - 1.5) * pitch
        back, ink = (empty, empty) if not tile else (((238, 228, 218), (119, 101, 88)) if tile < 3 else ((245, 149, 99), (255, 255, 255)))
        d.rectangle((x - half, y - half, x + half, y + half), back)
        if tile:
            _, wide, bits = [s for s in SHAPES if s[0] == tile][kind]
            mask = Image.fromarray(np.unpackbits(np.frombuffer(base64.b85decode(bits), np.uint8)).reshape(16, 48) * 255)
            tall = min(pitch * 0.3, pitch * 0.72 / wide)
            mask = mask.resize((max(1, round(tall * wide)), max(1, round(tall))), Image.Resampling.BILINEAR)
            image.paste(ink, (round(x - mask.width / 2), round(y - mask.height / 2)), mask)
    return np.asarray(image)


@pytest.mark.parametrize("kind", [0, 1])
@pytest.mark.parametrize("size", [280, 460, 730])
def test_reads_every_tile_at_any_size(kind, size):
    image = draw(EVERY, size, kind=kind)
    grid = board2048.find(image)
    assert abs(grid.size - size) <= 0.03 * size and board2048.read(image, grid) == EVERY


def test_unclear_is_not_guessed():
    image = draw(EVERY).copy()
    grid = board2048.find(image)
    image[260:330, 160:270] = np.random.default_rng(1).integers(0, 255, (70, 110, 3), np.uint8)
    assert board2048.read(image, grid) is None
    assert board2048.find(np.full((600, 800, 3), 250, np.uint8)) is None


def test_moves_follow_the_rules():
    assert solver2048.slide((1, 1, 1, 1)) == (2, 2, 0, 0)
    assert solver2048.slide((2, 1, 1, 0)) == (2, 2, 0, 0)
    left, right, _ = solver2048._tables()
    for r in random.Random(1).sample(range(65536), 500):
        row = tuple(r >> s & 15 for s in (12, 8, 4, 0))
        pack = lambda t: sum(v << s for v, s in zip(t, (12, 8, 4, 0)))
        assert left[r] == pack(solver2048.slide(row))
        assert right[r] == pack(solver2048.slide(row[::-1])[::-1])
    assert solver2048.best_move((1, 2, 1, 2, 2, 1, 2, 1, 1, 2, 1, 2, 2, 1, 2, 1)) == ""
    assert solver2048.best_move((10, 10) + (0,) * 14) in ("left", "right")


def test_wishes():
    assert play2048.named("play 2048") and play2048.named("play twenty forty-eight") and not play2048.named("play chess")
    assert play2048.wishes("play 2048") == (0, 0)
    assert play2048.wishes("play 2048 until you get 512") == (9, 0)
    assert play2048.wishes("play 2048 and reach 4,096") == (12, 0)
    assert play2048.wishes("make 20 moves in 2048")[1] == 20


class Game:
    """2048 itself, seen through a perfect eye."""

    def __init__(self, board=None, seed=5):
        self.random = random.Random(seed)
        self.tiles = board or self.new((0,) * 16)
        self.shown = True
        self.frozen = False
        self.pressed = 0

    def new(self, board):
        board = list(board)
        board[self.random.choice([i for i, t in enumerate(board) if not t])] = 1
        return tuple(board)

    def press(self, move):
        self.pressed += 1
        after = solver2048.apply(self.tiles, move)
        if not self.frozen and after != self.tiles:
            self.tiles = self.new(after)

    # what Eye offers
    hwnd = 0

    def board(self):
        return self.tiles if self.shown else None

    def forget(self):
        pass

    close = forget


def test_it_gets_good_scores():
    game = Game()
    while max(game.tiles) < 9 and (move := solver2048.best_move(game.tiles, 1500)):
        game.press(move)
    assert max(game.tiles) == 9


@pytest.fixture
def table(control, monkeypatch):  # noqa: F811
    game = Game()
    monkeypatch.setattr(ctl, "Eye", lambda hwnd: game)
    monkeypatch.setattr(control.executor, "move_key", lambda cmd, job: game.press(cmd.keys[0]))

    async def call(fn, *args):  # on another thread, as in the app, so that a stop can get through
        return await asyncio.to_thread(fn, *args)

    control.executor.call = call
    ended = []
    control.ui.ended = lambda text, status: ended.append((text, status))
    control.game, control.ended = game, ended
    return control, game


async def until(check):
    for _ in range(1500):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out")


def test_plays_without_the_brain(table):
    control, game = table

    async def go():
        control.hear("play 2048 until you get 32")
        await until(lambda: control.ended)

    control.run(go())
    assert max(game.tiles) == 5 and control.ended[0][0].startswith("I reached 32 in ")
    assert "task" not in [kind for kind, _ in control.sent]


def test_stops_at_once(table):
    control, game = table

    async def go():
        control.hear("play 2048")
        await until(lambda: game.pressed > 3)
        control.hear("stop")
        count = game.pressed
        await asyncio.sleep(0.3)
        assert game.pressed <= count + 1 and control.ended[-1][1] == "stopped"

    control.run(go())


def test_a_covered_board_goes_to_the_planner_and_back(table, monkeypatch):
    control, game = table
    monkeypatch.setattr(ctl.win32, "title", lambda h: "2048")
    monkeypatch.setattr(play2048, "READ_S", 0.2)
    monkeypatch.setattr(play2048, "HIDDEN_S", 0.2)
    game.shown = False

    async def go():
        control.hear("play 2048 for 3 moves")
        await until(lambda: "task" in [kind for kind, _ in control.sent])
        assert game.pressed == 0
        game.shown = True  # the planner closed a menu
        control._on_brain({"type": "observe", "task": control.task_id, "turn": 1})
        await until(lambda: control.ended)

    control.run(go())
    assert game.pressed == 3 and "cancel" in [kind for kind, _ in control.sent]


def test_the_planner_does_not_wait_while_it_plays(table, monkeypatch):
    """It gave up after a while, and its error stopped the game."""
    control, game = table
    monkeypatch.setattr(ctl.win32, "title", lambda h: "2048")
    monkeypatch.setattr(play2048, "READ_S", 0.2)
    monkeypatch.setattr(play2048, "HIDDEN_S", 0.2)
    game.shown = False
    kinds = lambda: [kind for kind, _ in control.sent]

    async def go():
        control.hear("play 2048")
        await until(lambda: "task" in kinds())
        control.sent.clear()
        game.shown = True
        control._on_brain({"type": "observe", "task": control.task_id, "turn": 1})
        await until(lambda: game.pressed > 3)
        assert kinds() == ["cancel"]
        game.shown = False  # covered again: a new plan, not an answer to the old one
        await until(lambda: "task" in kinds())
        assert "context" not in kinds() and not control.ended

    control.run(go())


def test_a_new_game_is_left_to_the_planner_first(table):
    control, game = table
    game.tiles = (9, 8, 7, 6) + (0,) * 12

    async def go():
        control.hear("start a new game of 2048 and play 2 moves")
        await until(lambda: "task" in [kind for kind, _ in control.sent])
        control._on_brain({"type": "observe", "task": control.task_id, "turn": 1})
        await until(lambda: "context" in [kind for kind, _ in control.sent])
        assert game.pressed == 0  # still the old game
        game.tiles = (1, 1) + (0,) * 14
        control._on_brain({"type": "observe", "task": control.task_id, "turn": 2})
        await until(lambda: control.ended)

    control.run(go())
    assert game.pressed == 2


def test_a_game_that_does_not_react(monkeypatch):
    monkeypatch.setattr(play2048, "REACT_S", 0.1)
    game = Game()
    game.frozen = True
    player = play2048.Player(game, game.press)
    player.start()
    with pytest.raises(play2048.Unplayable):
        for _ in range(5):
            player.step()
    assert game.pressed == play2048.MISSES
