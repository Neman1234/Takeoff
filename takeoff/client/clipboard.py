"""Borrows the clipboard for one paste, then puts back what the user had on it."""

from __future__ import annotations

import ctypes
import re
import time
from contextlib import contextmanager
from ctypes import wintypes as w

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
for _dll, _name, _args, _res in (
    (user32, "OpenClipboard", [w.HWND], w.BOOL), (user32, "CloseClipboard", [], w.BOOL),
    (user32, "EmptyClipboard", [], w.BOOL), (user32, "EnumClipboardFormats", [w.UINT], w.UINT),
    (user32, "GetClipboardData", [w.UINT], w.HANDLE), (user32, "SetClipboardData", [w.UINT, w.HANDLE], w.HANDLE),
    (user32, "RegisterClipboardFormatW", [w.LPCWSTR], w.UINT), (user32, "GetClipboardSequenceNumber", [], w.DWORD),
    (kernel32, "GlobalAlloc", [w.UINT, ctypes.c_size_t], w.HGLOBAL), (kernel32, "GlobalFree", [w.HGLOBAL], w.HGLOBAL),
    (kernel32, "GlobalLock", [w.HGLOBAL], ctypes.c_void_p), (kernel32, "GlobalUnlock", [w.HGLOBAL], w.BOOL),
    (kernel32, "GlobalSize", [w.HGLOBAL], ctypes.c_size_t),
):
    _fn = getattr(_dll, _name)
    _fn.argtypes, _fn.restype = _args, _res

TEXT = 13
NOT_MEMORY = {2, 3, 9, 14, 0x80, 0x82, 0x83, 0x8E}  # picture handles; Windows remakes them from the rest
MAX_KEEP = 100 * 1024 * 1024


@contextmanager
def _open():
    for _ in range(50):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        raise RuntimeError("another program is holding the clipboard")
    try:
        yield
    finally:
        user32.CloseClipboard()


def _read(kind: int) -> bytes | None:
    handle = user32.GetClipboardData(kind)
    size = kernel32.GlobalSize(handle) if handle else 0
    at = kernel32.GlobalLock(handle) if 0 < size <= MAX_KEEP else None
    if not at:
        return None
    try:
        return ctypes.string_at(at, size)
    finally:
        kernel32.GlobalUnlock(handle)


def read_all() -> dict[int, bytes]:
    out, kind = {}, 0
    with _open():
        while kind := user32.EnumClipboardFormats(kind):
            if kind not in NOT_MEMORY and not 0x300 <= kind <= 0x3FF and (data := _read(kind)) is not None:
                out[kind] = data
    return out


def write_all(items: dict[int, bytes]) -> None:
    with _open():
        user32.EmptyClipboard()
        for kind, data in items.items():
            handle = kernel32.GlobalAlloc(0x2, max(1, len(data)))
            at = kernel32.GlobalLock(handle)
            ctypes.memmove(at, data, len(data))
            kernel32.GlobalUnlock(handle)
            if not user32.SetClipboardData(kind, handle):
                kernel32.GlobalFree(handle)


def text() -> str:
    with _open():
        data = _read(TEXT)
    return data.decode("utf-16-le", "ignore").split("\0")[0] if data else ""


def html_format(fragment: str) -> bytes:
    """Wrap HTML the way Windows wants it: with byte offsets in front."""
    head = "Version:0.9\r\nStartHTML:{:010d}\r\nEndHTML:{:010d}\r\nStartFragment:{:010d}\r\nEndFragment:{:010d}\r\n"
    before, after = b"<html><body><!--StartFragment-->", b"<!--EndFragment--></body></html>"
    data, start = fragment.encode("utf-8"), len(head.format(0, 0, 0, 0))
    first = start + len(before)
    return (head.format(start, first + len(data) + len(after), first, first + len(data)).encode()
            + before + data + after)


def put_html(fragment: str) -> None:
    plain = re.sub(r"<[^>]+>", "", re.sub(r"</(?:p|h\d|li|tr)>", "\n", fragment)).replace("&nbsp;", " ")
    register = user32.RegisterClipboardFormatW
    write_all({register("HTML Format"): html_format(fragment), TEXT: plain.encode("utf-16-le") + b"\0\0",
               # Keep it out of the clipboard history (Win+V) and other clipboard tools.
               register("ExcludeClipboardContentFromMonitorProcessing"): b"\0"})


class Borrowed:
    """`with Borrowed() as c:` restores the user's clipboard at the end, unless
    they copied something themselves meanwhile."""

    def __enter__(self) -> "Borrowed":
        self.kept = read_all()
        self._ours = user32.GetClipboardSequenceNumber()
        return self

    def put(self, fragment: str) -> None:
        put_html(fragment)
        self.mine()

    def mine(self) -> None:
        """The clipboard as it is now came from Takeoff."""
        self._ours = user32.GetClipboardSequenceNumber()

    def __exit__(self, *_) -> None:
        if user32.GetClipboardSequenceNumber() == self._ours:
            write_all(self.kept)
