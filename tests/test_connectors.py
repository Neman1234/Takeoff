import asyncio
import json
import sys

import httpx
import pytest

if sys.platform != "win32":
    pytest.skip("Windows client", allow_module_level=True)

from takeoff.client import connectors as cn, meeting as mt
from takeoff.grammar import Rejected, parse_line

REPO = {"full_name": "me/app", "private": True, "stargazers_count": 3, "open_issues_count": 1, "language": "Python",
        "pushed_at": "2026-12-01T00:00:00Z", "description": "My app"}


def chart(price=110.0):
    day = 86400
    return {"chart": {"result": [{
        "meta": {"symbol": "ACME", "longName": "Acme Inc.", "instrumentType": "EQUITY", "fullExchangeName": "NasdaqGS", "currency": "USD", "regularMarketPrice": price,
                 "regularMarketTime": 3 * day + 100, "gmtoffset": 0, "regularMarketDayLow": 99, "regularMarketDayHigh": 111,
                 "fiftyTwoWeekLow": 50, "fiftyTwoWeekHigh": 120},
        "timestamp": [day, 2 * day, 3 * day], "indicators": {"quote": [{"close": [90.0, 100.0, price]}]}}]}}


class Web:
    def __init__(self):
        self.calls = []

    def __call__(self, r):
        self.calls.append(r)
        path = r.url.path
        if r.url.host == "api.github.com":
            if r.headers["authorization"] != "Bearer good":
                return httpx.Response(401, json={})
            if r.method == "POST":
                return httpx.Response(201, json={"number": 7, "html_url": "https://github.com/me/app/issues/7"})
            return {"/user": httpx.Response(200, json={"login": "me"}),
                    "/user/repos": httpx.Response(200, json=[REPO])}.get(path, httpx.Response(404, json={}))
        if path.endswith("/search"):
            return httpx.Response(200, json={"quotes": [{"symbol": "ACM.L", "quoteType": "EQUITY"},
                                                       {"symbol": "ACME", "quoteType": "EQUITY"}]})
        if "/chart/" in path:
            data = chart()
            data["chart"]["result"][0]["meta"]["symbol"] = path.rpartition("/")[2]
            return httpx.Response(200, json=data) if path.endswith(("ACME", "AAPL")) else httpx.Response(404, json={})
        return httpx.Response(500)


@pytest.fixture
def hub(tmp_path):
    web = Web()
    one = cn.Connectors(tmp_path / "connectors.json", httpx.MockTransport(web))
    one.web = web
    return one


def run(coro):
    return asyncio.run(coro)


def test_use_lines():
    c = parse_line('use github.create_issue "me/app" "A \\"title\\"" "Line\\nTwo"')
    assert (c.text, c.args, c.acts) == ("github.create_issue", ("me/app", 'A "title"', "Line\nTwo"), False)
    assert c.public() == 'use github.create_issue "me/app"'
    assert parse_line("use stocks.market").args == ()
    assert parse_line('stocks.quote "AAPL"') == parse_line('use stocks.quote "AAPL"')
    with pytest.raises(Rejected):
        parse_line("Let me check stocks.quote now")
    with pytest.raises(Rejected):
        parse_line("use stocks")


def test_nothing_is_available_until_it_is_added(hub):
    assert hub.guide() == "" and not any(c["on"] for c in hub.cards())
    with pytest.raises(cn.ConnectorError, match="not connected"):
        run(hub.run(parse_line('use stocks.quote "AAPL"')))
    assert not hub.web.calls


def test_a_token_is_kept_encrypted(hub, tmp_path):
    async def go():
        with pytest.raises(cn.ConnectorError):
            await hub.connect("github", "bad")
        assert not hub.cards()[0]["on"]
        await hub.connect("github", "good")
    run(go())
    assert hub.cards()[0]["account"] == "me" and "use github.repos" in hub.guide()
    saved = (tmp_path / "connectors.json").read_text()
    assert "good" not in saved
    again = cn.Connectors(tmp_path / "connectors.json", httpx.MockTransport(hub.web))
    assert "me/app (private" in run(again.run(parse_line("use github.repos")))
    again.disconnect("github")
    assert json.loads((tmp_path / "connectors.json").read_text()) == {} and again.all["github"]._token == ""


