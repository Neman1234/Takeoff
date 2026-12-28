"""Thin ctypes layer over the Win32 calls Takeoff needs."""

from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes as w

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
gdi32 = ctypes.WinDLL("gdi32")

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("mouseData", w.DWORD), ("dwFlags", w.DWORD),
                ("time", w.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", w.WORD), ("wScan", w.WORD), ("dwFlags", w.DWORD), ("time", w.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", w.DWORD), ("u", _INPUTUNION)]


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("flags", w.DWORD), ("hwndActive", w.HWND), ("hwndFocus", w.HWND),
                ("hwndCapture", w.HWND), ("hwndMenuOwner", w.HWND), ("hwndMoveSize", w.HWND),
                ("hwndCaret", w.HWND), ("rcCaret", w.RECT)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.UINT), ("dwTime", w.DWORD)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG), ("biPlanes", w.WORD),
                ("biBitCount", w.WORD), ("biCompression", w.DWORD), ("biSizeImage", w.DWORD),
                ("biXPelsPerMeter", w.LONG), ("biYPelsPerMeter", w.LONG), ("biClrUsed", w.DWORD),
                ("biClrImportant", w.DWORD)]


WNDENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

_SIGNATURES = {
    "SendInput": ([w.UINT, ctypes.POINTER(INPUT), ctypes.c_int], w.UINT),
    "GetForegroundWindow": ([], w.HWND),
    "SetForegroundWindow": ([w.HWND], w.BOOL),
    "IsWindow": ([w.HWND], w.BOOL),
    "IsWindowVisible": ([w.HWND], w.BOOL),
    "IsIconic": ([w.HWND], w.BOOL),
    "ShowWindow": ([w.HWND, ctypes.c_int], w.BOOL),
    "GetWindowTextW": ([w.HWND, w.LPWSTR, ctypes.c_int], ctypes.c_int),
    "GetWindowThreadProcessId": ([w.HWND, ctypes.POINTER(w.DWORD)], w.DWORD),
    "GetWindowRect": ([w.HWND, ctypes.POINTER(w.RECT)], w.BOOL),
    "WindowFromPoint": ([w.POINT], w.HWND),
    "GetAncestor": ([w.HWND, w.UINT], w.HWND),
    "GetCursorPos": ([ctypes.POINTER(w.POINT)], w.BOOL),
    "SetCursorPos": ([ctypes.c_int, ctypes.c_int], w.BOOL),
    "MonitorFromWindow": ([w.HWND, w.DWORD], w.HMONITOR),
    "GetMonitorInfoW": ([w.HMONITOR, ctypes.POINTER(MONITORINFO)], w.BOOL),
    "GetGUIThreadInfo": ([w.DWORD, ctypes.POINTER(GUITHREADINFO)], w.BOOL),
    "PostMessageW": ([w.HWND, w.UINT, w.WPARAM, w.LPARAM], w.BOOL),
    "GetAsyncKeyState": ([ctypes.c_int], ctypes.c_short),
    "MapVirtualKeyW": ([w.UINT, w.UINT], w.UINT),
    "VkKeyScanW": ([w.WCHAR], ctypes.c_short),
    "EnumWindows": ([WNDENUMPROC, w.LPARAM], w.BOOL),
    "SetWindowDisplayAffinity": ([w.HWND, w.DWORD], w.BOOL),
    "GetWindowLongPtrW": ([w.HWND, ctypes.c_int], ctypes.c_ssize_t),
    "SetWindowLongPtrW": ([w.HWND, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_ssize_t),
    "SetProcessDpiAwarenessContext": ([ctypes.c_void_p], w.BOOL),
    "RegisterHotKey": ([w.HWND, ctypes.c_int, w.UINT, w.UINT], w.BOOL),
    "UnregisterHotKey": ([w.HWND, ctypes.c_int], w.BOOL),
    "PeekMessageW": ([ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT], w.BOOL),
    "SetWindowPos": ([w.HWND, ctypes.c_ssize_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT], w.BOOL),
    "GetSystemMetrics": ([ctypes.c_int], ctypes.c_int),
    "GetLastInputInfo": ([ctypes.POINTER(LASTINPUTINFO)], w.BOOL),
    "IsHungAppWindow": ([w.HWND], w.BOOL),
    "GetWindowDC": ([w.HWND], w.HDC),
    "ReleaseDC": ([w.HWND, w.HDC], ctypes.c_int),
    "PrintWindow": ([w.HWND, w.HDC, w.UINT], w.BOOL),
}
_GDI = {
    "CreateCompatibleDC": ([w.HDC], w.HDC),
    "CreateCompatibleBitmap": ([w.HDC, ctypes.c_int, ctypes.c_int], w.HBITMAP),
    "SelectObject": ([w.HDC, w.HGDIOBJ], w.HGDIOBJ),
    "DeleteObject": ([w.HGDIOBJ], w.BOOL),
    "DeleteDC": ([w.HDC], w.BOOL),
    "GetDIBits": ([w.HDC, w.HBITMAP, w.UINT, w.UINT, ctypes.c_void_p, ctypes.c_void_p, w.UINT], ctypes.c_int),
}
for _dll, _table in ((user32, _SIGNATURES), (gdi32, _GDI)):
    for _name, (_args, _res) in _table.items():
        _fn = getattr(_dll, _name)
        _fn.argtypes, _fn.restype = _args, _res
kernel32.GetTickCount.restype = w.DWORD

kernel32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
kernel32.OpenProcess.restype = w.HANDLE
kernel32.CloseHandle.argtypes = [w.HANDLE]
kernel32.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
dwmapi.DwmGetWindowAttribute.argtypes = [w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD]

VK = {
    "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "insert": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25,
    "right": 0x27, "ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}
_EXTENDED = {"delete", "insert", "home", "end", "pageup", "pagedown", "up", "down", "left", "right", "win"}
KEYUP, UNICODE, EXTENDED = 0x2, 0x4, 0x1


def set_dpi_aware() -> None:
    """Per-monitor v2, so every coordinate is a physical pixel."""
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))


