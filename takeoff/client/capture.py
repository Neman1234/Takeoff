"""Change-gated screen stream. Frames stay in memory and are only passed on when
the picture changed (or when a turn asks for a fresh one)."""

from __future__ import annotations

import io
import logging
import threading
import time
from typing import Callable

import mss
from PIL import Image, ImageChops, ImageDraw, ImageStat

from . import win32

log = logging.getLogger("takeoff.capture")
THUMB = (96, 60)
THRESHOLD = 1.5  # mean gray difference, 0-255
LOCAL_CHANGE = 40  # a small spot changing this much also counts (a menu, a caret does not)
MAX_EDGE = 1280
IDLE_FPS, ACTIVE_FPS = 2.0, 10.0
SECRET_APPS = {"1password.exe", "bitwarden.exe", "keepassxc.exe", "keepass.exe", "dashlane.exe", "lastpass.exe",
               "proton pass.exe", "protonpass.exe", "credentialuibroker.exe", "nordpass.exe"}


def differs(a: Image.Image | None, b: Image.Image) -> bool:
    if a is None:
        return True
    diff = ImageChops.difference(a, b)
    if ImageStat.Stat(diff).mean[0] >= THRESHOLD:
        return True
    return sum(diff.histogram()[LOCAL_CHANGE:]) >= 12  # of 5760 thumbnail pixels


def encode(image: Image.Image) -> bytes:
    image = image.copy()
    image.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.BILINEAR)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=70)
    return out.getvalue()


def secret_rects(bounds: tuple[int, int, int, int]) -> list[tuple[int, int, int, int]]:
    """Password-manager windows, in coordinates of the captured monitor."""
    out = []
    for hwnd in win32.top_windows():
        if win32.process_name(hwnd) in SECRET_APPS:
            left, top, right, bottom = win32.rect(hwnd)
            out.append((left - bounds[0], top - bounds[1], right - bounds[0], bottom - bounds[1]))
    return out


def uncover(image: Image.Image, hwnd: int, bounds: tuple[int, int, int, int]) -> Image.Image:
    """The screen with this window drawn over whatever covers it."""
    if not win32.covered(hwnd) or win32.process_name(hwnd) in SECRET_APPS:
        return image
    left, top, _, _ = win32.rect(hwnd)
    if (shot := win32.picture(hwnd)) is None:
        return image
    image = image.copy()
    image.paste(Image.frombuffer("RGB", shot[:2], shot[2], "raw", "BGRX"), (left - bounds[0], top - bounds[1]))
    return image


class Capture(threading.Thread):
    def __init__(self, on_frame: Callable[[bytes], None]):
        super().__init__(name="capture", daemon=True)
        self.on_frame = on_frame
        self.bounds = win32.monitor_rect(0)
        self.active = False
        self.window = 0  # shown as if in front, so a task sees its own window and not what covers it
        self.changed_at = 0.0  # monotonic time of the last visible change
        self._stop_event = threading.Event()
        self._wake = threading.Event()
        self._fresh = threading.Event()
        self._force = False

    def follow(self, hwnd: int) -> None:
        """Capture the monitor that shows this window."""
        self.bounds = win32.monitor_rect(hwnd)

    def stop(self) -> None:
        self._stop_event.set()
        self._wake.set()

    def refresh(self, timeout: float = 1.0) -> bool:
        """Capture now and wait until the frame was handed over."""
        self._fresh.clear()
        self._force = True
        self._wake.set()
        return self._fresh.wait(timeout)

    def run(self) -> None:
        last: Image.Image | None = None
        last_bounds = None
        with mss.mss() as grabber:
            while not self._stop_event.is_set():
                started = time.monotonic()
                force, self._force = self._force, False
                self._wake.clear()
                try:
                    bounds = self.bounds
                    left, top, right, bottom = bounds
                    shot = grabber.grab({"left": left, "top": top, "width": right - left, "height": bottom - top})
                    image = Image.frombuffer("RGB", shot.size, bytes(shot.bgra), "raw", "BGRX")
                    hidden = secret_rects(bounds)
                    if hidden:
                        image = image.copy()
                        draw = ImageDraw.Draw(image)
                        for box in hidden:
                            if box[2] > box[0] and box[3] > box[1]:
                                draw.rectangle(box, fill="black")
                    if self.window:
                        image = uncover(image, self.window, bounds)
                    # Shrink by a whole factor first: much faster than one big resize.
                    thumb = image.reduce(8).convert("L").resize(THUMB, Image.Resampling.BOX)
                    if bounds != last_bounds or differs(last, thumb):
                        self.changed_at = time.monotonic()
                        last, last_bounds = thumb, bounds
                        self.on_frame(encode(image))
                    elif force:
                        self.on_frame(encode(image))
                except Exception as e:  # e.g. the lock screen or a display change
                    log.debug("no frame: %s", e)
                    last = None
                if force:
                    self._fresh.set()
                fps = ACTIVE_FPS if self.active else IDLE_FPS
                self._wake.wait(max(0.01, 1 / fps - (time.monotonic() - started)))
