"""Connectors: outside services Takeoff can look things up in, directly instead
of through the screen. Each is off until the user adds it.

An action that changes something is marked `writes`; the controller always asks
the user before it runs one.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import json
import logging
import re
import subprocess
import time
from ctypes import wintypes as w
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import quote

import httpx

from .. import config
from ..grammar import Command

log = logging.getLogger("takeoff.connectors")
MAX_RESULT = 5000
AGENT = "Takeoff/0.1 (desktop assistant)"


class ConnectorError(RuntimeError):
    pass


class NeedsToken(ConnectorError):
    """There is no account to use on this PC; the user has to paste a token."""


@dataclass(frozen=True)
class Action:
    usage: str  # what the planner reads: the arguments and what it does
    run: Callable[..., Awaitable[str]]
    least: int = 0  # arguments it cannot do without
    writes: str = ""  # what the user is asked to allow; '' when it only reads


def _clip(text, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _date(iso: str) -> str:
    return (iso or "")[:10]


class Connector:
    id = name = note = icon = consent = ""
    hint = ""  # for the planner, about all its actions

    def __init__(self, get: Callable[..., Awaitable[httpx.Response]]):
        self.get = get
        self.account = ""

    def actions(self) -> dict[str, Action]:
        raise NotImplementedError

    async def connect(self, secret: str) -> dict:
        """Check that it works. Returns what to remember."""
        return {}

    def restore(self, saved: dict) -> None:
        pass

    def forget(self) -> None:
        self.account = ""


# --- GitHub ------------------------------------------------------------------

class GitHub(Connector):
    id, name, icon = "github", "GitHub", "\uE943"
    note = "Your repositories, issues, pull requests and notifications."
    consent = ("Takeoff will be able to read your GitHub, including private repositories. What it looks up is sent to "
               "the AI model that runs Takeoff. With a free Gemini key, Google may use that to improve its products. "
               "Takeoff always asks you before it posts anything.")
    hint = 'For a repository of the user\'s own, write only its name, such as "app", without an owner.'
    API = "https://api.github.com"

    def __init__(self, get):
        super().__init__(get)
        self._token = ""
        self._via = ""

    def actions(self):
        return {
            "repos": Action("- the user's repositories, latest first", self.repos),
            "repo": Action('"owner/name" - about one repository, with its readme', self.repo, 1),
            "issues": Action('"owner/name" - open issues', self.issues, 1),
            "pulls": Action('"owner/name" - open pull requests', self.pulls, 1),
            "issue": Action('"owner/name" "number" - one issue or pull request with its comments', self.issue, 2),
            "commits": Action('"owner/name" - latest commits', self.commits, 1),
            "file": Action('"owner/name" "path" - read a file, or list a folder', self.file, 2),
            "notifications": Action("- unread notifications", self.notifications),
            "search": Action('"words" - find public repositories', self.search, 1),
            "create_issue": Action('"owner/name" "title" "text" - open an issue', self.create_issue, 2,
                                   "open this GitHub issue in {0}: “{1}” {2}"),
            "comment": Action('"owner/name" "number" "text" - comment on an issue or pull request', self.comment, 3,
                              "comment on #{1} in {0}: “{2}”"),
        }

    async def _gh_token(self) -> str:
        """From GitHub's own command line tool, if the user signed in with it."""
        def ask() -> str:
            try:
                done = subprocess.run(["gh", "auth", "token", "--hostname", "github.com"], capture_output=True, text=True,
                                      timeout=10, creationflags=0x08000000)
            except (OSError, subprocess.SubprocessError):
                return ""
            return done.stdout.strip() if done.returncode == 0 else ""
        return await asyncio.to_thread(ask)

    async def connect(self, secret: str) -> dict:
        self._via = "token" if secret else "gh"
        self._token = secret or await self._gh_token()
        if not self._token:
            raise NeedsToken("no GitHub account is signed in on this PC")
        self.account = (await self._api("/user"))["login"]
        return {"via": self._via, "account": self.account, "secret": secret}

    def restore(self, saved: dict) -> None:
        self._via, self.account, self._token = saved.get("via", ""), saved.get("account", ""), saved.get("secret", "")

    def forget(self) -> None:
        super().forget()
        self._token = self._via = ""

    async def _api(self, path: str, post: dict | None = None, **params):
        if not self._token and self._via == "gh":
            self._token = await self._gh_token()
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/vnd.github+json"}
        r = await self.get(self.API + path, headers=headers, params=params or None, post=post)
        if r.status_code == 401:
            if self._via == "gh":
                self._token = ""  # read it again next time; it may have been renewed
            raise ConnectorError("GitHub refused the sign-in. Disconnect GitHub in Connectors, then connect it again")
        if r.status_code in (403, 429):
            raise ConnectorError("GitHub does not allow that with this sign-in, or its hourly limit is reached")
        if r.status_code in (404, 410):
            raise ConnectorError("GitHub has nothing by that name, or you cannot see it")
        if r.status_code >= 400:
            raise ConnectorError(f"GitHub answered with error {r.status_code}")
        return r.json()

    def _repo(self, name: str) -> str:
        name = re.sub(r"^https?://github\.com/", "", name.strip()).removesuffix(".git").strip("/")
        name = name if "/" in name else f"{self.account}/{name}"
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", name) or ".." in name:
            raise ConnectorError(f"{_clip(name, 60)!r} is not a repository name")
        return name

    @staticmethod
    def _number(text: str) -> str:
        text = text.strip().lstrip("#")
        if not text.isdecimal():
            raise ConnectorError("that is not an issue number")
        return text

    @staticmethod
    def _repo_line(r: dict) -> str:
        return (f"{r['full_name']} ({'private' if r['private'] else 'public'}, {r['stargazers_count']} stars, "
                f"{r['open_issues_count']} open issues, {r.get('language') or 'no language'}, "
                f"updated {_date(r.get('pushed_at'))}): {_clip(r.get('description') or 'no description', 120)}")

    async def repos(self) -> str:
        found = await self._api("/user/repos", sort="pushed", per_page=30)
        return "\n".join(map(self._repo_line, found)) or "no repositories"

    async def repo(self, name: str) -> str:
        name = self._repo(name)
        about = await self._api(f"/repos/{name}")
        try:
            readme = base64.b64decode((await self._api(f"/repos/{name}/readme"))["content"]).decode("utf-8", "replace")
        except ConnectorError:
            readme = "(none)"
        return f"{self._repo_line(about)}\nReadme:\n{readme[:3000]}"

    @staticmethod
    def _issue_line(i: dict) -> str:
        labels = ", ".join(label["name"] for label in i.get("labels", []))
        return (f"#{i['number']} {_clip(i['title'], 120)} (by {i['user']['login']}, {_date(i['created_at'])}"
                + (f", {labels}" if labels else "") + ")")

    async def issues(self, name: str) -> str:
        found = await self._api(f"/repos/{self._repo(name)}/issues", state="open", per_page=40)
        return "\n".join(self._issue_line(i) for i in found if "pull_request" not in i) or "no open issues"

    async def pulls(self, name: str) -> str:
        found = await self._api(f"/repos/{self._repo(name)}/pulls", state="open", per_page=30)
        return "\n".join(map(self._issue_line, found)) or "no open pull requests"

    async def issue(self, name: str, number: str) -> str:
        path = f"/repos/{self._repo(name)}/issues/{self._number(number)}"
        i, comments = await asyncio.gather(self._api(path), self._api(path + "/comments", per_page=15))
        lines = [f"{self._issue_line(i)}, {i['state']}", (i.get("body") or "")[:2000]]
        return "\n".join(lines + [f"{c['user']['login']}: {_clip(c['body'], 500)}" for c in comments])

    async def commits(self, name: str) -> str:
        found = await self._api(f"/repos/{self._repo(name)}/commits", per_page=20)
        return "\n".join(f"{c['sha'][:7]} {_date(c['commit']['author']['date'])} {c['commit']['author']['name']}: "
                         f"{_clip(c['commit']['message'].splitlines()[0] if c['commit']['message'] else '', 120)}"
                         for c in found) or "no commits"

    async def file(self, name: str, path: str) -> str:
        path = path.strip().strip("/")
        if ".." in path.split("/"):
            raise ConnectorError("that is not a file path")
        found = await self._api(f"/repos/{self._repo(name)}/contents/{quote(path)}")
        if isinstance(found, list):
            return "\n".join(f"{f['type']} {f['path']}" for f in found[:100])
        if found.get("encoding") != "base64":
            raise ConnectorError("that file is too large to read")
        return base64.b64decode(found["content"]).decode("utf-8", "replace")

    async def notifications(self) -> str:
        found = await self._api("/notifications", per_page=30)
        return "\n".join(f"{n['repository']['full_name']}: {n['subject']['type']} “{_clip(n['subject']['title'], 120)}” "
                         f"({n['reason'].replace('_', ' ')}, {_date(n['updated_at'])})" for n in found) or "no unread notifications"

    async def search(self, words: str) -> str:
        found = await self._api("/search/repositories", q=words[:200], per_page=8)
        return "\n".join(map(self._repo_line, found["items"])) or "nothing found"

    async def create_issue(self, name: str, title: str, text: str = "") -> str:
        made = await self._api(f"/repos/{self._repo(name)}/issues", post={"title": title[:250], "body": text})
        return f"created issue #{made['number']}: {made['html_url']}"

    async def comment(self, name: str, number: str, text: str) -> str:
        made = await self._api(f"/repos/{self._repo(name)}/issues/{self._number(number)}/comments", post={"body": text})
        return f"commented: {made['html_url']}"