def test_github_without_an_account_asks_for_a_token(hub, monkeypatch):
    async def none(self):
        return ""

    monkeypatch.setattr(cn.GitHub, "_gh_token", none)
    with pytest.raises(cn.NeedsToken):
        run(hub.connect("github"))


def test_only_posting_asks_and_names_are_checked(hub):
    hub.saved["github"] = {}
    hub.all["github"].account = "me"
    assert hub.question(parse_line("use github.repos")) == ""
    asked = hub.question(parse_line('use github.create_issue "app" "Bug" "It broke"'))
    assert asked == "open this GitHub issue in me/app: “Bug” It broke"
    assert hub.all["github"]._repo("app") == "me/app" == hub.all["github"]._repo("https://github.com/me/app/")
    for bad in ("a/b/c", "../x", "a/b?x=1", "a b"):
        with pytest.raises(cn.ConnectorError):
            hub.all["github"]._repo(bad)


def test_quotes(hub):
    hub.saved["stocks"] = {}

    async def go():
        return (await hub.run(parse_line('use stocks.quote "acme, ZZZZ"')),
                await hub.run(parse_line('use stocks.history "ACME" "5d"')))
    quote, history = run(go())
    first, second = quote.splitlines()
    assert "Acme Inc. (ACME): publicly traded on NasdaqGS, 110.00 USD, +10.00 (+10.00%) on the day" in first  # against the day before, and the US listing
    assert "no such stock" in second
    assert "from 90.00 to 110.00 (+22.2%)" in history
    assert hub.web.calls[-1].url.params["interval"] == "1d"


def test_portfolio(hub, tmp_path):
    async def go():
        with pytest.raises(cn.NeedsToken):
            await hub.connect("portfolio")
        await hub.connect("portfolio", "10 shares of Acme at $80, AAPL 1,000.5")
        shown = await hub.run(parse_line("use portfolio.show"))
        with pytest.raises(cn.ConnectorError, match="can't read"):
            await hub.connect("portfolio", "10 Acme, lots of Apple")
        return shown
    shown = run(go()).splitlines()
    # 1010.5 shares, 100 before and 110 now; only Acme has a price paid.
    assert shown[0].startswith("Total: $111,155.00, +$10,105.00 (+10.00%)")
    assert "+$300.00 (+37.5%) on the 1 with a known price paid" in shown[0]


def test_portfolio_is_kept_and_a_slip_does_not_lose_it(hub, tmp_path):
    async def go():
        await hub.connect("portfolio", "10 Acme at 80")
        with pytest.raises(cn.ConnectorError):
            await hub.connect("portfolio", "ten Acme")
    run(go())
    card = next(c for c in hub.cards() if c["id"] == "portfolio")
    assert card["on"] and card["account"] == "10 ACME" and card["entry"] == "ten Acme"  # to correct it
    file = tmp_path / "connectors.json"
    assert "ACME" not in file.read_text()
    again = cn.Connectors(file, httpx.MockTransport(hub.web))
    ask = lambda line: run_fresh(again, line)
    assert "15 shares" in ask('use portfolio.bought "Acme" "5" "110"')
    assert again.all["portfolio"].held[0].paid == 90
    with pytest.raises(cn.ConnectorError, match="only 15"):
        ask('use portfolio.sold "Acme" "20"')
    for bad in ("-5", "0", "nan", "x"):
        with pytest.raises(cn.ConnectorError):
            ask(f'use portfolio.set "Acme" "{bad}"')
    assert "11 shares" in ask('use portfolio.sold "Acme Inc." "4"')
    assert cn.Connectors(file).cards()[2]["account"] == "11 ACME"
    ask('use portfolio.remove "ACME"')
    assert ask("use portfolio.show") == "The portfolio list is empty."


@pytest.mark.parametrize("typed", ["10 Apple 5 Nvidia", "10 Apple at 150,500 Nvidia", "Apple", "0 Apple", "-3 Apple"])
def test_portfolio_does_not_guess(hub, typed):
    with pytest.raises(cn.ConnectorError):
        run(hub.connect("portfolio", typed))


