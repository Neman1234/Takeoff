import base64
import json
import sys
import threading
import time

import pytest

if sys.platform != "win32":
    pytest.skip("Windows client", allow_module_level=True)

from websockets.sync.server import serve

from takeoff.client import tts, voice

SOUND = b"\x01\x00" * 2400  # 0.1 s


class Google:
    """A stand-in for the Live API."""

    def __init__(self):
        self.models, self.said, self.refuse, self.mute, self.pieces = [], [], (), "", 3
        self.pause = 0.0
        self.empty = ()  # these models finish without any sound
        self.hang_up = False  # close the idle session when the next line comes
        self.server = serve(self.talk, "127.0.0.1", 0)
        self.url = f"ws://127.0.0.1:{self.server.socket.getsockname()[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def talk(self, ws):
        setup = json.loads(ws.recv())["setup"]
        self.models.append(setup["model"])
        if setup["model"].endswith(self.refuse):
            return ws.close(1011, "quota")
        ws.send(b'{"setupComplete": {}}')
        for raw in ws:
            self.said.append(json.loads(raw)["clientContent"]["turns"][0]["parts"][0]["text"])
            if self.hang_up:
                self.hang_up = False
                return ws.close(1000)
            if self.empty and setup["model"].endswith(self.empty):
                ws.send(b'{"serverContent": {"turnComplete": true}}')
                continue
            if self.mute and setup["model"].endswith(self.mute):
                continue
            part = {"inlineData": {"data": base64.b64encode(SOUND).decode()}}
            for _ in range(self.pieces):
                ws.send(json.dumps({"serverContent": {"modelTurn": {"parts": [part]}}}).encode())
            ws.send(b'{"serverContent": {"generationComplete": true}}')
            time.sleep(self.pause)
            ws.send(b'{"serverContent": {"turnComplete": true}}')


@pytest.fixture
def google():
    one = Google()
    yield one
    one.server.shutdown()


class Out:
    """Stands in for the loudspeaker."""

    heard = b""

    def __init__(self, **_):
        Out.heard = b""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def write(self, data):
        time.sleep(0.002)
        Out.heard += data

    def stop(self):
        pass

    abort = stop


@pytest.fixture
def speaker(google, monkeypatch):
    import sounddevice as sd

    monkeypatch.setattr(sd, "RawOutputStream", Out)
    states, windows = [], []
    s = tts.Speaker(states.append, voice.LiveVoice("key", url=google.url))
    s._windows = windows.append
    s.states, s.windows = states, windows
    s.start()
    yield s
    s.close()
    s.join(3)


def until(check, limit=20.0):
    end = time.monotonic() + limit
    while not check():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


def test_it_plays_everything_and_keeps_the_connection(google, speaker):
    speaker.prepare()
    speaker.say("One.")
    until(lambda: speaker.states == [True, False])
    assert Out.heard == SOUND * 3
    speaker.say("What is <b> next?")
    until(lambda: speaker.states == [True, False] * 2)
    assert google.said == ["<read>One.</read>", "<read>What is  b  next?</read>"]
    assert len(google.models) == 1 and not speaker.windows


def test_a_cut_stops_at_once_and_drops_the_rest(google, speaker):
    google.pieces = 100
    speaker.say("A long story.")
    until(lambda: speaker.states == [True])
    speaker.cut()
    until(lambda: speaker.states == [True, False], 5.0)
    assert len(Out.heard) < len(SOUND) * 50
    google.pieces = 1
    speaker.say("Short.")
    until(lambda: speaker.states[-1] is False and len(google.said) == 2 and not speaker.speaking)
    assert Out.heard == SOUND  # nothing left over from the story


def test_a_closed_session_is_opened_again_with_the_same_voice(google):
    v = voice.LiveVoice("key", url=google.url)
    cut = threading.Event()
    assert b"".join(v.stream("One.", cut)) == SOUND * 3
    google.hang_up, google.empty = True, ("4-live",)
    assert b"".join(v.stream("Two.", cut)) == SOUND * 3
    assert [m.split("/")[1] for m in google.models] == [voice.MODELS[0]] * 2
    v.drop()


def test_no_sound_is_a_failure(google):
    v = voice.LiveVoice("key", url=google.url)
    google.empty = ("3.8-live",)
    assert b"".join(v.stream("One.", threading.Event())) == SOUND * 3  # from the second model
    v.drop()
    google.empty = ("live",)
    with pytest.raises(voice.VoiceError):
        b"".join(v.stream("Two.", threading.Event()))
    assert not v.ready  # so the Windows voice says it


def test_over_the_limit_uses_the_other_model_then_windows(google, speaker):
    google.refuse = ("3.8-live",)
    speaker.say("One.")
    until(lambda: speaker.states == [True, False])
    assert [m.split("/")[1] for m in google.models] == list(voice.MODELS)
    speaker.voice.drop()
    google.refuse = ("live",)
    speaker.say("Two.")
    until(lambda: speaker.windows == ["Two."])
    tried = len(google.models)
    speaker.say("Three.")  # not tried again for a while
    until(lambda: speaker.windows == ["Two.", "Three."])
    assert len(google.models) == tried


def test_silence_uses_windows(google, speaker, monkeypatch):
    monkeypatch.setattr(voice, "START_S", 0.2)
    google.mute = "3.8-live"
    speaker.say("One.")
    until(lambda: speaker.states == [True, False])
    assert Out.heard == SOUND * 3 and not speaker.windows  # the other model said it
    speaker.voice.drop()
    google.mute = "live"
    speaker.say("Hello.")
    until(lambda: speaker.windows == ["Hello."])


def test_a_long_sentence_ends_in_silence(google, speaker, monkeypatch):
    monkeypatch.setattr(voice, "START_S", 0.2)
    monkeypatch.setattr(voice, "STALL_S", 0.2)
    google.pause = 0.8  # the sound came at once; the turn ends when it was heard
    speaker.say("One.")
    speaker.say("Two.")
    until(lambda: speaker.states == [True, True, False])
    assert len(google.models) == 1 and not speaker.windows


def test_speakable():
    assert tts.speakable("**Now**: 59°F, wind 21 mph") == "Now: 59 degrees, wind 21 miles per hour"
    assert tts.speakable("Apple is at 345.67 USD.") == "Apple is at $345.67."
    assert tts.speakable("See [the issue](https://github.com/a/b) or https://www.github.com/a/b/1") == "See the issue or github.com"
    assert tts.speakable("snake_case stays, 2 * 3 too") == "snake_case stays, 2 * 3 too"
