"""Chess: the rules, the engine, and playing on a page that works like the bots page."""

import asyncio
import random

import pytest

from takeoff.client import controller as ctl
from takeoff.client import playchess as pc
from takeoff.client.chessengine import Engine
from takeoff.client.chessrules import START, Position, seen
from test_client import control, fake_input  # noqa: F401


def count(p, depth):
    return 1 if not depth else sum(count(p.play(m), depth - 1) for m in p.moves())


@pytest.mark.parametrize("fen, depth, want", [
    (START, 3, 8902),
    ("r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1", 2, 2039),
    ("8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1", 3, 2812),
    ("r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1", 2, 264),
    ("rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8", 2, 1486),
])
def test_rules_match_the_known_counts(fen, depth, want):
    p = Position.from_fen(fen)
    assert p.fen() == fen and count(p, depth) == want


@pytest.fixture(scope="module")
def engine():
    return Engine()


def test_engine_finds_mates_and_knows_its_openings(engine):
    engine.new_game()
    assert engine.best("6k1/5ppp/8/8/8/8/8/R3K3 w Q - 0 1", [], 1).move == "a1a8"
    assert engine.best("r2qkb1r/pp2nppp/3p4/2pNN1B1/2BnP3/3P4/PPP2PPP/R2bK2R w KQkq - 1 1", [], 1).move == "d5f6"
    for line in engine._book:  # every opening line is legal
        p = Position.from_fen(START)
        for move in line:
            assert move in p.moves()
            p = p.play(move)
    assert engine.book([]) in ("e2e4", "d2d4", "c2c4", "g1f3", "f2f4", "b2b3") and engine.book(["a2a4", "a7a5"]) == ""


class Table:
    """The bots page, as Game sees it. The bot answers with a random legal move."""

    def __init__(self, fen=START, ours=True):
        self.pos, self.ours, self.running, self._world, self.url = Position.from_fen(fen), ours, True, 1, pc.URL
        self.held, self.path, self.marks, self.pending = "", "www.chess.com/play/computer", [], ""
        self.luck = random.Random(4)

    def _move(self, move):
        self.pos, self.marks = self.pos.play(move), [pc.number(move[2:4])]

    async def _js(self, source, fresh=False):
        if source == pc.LOOK:
            if self.pos.white != self.ours and self.pos.moves():
                self._move(self.luck.choice(self.pos.moves()))
            return {"path": self.path, "board": self.pos.board, "flipped": not self.ours, "marks": self.marks, "over": "", "playing": True}
        if source.startswith(pc.SQUARE):
            return {"x": int(source[len(pc.SQUARE) + 1:].split(",")[0]), "y": 0, "free": True}
        if source.startswith(pc.PROMOTE):
            return {"x": -1, "y": source[-4]} if self.pending else None
        return None

    async def _click(self, x, y):
        if x == -1:
            self._move(self.pending + "q")
            self.pending = ""
            return
        square = "abcdefgh"[x % 8] + str(x // 8 + 1)
        if not self.held:
            self.held = square
            return
        move, self.held = self.held + square, ""
        if move in self.pos.moves():
            self._move(move)
        elif move + "q" in self.pos.moves():
            self.pending = move


def play(table, engine, monkeypatch, seconds=0.05):
    monkeypatch.setattr(pc, "THINK_S", seconds)

    async def ready():
        pass

    async def go():
        game = pc.Game(table, engine, ready, lambda s: None)
        await game.open(2, False)
        return await game.play(), game

    return asyncio.run(asyncio.wait_for(go(), 100))


@pytest.mark.parametrize("ours", [True, False])
def test_beats_a_bot_that_moves_at_random(engine, monkeypatch, ours):
    engine.new_game()
    result, game = play(Table(ours=ours), engine, monkeypatch)
    assert "I beat" in result and game.white is ours


def test_joins_a_game_and_promotes(engine, monkeypatch):
    engine.new_game()
    result, _ = play(Table("7k/P7/5K2/8/8/8/8/8 w - - 0 1"), engine, monkeypatch)
    assert "I beat" in result


def test_never_plays_away_from_the_bots_page(engine, monkeypatch):
    table = Table()
    table.path = "www.chess.com/game/live/123"
    with pytest.raises(pc.Unplayable):
        play(table, engine, monkeypatch)


def test_which_requests_are_a_game():
    for text in ("play chess", "play chess with me", "Play chess against the hardest bot", "beat the computer at chess", "win a game of chess"):
        assert pc.named(text) and not pc.refusal(text)
    for text in ("how do I play chess", "play a chess video", "who is the chess champion", "play 2048"):
        assert not pc.named(text)
    for text in ("play chess against my friend", "play a rated chess game", "play chess online against people"):
        assert pc.named(text) and pc.refusal(text)
    assert (pc.level("play chess"), pc.level("easy chess"), pc.level("play the hardest chess bot")) == (2, 0, 3)


def test_people_are_refused_before_anything_opens(control):  # noqa: F811
    said = []
    control._finish = lambda text, **k: said.append(text)
    control.job = ctl.Job("background", 77, ctl.Halt())
    control.loop.run_until_complete(control._task("play chess against real people online"))
    control.job = None
    assert "cheating" in said[0] and not control.web.running and not control.sent


def test_a_game_seen_in_the_middle():
    p = seen(Position.from_fen("r3k2r/8/8/8/8/8/8/4K2R w Kkq - 0 1").board, True)
    assert p.castling == "Kkq" and "e1g1" in p.moves()