@pytest.mark.parametrize("typed, shares, name, paid", [
    ("10 Apple at 150", "10", "Apple", "150"), ("2.5 shares of Berkshire Hathaway @ $400.10 each", "2.5", "Berkshire Hathaway", "400.10"),
    ("1,000 3M", "1,000", "3M", None), ("AAPL 10 at 150", "10", "AAPL", "150"), ("VOO: 3 shares", "3", "VOO", None)])
def test_ways_to_type_a_holding(typed, shares, name, paid):
    m = next(m for pattern in cn._HOLDING if (m := pattern.fullmatch(typed)))
    assert m["name"] == name and {shares, paid} <= set(m.groups())


def test_weather_never_guesses_where_the_user_lives(tmp_path):
    asked = []

    def web(r):
        if r.url.host.startswith("geocoding"):
            asked.append(r.url.params["name"])
            return httpx.Response(200, json={"results": [{"name": r.url.params["name"], "admin1": "Kansas", "country": "United States",
                                                          "country_code": "US", "latitude": 1, "longitude": 1}]})
        return httpx.Response(200, json={
            "current": {"temperature_2m": 60, "apparent_temperature": 59, "weather_code": 0, "wind_speed_10m": 3, "relative_humidity_2m": 40},
            "daily": {"time": ["2026-12-24"], "weather_code": [0], "temperature_2m_max": [65], "temperature_2m_min": [40],
                      "precipitation_probability_max": [0]}})

    file = tmp_path / "connectors.json"
    file.write_text('{"weather": {}}')  # connected before there was a town
    hub = cn.Connectors(file, httpx.MockTransport(web))
    assert "Boston" not in hub.guide()

    async def go():
        with pytest.raises(cn.ConnectorError, match="which town"):
            await hub.run(parse_line("use weather.forecast"))
        await hub.run(parse_line('use weather.set_home "Salina, Kansas"'))
        assert "Salina, Kansas" in await hub.run(parse_line("use weather.forecast"))
        await hub.run(parse_line('use weather.forecast "Paris"'))
    run(go())
    assert asked == ["Salina", "Salina", "Paris"]
    assert cn.Connectors(file).cards()[3]["account"] == "Salina, Kansas"


def run_fresh(hub, line):
    hub._http = hub.all["portfolio"]._few = None  # each run has its own event loop
    return run(hub.run(parse_line(line)))


def test_portfolio_changes_ask_first(hub):
    hub.saved["portfolio"] = {}
    assert hub.question(parse_line("use portfolio.show")) == ""
    assert hub.question(parse_line('use portfolio.bought "Apple" "5" "180"')) == "add 5 shares of Apple at $180 each to your portfolio list"
    assert hub.question(parse_line('use portfolio.set "Apple" "5"')) == "write in your portfolio list that you own 5 shares of Apple"
    assert hub.question(parse_line('use portfolio.remove "Apple"')) == "take Apple off your portfolio list"


def test_wrong_use_is_explained(hub):
    hub.saved["stocks"] = {}
    for line in ("use stocks.quote", "use stocks.buy", 'use stocks.market "a" "b"', 'use bank.pay "x"'):
        with pytest.raises(cn.ConnectorError):
            run(hub.run(parse_line(line)))


# --- Teams calls ---

LINK = "https://teams.microsoft.com/l/meetup-join/19%3ameeting_x%40thread.v2/0?context=%7b%7d"


def test_only_teams_links():
    assert mt.find_link(f"Join here: <{LINK}>\nMeeting ID: 1") == LINK
    assert mt.find_link("https://teams.live.com/meet/931?p=Ab.") == "https://teams.live.com/meet/931?p=Ab"
    for bad in ("https://teams.microsoft.com.evil.com/meet/1", "http://teams.live.com/meet/1", "https://evil.com/meet/1", "", None):
        assert mt.find_link(bad) == ""


def test_a_pause_after_the_name(monkeypatch, tmp_path):
    async def go():
        call, got = a_call(monkeypatch, tmp_path, "in"), []

        async def answer(question):
            got.append(question)
        call._answer = answer
        for said in (b"What a day", b"Hey Takeoff.", b"What is 5 plus 5?", b"Nice weather today", b"Hey Takeoff, who sends it?", b"Sam does"):
            call.heard.put_nowait(said)
        call.heard.put_nowait(None)
        await call._listen()
        return got
    assert run(go()) == ["What is 5 plus 5?", "who sends it?"]


