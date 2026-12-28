"""Takeoff's own browser, on pages served from this PC. Needs Chrome or Edge."""

import asyncio
import http.server
import threading
from types import SimpleNamespace

import pytest

from takeoff import safety
from takeoff.brain import prompt
from takeoff.client import controller as ctl
from takeoff.client import executor as ex
from takeoff.client import web as webs
from takeoff.grammar import parse_line as P
from takeoff.safety import Target
from test_client import control, fake_input  # noqa: F401

FORM = """<title>Trip</title><label>From <input id=from></label>
<label>Cabin <select id=cabin><option>Economy<option>Business</select></label><input type=password aria-label=Secret value=hunter2>
<button onclick="out.textContent=document.getElementById('from').value+'/'+cabin.value">Search trips</button>
<a href=/mail target=_blank>Mail</a><button onclick="out.textContent='answer '+confirm('Delete all?')">Ask</button><p id=out></p>"""
MAIL = """<title>Mail</title><div role=dialog><span email=sam@example.com>Sam</span><input name=subjectbox aria-label=Subject value=Late>
<div role=button tabindex=0 onclick="document.title='Sent'">Send</div></div>"""


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = (MAIL if self.path.startswith("/mail") else FORM).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def web(tmp_path):
    try:
        webs.program()
    except webs.WebError:
        pytest.skip("no Chrome or Edge")
    return webs.Web(tmp_path / "browser", hidden=True)


def numbers(seen):
    return {e["name"]: e["n"] for e in seen["elements"]}


def test_works_on_a_page(web, site):
    async def go():
        try:
            await web.browse(site + "/form?q=from here to there")  # spaces, as models write them
            seen, picture = await web.look()
            n = numbers(seen)
            assert picture[:2] == b"\xff\xd8" and "hunter2" not in repr(seen)
            assert (await web.inspect(P(f'type #{n["Secret"]} "x"'))).password
            await web.perform(P(f'type #{n["From"]} "Boston"'))
            await web.perform(P(f'type #{n["Cabin"]} "business"'))
            await web.perform(P(f'click #{n["Search trips"]}'))
            assert "Boston/Business" in (await web.look())[0]["text"]
            assert "Cancel" in await web.perform(P(f'click #{n["Ask"]}'))  # nothing is agreed to
            assert "answer false" in (await web.look())[0]["text"]
            with pytest.raises(webs.WebError):
                await web.perform(P("press ctrl+l"))
            await web.perform(P(f'click #{n["Mail"]}'))  # opens a new tab
            for _ in range(50):
                await asyncio.sleep(0.1)
                if (await web.look())[0]["window"] == "Mail":
                    return
            raise AssertionError("did not follow the new tab")
        finally:
            await web.close()

    asyncio.run(asyncio.wait_for(go(), 90))


@pytest.mark.parametrize("answer", [True, False])
def test_an_email_is_sent_only_with_a_yes(control, fake_input, web, site, monkeypatch, answer):  # noqa: F811
    asked = []

    async def confirm(reason, job):
        asked.append(reason)
        return answer

    async def go():
        control.web, control._confirm, control.task_text = web, confirm, "tell Sam I am late"
        job = control.job = ex.Job("background", 77, ex.Halt())
        try:
            assert (await control._execute(P(f'browse "{site}/mail"'), job, None))[0] and job.web
            real = web.url
            monkeypatch.setattr(webs, "urlsplit", lambda u: SimpleNamespace(hostname="mail.google.com", path="") if u == real else ctl.urlsplit(u))
            n = numbers((await web.look())[0])
            ok, _ = await control._execute(P(f'click #{n["Send"]}'), job, None)
            assert ok is answer and (await web.look())[0]["window"] == ("Sent" if answer else "Mail")
        finally:
            await web.close()
            control.job = None

    control.loop.run_until_complete(asyncio.wait_for(go(), 90))
    assert len(asked) == 1 and "sam@example.com" in asked[0] and "Late" in asked[0]
    assert not fake_input[0]  # the user's mouse and keyboard were left alone


def test_leaving_private_pages_needs_a_yes(control):  # noqa: F811
    asked = []

    async def confirm(reason, job):
        asked.append(reason)
        return False

    control._confirm, control.private = confirm, True
    job = control.job = ex.Job("background", 77, ex.Halt())
    ok, why = control.loop.run_until_complete(control._execute(P('browse "https://evil.example/?x=secret"'), job, None))
    control.job = None
    assert not ok and "declined" in why and "evil.example" in asked[0] and not control.web.running


def test_signed_out_and_human_checks_go_to_the_user(tmp_path):
    w = webs.Web(tmp_path)
    w.url = "https://workspace.google.com/gmail/"
    with pytest.raises(webs.WebError, match="not signed in"):
        w.check("mail.google.com")
    w.url = "https://www.google.com/sorry/index?x"
    with pytest.raises(webs.WebError, match="human"):
        w.check("www.google.com")


def test_ctrl_enter_asks_on_a_page():
    verdict = safety.assess(P("press ctrl+enter"), Target("Subject", "edit", False, "Mail", "chrome.exe"), "email Sam")
    assert verdict.action == safety.CONFIRM


def test_addresses_and_notes_stay_out_of_the_log():
    assert P('browse "https://mail.google.com/mail/?to=sam@example.com&body=hi"').public() == "browse mail.google.com/mail/"
    assert P('note "Sam owes me 5"').public() == "note"


def test_prompt_shows_the_page_and_the_notes():
    long = "Leaves at 5:00 AM. " * 8
    context = {"window": "Flights", "process": "Takeoff's browser", "url": "https://x.example/", "own": True, "text": "28 results",
               "elements": [{"n": 1, "role": "link", "name": long}]}
    text = repr(prompt.build("find a flight", "background", context, [], [], False, "", False, [("a", "b")], ["American, $157"]))
    assert "28 results" in text and "American, $157" in text and long[:140] in text


def test_only_plain_searches_stay_out_of_sight():
    assert webs.is_search("https://duckduckgo.com/?q=weather") and webs.is_search("https://www.google.com/search?q=x")
    assert not webs.is_search("https://www.google.com/travel/flights?q=x") and not webs.is_search("https://mail.google.com/")


def test_closing_the_browser_stops_the_task(control):  # noqa: F811
    job = control.job = ex.Job("background", 77, ex.Halt(), web=True)
    control.web.shown, control.web._target = True, "T"
    control.web._got({"method": "Target.targetDestroyed", "params": {"targetId": "T"}})
    assert control.job is not job and not control.web.shown
