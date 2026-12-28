"""The safety gate. Runs in the client, right before a command executes, so it
judges the real control under the action and not only what the model claims.

A model's risk score can only add a confirmation, never remove one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .grammar import POINTING, Command

ALLOW, CONFIRM, DENY = "allow", "confirm", "deny"

RISKY = re.compile(
    r"\b(send(?:s|ing)?|submit(?:s|ting)?|repl(?:y|ies|ying)|forward(?:s|ing)?|publish(?:es|ing)?|"
    r"post(?:s|ing)?|tweet(?:s|ing)?|share|delet(?:e|es|ing|ion)|remov(?:e|es|ing|al)|eras(?:e|es|ing)|"
    r"discard|trash|recycle|empty|permanently|uninstall(?:s|ing)?|format|reset|wipe|overwrite|replace all|"
    r"buy(?:s|ing)?|purchas(?:e|es|ing)|pay(?:s|ing)?|payments?|checkout|check out|place (?:\w+ )?order|"
    r"order now|book now|transfer(?:s|ring)?|donate|bid|subscribe|unsubscribe|confirm|authorize|approve|"
    r"passwords?|passcode|pin|credentials?|api key|secret|sign[\s-]*in|log[\s-]*in|sign[\s-]*out|log[\s-]*out|"
    r"close account|deactivate|install|shut ?down|restart|"
    r"enviar|eliminar|borrar|pagar|comprar|envoyer|supprimer|payer|acheter|senden|löschen|bezahlen|kaufen)\b",
    re.I,
)
SENSITIVE_FIELD = re.compile(
    r"\b(password|passcode|passphrase|pin|cvv|cvc|security code|card number|iban|routing|ssn|"
    r"social security|one[- ]time|verification code|2fa|api key|secret|token)\b", re.I)
MESSAGE_FIELD = re.compile(r"\b(message|reply|comment|compose|chat|tweet|post|write a)\b", re.I)
SEARCH_FIELD = re.compile(r"\b(search|address|find|url|filter)\b", re.I)
CHAT_APPS = {"slack.exe", "discord.exe", "ms-teams.exe", "teams.exe", "whatsapp.exe", "whatsapp.root.exe",
             "telegram.exe", "signal.exe", "outlook.exe", "olk.exe", "thunderbird.exe", "messenger.exe"}
SHELLS = {"windowsterminal.exe", "cmd.exe", "powershell.exe", "pwsh.exe", "conhost.exe", "openconsole.exe",
          "wezterm-gui.exe", "alacritty.exe", "mintty.exe", "regedit.exe"}
DESTRUCTIVE_SHELL = re.compile(
    r"\brm\s+-\w*[rf]|\bdel\s+/|\brmdir\s+/s|\brd\s+/s|remove-item\b.*-recurse|\bformat(?:-volume)?\s+\w:?|"
    r"\bdiskpart\b|\breg\s+delete\b|\bcipher\s+/w|vssadmin\s+delete|\bbcdedit\b|"
    r"\|\s*(?:iex|invoke-expression|sh|bash)\b|\biex\s*\(|-enc(?:odedcommand)?\s", re.I)
EDIT_ROLES = {"edit", "document", "combobox"}

ASK_KEYS = {
    ("alt", "f4"): "close the window", ("ctrl", "w"): "close the tab or window",
    ("ctrl", "f4"): "close the tab", ("ctrl", "shift", "w"): "close the window",
    ("ctrl", "q"): "quit the app", ("ctrl", "enter"): "send or submit",
    ("ctrl", "shift", "enter"): "send or submit", ("alt", "s"): "send",
    ("shift", "delete"): "permanently delete", ("ctrl", "d"): "delete or bookmark",
    ("ctrl", "shift", "delete"): "clear data", ("win", "r"): "open the Run box",
    ("win", "x"): "open the system menu", ("win", "l"): "lock the PC",
}


# Code run in a page's developer tools can act as the signed-in user, so Takeoff
# never opens or uses them. Only where these keys mean that: F12 is Save As in
# Word, and Ctrl+Shift+C is Copy in a terminal.
BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "arc.exe",
            "chromium.exe", "iexplore.exe", "zen.exe", "librewolf.exe", "comet.exe"}
FIREFOX = {"firefox.exe", "zen.exe", "librewolf.exe"}  # Ctrl+Shift+K is its console
DEVTOOLS_KEYS = {("f12",), ("ctrl", "shift", "i"), ("ctrl", "shift", "j"), ("ctrl", "shift", "c"),
                 ("shift", "f12")}
_DEVTOOLS_ITEM = re.compile(r"^\s*(?:inspect(?: element)?|(?:web )?developer tools|devtools|(?:browser|javascript|web) console)\b", re.I)
_DEVTOOLS_OPEN = re.compile(r"^\s*(?:devtools|developer tools)\s*(?:[-–—]\s|$)", re.I)  # the title of its own window
_CONSOLE = re.compile(r"\bconsole prompt\b", re.I)
_SCRIPT_URL = re.compile(r"^\s*(?:javascript|view-source|devtools|chrome-devtools)\s*:", re.I)
NO_DEVTOOLS = "developer tools are blocked"
_PLAY = re.compile(r"\bplay(?:ing)?\b", re.I)
_MEDIA = re.compile(
    r"\b(music|songs?|tracks?|albums?|artist|playlists?|videos?|movies?|films?|episodes?|shows?|podcasts?|radio|"
    r"trailers?|audio|sound|lo-?fi|youtube|spotify|netflix|play ?store|google play|(?:press|click|hit) play)\b", re.I)


def playing(task: str) -> bool:
    """True when the task is to play a game, not music or a video."""
    return bool(_PLAY.search(task)) and not _MEDIA.search(task)


@dataclass(frozen=True)
class Target:
    """What the command would land on, as read from Windows just now."""

    name: str = ""
    role: str = ""
    password: bool = False
    window: str = ""
    process: str = ""  # lower-case executable name


@dataclass(frozen=True)
class Verdict:
    action: str
    reason: str = ""


def _ask(reason: str) -> Verdict:
    return Verdict(CONFIRM, reason)


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= 60 else text[:57] + "..."


def assess(cmd: Command, target: Target, task: str, risk: float | None = None) -> Verdict:
    if not cmd.acts:
        return Verdict(ALLOW)
    verdict = _rules(cmd, target, task)
    if verdict.action == ALLOW and risk is not None and risk >= 0.5:
        return _ask(f"this may be hard to undo: {cmd.public()}")
    return verdict


def _devtools(cmd: Command, target: Target, task: str) -> bool:
    if cmd.verb == "press" and cmd.keys in DEVTOOLS_KEYS and playing(task):
        return True
    if target.process not in BROWSERS and target.process not in CHAT_APPS:
        return False
    if _DEVTOOLS_OPEN.search(target.window) or _CONSOLE.search(target.name):
        return cmd.verb in ("type", "press") or cmd.verb in POINTING
    if cmd.verb == "press":
        return cmd.keys in DEVTOOLS_KEYS or (cmd.keys == ("ctrl", "shift", "k") and target.process in FIREFOX)
    if cmd.verb == "type":
        return bool(_SCRIPT_URL.search(cmd.text))
    return cmd.verb in POINTING and bool(_DEVTOOLS_ITEM.search(target.name) or _DEVTOOLS_ITEM.search(cmd.label))


def _rules(cmd: Command, target: Target, task: str) -> Verdict:
    in_shell = target.process in SHELLS
    if _devtools(cmd, target, task):
        return Verdict(DENY, NO_DEVTOOLS)
    if cmd.verb == "type":
        if in_shell or target.window.strip().lower() == "run":
            if DESTRUCTIVE_SHELL.search(cmd.text):
                return Verdict(DENY, "destructive shell commands are blocked")
            return _ask(f"type into a command line: {_short(cmd.text)}")
        if target.password or SENSITIVE_FIELD.search(target.name):
            return _ask(f"type into a sensitive field ({_short(target.name) or 'password'})")
        if "\n" in cmd.text and (target.process in CHAT_APPS or MESSAGE_FIELD.search(target.name)):
            return _ask("type text with a line break, which may send it")
        return Verdict(ALLOW)
    if cmd.verb == "press":
        return _press(cmd, target, task, in_shell)
    if cmd.verb in POINTING:
        for name in (target.name, cmd.label):
            if m := RISKY.search(name):
                return _ask(f'{cmd.verb} "{_short(name)}" ({m[0].lower()})')
        if not target.name and RISKY.search(task):
            return _ask(f"{cmd.public()}, a control Windows cannot name")
        return Verdict(ALLOW)
    if cmd.verb == "drag":
        if RISKY.search(task) or RISKY.search(target.name):
            return _ask("drag an item during a risky task")
        return Verdict(ALLOW)
    # `open` only starts installed apps, known folders and web or mail-draft links
    # (client/apps.py refuses the rest); `scroll` changes nothing.
    return Verdict(ALLOW)


def _press(cmd: Command, target: Target, task: str, in_shell: bool) -> Verdict:
    keys = cmd.keys
    if keys in ASK_KEYS:
        return _ask(f"press {'+'.join(keys)} ({ASK_KEYS[keys]})")
    main = keys[-1]
    if main == "enter" and "ctrl" in keys and target.process in BROWSERS:
        return _ask("press Ctrl+Enter, which sends the message on many sites")
    if main == "enter":
        if in_shell:
            return _ask("run the command line")
        if target.process in CHAT_APPS or MESSAGE_FIELD.search(target.name):
            return _ask("press Enter, which may send the message")
        if target.password or SENSITIVE_FIELD.search(target.name):
            return _ask("press Enter in a sign-in or payment field")
    if main in ("enter", "space"):
        if target.role not in EDIT_ROLES and RISKY.search(target.name):
            return _ask(f'activate "{_short(target.name)}"')
        if main == "enter" and RISKY.search(task) and not SEARCH_FIELD.search(target.name):
            return _ask("press Enter during a risky task")
    if main == "delete" and target.role not in EDIT_ROLES:
        return _ask("press Delete outside a text field")
    if main == "backspace" and target.process == "explorer.exe" and target.role not in EDIT_ROLES:
        return _ask("press Backspace in Explorer")
    return Verdict(ALLOW)
