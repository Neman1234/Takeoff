"""Takeoff's own browser window, for work on websites.

It is a separate Chrome or Edge with its own profile, on the screen without taking the
keyboard (for plain web searches it stays out of sight), and worked through the browser's own control channel. So nothing here needs the user's
keyboard, mouse, clipboard or tabs. The channel is a private pipe, not a port, so other
programs on the PC cannot use it. The browser is not disguised: pages can tell that it
is automated, and human checks and sign-ins are left to the user.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import msvcrt
import os
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

from PIL import Image

from ..grammar import GRID, POINTING, Command
from ..safety import Target
from . import win32
from .apps import OpenError, link
from .capture import encode

log = logging.getLogger("takeoff.web")
AWAY = -20000  # pixels: left of every monitor
START_S = 90.0  # a busy PC can take this long to start it
LOAD_S = 25.0
ANSWER_S = 30.0
NAME = "chrome.exe"  # what the safety rules judge its pages as
# Google sends people who are not signed in from these to other addresses.
SEARCHES = {"duckduckgo.com", "www.google.com/search", "www.bing.com"}  # looked up out of sight
NEEDS_ACCOUNT = {"mail.google.com", "docs.google.com", "calendar.google.com", "drive.google.com"}
SIGN_IN = "https://accounts.google.com/"


class WebError(RuntimeError):
    """In words that fit a reply to the user."""


NOT_SIGNED_IN = ("the user is not signed in to this site in Takeoff's browser. Tell them: open Takeoff's Settings, press Sign in "
                 "next to Takeoff's browser, sign in once, close that window, and ask again")
HUMAN_CHECK = ("the site wants to check that a human is there. Do not try to pass it. Tell the user: do the check yourself in "
               "Takeoff's browser window (Settings, Takeoff's browser, Show), then ask again")

# Runs apart from the page's own scripts. Numbers what can be used and is on the screen now.
LOOK = r"""(() => {
  const W = innerWidth, H = innerHeight, out = [], els = [], seen = new Set();
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const ROLE = {A: 'link', BUTTON: 'button', SELECT: 'combobox', TEXTAREA: 'edit', SUMMARY: 'button', OPTION: 'option'};
  const KEEP = new Set(['button','link','checkbox','radio','tab','menuitem','menuitemcheckbox','menuitemradio','option','combobox',
    'textbox','searchbox','switch','slider','spinbutton','listbox','gridcell','treeitem']);
  const own = l => { const c = l.cloneNode(true); c.querySelectorAll('select,input,textarea').forEach(x => x.remove()); return c.textContent; };
  const role = e => {
    const r = e.getAttribute('role');
    if (r === 'textbox' || r === 'searchbox') return 'edit';
    if (r && KEEP.has(r)) return r;
    if (e.tagName === 'INPUT') return {checkbox: 'checkbox', radio: 'radio', button: 'button', submit: 'button', image: 'button', reset: 'button',
      range: 'slider', file: 'file', hidden: ''}[e.type] ?? 'edit';
    if (e.isContentEditable && !(e.parentElement && e.parentElement.isContentEditable)) return 'edit';
    return ROLE[e.tagName] || '';
  };
  const name = e => {
    const by = (e.getAttribute('aria-labelledby') || '').split(/\s+/).map(i => i && e.getRootNode().getElementById && e.getRootNode().getElementById(i)).filter(Boolean);
    return clean(e.getAttribute('aria-label')) || clean(by.map(b => b.innerText || b.textContent).join(' ')) || clean(e.labels && [...e.labels].map(own).join(' '))
      || (['INPUT','SELECT','TEXTAREA'].includes(e.tagName) ? '' : e.isContentEditable ? '' : clean(e.innerText)) || clean(e.placeholder) || clean(e.title)
      || clean(e.alt) || (e.type === 'submit' || e.type === 'button' ? clean(e.value) : '') || clean((e.querySelector && e.querySelector('img[alt],svg[aria-label],[title]') || {getAttribute: () => ''}).getAttribute('alt'))
      || clean(e.name);
  };
  const visit = (root, dx, dy) => {
    for (const e of root.querySelectorAll('*')) {
      if (e.shadowRoot) visit(e.shadowRoot, dx, dy);
      if (e.tagName === 'IFRAME') {
        try { const b = e.getBoundingClientRect(); if (e.contentDocument && b.width > 5 && b.height > 5) visit(e.contentDocument, dx + b.left, dy + b.top); } catch {}
        continue;
      }
      const r = role(e); if (!r) continue;
      const b = e.getBoundingClientRect(), x = b.left + dx, y = b.top + dy;
      if (b.width < 3 || b.height < 3 || x + b.width <= 0 || y + b.height <= 0 || x >= W || y >= H) continue;
      const s = getComputedStyle(e); if (s.visibility === 'hidden' || s.display === 'none' || s.pointerEvents === 'none') continue;
      if (e.closest('[aria-hidden="true"]') && r !== 'edit') continue;
      const n = name(e).slice(0, 220), key = r + n + Math.round(x / 6) + ',' + Math.round(y / 6);
      if ((!n && r !== 'edit') || seen.has(key)) continue; seen.add(key);
      const o = {role: r, name: n}, on = e.getAttribute('aria-checked') || e.getAttribute('aria-selected') || e.getAttribute('aria-pressed');
      if (e.type === 'password') o.password = true;
      else if (e.tagName === 'SELECT') o.value = clean(e.selectedOptions[0] && e.selectedOptions[0].text);
      else if (r === 'edit' || r === 'combobox') o.value = clean('value' in e ? e.value : e.innerText).slice(0, 200);
      if (e.checked || on === 'true') o.state = 'on';
      const open = e.getAttribute('aria-expanded'); if (open && !o.state) o.state = open === 'true' ? 'expanded' : 'collapsed';
      if (e.disabled || e.getAttribute('aria-disabled') === 'true') o.disabled = true;
      if (e.getRootNode().activeElement === e) o.focused = true;
      out.push(o); els.push([e, dx, dy]);
    }
  };
  visit(document, 0, 0);
  // Text fields first when there is too much: a long list of links must not push them out.
  let pick = out.map((o, i) => i);
  if (pick.length > 110) { const f = pick.filter(i => out[i].role === 'edit' || out[i].role === 'combobox' || out[i].focused).slice(0, 40), s = new Set(f);
    for (const i of pick) { if (s.size >= 110) break; s.add(i); } pick = [...s].sort((a, b) => a - b); }
  globalThis.takeoffEls = pick.map(i => els[i]);
  const words = []; let size = 0;
  if (document.body) {
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), range = document.createRange();
    for (let n; size < 6000 && (n = walk.nextNode());) {
      const t = clean(n.data); if (!t || /^(SCRIPT|STYLE|NOSCRIPT)$/.test(n.parentElement.tagName)) continue;
      range.selectNodeContents(n); const b = range.getBoundingClientRect();
      if (!b.width || b.bottom < 0 || b.top > H * 2.2 || getComputedStyle(n.parentElement).visibility === 'hidden') continue;
      words.push(t); size += t.length + 1;
    }
  }
  const all = document.scrollingElement || document.documentElement;
  return {title: document.title, url: location.href, elements: pick.map((i, k) => ({n: k + 1, ...out[i]})), text: words.join(' | ').slice(0, 6000),
    more: Math.max(0, Math.round((all.scrollHeight - all.scrollTop - H) / H * 10) / 10)};
})()"""

# Where control N is now, brought into view; and whether something lies over it.
SPOT = r"""(n => {
  const it = (globalThis.takeoffEls || [])[n - 1]; if (!it) return {error: `there is no control #${n}`};
  const [e] = it; if (!e.isConnected) return {error: `control #${n} is gone`};
  const at = () => { let b = e.getBoundingClientRect(), x = b.left, y = b.top, w = e.ownerDocument.defaultView;
    while (w && w !== window) { const f = w.frameElement; if (!f) break; const c = f.getBoundingClientRect(); x += c.left; y += c.top; w = w.parent; }
    return [x, y, b.width, b.height]; };
  let [x, y, w, h] = at();
  if (y < 0 || x < 0 || y + Math.min(h, 40) > innerHeight || x + Math.min(w, 40) > innerWidth) { e.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'}); [x, y, w, h] = at(); }
  if (w < 1 || h < 1) return {error: `control #${n} is no longer visible`};
  const cx = Math.max(1, Math.min(innerWidth - 2, x + w / 2)), cy = Math.max(1, Math.min(innerHeight - 2, y + h / 2));
  let top = document.elementFromPoint(cx, cy);
  const same = document === e.ownerDocument && !(e.getRootNode() instanceof ShadowRoot);
  const label = e.labels && [...e.labels].some(l => l.contains(top));
  return {x: cx, y: cy, tag: e.tagName, covered: !!(same && top && !e.contains(top) && !top.contains(e) && !label)};
})(N)"""

AT = r"""((x, y) => { let e = document.elementFromPoint(x, y), t = e;
  while (t && !(t.getAttribute('role') || /^(A|BUTTON|INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) t = t.parentElement;
  e = t || e; if (!e) return {}; return {name: (e.getAttribute('aria-label') || e.innerText || e.value || e.title || '').replace(/\s+/g, ' ').trim().slice(0, 120),
  role: e.tagName === 'TEXTAREA' || e.isContentEditable || (e.tagName === 'INPUT' && !/^(button|submit|checkbox|radio)$/.test(e.type)) ? 'edit' : 'button', password: e.type === 'password'}; })(X, Y)"""

FOCUSED = r"""(() => { let e = document.activeElement; while (e) { if (e.shadowRoot && e.shadowRoot.activeElement) e = e.shadowRoot.activeElement;
    else { let d = null; try { d = e.tagName === 'IFRAME' && e.contentDocument; } catch {} if (d && d.activeElement && d.activeElement !== d.body) e = d.activeElement; else break; } }
  if (!e || e === document.body) return {}; return {name: (e.getAttribute('aria-label') || (e.labels && e.labels[0] && e.labels[0].innerText) || e.placeholder || e.name || (e.isContentEditable ? '' : e.innerText) || '').replace(/\s+/g, ' ').trim().slice(0, 120),
  role: /^(INPUT|TEXTAREA)$/.test(e.tagName) || e.isContentEditable ? 'edit' : 'button', password: e.type === 'password'}; })()"""

SELECT = r"""((n, want) => { const e = takeoffEls[n - 1][0], low = want.trim().toLowerCase(), all = [...e.options];
  const o = all.find(o => o.text.trim().toLowerCase() === low) || all.find(o => o.text.toLowerCase().includes(low));
  if (!o) return 'the choices are: ' + all.slice(0, 30).map(o => o.text.trim()).join(', ');
  e.value = o.value; e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true})); return ''; })(N, WANT)"""

# Who a Gmail draft goes to, read from the page itself for the question to the user.
DRAFT = r"""(() => { const s = document.querySelector('input[name=subjectbox]'); if (!s) return null;
  const box = s.closest('[role=dialog]') || s.closest('form') || document.body;
  const to = [...new Set([...box.querySelectorAll('[role=option][data-hovercard-id], [email]')].map(e => e.getAttribute('data-hovercard-id') || e.getAttribute('email')))];
  return {to: to.slice(0, 6), subject: s.value.slice(0, 80)}; })()"""

KEYS = {"enter": ("Enter", 13), "tab": ("Tab", 9), "esc": ("Escape", 27), "space": (" ", 32), "backspace": ("Backspace", 8),
        "delete": ("Delete", 46), "home": ("Home", 36), "end": ("End", 35), "pageup": ("PageUp", 33), "pagedown": ("PageDown", 34),
        "up": ("ArrowUp", 38), "down": ("ArrowDown", 40), "left": ("ArrowLeft", 37), "right": ("ArrowRight", 39)}
MODS = {"alt": 1, "ctrl": 2, "shift": 8}
EDITING = {("ctrl", "a"): "selectAll", ("ctrl", "z"): "undo", ("ctrl", "y"): "redo"}


def program() -> str:
    for base in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        for path in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe"):
            if (full := Path(os.environ.get(base, "C:/nowhere"), path)).exists():
                return str(full)
    raise WebError("Takeoff's browser needs Chrome or Edge")


def is_search(address: str) -> bool:
    at = urlsplit(address)
    return (at.hostname or "") in SEARCHES or f"{at.hostname}{at.path}" in SEARCHES


class Web:
    """One browser. Everything runs on the controller's loop."""

    def __init__(self, folder: Path, hidden: bool = False):
        self.folder, self.hidden = folder, hidden  # hidden: without a window, for tests
        self.process: subprocess.Popen | None = None
        self.hwnd = 0
        self.shown = False  # on the screen
        self.on_closed = lambda: None  # the user closed it while it was on the screen
        self.title = self.url = ""
        self.note = ""  # something the page asked meanwhile
        self._signing: subprocess.Popen | None = None
        self._to = None
        self._n = 0
        self._waiting: dict[int, asyncio.Future] = {}
        self._session = self._target = ""
        self._world = 0
        self._busy: set[str] = set()  # requests that are still loading
        self._changed = 0.0
        self._lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None and bool(self._session)

    # --- the program ------------------------------------------------------------

    def _switches(self) -> list[str]:
        return [program(), f"--user-data-dir={self.folder}", "--no-first-run", "--no-default-browser-check",
                "--disable-background-mode"]  # closing its window ends it

    def sign_in(self) -> None:
        """An ordinary window with the same profile, where only the user is in control."""
        if self._signing and self._signing.poll() is None:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        self._signing = subprocess.Popen(self._switches() + ["--new-window", SIGN_IN], close_fds=True)

    async def start(self) -> None:
        async with self._lock:
            if self.running:
                return
            if self._signing and self._signing.poll() is None:
                raise WebError("the window for signing in is still open. Ask the user to close it first")
            await self.close()
            self.folder.mkdir(parents=True, exist_ok=True)
            front, before = win32.foreground(), set(win32.top_windows())
            await asyncio.to_thread(self._launch, asyncio.get_running_loop())
            await self._do("Target.getTargets", timeout=START_S, session="")
            # Started without a window: the first one of a program would jump in front of the user's.
            quiet = {} if self.hidden else {"newWindow": True, "background": True, "left": AWAY, "top": 0, "width": 1280, "height": 900}
            page = await self._do("Target.createTarget", session="", timeout=START_S, url="about:blank", **quiet)
            await self._do("Target.setDiscoverTargets", session="", discover=True)
            await self._do("Browser.setDownloadBehavior", session="", behavior="deny")
            await self._attach(page["targetId"])
            if not self.hidden:
                await self._put_away(front, before)

    def _launch(self, loop: asyncio.AbstractEventLoop) -> None:
        their_in, our_out = os.pipe()
        our_in, their_out = os.pipe()
        handles = [msvcrt.get_osfhandle(their_in), msvcrt.get_osfhandle(their_out)]
        for handle in handles:
            os.set_handle_inheritable(handle, True)
        how = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=4,  # shown, but not in front
                                     lpAttributeList={"handle_list": handles})
        more = ["--headless=new"] if self.hidden else ["--no-startup-window"]
        try:
            self.process = subprocess.Popen(self._switches() + more + [
                "--remote-debugging-pipe", f"--remote-debugging-io-pipes={handles[0]},{handles[1]}",
                "--window-size=1280,900", "--hide-crash-restore-bubble",
                # It must go on working while the user's windows cover it.
                "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
                "--disable-background-timer-throttling", "--disable-features=CalculateNativeWinOcclusion",
                ], startupinfo=how, close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
        except OSError as e:
            for fd in (our_in, our_out):
                os.close(fd)
            raise WebError(f"Takeoff's browser did not start: {e.strerror}") from None
        finally:
            os.close(their_in)
            os.close(their_out)
        self._to = os.fdopen(our_out, "wb", buffering=0)
        threading.Thread(target=self._read, args=(os.fdopen(our_in, "rb", buffering=0), loop), name="web", daemon=True).start()

    async def _put_away(self, front: int, before: set[int]) -> None:
        for _ in range(100):
            ours = [h for h in win32.top_windows() if h not in before and win32.pid(h) == self.process.pid and win32.title(h)]
            if ours:
                self.hwnd = ours[0]
                break
            await asyncio.sleep(0.02)
        self.hide()
        self.leave_front(front)

    def leave_front(self, front: int) -> None:
        """The user's window keeps the keyboard, should ours have taken it."""
        if self.hwnd and not self.shown and win32.foreground() == self.hwnd and win32.user32.IsWindow(front):
            win32.activate(front)

    def hide(self) -> None:
        self.shown = False
        if self.hwnd:
            win32.put_away(self.hwnd, AWAY)

    def show(self, front: bool = True) -> bool:
        """Let the user see it, and use it. Without `front` they keep the keyboard."""
        if not (self.running and self.hwnd and win32.user32.IsWindow(self.hwnd)):
            return False
        if front or not self.shown:  # else it stays where the user put it
            win32.bring_back(self.hwnd, front)
        self.shown = True
        return True

    async def close(self) -> None:
        process, self.process = self.process, None
        to, self._to = self._to, None
        self._session = self._target = ""
        self.hwnd, self.shown = 0, False
        if to:
            try:
                to.write(json.dumps({"id": 0, "method": "Browser.close"}).encode() + b"\0")  # keeps the cookies
            except OSError:
                pass
        if process and process.poll() is None:
            try:
                await asyncio.to_thread(process.wait, 8)
            except subprocess.TimeoutExpired:
                process.kill()
        if to:
            to.close()

    # --- the channel ------------------------------------------------------------

    def _read(self, pipe, loop) -> None:  # its own thread
        buffer = b""
        try:
            while chunk := pipe.read(1 << 16):
                *whole, buffer = (buffer + chunk).split(b"\0")
                for raw in whole:
                    loop.call_soon_threadsafe(self._got, json.loads(raw))
        except (OSError, ValueError, RuntimeError):
            pass
        finally:
            pipe.close()
            try:
                loop.call_soon_threadsafe(self._lost)
            except RuntimeError:
                pass

    def _lost(self) -> None:
        for future in self._waiting.values():
            if not future.done():
                future.set_exception(WebError("Takeoff's browser was closed"))
        self._waiting.clear()

    def _got(self, m: dict) -> None:
        if "id" in m:
            if (future := self._waiting.pop(m["id"], None)) and not future.done():
                future.set_result(m)
            return
        kind, p = m.get("method", ""), m.get("params", {})
        if kind == "Target.targetCreated":
            t = p["targetInfo"]
            if t["type"] == "page" and t.get("openerId") == self._target:  # a link that opened a new tab
                asyncio.get_running_loop().create_task(self._go_along(t["targetId"]))
        elif kind == "Target.targetDestroyed" and p["targetId"] == self._target:
            self._session = self._target = ""
            if self.shown:
                self.shown = False
                self.on_closed()
        elif m.get("sessionId") != self._session:
            return
        elif kind == "Network.requestWillBeSent":
            if p.get("type") in ("Document", "XHR", "Fetch", "Script"):
                self._busy.add(p["requestId"])
                self._changed = time.monotonic()
        elif kind in ("Network.loadingFinished", "Network.loadingFailed"):
            if p["requestId"] in self._busy:
                self._busy.discard(p["requestId"])
                self._changed = time.monotonic()
        elif kind == "Page.javascriptDialogOpening":
            # The page stands still until it is answered. Nothing is agreed to on the user's behalf.
            fine = p.get("type") == "alert"
            self.note = f"the page said \"{p.get('message', '')[:200]}\"" + ("" if fine else " and was answered with Cancel")
            asyncio.get_running_loop().create_task(self._quietly("Page.handleJavaScriptDialog", accept=fine))

    async def _quietly(self, method: str, **params) -> None:
        try:
            await self._do(method, **params)
        except WebError:
            pass

    async def _go_along(self, target: str) -> None:
        try:
            await self._attach(target)
        except WebError as e:
            log.info("did not follow a new tab: %s", e)

    async def _do(self, method: str, session: str | None = None, timeout: float = ANSWER_S, **params) -> dict:
        if self._to is None or self.process is None or self.process.poll() is not None:
            raise WebError("Takeoff's browser was closed")
        self._n += 1
        n, message = self._n, {"id": self._n, "method": method, "params": params}
        if session := self._session if session is None else session:
            message["sessionId"] = session
        self._waiting[n] = future = asyncio.get_running_loop().create_future()
        try:
            await asyncio.to_thread(self._to.write, json.dumps(message).encode() + b"\0")
            m = await asyncio.wait_for(future, timeout)
        except (OSError, ValueError):
            raise WebError("Takeoff's browser was closed") from None
        except TimeoutError:
            raise WebError("the page does not answer") from None
        finally:
            self._waiting.pop(n, None)
        if "error" in m:
            raise WebError(str(m["error"].get("message", "the browser refused"))[:120])
        return m.get("result") or {}

    async def _attach(self, target: str) -> None:
        session = (await self._do("Target.attachToTarget", session="", targetId=target, flatten=True))["sessionId"]
        self._session, self._target, self._world = session, target, 0
        self._busy.clear()
        for method in ("Page.enable", "Network.enable"):
            await self._do(method)
        await self._do("Emulation.setFocusEmulationEnabled", enabled=True)  # the page acts as if it were in front

    async def _js(self, source: str, fresh: bool = False):
        """Run in a world of our own, which the page's scripts cannot reach."""
        if fresh or not self._world:
            frame = (await self._do("Page.getFrameTree"))["frameTree"]["frame"]["id"]
            self._world = (await self._do("Page.createIsolatedWorld", frameId=frame, worldName="takeoff"))["executionContextId"]
        try:
            r = await self._do("Runtime.evaluate", expression=source, returnByValue=True, contextId=self._world)
        except WebError as e:
            if "context" in str(e).lower():
                self._world = 0
                raise WebError("the page changed; look again") from None
            raise
        if "exceptionDetails" in r:
            raise WebError("the page changed; look again")
        return r.get("result", {}).get("value")

    # --- using it ---------------------------------------------------------------

    async def browse(self, address: str) -> str:
        try:
            url = link(quote(address.strip(), safe="%/:?#[]@!$&'()*+,;=~"))  # models write spaces as they are
        except OpenError as e:
            raise WebError(str(e)) from None
        if not url or not url.startswith(("http://", "https://")):
            raise WebError("browse needs a full https:// address")
        await self.start()
        r = await self._do("Page.navigate", url=url, timeout=60)
        self._world = 0
        if r.get("errorText") and "ABORTED" not in r["errorText"]:
            raise WebError(f"the page did not open ({r['errorText'].removeprefix('net::')})")
        await self.settle(LOAD_S)
        await self.where()
        self.check(urlsplit(url).hostname or "")
        return f"opened {urlsplit(self.url).hostname}"

    def check(self, asked: str = "") -> None:
        """Raises where only the user can go on."""
        at = urlsplit(self.url)
        if asked in NEEDS_ACCOUNT and at.hostname not in NEEDS_ACCOUNT:
            raise WebError(NOT_SIGNED_IN)
        if at.hostname and at.hostname.endswith("google.com") and at.path.startswith("/sorry"):
            raise WebError(HUMAN_CHECK)

    async def where(self) -> None:
        at = await self._js("({title: document.title, url: location.href})", fresh=True) or {}
        self.title, self.url = at.get("title", ""), at.get("url", "")

    async def settle(self, limit: float = 6.0) -> None:
        """Until the page has loaded and is quiet, or the time is up."""
        end, self._changed = time.monotonic() + limit, max(self._changed, time.monotonic() - 0.2)
        while time.monotonic() < end:
            await asyncio.sleep(0.1)
            quiet = time.monotonic() - self._changed
            if quiet > (2.0 if self._busy else 0.5):  # some pages always keep one request open
                try:
                    if await self._js("document.readyState", fresh=not self._world) == "complete" or quiet > 4:
                        return
                except WebError:
                    self._world = 0

    async def look(self) -> tuple[dict, bytes]:
        """What the planner sees: the controls, the text, and a picture."""
        for last in (False, False, True):
            try:
                seen = await self._js(LOOK, fresh=True)
                break
            except WebError:
                if last:
                    raise
                await asyncio.sleep(0.6)
        self.title, self.url = seen["title"], seen["url"]
        shot = await self._do("Page.captureScreenshot", format="jpeg", quality=80)
        picture = await asyncio.to_thread(lambda: encode(Image.open(io.BytesIO(base64.b64decode(shot["data"]))).convert("RGB")))
        text = seen["text"] + (f" (the page goes on for {seen['more']} more screens; scroll down to see them)" if seen["more"] >= 0.3 else "")
        return {"window": seen["title"] or "untitled page", "process": "Takeoff's browser", "url": seen["url"][:300],
                "elements": seen["elements"], "text": text}, picture

    async def _size(self) -> tuple[int, int]:
        return tuple(await self._js("[innerWidth, innerHeight]"))

    async def _pixel(self, x: int, y: int) -> tuple[float, float]:
        w, h = await self._size()
        return min(x * w / GRID, w - 1), min(y * h / GRID, h - 1)

    async def _spot(self, cmd: Command) -> tuple[float, float]:
        if cmd.element is None:
            return await self._pixel(cmd.x, cmd.y)
        spot = await self._js(SPOT.replace("(N)", f"({cmd.element})"))
        if spot.get("error"):
            raise WebError(spot["error"])
        if spot["covered"]:
            raise WebError(f"something on the page covers control #{cmd.element}; close it first")
        return spot["x"], spot["y"]

    async def inspect(self, cmd: Command) -> Target:
        """What the step would land on, for the safety rules."""
        found: dict = {}
        if cmd.element is not None:
            x, y = await self._spot(cmd)
            found = await self._js("""(n => { const e = takeoffEls[n - 1][0]; return {name: (e.getAttribute('aria-label') || (e.labels && e.labels[0] && e.labels[0].innerText)
                || (e.isContentEditable ? '' : e.innerText) || e.placeholder || e.title || e.value || '').replace(/\\s+/g, ' ').trim().slice(0, 120),
                role: e.tagName === 'TEXTAREA' || e.isContentEditable || (e.tagName === 'INPUT' && !/^(button|submit|checkbox|radio)$/.test(e.type)) ? 'edit' : 'button',
                password: e.type === 'password'}; })(%d)""" % cmd.element)
        elif cmd.verb in POINTING:
            x, y = await self._pixel(cmd.x, cmd.y)
            found = await self._js(AT.replace("(X, Y)", f"({x}, {y})"))
        elif cmd.verb in ("type", "press"):
            found = await self._js(FOCUSED)
        found = found or {}
        return Target(found.get("name", ""), found.get("role", ""), bool(found.get("password")), self.title, NAME)

    async def draft(self) -> str:
        """ "to a@b.c, about "Hi" " for a Gmail draft that is open."""
        if urlsplit(self.url).hostname != "mail.google.com":
            return ""
        d = await self._js(DRAFT)
        if not d:
            return ""
        return f"to {', '.join(d['to']) or 'nobody yet'}, subject \"{d['subject'] or 'none'}\""

    async def _mouse(self, kind: str, x: float, y: float, **more) -> None:
        await self._do("Input.dispatchMouseEvent", type=kind, x=x, y=y, **more)

    async def _click(self, x: float, y: float, button: str = "left", times: int = 1) -> None:
        await self._mouse("mouseMoved", x, y)
        for i in range(1, times + 1):
            await self._mouse("mousePressed", x, y, button=button, buttons=1, clickCount=i)
            await self._mouse("mouseReleased", x, y, button=button, clickCount=i)

    async def perform(self, cmd: Command) -> str:
        self.note = ""
        if cmd.verb in POINTING:
            x, y = await self._spot(cmd)
            await self._click(x, y, "right" if cmd.verb == "right" else "left", 2 if cmd.verb == "double" else 1)
        elif cmd.verb == "type":
            await self._type(cmd)
        elif cmd.verb == "press":
            await self._press(cmd.keys)
        elif cmd.verb == "scroll":
            x, y = await self._pixel(cmd.x if cmd.x is not None else 500, cmd.y if cmd.y is not None else 500)
            await self._mouse("mouseWheel", x, y, deltaX=0, deltaY=cmd.amount * 120)
        elif cmd.verb == "drag":
            (x, y), (x2, y2) = await self._pixel(cmd.x, cmd.y), await self._pixel(cmd.x2, cmd.y2)
            await self._mouse("mouseMoved", x, y)
            await self._mouse("mousePressed", x, y, button="left", buttons=1, clickCount=1)
            for i in range(1, 11):
                await self._mouse("mouseMoved", x + (x2 - x) * i / 10, y + (y2 - y) * i / 10, button="left", buttons=1)
            await self._mouse("mouseReleased", x2, y2, button="left", clickCount=1)
        await asyncio.sleep(0.15)
        return self.note

    async def _type(self, cmd: Command) -> None:
        if cmd.element is not None:
            tag = (await self._js(SPOT.replace("(N)", f"({cmd.element})"))).get("tag")
            if tag == "SELECT":
                if wrong := await self._js(SELECT.replace("(N, WANT)", f"({cmd.element}, {json.dumps(cmd.text)})")):
                    raise WebError(wrong)
                return
            await self._click(*await self._spot(cmd))
            await asyncio.sleep(0.15)
            await self._press(("ctrl", "a"))
        if not await self._js(FOCUSED):
            raise WebError("no text field has the caret; type into a numbered field")
        await self._do("Input.insertText", text=cmd.text)

    async def _press(self, keys: tuple[str, ...]) -> None:
        if keys in (("alt", "left"), ("alt", "right")):
            await self._js("history.go(%d)" % (-1 if keys[1] == "left" else 1))
            return
        if keys in (("f5",), ("ctrl", "r")):
            await self._do("Page.reload")
            return
        *mods, main = keys
        if "win" in keys or main in MODS or (main not in KEYS and len(main) > 1) or (
                "ctrl" in mods and main in ("l", "t", "w", "n", "f", "p", "s", "o", "tab")):
            raise WebError("that key does nothing in Takeoff's browser; use browse for another address")
        name, code = KEYS.get(main) or (main, ord(main.upper()))
        bits = sum(MODS[m] for m in mods)
        plain = "\r" if main == "enter" else " " if main == "space" else main if len(main) == 1 else ""
        event = {"key": name, "code": name if len(name) > 1 else "Space" if name == " " else f"Key{name.upper()}" if name.isalpha() else "",
                 "windowsVirtualKeyCode": code, "modifiers": bits}
        text = {"text": plain} if plain and not bits & 3 else {}
        do = {"commands": [EDITING[keys]]} if keys in EDITING else {}
        await self._do("Input.dispatchKeyEvent", type="keyDown" if text else "rawKeyDown", **event, **text, **do)
        await self._do("Input.dispatchKeyEvent", type="keyUp", **event)