# --- input -----------------------------------------------------------------

sent_tick = 0  # when Takeoff last sent input, on the clock of last_input_tick()


def _mark() -> None:
    global sent_tick
    sent_tick = kernel32.GetTickCount()


def last_input_tick() -> int:
    """When Windows last saw any input, from the user or from a program."""
    info = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
    user32.GetLastInputInfo(ctypes.byref(info))
    return info.dwTime


def _send(*events: INPUT) -> None:
    array = (INPUT * len(events))(*events)
    _mark()
    if user32.SendInput(len(events), array, ctypes.sizeof(INPUT)) != len(events):
        raise OSError("Windows blocked the input (is an administrator window in front?)")


def _key(vk: int, flags: int = 0) -> INPUT:
    event = INPUT(type=1)
    event.u.ki = KEYBDINPUT(vk, user32.MapVirtualKeyW(vk, 0), flags, 0, 0)
    return event


def vk_of(key: str) -> tuple[int, bool]:
    """(virtual key, needs shift) on the current keyboard layout."""
    if key in VK:
        return VK[key], False
    scan = user32.VkKeyScanW(key)
    if scan == -1:
        raise OSError(f"your keyboard layout has no key for {key!r}")
    return scan & 0xFF, bool(scan & 0x100)


def press(keys: tuple[str, ...]) -> None:
    down = []
    for key in keys:
        vk, shift = vk_of(key)
        if shift and "shift" not in keys:
            down.append(_key(VK["shift"]))
        down.append(_key(vk, EXTENDED if key in _EXTENDED else 0))
    ups = [_key(e.u.ki.wVk, e.u.ki.dwFlags | KEYUP) for e in reversed(down)]
    try:
        _send(*down)
    finally:
        _send(*ups)


