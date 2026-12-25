import asyncio
import json
import sys

import httpx
import pytest

if sys.platform != "win32":
    pytest.skip("Windows client", allow_module_level=True)

from takeoff.client import connectors as cn
from takeoff.grammar import Rejected, parse_line

REPO = {"full_name": "me/app", "private": True, "stargazers_count": 3, "open_issues_count": 1, "language": "Python",
        "pushed_at": "2026-12-01T00:00:00Z", "description": "My app"}


def chart(price=110.0):
    day = 86400
    return {"chart": {"result": [{
        "meta": {"symbol": "ACME", "longName": "Acme Inc.", "currency": "USD", "regularMarketPrice": price,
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
            return httpx.Response(200, json=chart()) if path.endswith(("ACME", "AAPL")) else httpx.Response(404, json={})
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
    assert "Acme Inc. (ACME): 110.00 USD, +10.00 (+10.00%) on the day" in first  # against the day before, and the US listing
    assert "no such stock" in second
    assert "from 90.00 to 110.00 (+22.2%)" in history
    assert hub.web.calls[-1].url.params["interval"] == "1d"


def test_wrong_use_is_explained(hub):
    hub.saved["stocks"] = {}
    for line in ("use stocks.quote", "use stocks.buy", 'use stocks.market "a" "b"', 'use bank.pay "x"'):
        with pytest.raises(cn.ConnectorError):
            run(hub.run(parse_line(line)))