def test_it_catches_up_when_it_is_behind(monkeypatch, tmp_path):
    async def go():
        call = a_call(monkeypatch, tmp_path, "in")
        monkeypatch.setattr(mt, "LONGEST", mt.RATE + 50)
        call.ears.run = None
        sizes = []
        call.ears = type("E", (), {"run": lambda s, pcm: sizes.append(pcm.replace(b"\0", b"")) or "Hello there"})()
        for said in (b"a" * 20, b"b" * 20, b"c" * 20, b"d" * 20):
            call.heard.put_nowait(said)
        call.heard.put_nowait(None)
        await asyncio.wait_for(call._listen(), 5)
        return sizes
    assert run(go()) == [b"a" * 20 + b"b" * 20, b"c" * 20 + b"d" * 20]


def test_quiet_voices_are_made_louder():
    import numpy as np
    for level in (0, 300, 6000, 32767):
        out = np.frombuffer(mt.clear(np.array([level, -level] * 800, np.int16).tobytes()), np.int16)
        assert len(out) == mt.RATE + 1600 and not out[:mt.RATE].any()
        assert abs(int(out.max()) - min(29_000, level * 20)) < 5


def test_teams_accepts_the_name():
    import re
    assert re.fullmatch(r"[A-Za-z0-9 \-'._@]+", mt.NAME) and "AI" in mt.NAME


def test_it_answers_only_when_called():
    assert mt.asked("Hey Takeoff, when do we launch?") == "when do we launch?"
    assert mt.asked("A takeoff, who sends it?") == "who sends it?"
    assert mt.asked("Take off, what did Sam say?") == "what did Sam say?"  # as it is often heard
    assert mt.asked("Fine. Sam is late. Hey Takeoff, who is late? Tell us.") == "who is late? Tell us."
    assert mt.asked("We take off at nine.") is None and mt.asked("I like Takeoff") is None


def test_joining_asks_first_and_needs_a_link(hub, monkeypatch):
    started = []
    teams = hub.all["teams"]
    call = type("Call", (), {"state": "in", "recap": "", "text": lambda s: "[10:00] Hi", "leave": lambda s: started.append("left")})()
    teams.start = lambda url: started.append(url) or call
    hub.saved["teams"] = {}
    assert "everyone in the call has agreed" in hub.question(parse_line("use teams.join"))
    monkeypatch.setattr(cn.clipboard, "text", lambda: "groceries")
    with pytest.raises(cn.ConnectorError, match="copy the meeting link"):
        run(hub.run(parse_line("use teams.join")))
    monkeypatch.setattr(cn.clipboard, "text", lambda: f"Join: {LINK}")
    run(hub.run(parse_line("use teams.join")))
    assert started == [LINK] and next(c for c in hub.cards() if c["id"] == "teams")["live"]
    assert run(hub.run(parse_line("use teams.notes"))) == "[10:00] Hi"
    with pytest.raises(cn.ConnectorError, match="already"):
        run(hub.run(parse_line("use teams.join")))
    hub.disconnect("teams")
    assert started[-1] == "left"


class FakeBrowser:
    """The page of a call: the lobby, then in, and over once it is told so."""

    def __init__(self, *states):
        self.states, self.scripts, self.typed, self.closed = list(states), [], "", False

    async def open(self, url):
        pass

    async def do(self, method, **k):
        self.typed += k["text"]

    async def js(self, source):
        self.scripts.append(source)
        if "hangup" in source:
            return self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return 0.0 if "takeoffSay" in source else True

    async def close(self):
        self.closed = True


def a_call(monkeypatch, tmp_path, *states):
    cfg = type("C", (), {"local_whisper": "base.en", "language": "en", "provider": "gemini", "api_key": "k", "text_model": "m"})()
    monkeypatch.setattr(mt, "FOLDER", tmp_path / "calls")
    monkeypatch.setattr(mt, "LONGEST", 0)  # one piece at a time
    monkeypatch.setattr(mt, "clear", lambda pcm: pcm)  # these tests send words instead of sound
    notes = []
    call = mt.Call(cfg, LINK, "", lambda: notes.append(call.state))
    call.browser, call.told = FakeBrowser(*states), notes
    call.ears = type("E", (), {"load": lambda s: None, "run": lambda s, pcm: pcm.decode()})()
    call.voice = type("V", (), {"ready": True, "stream": lambda s, text, cut: [b"\0\0" * 10], "drop": lambda s: None})()

    async def ask(system, user, model, length):
        return "Bob brings cake." if system == mt.RECAP else "At nine."

    call._ask = ask
    return call


