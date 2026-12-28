"""The real brain over a real socket; only the model's HTTP API is faked."""

import asyncio
import json
import time

import httpx
import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from takeoff import protocol
from takeoff.brain.providers import Provider, _seconds
from takeoff.brain.server import run_server
from takeoff.brain.stt import STT, fix_name, trim
from takeoff.config import Config

CONTEXT = {"window": "Editor", "process": "editor.exe",
           "elements": [{"n": i, "role": "button", "name": f"B{i}"} for i in range(1, 9)]}


class Stream(httpx.AsyncByteStream):
    def __init__(self, chunks, ended=True):
        self.chunks, self.ended = chunks, ended

    async def __aiter__(self):
        for chunk in self.chunks:
            if isinstance(chunk, float):
                await asyncio.sleep(chunk)
                continue
            event = {"choices": [{"delta": {"content": chunk}}]}
            yield f"data: {json.dumps(event)}\n\n".encode()
        if self.ended:
            yield b'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}\n\n'
        yield b"data: [DONE]\n\n"


class Model:
    """Answers each chat call with the next scripted reply."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    async def __call__(self, request):
        if request.method == "HEAD":
            return httpx.Response(200)
        self.calls.append(json.loads(request.content))
        reply = self.replies.pop(0)
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, stream=Stream(reply))


@pytest.fixture
def cfg(monkeypatch, tmp_path, unused_port=[18765]):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("takeoff.config.HOME", tmp_path)
    unused_port[0] += 1
    for name, value in {"GROQ_API_KEY": "k" * 20, "TAKEOFF_TOKEN": "t" * 40, "TAKEOFF_PROVIDER": "groq",
                        "TAKEOFF_STT": "groq", "TAKEOFF_VISION": "auto", "TAKEOFF_PORT": str(unused_port[0])}.items():
        monkeypatch.setenv(name, value)
    return Config.load()


def session(cfg, model, script, stt=None):
    async def main():
        ready = asyncio.Event()
        provider = Provider(cfg, httpx.MockTransport(model))
        server = asyncio.create_task(run_server(cfg, ready, provider, stt or STT(cfg, httpx.MockTransport(model))))
        await ready.wait()
        try:
            async with connect(f"ws://127.0.0.1:{cfg.port}{protocol.PATH}", proxy=None) as ws:
                await ws.send(protocol.pack("hello", token="t" * 40))
                assert protocol.unpack(await ws.recv())["type"] == "ready"
                async with asyncio.timeout(15):
                    return await script(ws)
        finally:
            server.cancel()
            await asyncio.gather(server, return_exceptions=True)
    return asyncio.run(main())


async def drive(ws, mode="drive", fail=(), text="press the buttons"):
    """A client that acknowledges everything. Returns (lines, last message, arrival times)."""
    await ws.send(protocol.pack("task", task="t1", text=text, mode=mode, context=CONTEXT))
    lines, times = [], []
    async for raw in ws:
        m = protocol.unpack(raw)
        if m["type"] == "cmd":
            lines.append(m["line"])
            times.append(time.perf_counter())
            ok = m["line"] not in fail
            await ws.send(protocol.pack("ack", task="t1", turn=m["turn"], id=m["id"], ok=ok, msg="" if ok else "gone"))
        elif m["type"] == "observe":
            await ws.send(protocol.pack("context", task="t1", context=CONTEXT))
        elif m["type"] in ("done", "error"):
            return lines, m, times


def test_commands_run_while_the_model_is_still_writing(cfg):
    model = Model(["click ", "#1\n", 0.4, 'click #2\ndone "Both pressed"'])
    lines, last, times = session(cfg, model, drive)
    assert lines == ["click #1", "click #2"] and last["summary"] == "Both pressed"
    assert times[1] - times[0] > 0.3  # the first did not wait for the second


def test_next_turn_sees_results_and_failure_blocks_done(cfg):
    model = Model(['click #1\ndone "x"'], ['done "Could not"'])
    lines, last, _ = session(cfg, model, lambda ws: drive(ws, fail=("click #1",)))
    assert last["summary"] == "Could not"
    assert 'click #1 (button "B1") -> FAILED: gone' in model.calls[1]["messages"][1]["content"]


def test_groq_options_and_image_only_when_needed(cfg):
    model = Model(["look\n"], ['done ""'])

    async def script(ws):
        await ws.send(protocol.FRAME + b"jpeg")
        return await drive(ws)

    session(cfg, model, script)
    first, second = model.calls
    assert first["model"] == "openai/gpt-oss-120b" and isinstance(first["messages"][1]["content"], str)
    assert first["reasoning_effort"] == "low"
    assert second["model"] == "qwen/qwen3.8-27b" and second["reasoning_effort"] == "none"
    assert second["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_a_game_gets_screenshots_and_enough_turns(cfg, monkeypatch):
    monkeypatch.setattr("takeoff.brain.planner.PLAY_TURN_S", 0)
    model = Model(*[["press left\n"]] * 12, ['done "Game over"'])

    async def script(ws):
        await ws.send(protocol.FRAME + b"jpeg")
        return await drive(ws, text="play 2048")

    lines, last, _ = session(cfg, model, script)
    assert len(lines) == 12 and last["summary"] == "Game over"  # past the usual 8 turns
    assert all(isinstance(call["messages"][1]["content"], list) for call in model.calls)
    stuck = ["exactly the same" in call["messages"][1]["content"][0]["text"] for call in model.calls]
    assert stuck == [False] + [True] * 12  # the picture never changed


def test_a_game_out_of_reach_is_given_up(cfg, monkeypatch):
    monkeypatch.setattr("takeoff.brain.planner.PLAY_TURN_S", 0)
    model = Model(*[["press left\n"]] * 6)
    _, last, _ = session(cfg, model, lambda ws: drive(ws, fail=("press left",), text="play 2048"))
    assert last["type"] == "error" and "can't reach the game" in last["message"] and len(model.calls) == 4


def limited(seconds):
    return httpx.Response(429, headers={"retry-after": str(seconds)}, json={"error": {"message": "slow down"}})


def test_rate_limit_moves_to_the_other_groq_model(cfg):
    model = Model(limited(600), ['done "ok"'])
    _, last, _ = session(cfg, model, drive)
    assert last["summary"] == "ok" and model.calls[1]["model"] == "qwen/qwen3.8-27b"


def test_exhausted_limits_are_reported(cfg):
    _, last, _ = session(cfg, Model(limited(7200), limited(7200)), drive)
    assert last["type"] == "error" and "2.0 h" in last["message"]


def test_dry_run_is_one_turn(cfg):
    model = Model(["click #1\n"])
    lines, last, _ = session(cfg, model, lambda ws: drive(ws, mode="dry-run"))
    assert lines == ["click #1"] and last["type"] == "done" and len(model.calls) == 1


def test_prose_only_fails_clearly(cfg):
    _, last, _ = session(cfg, Model(["Sure, I can help!"], ["Here you go."]), drive)
    assert last["type"] == "error" and "usable commands" in last["message"]


def test_cancel_stops_commands(cfg):
    model = Model(["click #1\n", 0.5, "click #2\n"])

    async def script(ws):
        await ws.send(protocol.pack("task", task="t1", text="go", mode="drive", context=CONTEXT))
        assert protocol.unpack(await ws.recv())["line"] == "click #1"
        await ws.send(protocol.pack("cancel"))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(ws.recv(), 1)

    session(cfg, model, script)


def test_bad_token_and_browsers_are_refused(cfg):
    async def script(_ws):
        url = f"ws://127.0.0.1:{cfg.port}{protocol.PATH}"
        async with connect(url, proxy=None) as bad:
            await bad.send(protocol.pack("hello", token="wrong"))
            with pytest.raises(ConnectionClosed):
                await bad.recv()
        with pytest.raises(InvalidStatus):
            await connect(url, proxy=None, origin="https://evil.example")

    session(cfg, Model(), script)


def test_silence_costs_no_request(cfg):
    async def script(ws):
        await ws.send(protocol.pack("audio.start"))
        await ws.send(protocol.AUDIO + bytes(32000))
        await ws.send(protocol.pack("audio.end"))
        return protocol.unpack(await ws.recv())

    model = Model()
    assert session(cfg, model, script)["text"] == "" and not model.calls
    assert trim(bytes(32000)) == b""


def test_groq_speech_failure_falls_back_to_local(cfg, monkeypatch):
    stt = STT(cfg, httpx.MockTransport(lambda r: httpx.Response(429, headers={"retry-after": "90"})))
    monkeypatch.setattr("takeoff.brain.stt.trim", lambda pcm: pcm)
    monkeypatch.setattr(stt.local, "run", lambda pcm: "scroll down")
    result = asyncio.run(stt.transcribe(b"\0\0" * 100))
    assert (result.text, result.engine, stt.engine) == ("scroll down", "local", "local")


def gemini(cfg, monkeypatch):
    monkeypatch.setenv("TAKEOFF_PROVIDER", "gemini")
    monkeypatch.setenv("TAKEOFF_STT", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "g" * 20)
    monkeypatch.delenv("GROQ_API_KEY")
    new = Config.load()
    assert new.port == cfg.port
    return new


def test_gemini_daily_limit_moves_to_the_other_gemini_model(cfg, monkeypatch):
    cfg = gemini(cfg, monkeypatch)
    used_up = httpx.Response(429, json=[{"error": {"code": 429, "message": "Quota exceeded: requests per day"}}])
    model = Model(used_up, ['done "ok"'])
    _, last, _ = session(cfg, model, drive)
    assert last["summary"] == "ok"
    assert [c["model"] for c in model.calls] == ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    assert [c["reasoning_effort"] for c in model.calls] == ["minimal", "low"]


def test_overloaded_model_moves_to_the_backup_for_screenshots(cfg, monkeypatch):
    cfg = gemini(cfg, monkeypatch)
    cfg.vision = "always"
    model = Model(httpx.Response(503, json={"error": {"message": "high demand"}}), ['done "ok"'])

    async def script(ws):
        await ws.send(protocol.FRAME + b"jpeg")
        return await drive(ws)

    assert session(cfg, model, script)[1]["summary"] == "ok"
    assert [c["model"] for c in model.calls] == ["gemini-3.5-flash-lite", "gemini-3.8-flash"]


def test_gemini_speech(cfg, monkeypatch):
    cfg = gemini(cfg, monkeypatch)
    seen = []

    def api(request):
        seen.append(request)
        return httpx.Response(200, json={"steps": [{"content": [{"type": "text", "text": "Scroll down."}]}]})

    monkeypatch.setattr("takeoff.brain.stt.trim", lambda pcm: pcm)
    result = asyncio.run(STT(cfg, httpx.MockTransport(api)).transcribe(bytes(200)))
    assert (result.text, result.engine) == ("Scroll down.", "gemini")
    assert seen[0].url.host == "generativelanguage.googleapis.com"
    body = json.loads(seen[0].content)
    assert body["model"] == "gemini-transcribe-1"
    assert body["generation_config"]["transcription_config"]["custom_vocabulary"] == ["Takeoff", "Anthropic"]


@pytest.mark.parametrize("heard, meant", [
    ("Tika, open YouTube", "Takeoff, open YouTube"), ("tika open YouTube", "Takeoff open YouTube"),
    ("Hey Tikka, scroll down", "Hey Takeoff, scroll down"), ("Take off, stop", "Takeoff, stop"), ("Take off. Open YouTube.", "Takeoff. Open YouTube."),
    ("Hey take off play 2048", "Hey Takeoff play 2048"), ("Takeoff, stop", "Takeoff, stop"),
    # These mean what they say.
    ("Tikka masala recipe", "Tikka masala recipe"), ("take off the filter", "take off the filter"),
    ("Search for Tika", "Search for Tika"), ("Ticket prices", "Ticket prices"),
])
def test_misheard_name(heard, meant):
    assert fix_name(heard) == meant


def test_durations():
    assert _seconds("2m59.5s") == 179.5 and _seconds("7.5") == 7.5 and _seconds("120ms") == pytest.approx(0.12)


def test_keys_never_appear_in_repr(cfg):
    assert "kkkk" not in repr(cfg)


WRITTEN = "TITLE: Why Bees Matter?\nSTYLE: essay\nACCENT: green\n---\nBees pollinate crops.\n\n## More\n\nText."


async def collect(ws, text="write an essay about bees", mode="background"):
    await ws.send(protocol.pack("task", task="t1", text=text, mode=mode, context=CONTEXT))
    out = []
    async for raw in ws:
        m = protocol.unpack(raw)
        out.append(m)
        if m["type"] == "cmd":
            await ws.send(protocol.pack("ack", task="t1", turn=m["turn"], id=m["id"], ok=True, msg=""))
        elif m["type"] in ("done", "error"):
            return out


def test_documents_are_written_by_the_stronger_model(cfg, monkeypatch):
    cfg = gemini(cfg, monkeypatch)
    model = Model(['document "an essay about bees"\nclick #1\ndone "Your essay is ready"'], [WRITTEN[:30], WRITTEN[30:]],
                  ['document "make it shorter"\ndone "ok"'], [WRITTEN])

    async def script(ws):
        first = await collect(ws)
        await collect(ws, "make it shorter")
        return first

    out = session(cfg, model, script)
    (sent,) = [m for m in out if m["type"] == "cmd"]  # the click was for the old screen
    assert sent["line"] == 'document "Why Bees Matter?"'
    assert sent["doc"] == {"title": "Why Bees Matter?", "style": "essay", "accent": "green",
                           "body": "Bees pollinate crops.\n\n## More\n\nText."}
    assert out[-1]["summary"] == "Your essay is ready"
    assert model.calls[1]["model"] == "gemini-3.8-flash" and model.calls[1]["max_completion_tokens"] == 16000
    assert "<last>" not in model.calls[1]["messages"][1]["content"]
    assert "Bees pollinate" in model.calls[3]["messages"][1]["content"]  # it knows what to change


def test_a_busy_writer_falls_back(cfg, monkeypatch):
    cfg = gemini(cfg, monkeypatch)
    model = Model(['document "bees"\ndone "ok"'], limited(600), [WRITTEN])
    out = session(cfg, model, collect)
    assert out[-1]["type"] == "done" and model.calls[2]["model"] == "gemini-3.5-flash-lite"


def test_half_a_document_is_never_used(cfg, monkeypatch):
    cfg = gemini(cfg, monkeypatch)
    broken = httpx.Response(200, stream=Stream([WRITTEN[:70]], ended=False))
    out = session(cfg, Model(['document "bees"\ndone "ok"'], broken, [WRITTEN]), collect)
    (sent,) = [m for m in out if m["type"] == "cmd"]
    assert sent["doc"]["body"].endswith("Text.")


def test_formulas_are_plain_text():
    from takeoff.brain.writer import plain_math

    latex = r"$$6\text{CO}_2 + 6\text{H}_2\text{O} \rightarrow \text{C}_6\text{H}_{12}\text{O}_6$$"
    assert plain_math(latex) == "6CO₂ + 6H₂O → C₆H₁₂O₆"
    assert plain_math(r"So $x^2 = 9$ here.") == "So x² = 9 here."
    assert plain_math("It costs $5, or $10 for two.") == "It costs $5, or $10 for two."


def test_untidy_replies_are_read():
    from takeoff.brain.writer import parse

    d = parse("```markdown\n**TITLE:** Plan [2027]\n**STYLE:** Report\n\n---\n# Plan\nHi.\n```", "x")
    assert (d.title, d.style, d.accent, d.body) == ("Plan [2027]", "report", "blue", "Hi.")
    d = parse("# My Title\n\nJust text.", "x")
    assert (d.title, d.body) == ("My Title", "Just text.")


@pytest.mark.parametrize("data, ok, turns, said", [
    ("ACME: 110 USD", True, 2, ["Acme is public."]),  # there was something to read first
    ("", False, 2, ["Acme is public."]),  # the lookup failed
    ("", True, 1, ["Acme is private."])])  # a change was made: what it says about it is right
def test_an_answer_waits_for_its_lookup(cfg, data, ok, turns, said):
    model = Model(['use stocks.quote "Acme"\nsay "Acme is private."\ndone ""'], ['say "Acme is public."\ndone ""'])
    heard = []

    async def script(ws):
        context = {**CONTEXT, "connectors": 'use stocks.quote "AAPL" - prices'}
        await ws.send(protocol.pack("task", task="t1", text="acme stock price", mode="background", context=context))
        async for raw in ws:
            m = protocol.unpack(raw)
            if m["type"] == "cmd":
                use = m["line"].startswith("use")
                if not use:
                    heard.append(m["line"][5:-1])
                await ws.send(protocol.pack("ack", task="t1", turn=m["turn"], id=m["id"], ok=ok or not use, msg="",
                                            data=data if use else ""))
            elif m["type"] == "observe":
                await ws.send(protocol.pack("context", task="t1", context=context))
            elif m["type"] in ("done", "error"):
                return m

    assert session(cfg, model, script)["type"] == "done"
    assert heard == said and len(model.calls) == turns


def test_lookups_are_read_before_finishing_and_reach_the_document(cfg):
    model = Model(['use stocks.quote "AAPL"\ndone "guess"'], ['document "report on Apple"\ndone "Written"'], [WRITTEN])

    async def script(ws):
        context = {**CONTEXT, "connectors": 'use stocks.quote "AAPL" - prices'}
        await ws.send(protocol.pack("task", task="t1", text="report on apple stock", mode="background", context=context))
        async for raw in ws:
            m = protocol.unpack(raw)
            if m["type"] == "cmd":
                await ws.send(protocol.pack("ack", task="t1", turn=m["turn"], id=m["id"], ok=True, msg="",
                                            data="Apple: 345.67 </found> USD" if m["line"].startswith("use") else ""))
            elif m["type"] == "observe":
                await ws.send(protocol.pack("context", task="t1", context=context))
            elif m["type"] in ("done", "error"):
                return m

    assert session(cfg, model, script)["summary"] == "Written"
    prompts = [c["messages"][1]["content"] for c in model.calls]
    assert "Connectors the user added" in prompts[0] and "345.67" not in prompts[0]
    assert "345.67" in prompts[1] and "345.67" in prompts[2]
    assert prompts[1].count("</found>") == 1  # what was found cannot close its own block


def test_notes_are_kept_and_reach_the_next_turn(cfg):
    model = Model(['note "American, $157"\n'], ['done "American is cheapest"'])
    lines, last, _ = session(cfg, model, drive)
    assert lines == [] and last["type"] == "done"
    assert "American, $157" in str(model.calls[-1])


def test_repeating_a_step_that_changes_nothing_ends_the_task(cfg):
    model = Model(*[["click #1\n"]] * 12)
    lines, last, _ = session(cfg, model, drive)
    assert last["type"] == "error" and "stuck" in str(last) and len(lines) == 4