# --- US stock market -----------------------------------------------------------

class Stocks(Connector):
    id, name, icon = "stocks", "US stock market", "\uE9D2"
    note = "Prices, history, news and the day's biggest movers. It cannot trade."
    consent = ("Takeoff will look up prices and news on Yahoo Finance. Prices can be delayed, and nothing here is advice. "
               "It cannot buy or sell.")
    API = "https://query1.finance.yahoo.com"
    RANGES = ("5d", "1mo", "3mo", "6mo", "1y", "5y")
    LISTS = {"gainers": "day_gainers", "losers": "day_losers", "active": "most_actives"}

    def actions(self):
        return {
            "quote": Action('"AAPL, Tesla" - current prices, by ticker or company name, up to 8', self.quote, 1),
            "history": Action('"AAPL" "1mo" - how a price moved over 5d, 1mo, 3mo, 6mo, 1y or 5y', self.history, 1),
            "news": Action('"AAPL" - latest headlines', self.news, 1),
            "movers": Action('"gainers" - the day\'s top stocks: gainers, losers or active', self.movers),
            "market": Action("- the main indexes: S&P 500, Dow and Nasdaq", self.market),
        }

    async def connect(self, secret: str) -> dict:
        await self._chart("AAPL", "5d", "1d")
        return {}

    async def _json(self, path: str, **params) -> dict:
        r = await self.get(self.API + path, params=params)
        if r.status_code == 404:
            raise ConnectorError("there is no such stock")
        if r.status_code != 200:
            raise ConnectorError(f"the stock data service answered with error {r.status_code}. Try again in a minute")
        return r.json()

    async def _chart(self, symbol: str, span: str, step: str) -> dict:
        data = await self._json(f"/v8/finance/chart/{quote(symbol, safe='^=.-')}", range=span, interval=step)
        if not data["chart"].get("result"):
            raise ConnectorError(f"no prices for {symbol}")
        return data["chart"]["result"][0]

    async def _symbol(self, said: str) -> str:
        said = said.strip().lstrip("$")
        if re.fullmatch(r"\^?[A-Z]{1,5}(?:[.-][A-Z]{1,2})?", said):
            return said
        found = await self._json("/v1/finance/search", q=said[:60], quotesCount=6, newsCount=0)
        kinds = ("EQUITY", "ETF", "INDEX", "MUTUALFUND")
        # A US listing has no suffix such as .L or .DE.
        hits = sorted((q for q in found["quotes"] if q.get("quoteType") in kinds), key=lambda q: "." in q["symbol"])
        if not hits:
            raise ConnectorError(f"no stock is called {_clip(said, 40)!r}")
        return hits[0]["symbol"]

    @staticmethod
    def _closes(chart: dict) -> list[tuple[int, float]]:
        closes = chart["indicators"]["quote"][0].get("close") or []
        return [(t, c) for t, c in zip(chart.get("timestamp") or [], closes) if c is not None]

    @staticmethod
    def _day(stamp: int, meta: dict) -> str:
        zone = timezone(timedelta(seconds=meta.get("gmtoffset") or 0))
        return f"{datetime.fromtimestamp(stamp, zone):%b %d, %Y}"

    async def _line(self, said: str) -> str:
        chart = await self._chart(await self._symbol(said), "5d", "1d")
        m, days = chart["meta"], self._closes(chart)
        price, stamp = m["regularMarketPrice"], m["regularMarketTime"]
        # The last close before the day of the current price.
        before = [c for t, c in days if self._day(t, m) != self._day(stamp, m)]
        moved = f"{price - before[-1]:+,.2f} ({(price / before[-1] - 1) * 100:+.2f}%) on the day, " if before else ""
        zone = timezone(timedelta(seconds=m.get("gmtoffset") or 0))
        at = datetime.fromtimestamp(stamp, zone)
        hours = m.get("currentTradingPeriod", {}).get("regular", {})
        is_open = hours.get("start", 0) <= time.time() < hours.get("end", 0)
        return (f"{m.get('longName') or m.get('shortName') or m['symbol']} ({m['symbol']}): {price:,.2f} {m.get('currency', '')}, "
                f"{moved}day range {m.get('regularMarketDayLow', 0):,.2f}-{m.get('regularMarketDayHigh', 0):,.2f}, "
                f"52-week range {m.get('fiftyTwoWeekLow', 0):,.2f}-{m.get('fiftyTwoWeekHigh', 0):,.2f}, "
                f"as of {at:%b %d, %Y %I:%M %p} exchange time ({'market open' if is_open else 'market closed'})")

    async def _lines(self, names: list[str]) -> str:
        out = await asyncio.gather(*map(self._line, names), return_exceptions=True)
        if all(isinstance(o, Exception) for o in out):
            raise out[0]
        return "\n".join(f"{n}: {o}" if isinstance(o, ConnectorError) else f"{n}: no answer" if isinstance(o, Exception)
                         else o for n, o in zip(names, out))

    async def quote(self, names: str) -> str:
        wanted = [n for n in (part.strip() for part in names.split(",")) if n][:8]
        if not wanted:
            raise ConnectorError("name a stock")
        return await self._lines(wanted)

    async def market(self) -> str:
        return await self._lines(["^GSPC", "^DJI", "^IXIC"])

    async def history(self, name: str, span: str = "1mo") -> str:
        span = span.strip().lower()
        if span not in self.RANGES:
            raise ConnectorError("the period must be one of " + ", ".join(self.RANGES))
        # Always daily: weekly prices carry the date the week began, not the day of the price.
        chart = await self._chart(await self._symbol(name), span, "1d")
        m, points = chart["meta"], self._closes(chart)
        if len(points) < 2:
            raise ConnectorError("there is no price history for that")
        first, last = points[0][1], points[-1][1]
        high, low = max(points, key=lambda p: p[1]), min(points, key=lambda p: p[1])
        every = max(1, len(points) // 14)
        shown = points[::every] + ([points[-1]] if (len(points) - 1) % every else [])
        return (f"{m.get('longName') or m['symbol']} ({m['symbol']}) over {span}, closing prices in {m.get('currency', '')}: "
                f"from {first:,.2f} to {last:,.2f} ({(last / first - 1) * 100:+.1f}%), "
                f"highest {high[1]:,.2f} on {self._day(high[0], m)}, lowest {low[1]:,.2f} on {self._day(low[0], m)}\n"
                + "\n".join(f"{self._day(t, m)}: {c:,.2f}" for t, c in shown))

    async def news(self, name: str) -> str:
        found = await self._json("/v1/finance/search", q=await self._symbol(name), quotesCount=0, newsCount=8)
        return "\n".join(f"{datetime.fromtimestamp(n['providerPublishTime']):%b %d, %Y}, {n.get('publisher', '')}: "
                         f"{_clip(n['title'], 160)} {n.get('link', '')}" for n in found.get("news", [])) or "no news"

    async def movers(self, kind: str = "gainers") -> str:
        if (which := self.LISTS.get(kind.strip().lower())) is None:
            raise ConnectorError("say gainers, losers or active")
        data = await self._json("/v1/finance/screener/predefined/saved", scrIds=which, count=10)
        rows = data["finance"]["result"][0]["quotes"]
        return "\n".join(f"{q.get('shortName') or q['symbol']} ({q['symbol']}): {q['regularMarketPrice']:,.2f}, "
                         f"{q['regularMarketChangePercent']:+.2f}%" for q in rows)


# --- weather ---------------------------------------------------------------------

class Weather(Connector):
    id, name, icon = "weather", "Weather", "\uE753"
    note = "The weather now and for the next week, for any place."
    consent = "Takeoff will look up places you name on Open-Meteo, a free weather service."
    SKIES = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "cloudy", 45: "fog", 48: "freezing fog", 51: "light drizzle",
             53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle", 61: "light rain",
             63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain", 71: "light snow", 73: "snow",
             75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers", 82: "heavy showers",
             85: "snow showers", 86: "heavy snow showers", 95: "thunderstorms", 96: "thunderstorms with hail",
             99: "thunderstorms with hail"}

    def actions(self):
        return {"forecast": Action('"Boston" or "Boston, Massachusetts" - now and the next 7 days', self.forecast, 1)}

    async def connect(self, secret: str) -> dict:
        await self.forecast("New York")
        return {}

    async def _json(self, url: str, **params) -> dict:
        r = await self.get(url, params=params)
        if r.status_code != 200:
            raise ConnectorError(f"the weather service answered with error {r.status_code}")
        return r.json()

    async def forecast(self, place: str) -> str:
        city, _, area = (p.strip() for p in place.partition(","))
        found = (await self._json("https://geocoding-api.open-meteo.com/v1/search", name=city[:80], count=10)).get("results") or []
        if area:
            fits = [p for p in found if area.lower() in " ".join(
                str(p.get(k, "")) for k in ("admin1", "country", "country_code")).lower()]
            found = fits or found
        if not found:
            raise ConnectorError(f"no place is called {_clip(place, 60)!r}")
        p = found[0]
        us = p.get("country_code") in ("US", "LR", "MM")
        units = {"temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "precipitation_unit": "inch"} if us else {}
        data = await self._json(
            "https://api.open-meteo.com/v1/forecast", latitude=p["latitude"], longitude=p["longitude"], timezone="auto",
            current="temperature_2m,apparent_temperature,weather_code,wind_speed_10m,relative_humidity_2m",
            daily="weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max", **units)
        now, days, deg, speed = data["current"], data["daily"], "°F" if us else "°C", "mph" if us else "km/h"
        lines = [f"{p['name']}, {p.get('admin1', '')}, {p.get('country', '')}. Now: {now['temperature_2m']:.0f}{deg}, feels like "
                 f"{now['apparent_temperature']:.0f}{deg}, {self.SKIES.get(now['weather_code'], 'unknown')}, "
                 f"wind {now['wind_speed_10m']:.0f} {speed}, humidity {now['relative_humidity_2m']}%"]
        for n, (day, code, high, low, rain) in enumerate(zip(*(days[k] for k in (
                "time", "weather_code", "temperature_2m_max", "temperature_2m_min", "precipitation_probability_max")))):
            lines.append(f"{('Today, ', 'Tomorrow, ')[n] if n < 2 else ''}{datetime.fromisoformat(day):%A %b %d}: {self.SKIES.get(code, 'unknown')}, high {high:.0f}{deg}, "
                         f"low {low:.0f}{deg}, {rain or 0}% chance of rain or snow")
        return "\n".join(lines)


# --- all of them ---------------------------------------------------------------------

class _Blob(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(name: str, data: bytes) -> bytes:
    """Encrypt or decrypt with the key Windows keeps for this user."""
    crypt32, kernel32 = ctypes.WinDLL("crypt32", use_last_error=True), ctypes.WinDLL("kernel32")
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    source, out = _Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char))), _Blob()
    if not getattr(crypt32, name)(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(out)):
        raise OSError("Windows could not protect the token")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        kernel32.LocalFree(out.data)