def type_char(ch: str) -> None:
    if ch in "\n\t":
        press(("enter",) if ch == "\n" else ("tab",))
        return
    data = ch.encode("utf-16-le")
    events = []
    for i in range(0, len(data), 2):
        unit = int.from_bytes(data[i:i + 2], "little")
        for flags in (UNICODE, UNICODE | KEYUP):
            event = INPUT(type=1)
            event.u.ki = KEYBDINPUT(0, unit, flags, 0, 0)
            events.append(event)
    _send(*events)


def modifiers_held() -> bool:
    return any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in (0x10, 0x11, 0x12, 0x5B, 0x5C))


def buttons_held() -> bool:
    return any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in (1, 2, 4))


def mouse(flags: int, data: int = 0) -> None:
    event = INPUT(type=0)
    event.u.mi = MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, 0)
    _send(event)


BUTTONS = {"left": (0x2, 0x4), "right": (0x8, 0x10)}


def button(which: str) -> None:
    down, up = BUTTONS[which]
    if user32.GetSystemMetrics(23):  # the user swapped the buttons
        down, up = BUTTONS["right" if which == "left" else "left"]
    mouse(down)
    time.sleep(0.02)
    mouse(up)


def wheel(notches: int) -> None:
    """Positive scrolls down."""
    mouse(0x800, -120 * notches)


def cursor() -> tuple[int, int]:
    p = w.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def move(x: int, y: int) -> None:
    _mark()
    user32.SetCursorPos(x, y)


# --- windows ---------------------------------------------------------------

def foreground() -> int:
    return user32.GetForegroundWindow() or 0


def title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(300)
    user32.GetWindowTextW(hwnd, buf, 300)
    return buf.value


def pid(hwnd: int) -> int:
    out = w.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(out))
    return out.value


def process_name(hwnd: int) -> str:
    handle = kernel32.OpenProcess(0x1000, False, pid(hwnd))
    if not handle:
        return ""
    try:
        size = w.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        ok = kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
        return os.path.basename(buf.value).lower() if ok else ""
    finally:
        kernel32.CloseHandle(handle)


def root(hwnd: int) -> int:
    return user32.GetAncestor(hwnd, 2) or 0


def window_at(x: int, y: int) -> int:
    hwnd = user32.WindowFromPoint(w.POINT(x, y))
    return root(hwnd) if hwnd else 0


def _owner(hwnd: int) -> int:
    return user32.GetAncestor(hwnd, 3) or hwnd


def same_window(a: int, b: int) -> bool:
    """True if `a` is window `b`, or a dialog, menu or list that belongs to it.
    Two windows of one program, such as two browser windows, are not the same."""
    if not a or not b:
        return False
    if a == b:
        return True
    if _owner(a) != a or _owner(b) != b:
        return _owner(a) == _owner(b)
    # Menus and lists may have no owner; what tells them from a window is the missing title bar.
    return pid(a) == pid(b) and user32.GetWindowLongPtrW(a, -16) & 0xC00000 != 0xC00000


def moving(hwnd: int) -> bool:
    """The user is dragging this window or its edge right now."""
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    thread = user32.GetWindowThreadProcessId(hwnd, None)
    return bool(thread and user32.GetGUIThreadInfo(thread, ctypes.byref(info)) and info.flags & 0x2)


def covered(hwnd: int) -> bool:
    """Some other program's or window's picture is on top of part of this window."""
    box = rect(hwnd)
    for other in top_windows():
        if other == hwnd:
            return False
        if pid(other) == os.getpid() or same_window(other, hwnd) or user32.GetWindowLongPtrW(other, -20) & 0x20:
            continue  # ours are never in screenshots; click-through ones are decoration
        r = rect(other)
        if min(r[2], box[2]) - max(r[0], box[0]) > 8 and min(r[3], box[3]) - max(r[1], box[1]) > 8:
            return True
    return False


