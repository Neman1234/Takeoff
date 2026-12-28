"""The built-in chess game: its words, its rules and its page."""

import time

import pytest

from takeoff.client import chessgame as cg
from takeoff.client import chesstalk as talk
from takeoff.client.chessengine import Engine
from takeoff.client.chessrules import START, Position, number
from test_client import companion, control, fake_input, find, qt  # noqa: F401


def play(fen, text):
    pos = Position.from_fen(fen)
    wish = talk.spoken(text)
    return talk.matching(pos, wish) if wish else None


@pytest.mark.parametrize("text, move", [
    ("knight to f3", "g1f3"), ("Night to F three.", "g1f3"), ("e2 to e4", "e2e4"), ("E4", "e2e4"), ("e four", "e2e4"), ("e2e4", "e2e4"),
    ("pawn to d for", "d2d4"), ("move my pawn to e4 please", "e2e4"), ("see four", "c2c4"), ("e 2 to e 4", "e2e4"), ("horse c3", "b1c3")])
def test_spoken_moves(text, move):
    assert play(START, text) == [move]


def test_more_spoken_moves():
    both = "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1"
    assert play(both, "castle") == ["e1g1", "e1c1"] and play(both, "castle kingside") == ["e1g1"]
    assert play(both, "castle on the queen side") == ["e1c1"]
    assert play("8/P6k/8/8/8/8/8/K7 w - - 0 1", "a8") == ["a7a8q"]
    assert play("8/P6k/8/8/8/8/8/K7 w - - 0 1", "pawn to a8 knight") == ["a7a8n"]
    assert play("4k3/8/8/3p4/4P3/2N5/8/4K3 w - - 0 1", "knight takes d5") == ["c3d5"]
    assert play(START, "queen to h5") == []
    for text in ("what is the weather", "open YouTube", "write an email to Sam", "play music", "take a break", "a", "to"):
        assert talk.spoken(text) is None and not talk.command(text)
    assert [talk.command(t) for t in ("Take back.", "hint", "new game", "I resign", "flip the board")] == ["undo", "hint", "new", "resign", "flip"]


def test_notation():
    pos = Position.from_fen("4k3/8/8/3p4/4P3/2N3N1/8/R3K2R w KQ - 0 1")
    assert [talk.san(pos, m) for m in ("c3e2", "g3e2", "e4d5", "e1g1", "a1a8", "h1h8")] == ["Nce2", "Nge2", "exd5", "O-O", "Ra8+", "Rh8+"]


def test_draws():
    pos = Position.from_fen(START)
    assert cg.drawn(Position.from_fen("8/8/4k3/8/8/4K3/4N3/8 w - - 0 1"), []) and not cg.drawn(pos, [])
    assert cg.drawn(Position.from_fen("8/8/4k3/8/8/4K3/4R3/8 w - - 100 90"), [])
    assert cg.drawn(pos, [cg.key(pos)] * 3)


@pytest.fixture(scope="module")
def engine():
    return Engine()


@pytest.mark.parametrize("level", range(4))
def test_every_level_moves_and_takes_a_mate(engine, level, monkeypatch):
    monkeypatch.setattr(cg, "SECONDS", (0, 0, 0.1, 0.2))
    line = "a2a3 e7e5 b2b3 f8c5 h2h3 d8f6 h3h4".split()  # Qxf2 and Bxf2 are both mate
    pos = Position.from_fen(START)
    for move in line:
        pos = pos.play(move)
    after = pos.play(cg.choose(engine, line, pos, level))
    assert after.check() and not after.moves()
    assert cg.choose(engine, ["a2a3"], Position.from_fen(START).play("a2a3"), level) in Position.from_fen(START).play("a2a3").moves()


