"""Reads and presses controls through Windows UI Automation.

Every method must run on the one executor thread, which owns the COM objects.
A whole window is read with a single cached call, so there is no round trip
per control. Password values are never requested.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import comtypes
import comtypes.client

from ..safety import Target
from . import win32
from .executor import UIAError

comtypes.client.gen_dir = None  # build the wrapper in memory, no files in site-packages
UIA = comtypes.client.GetModule("UIAutomationCore.dll")

P_RECT, P_PID, P_TYPE, P_NAME, P_FOCUS, P_ENABLED, P_ID, P_HELP = 30001, 30002, 30003, 30005, 30008, 30010, 30011, 30013
P_PASSWORD, P_HWND, P_OFFSCREEN = 30019, 30020, 30022
HAS_EXPAND, HAS_INVOKE, HAS_SCROLL, HAS_SELECT, HAS_TOGGLE, HAS_VALUE = 30028, 30031, 30034, 30036, 30041, 30043
P_VALUE, P_READONLY, P_TOGGLED, P_SELECTED, P_EXPANDED = 30045, 30046, 30086, 30079, 30070
CACHED = (P_RECT, P_TYPE, P_NAME, P_FOCUS, P_ENABLED, P_ID, P_HELP, P_PASSWORD, P_HWND, P_OFFSCREEN,
          HAS_EXPAND, HAS_INVOKE, HAS_SCROLL, HAS_SELECT, HAS_TOGGLE, HAS_VALUE,
          P_READONLY, P_TOGGLED, P_SELECTED, P_EXPANDED)

ROLES = {
    50000: "button", 50002: "checkbox", 50003: "combobox", 50004: "edit", 50005: "link", 50007: "listitem",
    50009: "menu", 50011: "menuitem", 50013: "radio", 50015: "slider", 50016: "spinner", 50019: "tab",
    50020: "text", 50024: "treeitem", 50029: "dataitem", 50030: "document", 50031: "splitbutton", 50006: "image",
    50033: "pane", 50032: "window", 50026: "group", 50025: "custom", 50008: "list",
}
ALWAYS = {"button", "checkbox", "combobox", "edit", "link", "menuitem", "radio", "slider", "spinner", "tab",
          "splitbutton", "document"}
MAX_ELEMENTS = 70
MAX_TEXTS = 25


@dataclass
class Element:
    n: int
    role: str
    name: str
    rect: tuple[int, int, int, int]
    com: object = field(repr=False)
    value: str = ""
    password: bool = False
    focused: bool = False
    disabled: bool = False
    state: str = ""
    acts: bool = True
    pressable: bool = False  # can be pressed without the mouse

    @property
    def center(self) -> tuple[int, int]:
        left, top, right, bottom = self.rect
        return (left + right) // 2, (top + bottom) // 2

    def wire(self) -> dict:
        out = {"n": self.n, "role": self.role, "name": self.name}
        for key in ("value", "state"):
            if getattr(self, key):
                out[key] = getattr(self, key)
        for key in ("password", "focused", "disabled"):
            if getattr(self, key):
                out[key] = True
        return out


class Automation:
    def __init__(self):
        comtypes.CoInitializeEx(0)
        self.api = comtypes.CoCreateInstance(
            UIA.CUIAutomation8._reg_clsid_, interface=UIA.IUIAutomation2, clsctx=comtypes.CLSCTX_INPROC_SERVER)
        self.api.ConnectionTimeout = 1500
        self.api.TransactionTimeout = 2500  # an app showing a modal dialog must not hang us
        self.cache = self.api.CreateCacheRequest()
        for prop in CACHED:
            self.cache.AddProperty(prop)
        yes = self.api.CreatePropertyCondition
        self.visible = self.api.CreateAndCondition(self.api.ControlViewCondition, yes(P_OFFSCREEN, False))
        self.elements: list[Element] = []

    # --- reading ---------------------------------------------------------

    def _describe(self, com, n: int = 0) -> Element:
        get = com.GetCachedPropertyValue
        r = com.CachedBoundingRectangle
        role = ROLES.get(com.CachedControlType, "other")
        name = " ".join((com.CachedName or com.CachedHelpText or "").split())
        if not name and role in ("button", "edit", "combobox"):
            name = com.CachedAutomationId or ""
        password = bool(com.CachedIsPassword)
        state = ""
        if get(HAS_TOGGLE):
            state = {0: "off", 1: "on"}.get(get(P_TOGGLED), "")
        elif get(HAS_SELECT) and get(P_SELECTED):
            state = "selected"
        elif get(HAS_EXPAND):
            state = {0: "collapsed", 1: "expanded"}.get(get(P_EXPANDED), "")
        acts = role in ALWAYS or any(get(p) for p in (HAS_INVOKE, HAS_TOGGLE, HAS_SELECT, HAS_EXPAND))
        element = Element(n, role, name[:200], (r.left, r.top, r.right, r.bottom), com, password=password,
                          focused=bool(com.CachedHasKeyboardFocus), disabled=not com.CachedIsEnabled,
                          state=state, acts=acts,
                          pressable=com.CachedIsEnabled and any(
                              get(p) for p in (HAS_INVOKE, HAS_TOGGLE, HAS_SELECT, HAS_EXPAND))
                          and role not in ("edit", "document"))
        if role in ("edit", "combobox", "document") and get(HAS_VALUE) and not password:
            try:
                element.value = str(com.GetCurrentPropertyValue(P_VALUE) or "")[:200]
            except comtypes.COMError:
                pass
        return element

    def snapshot(self, hwnd: int) -> list[Element]:
        """Number the useful on-screen controls of a window. Replaces the last snapshot."""
        self.elements = []
        if not hwnd or not win32.user32.IsWindow(hwnd):
            return []
        try:
            top = self.api.ElementFromHandle(hwnd)
            found = top.FindAllBuildCache(4, self.visible, self.cache)  # 4: descendants
        except (comtypes.COMError, ValueError):
            return []
        bounds = win32.rect(hwnd)
        actions, texts, seen = [], [], set()
        for i in range(min(found.Length, 1500)):
            try:
                e = self._describe(found.GetElement(i))
            except (comtypes.COMError, ValueError):
                continue
            left, top_, right, bottom = e.rect
            cx, cy = e.center
            if right - left < 3 or bottom - top_ < 3 or not (bounds[0] <= cx < bounds[2] and bounds[1] <= cy < bounds[3]):
                continue
            key = (e.role, e.name, left // 4, top_ // 4)
            if key in seen or not (e.name or e.role in ("edit", "document")):
                continue
            seen.add(key)
            if e.acts:
                actions.append(e)
            elif e.role == "text" and len(e.name) > 1:
                texts.append(e)
        labels = {e.name for e in actions}
        texts = [e for e in texts if e.name not in labels][:MAX_TEXTS]
        # Fields matter most, so a long list of links never pushes them out.
        fields = [e for e in actions if e.role in ("edit", "document", "combobox") or e.focused]
        others = [e for e in actions if e not in fields]
        room = MAX_ELEMENTS - len(texts) - len(fields)
        keep = fields[:MAX_ELEMENTS] + others[:max(20, room)] + texts
        keep.sort(key=lambda e: (e.rect[1] // 12, e.rect[0]))
        for n, e in enumerate(keep, 1):
            e.n = n
        self.elements = keep
        return keep

    def get(self, n: int) -> Element:
        if not 1 <= n <= len(self.elements):
            raise UIAError(f"there is no control #{n}")
        old = self.elements[n - 1]
        try:
            fresh = self._describe(old.com.BuildUpdatedCache(self.cache), n)
        except (comtypes.COMError, ValueError):
            raise UIAError(f"control #{n} is gone") from None
        if fresh.name != old.name and old.role not in ("edit", "document", "combobox"):
            raise UIAError(f"control #{n} changed")
        left, top, right, bottom = fresh.rect
        if right <= left or bottom <= top:
            raise UIAError(f"control #{n} is no longer visible")
        return fresh

    def at(self, x: int, y: int) -> Element | None:
        """The control under a point, or its nearest named, pressable parent."""
        try:
            com = self.api.ElementFromPointBuildCache(UIA.tagPOINT(x, y), self.cache)
            walker = self.api.ControlViewWalker
            first = None
            for _ in range(5):
                e = self._describe(com)
                first = first or e
                if e.acts and (e.name or e.role in ("edit", "document")):
                    return e
                if e.role == "window":
                    break
                com = walker.GetParentElementBuildCache(com, self.cache)
                if not com:
                    break
            return first
        except (comtypes.COMError, ValueError):
            return None

    def focused(self) -> Element | None:
        try:
            return self._describe(self.api.GetFocusedElementBuildCache(self.cache))
        except (comtypes.COMError, ValueError):
            return None

    def focused_in(self, hwnd: int) -> Element | None:
        """The focused control if it belongs to this window; for a background
        window, the control that holds its thread's keyboard focus."""
        if win32.foreground() == hwnd:
            return self.focused()
        child = win32.focus_hwnd(hwnd)
        if child:
            try:
                return self._describe(self.api.ElementFromHandleBuildCache(child, self.cache))
            except (comtypes.COMError, ValueError):
                pass
        return next((e for e in self.elements if e.focused), None)

    @staticmethod
    def target(e: Element | None, hwnd: int) -> Target:
        window, process = win32.title(hwnd), win32.process_name(hwnd)
        if e is None:
            return Target(window=window, process=process)
        return Target(e.name, e.role, e.password, window, process)

    # --- acting without the mouse ----------------------------------------

    def _pattern(self, e: Element, pattern_id: int, interface):
        raw = e.com.GetCurrentPattern(pattern_id)
        if not raw:
            raise UIAError(f'"{e.name}" does not support this')
        return raw.QueryInterface(interface)

    def invoke(self, e: Element) -> None:
        if e.disabled:
            raise UIAError(f'"{e.name}" is disabled')
        get = e.com.GetCachedPropertyValue
        try:
            if get(HAS_INVOKE):
                self._pattern(e, 10000, UIA.IUIAutomationInvokePattern).Invoke()
            elif get(HAS_TOGGLE):
                self._pattern(e, 10015, UIA.IUIAutomationTogglePattern).Toggle()
            elif get(HAS_SELECT):
                self._pattern(e, 10010, UIA.IUIAutomationSelectionItemPattern).Select()
            elif get(HAS_EXPAND):
                expand = self._pattern(e, 10005, UIA.IUIAutomationExpandCollapsePattern)
                expand.Collapse() if expand.CurrentExpandCollapseState == 1 else expand.Expand()
            elif e.role in ("edit", "document", "combobox"):
                e.com.SetFocus()
            else:
                raise UIAError(f'"{e.name or e.role}" cannot be pressed in the background; use Drive mode')
        except comtypes.COMError as error:
            # A press that opens a modal dialog returns only when the dialog closes.
            if error.hresult & 0xFFFFFFFF not in (0x80131505, 0x80040201):
                raise UIAError(f'"{e.name}" refused the press') from None

    def set_value(self, e: Element, text: str) -> None:
        if e.disabled or e.com.GetCachedPropertyValue(P_READONLY) and e.com.GetCachedPropertyValue(HAS_VALUE):
            raise UIAError(f'"{e.name}" is read-only')
        if not e.com.GetCachedPropertyValue(HAS_VALUE):
            raise UIAError("no value")
        try:
            pattern = self._pattern(e, 10002, UIA.IUIAutomationValuePattern)
            if e.role == "document":  # never wipe a document
                text = (pattern.CurrentValue or "") + text
            pattern.SetValue(text)
        except comtypes.COMError:
            raise UIAError(f'"{e.name}" refused the text') from None

    def scroll(self, e: Element | None, hwnd: int, notches: int) -> None:
        """Scroll the nearest scrollable control, by pages of about five notches."""
        condition = self.api.CreatePropertyCondition(HAS_SCROLL, True)
        candidates = []
        try:
            com = e.com if e else None
            walker = self.api.ControlViewWalker
            for _ in range(12):
                if not com:
                    break
                if com.GetCurrentPropertyValue(HAS_SCROLL):
                    candidates.append(com)
                com = walker.GetParentElement(com)
            found = self.api.ElementFromHandle(hwnd).FindAll(4, condition)
            candidates += [found.GetElement(i) for i in range(min(found.Length, 10))]
            for com in candidates:
                pattern = com.GetCurrentPattern(10004).QueryInterface(UIA.IUIAutomationScrollPattern)
                if pattern.CurrentVerticallyScrollable:
                    large = abs(notches) >= 5
                    amount = (3 if large else 4) if notches > 0 else (0 if large else 1)
                    for _ in range(max(1, abs(notches) // 5) if large else abs(notches)):
                        pattern.Scroll(2, amount)  # 2: no horizontal scroll
                    return
        except (comtypes.COMError, ValueError):
            pass
        raise UIAError("nothing here scrolls in the background; use Drive mode")