def picture(hwnd: int) -> tuple[int, int, bytes] | None:
    """(width, height, BGRX pixels) of a window's visible frame, even while covered."""
    if user32.IsIconic(hwnd) or user32.IsHungAppWindow(hwnd):
        return None
    full, box = w.RECT(), rect(hwnd)
    user32.GetWindowRect(hwnd, ctypes.byref(full))
    width, height = full.right - full.left, full.bottom - full.top
    if width <= 0 or height <= 0:
        return None
    screen = user32.GetWindowDC(hwnd)
    memory = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateCompatibleBitmap(screen, width, height)
    old = gdi32.SelectObject(memory, bitmap)
    try:
        if not user32.PrintWindow(hwnd, memory, 2):  # 2: also what is drawn by the graphics card
            return None
        gdi32.SelectObject(memory, old)
        x, y = box[0] - full.left, box[1] - full.top
        wide, high = min(box[2] - box[0], width - x), min(box[3] - box[1], height - y)
        header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), width, -height, 1, 32)
        pixels = ctypes.create_string_buffer(width * height * 4)
        if x < 0 or y < 0 or not gdi32.GetDIBits(memory, bitmap, 0, height, pixels, ctypes.byref(header), 0):
            return None
        rows = memoryview(pixels)
        return wide, high, b"".join(
            rows[((y + i) * width + x) * 4:((y + i) * width + x + wide) * 4] for i in range(high))
    finally:
        gdi32.SelectObject(memory, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory)
        user32.ReleaseDC(hwnd, screen)


def rect(hwnd: int) -> tuple[int, int, int, int]:
    r = w.RECT()
    # The visible frame, without the invisible resize border.
    if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def monitor_rect(hwnd: int) -> tuple[int, int, int, int]:
    """The monitor showing this window (the primary one for no window)."""
    handle = user32.MonitorFromWindow(hwnd, 1 if not hwnd else 2)
    info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    user32.GetMonitorInfoW(handle, ctypes.byref(info))
    r = info.rcMonitor
    return r.left, r.top, r.right, r.bottom


def top_windows() -> list[int]:
    """Visible, uncloaked top-level windows, front to back."""
    found: list[int] = []

    @WNDENUMPROC
    def visit(hwnd, _):
        cloaked = w.DWORD()
        dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)
        if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd) and not cloaked.value:
            found.append(hwnd)
        return True

    user32.EnumWindows(visit, 0)
    return found


TASKBAR = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow",
           "TopLevelWindowForOverflowXamlIsland"}


DESKTOP = {"Progman", "WorkerW"}


def class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(w.HWND(hwnd), buf, 256)
    return buf.value


def is_taskbar(hwnd: int) -> bool:
    """The taskbar or its tray pop-up: in front after a click there, but never what a task is about."""
    return class_name(hwnd) in TASKBAR


def is_desktop(hwnd: int) -> bool:
    return class_name(hwnd) in DESKTOP


def app_window(own_pid: int) -> int:
    """The frontmost ordinary app window, or 0."""
    for hwnd in top_windows():
        topmost = user32.GetWindowLongPtrW(hwnd, -20) & 0x8
        left, top, right, bottom = rect(hwnd)
        if (not topmost and title(hwnd) and right > left and bottom > top and pid(hwnd) != own_pid
                and not is_desktop(hwnd)):
            return hwnd
    return 0


def focus_hwnd(hwnd: int) -> int:
    """The child of this window's thread that has keyboard focus."""
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    if user32.GetGUIThreadInfo(user32.GetWindowThreadProcessId(hwnd, None), ctypes.byref(info)):
        return info.hwndFocus or info.hwndCaret or 0
    return 0


def activate(hwnd: int) -> bool:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)
    if foreground() != hwnd:
        user32.SetForegroundWindow(hwnd)
        if foreground() != hwnd:
            # Windows only lets a process that just had input change the foreground
            # window. A zero-distance mouse event counts as input and does nothing.
            mouse(0x1)
            user32.SetForegroundWindow(hwnd)
        time.sleep(0.05)
    return foreground() == hwnd


def place_overlay(hwnd: int, x: int, y: int) -> None:
    """Move a window in physical pixels, on top, without activating it."""
    user32.SetWindowPos(hwnd, -1, x, y, 0, 0, 0x1 | 0x10)