class Connectors:
    KINDS = (GitHub, Stocks, Weather)

    def __init__(self, path: Path | None = None, transport: httpx.AsyncBaseTransport | None = None):
        self.path = path or config.HOME / "connectors.json"
        self._transport, self._http = transport, None
        self.all = {kind.id: kind(self._request) for kind in self.KINDS}
        self.saved: dict[str, dict] = {}
        self.busy = ""  # the one being connected
        self._load()

    async def _request(self, url: str, headers=None, params=None, post: dict | None = None) -> httpx.Response:
        if self._http is None:  # belongs to the controller's event loop
            self._http = httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=5.0), transport=self._transport,
                                           headers={"User-Agent": AGENT}, follow_redirects=True)
        try:
            if post is not None:
                return await self._http.post(url, headers=headers, json=post)
            return await self._http.get(url, headers=headers, params=params)
        except httpx.HTTPError as e:
            raise ConnectorError(f"no answer from {httpx.URL(url).host} ({type(e).__name__})") from None

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text("utf-8"))
            saved = {k: v for k, v in data.items() if k in self.all and isinstance(v, dict)}
        except (OSError, ValueError, AttributeError):
            return
        for key, entry in saved.items():
            entry = dict(entry)
            if entry.get("secret"):
                try:
                    entry["secret"] = _dpapi("CryptUnprotectData", base64.b64decode(entry["secret"])).decode()
                except (OSError, ValueError):
                    continue  # from another PC or user: it has to be connected again
            self.saved[key] = entry
            self.all[key].restore(entry)

    def _save(self) -> None:
        out = {}
        for key, entry in self.saved.items():
            out[key] = dict(entry)
            if entry.get("secret"):
                out[key]["secret"] = base64.b64encode(_dpapi("CryptProtectData", entry["secret"].encode())).decode()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(out, indent=2), "utf-8")
        tmp.replace(self.path)

    def cards(self) -> list[dict]:
        """For the Connectors page."""
        return [{"id": c.id, "name": c.name, "note": c.note, "icon": c.icon, "consent": c.consent, "on": c.id in self.saved,
                 "account": c.account, "busy": self.busy == c.id} for c in self.all.values()]

    async def connect(self, key: str, secret: str = "") -> None:
        try:
            self.saved[key] = await self.all[key].connect(secret.strip())
        except Exception:
            self.all[key].forget()
            self.saved.pop(key, None)
            raise
        self._save()

    def disconnect(self, key: str) -> None:
        self.all[key].forget()
        self.saved.pop(key, None)
        self._save()

    def guide(self) -> str:
        """What the planner is told it can use."""
        lines = []
        for key in self.saved:
            lines += [f"use {key}.{name} {a.usage}" for name, a in self.all[key].actions().items()]
            lines += [self.all[key].hint] if self.all[key].hint else []
        return "\n".join(lines)

    def _find(self, cmd: Command) -> Action:
        key, _, name = cmd.text.partition(".")
        if key not in self.all:
            raise ConnectorError(f"there is no connector called {key}")
        if key not in self.saved:
            raise ConnectorError(f"{self.all[key].name} is not connected; the user can add it under Connectors")
        action = self.all[key].actions().get(name)
        if action is None:
            raise ConnectorError(f"{key} has no {name}")
        if len(cmd.args) < action.least:
            raise ConnectorError(f"{cmd.text} needs {action.usage}")
        return action

    def question(self, cmd: Command) -> str:
        """What the user must allow first; '' if it only looks something up."""
        action = self._find(cmd)
        if not action.writes:
            return ""
        args = (self.all["github"]._repo(cmd.args[0]), *cmd.args[1:], "", "")  # only GitHub can write
        return " ".join(action.writes.format(*(_clip(a, 260) for a in args)).split())

    async def run(self, cmd: Command) -> str:
        action = self._find(cmd)
        try:
            text = await action.run(*cmd.args)
        except TypeError as e:
            if "positional argument" not in str(e):
                raise
            raise ConnectorError(f"{cmd.text} takes {action.usage}") from None
        except (KeyError, IndexError, ValueError) as e:
            log.warning("%s: unexpected answer (%s)", cmd.text, type(e).__name__)
            raise ConnectorError(f"{self.all[cmd.text.partition('.')[0]].name} sent an answer Takeoff does not understand") from None
        return text if len(text) <= MAX_RESULT else text[:MAX_RESULT] + "\n(cut off here)"
