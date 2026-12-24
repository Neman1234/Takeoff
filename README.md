# Takeoff

A voice-first desktop agent for Windows 11. Hold **Ctrl+Space**, say what you want, let go. It runs on Google Gemini's free tier, and its architecture is modeled on [Freefall](https://github.com/walidboulanouar/freefall) (MIT).

## Set up

You need Python 3.11 or newer. In PowerShell, from this folder:

```powershell
py -m venv .venv
.venv\Scripts\python -m pip install -e .
Copy-Item .env.example .env
notepad .env                      # paste your key after GEMINI_API_KEY=
.venv\Scripts\takeoff setup       # downloads the backup speech model (about 150 MB)
.venv\Scripts\takeoff doctor --online
.venv\Scripts\takeoff
```

Free Gemini keys: <https://aistudio.google.com/apikey>.

### Windows permissions

- **Microphone:** in Settings > Privacy & security > Microphone, turn on *Microphone access*, *Let apps access your microphone* and *Let desktop apps access your microphone*.
- **Screen recording and accessibility:** Windows has no permission for these (macOS does), so there is nothing to grant.
- **Administrator windows:** Windows blocks normal programs from controlling windows that run as administrator. Takeoff cannot act there, and **Esc twice may not register while one is in front**; click another window first. Do not run Takeoff itself as administrator.

## Use

| Do this | Result |
|---|---|
| Hold Ctrl+Space, speak, release | Runs the request |
| Speak while Takeoff is talking | It goes quiet, pauses and listens |
| Press Ctrl+Space during a task | Pauses it. Say something new to replace it, "continue" to resume, or "stop" |
| Click Stop, or press Esc twice within a second | Stops everything |
| Click the pill | Opens the window, which stays open while Takeoff works. Closing it with X shrinks it to the pill |
| Right-click the pill or tray icon | Modes, typed requests, quit |

**Chats.** Each request is saved with its result and steps in `%USERPROFILE%\.takeoff\history.json`, on this PC only. Open one to read it, run it again or delete it. Settings can delete them all, or turn saving off.

The microphone is open only while you hold the keys or while Takeoff is speaking.

**Modes.** Takeoff starts in Dry run.

- **Dry run** shows the steps and changes nothing.
- **Own cursor** gives Takeoff its own blue cursor, so your mouse stays free. It presses controls through Windows accessibility. Where an app only accepts a real click, Takeoff borrows your pointer for a split second and puts it back. There is only one keyboard: when it types or uses shortcuts it brings its window to the front, so don't type at the same time.
- **Drive** uses the real mouse and keyboard. Moving the mouse stops it.

**Instant commands** skip the planner: scroll up/down, next/previous/new/close tab, zoom in/out, back, forward, refresh, undo, copy, paste, press *keys*, click, double click, type *text*, open *app or site*, again. Spoken ones still need speech to text first; typed ones use no network.

**Confirmations.** Takeoff asks before it sends, deletes, pays, signs in, types into a password field or command line, or closes a window. Click Allow, or hold Ctrl+Space and say yes. Destructive shell commands and browser developer tools are blocked. These checks look for risky words and controls, so they can miss an unusual one: watch it in Drive.

## Limits and privacy

- **Free limits.** Google lists 300 speech requests a day; the Flash limits for your account are in the AI Studio dashboard. To stretch them, Takeoff sends a text list of the window's controls and adds a screenshot only when that is not enough. It uses Gemini 3.5 Flash-Lite, and Gemini 3.8 Flash as a backup when that is busy or over its limit; speech moves to local Whisper.
- **Google uses free-tier content to improve its products.** That includes your speech and screenshots, so avoid sensitive windows.
- **What goes to Google:** your speech, the title and visible controls of the current window (including text in fields, never password fields), and sometimes a screenshot of that monitor. Windows of common password managers are blacked out; browser extensions are not.
- **Nothing else is sent.** Frames stay in memory. Logs in `%USERPROFILE%\.takeoff` hold commands without typed text, though labels of clicked controls do appear.
- **Fully local:** set `TAKEOFF_PROVIDER=ollama` and `TAKEOFF_STT=local`. Expect it to be slow without a GPU.
- `TAKEOFF_PROVIDER=groq` with `TAKEOFF_STT=groq` also works with a `GROQ_API_KEY`. Takeoff never switches provider by itself.

## How it works

```
client (takeoff/client)                         brain (takeoff/brain)
  screen, sent only when it changes  ─frames──▶   speech to text
  microphone                         ─audio───▶   planner: one command per line
  instant commands, safety gate      ◀─command─   each line sent as it completes
  mouse, keyboard, accessibility     ─result──▶   next turn
  window, pill, spoken replies                    ws://127.0.0.1:8765, token required
```

The window's controls are read while you are still talking, so planning starts when you let go. The safety gate runs in the client, immediately before each action, and judges the real control under it.

| Command | |
|---|---|
| `takeoff` | brain and client together |
| `takeoff serve` / `takeoff client` | each on its own |
| `takeoff doctor [--online]` | checks permissions, devices and key |
| `takeoff setup` | downloads the local speech model |
| `takeoff shortcut` | adds Takeoff to the desktop and Start menu |

Settings are described in `.env.example`. Run the tests with `pip install -e .[dev]`, then `pytest`; they use no key and send no real input.

## Troubleshooting

- **Ctrl+Space also triggers something else:** another program registered it first. Close that program and restart Takeoff.
- **It talks over itself or interrupts itself:** there is no echo cancellation. Use headphones, lower the volume, or turn off Speak replies.
- **Local speech is slow:** set `TAKEOFF_LOCAL_WHISPER=tiny.en` (faster, less accurate).