def step_behind(hwnd: int, other: int) -> bool:
    """Put our window just below another one it covers, same size and place.
    False if it was not in the way."""
    if not (hwnd and other and hwnd != other and user32.IsWindow(other)) or user32.IsIconic(other):
        return False
    order = top_windows()
    if hwnd not in order or other not in order or order.index(hwnd) > order.index(other):
        return False
    a, b = rect(hwnd), rect(other)
    if a[0] >= b[2] or b[0] >= a[2] or a[1] >= b[3] or b[1] >= a[3]:
        return False
    # No resize, no move, no activation; do not wait for the window's own thread.
    user32.SetWindowPos(hwnd, other, 0, 0, 0, 0, 0x1 | 0x2 | 0x10 | 0x4000)
    return True


def step_forward(hwnd: int) -> None:
    """Bring our window to the top, restored if minimized, without taking the focus."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 4)
    for after in (-1, -2):  # topmost and back: the way past the limits on background programs
        user32.SetWindowPos(hwnd, after, 0, 0, 0, 0, 0x1 | 0x2 | 0x10)


def put_away(hwnd: int, x: int) -> None:
    """Off the screen, the taskbar and Alt+Tab, but still a visible window to its own program."""
    style = user32.GetWindowLongPtrW(hwnd, -20)
    user32.SetWindowLongPtrW(hwnd, -20, (style | 0x80 | 0x08000000) & ~0x40000)  # TOOLWINDOW, NOACTIVATE, not APPWINDOW
    user32.SetWindowPos(hwnd, 1, x, 0, 0, 0, 0x1 | 0x10 | 0x20)


def _other_monitor(hwnd: int) -> tuple[int, int, int, int]:
    """A monitor without this window if there is one, else the one with it."""
    found = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(w.RECT), ctypes.c_void_p)

    def each(_m, _dc, r, _p):
        found.append((r[0].left, r[0].top, r[0].right, r[0].bottom))
        return 1

    ctypes.windll.user32.EnumDisplayMonitors(None, None, proc(each), None)
    own = monitor_rect(hwnd)
    return next((m for m in found if m != own), own)


def bring_back(hwnd: int, front: bool = True) -> None:
    """Undo put_away. Without `front` it is seen, but the keyboard stays where it is."""
    style = user32.GetWindowLongPtrW(hwnd, -20)
    user32.ShowWindow(hwnd, 0)  # the taskbar only notices the change while it is hidden
    user32.SetWindowLongPtrW(hwnd, -20, (style & ~(0x80 | 0x08000000)) | 0x40000)
    left, top, right, bottom = monitor_rect(0) if front else _other_monitor(foreground())
    wide, high = min(1500, (right - left) * 9 // 10), min(1000, (bottom - top) * 85 // 100)
    x, y = (left + right - wide) // 2, top + (bottom - top - high) // 3
    user32.SetWindowPos(hwnd, 0, x, y, wide, high, 0x10 | 0x20)
    user32.ShowWindow(hwnd, 5 if front else 8)  # 8: without activating it
    if front:
        activate(hwnd)
    else:  # Windows raises a window of a program in the background only this way
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x1 | 0x2 | 0x10)
        user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x1 | 0x2 | 0x10)
    for _ in range(6):  # a monitor with another scale resizes it a moment after it arrives
        time.sleep(0.05)
        user32.SetWindowPos(hwnd, 0, x, y, wide, high, 0x4 | 0x10)


def click_through(hwnd: int) -> None:
    style = user32.GetWindowLongPtrW(hwnd, -20)
    user32.SetWindowLongPtrW(hwnd, -20, style | 0x08000000 | 0x80 | 0x80000 | 0x20)


def hide_from_capture(hwnd: int, hidden: bool = True) -> None:
    user32.SetWindowDisplayAffinity(hwnd, 0x11 if hidden else 0)


def never_activate(hwnd: int) -> None:
    style = user32.GetWindowLongPtrW(hwnd, -20)
    user32.SetWindowLongPtrW(hwnd, -20, style | 0x08000000 | 0x80)  # NOACTIVATE | TOOLWINDOW