def test_a_call_from_lobby_to_recap(monkeypatch, tmp_path):
    async def go():
        call = a_call(monkeypatch, tmp_path, "name", "asked", "lobby", "in")
        job = asyncio.create_task(call.run())
        while call.state != "in":
            await asyncio.sleep(0.05)
        while not call.lines:
            await asyncio.sleep(0.05)
        await call.speak("Sam is late.")
        for said in (b"Bob brings cake", b"Hey Takeoff, when do we start?", b"at nine at nine"):
            call.heard.put_nowait(said)
        while len(call.lines) < 5:
            await asyncio.sleep(0.05)
        await asyncio.sleep(1.2)
        call.leave()
        await asyncio.wait_for(job, 5)
        return call
    call = run(go())
    assert call.browser.typed == mt.NAME and call.browser.closed
    assert call.told[:3] == ["joining", "lobby", "in"] and call.told[-1] == "done"
    assert [t for _, t in call.lines] == [
        f"Takeoff said: {mt.HELLO}", "Takeoff said: Sam is late.", "Bob brings cake", "Hey Takeoff, when do we start?", "Takeoff said: At nine."]  # not its echo
    mic = [s for s in call.browser.scripts if "unmute" in s]
    assert "=== true" in mic[0] and "=== false" in mic[-1]  # muted again
    saved = call.file.read_text("utf-8")
    assert "Bob brings cake." in saved and "when do we start" in saved


def test_speaking_in_a_call(hub, monkeypatch, tmp_path):
    hub.saved["teams"] = {}
    with pytest.raises(cn.ConnectorError, match="not in a call"):
        run(hub.run(parse_line('use teams.say "Hi"')))

    async def go():
        call = hub.all["teams"].call = a_call(monkeypatch, tmp_path, "in")
        call.state = "in"
        call.voice.stream = lambda text, cut: (_ for _ in ()).throw(mt.VoiceError("gone"))
        plain = []
        monkeypatch.setattr(mt, "plain_voice", lambda text: plain.append(text) or b"\0\0" * 10)
        await hub.run(parse_line('use teams.say "Hi all"'))
        assert plain == ["Hi all"]  # the other voice
        await hub.run(parse_line('use teams.say "I\'ll be late"'))
        await hub.run(parse_line('use teams.say "I\'m Takeoff, an AI"'))
        assert plain[1:] == ["A message from the person I'm here for: I'll be late", "I'm Takeoff, an AI"]
        js = call.browser.js

        async def no_button(source):
            return False if "unmute" in source else await js(source)
        call.browser.js = no_button
        with pytest.raises(cn.ConnectorError, match="can't unmute"):
            await hub.run(parse_line('use teams.say "Again"'))
        assert len(call.lines) == 3
    run(go())


def test_a_page_that_stands_still_is_not_the_end(monkeypatch, tmp_path):
    async def go():
        call = a_call(monkeypatch, tmp_path, "asked", "in")
        js, slow = call.browser.js, [1, 1]

        async def stuck(source):
            if "hangup" in source and slow:
                slow.pop()
                raise mt.Slow("busy")
            return await js(source)
        call.browser.js = stuck
        job = asyncio.create_task(call.run())
        while call.state != "in":
            await asyncio.sleep(0.05)
        slow.append(1)
        await asyncio.sleep(2.2)
        assert call.state == "in"
        call.leave()
        await asyncio.wait_for(job, 5)
    run(go())


@pytest.mark.parametrize("state, why", [("captcha", "robot"), ("signin", "signed in"), ("over", "nobody let me in"), ("name refused", "my name"), ("not found", "Copy the link again")])
def test_a_call_it_cannot_join(monkeypatch, tmp_path, state, why):
    call = a_call(monkeypatch, tmp_path, state)
    run(call.run())
    assert why in call.note and call.error and call.browser.closed and not (tmp_path / "calls").exists()
