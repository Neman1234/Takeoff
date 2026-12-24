"""Bounded judgments. Everything here is a local heuristic except `risk`, which
can ask a small model when TAKEOFF_DECIDER=model."""

from __future__ import annotations

import asyncio
import re

from ..config import Config
from ..grammar import Command
from ..safety import playing
from .providers import Provider, ProviderError

_VISUAL = re.compile(
    r"\b(see|look|looks|looking|screen|picture|photo|image|icon|colou?r|chart|graph|diagram|video|map|"
    r"drag|draw|describe|what(?:'s| is) (?:this|that|on))\b", re.I)
USABLE = 6  # with fewer named controls than this, the control list is not enough


def needs_image(cfg: Config, task: str, context: dict, turn: int, asked: bool, failed: bool) -> bool:
    if cfg.vision == "never":
        return False
    if cfg.vision == "always" or asked or failed or playing(task):  # a game board is not in the list
        return True
    named = sum(1 for e in context.get("elements", []) if e.get("name"))
    return named < USABLE or (turn == 1 and bool(_VISUAL.search(task)))


RISK_PROMPT = (
    "You judge one step of a desktop agent. Is the step irreversible or high-risk: sending or publishing "
    "something, deleting, paying, entering credentials, changing security settings? "
    "Reply with only a number from 0 (harmless) to 1 (irreversible)."
)


async def risk(cfg: Config, provider: Provider, task: str, cmd: Command) -> float | None:
    """A 0-1 score, or None to rely on the client's rules alone."""
    if cfg.decider != "model" or cmd.verb not in ("click", "double", "right", "press", "drag"):
        return None
    try:
        async with asyncio.timeout(1.5):
            reply = await provider.complete(RISK_PROMPT, f"Task: {task}\nStep: {cmd.public()}", cfg.decider_model)
    except (ProviderError, TimeoutError):
        return None
    m = re.search(r"\d(?:\.\d+)?", reply)
    return min(1.0, float(m[0])) if m else None