@pytest.fixture
def game(qt, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr("takeoff.config.HOME", tmp_path)
    monkeypatch.setattr(cg, "PAUSE_S", 0)
    answers = []
    monkeypatch.setattr(cg, "choose", lambda engine, moves, pos, level: answers.pop(0) if answers else pos.moves()[0])
    g = cg.ChessGame()
    g.answers = answers

    def wait():
        end = time.monotonic() + 15
        while g.busy and time.monotonic() < end:
            qt.processEvents()
            time.sleep(0.005)
        assert not g.busy

    g.wait = wait
    yield g
    g.close()


def test_a_whole_game_by_mouse_and_voice(game):
    game.answers += ["e7e5", "b8c6", "g8f6"]
    game.tap(12, False)
    assert set(game.view["targets"]) == {20, 28}
    game.tap(28, False)
    game.tap(8, False)  # not your turn: nothing happens
    assert game.moves == ["e2e4"] and game.view["status"] == "Takeoff is thinking"
    game.hear("d4")
    assert game.moves == ["e2e4"] and game.view["status"] == "Wait for Takeoff's move"
    game.wait()
    game.hear("queen to h5"); game.wait()
    game.hear("bishop to c4"); game.wait()
    game.hear("knight to h8")
    assert "can't" in game.view["status"]
    game.hear("queen takes f7")
    assert game.result == "Checkmate. You win!" and game.sans[-1] == "Qxf7#"
    game.undo()
    assert len(game.moves) == 5 or not game.result


def test_take_back_resign_and_a_late_answer(game):
    game.hear("e4"); game.wait()
    game.hear("d4"); game.wait()
    game.undo()
    assert len(game.moves) == 2 and game.mine
    game.hear("d4")
    game.undo()  # while Takeoff thinks: its answer must not land on the older board
    game.wait()
    time.sleep(0.05)
    assert len(game.moves) == 2 and game.mine
    game.resign()
    assert "resigned" in game.view["status"] and not game.mine
    game.undo()
    assert game.mine and len(game.moves) == 2


def test_playing_black_and_coming_back_later(game):
    game.hear("play chess as black on hard")
    game.wait()
    assert (game.level, game.white, len(game.moves)) == (2, False, 1) and game.view["flipped"] and game.mine
    again = cg.ChessGame()
    assert (again.moves, again.white, again.level) == (game.moves, False, 2)
    again.close()
    before = list(game.moves)
    game.hear("play chess")  # only opens the board; the game goes on
    assert game.moves == before


def test_promotion_asks_which_piece(game):
    game._reset()
    game.line = [Position.from_fen("8/P6k/8/8/8/8/8/K7 w - - 0 1")]
    game.tap(48, False)
    game.tap(56, False)
    assert game.view["promoting"] and not game.moves
    game.promote("n")
    assert game.moves == ["a7a8n"]
    game.wait()


def test_a_broken_save_starts_a_new_game(game, tmp_path):
    (tmp_path / "chess.json").write_text('{"level": 1, "white": true, "moves": ["e2e5"]}')
    again = cg.ChessGame()
    assert again.moves == []
    again.close()


def test_dragging_on_the_page(qt, companion, monkeypatch):  # noqa: F811
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtTest import QTest

    monkeypatch.setattr(cg, "choose", lambda engine, moves, pos, level: pos.moves()[0])
    companion.bridge.chess("play chess")
    QTest.qWait(300)
    assert companion.main.property("page") == "chess" and companion.bridge.chess_open
    board = find(companion.main, "chessBoard")

    def spot(square):
        cell, i = board.property("cell"), number(square)
        return board.mapToScene(QPointF(4 + (i % 8 + 0.5) * cell, 4 + (7 - i // 8 + 0.5) * cell)).toPoint()

    a, b = spot("e2"), spot("e4")
    QTest.mousePress(companion.main, Qt.LeftButton, Qt.NoModifier, a)
    for i in range(1, 6):
        QTest.mouseMove(companion.main, a + QPoint((b - a).x() * i // 5, (b - a).y() * i // 5))
        QTest.qWait(10)
    QTest.mouseRelease(companion.main, Qt.LeftButton, Qt.NoModifier, b)
    assert companion.chess.moves[0] == "e2e4"
    for _ in range(200):
        QTest.qWait(20)
        if len(companion.chess.moves) == 2:
            break
    for square in ("d2", "d4"):  # and by clicking
        QTest.mouseClick(companion.main, Qt.LeftButton, Qt.NoModifier, spot(square))
    assert companion.chess.moves[2] == "d2d4"
    companion.bridge.chess("knight to h8")  # impossible: shown, not said
    assert not any(fn == "_say" for fn, *_ in companion.posted)
    companion.main.setProperty("page", "home")
    assert not companion.bridge.chess_open


def test_chess_is_quiet_even_with_speak_replies_on(control):  # noqa: F811
    said = []
    control.speak, control.speaker.say = True, said.append
    control.ui.chess, control.ui.chess_open = lambda text: None, True
    for text in ("play chess", "knight to f3", "hint", "resign"):
        control.hear(text)
    control._finish("I had to stop playing chess: x", error=True, quiet=True)
    assert not said


def test_the_controller_sends_chess_to_the_app(control):  # noqa: F811
    heard = []
    control.ui.chess, control.ui.chess_open = heard.append, False
    control.ws = None  # it needs no AI
    for text in ("play chess", "Open chess.", "play chess with me as black", "beat me at chess"):
        control.hear(text)
        assert heard[-1] == text
    assert not control._about_chess("knight to f3")
    control.ui.chess_open = True
    control.hear("knight to f3")
    assert heard[-1] == "knight to f3" and control.job is None
    for text in ("open YouTube", "play chess on chess.com", "play chess against a bot", "play chess against my friend online", "how do I play chess"):
        assert not control._about_chess(text)
