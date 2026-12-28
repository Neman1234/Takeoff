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
| Minimize the window | Takeoff keeps running and Ctrl+Space still works |
| Close the window (X) | Turns Takeoff off. During a Teams call it stays in the call, still answers Ctrl+Space, and turns off when the call ends |
| Right-click the tray icon | Modes, typed requests, quit |

**Chats.** Each request is saved with its result and steps in `%USERPROFILE%\.takeoff\history.json`, on this PC only. Open one to read it, run it again or delete it. Settings can delete them all, or turn saving off.

**Voice.** Takeoff answers aloud with a natural voice; choose one, or turn it off, in Settings. It comes from Google's Gemini Live API and uses your Gemini key. Without internet, over the free limit, or with another provider, Takeoff uses the voice built into Windows.

The microphone is open only while you hold the keys or while Takeoff is speaking.

**Modes.** Takeoff starts in Dry run.

- **Dry run** shows the steps and changes nothing.
- **Own cursor** gives Takeoff its own blue cursor, so your mouse stays free. It presses controls through Windows accessibility. Where an app only accepts a real click, Takeoff borrows your pointer for a split second and puts it back. Pages you ask to see open in a new window of your browser, and it stays with that window, even if you move it to another monitor. Windows has only one keyboard focus: to type or use shortcuts, Takeoff waits until you have paused for a moment, uses its window, and gives the keyboard back as soon as you press a key or click your window.
- **Drive** uses the real mouse and keyboard. Moving the mouse stops it.

**Websites and long tasks.** For work on websites, such as "find a nonstop flight from Chicago to Miami on February 10" or "send an email to sam@example.com saying I'll be late", Takeoff uses a Chrome or Edge window of its own. It opens where you can see it, on your other monitor if you have one, but never uses your keyboard, mouse, clipboard or tabs, so you can keep working. Closing it stops the task. Plain web searches stay out of sight; Settings > Takeoff's browser > Show brings the window up. It has its own profile, so it is not signed in to anything: for Gmail, press Sign in there once, sign in yourself, and close that window. The sign-in stays on your PC in `~/.takeoff/browser`; delete that folder to remove it. Takeoff asks before it sends an email and names who it goes to. It does not try to pass "are you human" checks. A task can take up to 40 rounds (`TAKEOFF_MAX_TURNS`), and Takeoff keeps notes between pages. Prices and times come from the page, so check them before you book.

**Documents.** Ask for any document, such as "write a two-page report on solar power for my science class" or "make me a resume template". Takeoff writes it with Gemini 3.8 Flash and puts it, formatted, in a new Google Doc. You need to be signed in to Google in your default browser. To change it, say what to change: you get a new version, and the old one stays. It writes from what the model knows, so check facts and fill in anything in [square brackets]. Your clipboard is borrowed for the paste and then put back.

**Connectors.** On the Connectors page you choose what Takeoff may look up directly:

| Connector | Try | Needs |
|---|---|---|
| GitHub | "What are my latest repositories?", "Any open issues in Takeoff?" | GitHub's `gh` tool signed in on this PC, or a token you paste |
| US stock market | "How is Apple doing today?", "Top gainers" | Nothing |
| My portfolio | "How's my portfolio?", "I bought 5 more Nvidia at 180" | A list you type, such as `10 Apple at 150, 5 Nvidia` |
| Weather | "Will it rain tomorrow?" | Your town |
| Microsoft Teams calls | Copy the meeting link, then "join my Teams call" | Chrome or Edge, and everyone's agreement |

**Teams calls.** Takeoff joins as a guest named "Takeoff - AI notetaker" that everyone can see, and someone in the call has to let it in. It says hello and that it is taking notes, answers aloud when somebody says "Takeoff, ...", and says what you tell it to ("tell them I'll be five minutes late"). Otherwise it stays muted. While it is in a call, what you ask with Ctrl+Space is answered in the call too, for everyone to hear, except about your portfolio and GitHub; the Takeoff window can be minimized. Its camera shows only its icon. Say "leave the call" (or press Esc twice) and it writes a recap in the `Takeoff meetings` folder in your user folder. Speech becomes text on your PC; the text goes to the AI model. Tell everyone first and use it only if they all agree: recording or transcribing people without consent is illegal in many places. The notes do not say who spoke. Some meetings do not let guests in.

They only read, except that GitHub can open an issue or comment, and Takeoff can correct your portfolio list; it always asks before either. The portfolio is a list on your PC, not your broker account: Takeoff cannot see that account or trade, so update the list when you buy or sell. Stock data comes from Yahoo Finance's public web endpoints, which are unofficial: prices can be delayed and the service can change. What a connector finds goes to the AI model, private repositories included. A pasted token and your portfolio list are encrypted by Windows for your account in `%USERPROFILE%\.takeoff\connectors.json`. To add a connector, write a class in `takeoff/client/connectors.py`.

**Instant commands** skip the planner: scroll up/down, next/previous/new/close tab, zoom in/out, back, forward, refresh, undo, copy, paste, press *keys*, click, double click, type *text*, open *app or site*, again. Spoken ones still need speech to text first; typed ones use no network.

**Confirmations.** Takeoff asks before it sends, deletes, pays, signs in, types into a password field or command line, or closes a window. Click Allow, or hold Ctrl+Space and say yes. Destructive shell commands and browser developer tools are blocked. These checks look for risky words and controls, so they can miss an unusual one: watch it in Drive.

**Chess:** say "play chess" or open Chess in the sidebar to play against Takeoff in the app. Drag the pieces, or say your move: "knight to f3", "e2 to e4", "castle". There are four levels, hints, take back, and either colour; your game is kept when you close Takeoff. Takeoff never speaks during a game, even with Speak replies on. The opponent is Gambit, a chess engine that combines move search with a small neural network. It runs on your PC and needs no internet; only spoken moves use speech recognition.

Takeoff can also play for you against a computer: say "play chess against a bot" (easy, medium, advanced or hardest) and it plays on chess.com in its own browser window. It picks the strongest bot of that level that is free without an account, and it can carry on a bot game that is already open there. It only plays bots: using an engine against people is cheating, so it refuses.

**2048:** say "play 2048", "play 2048 until you get 512" or "keep playing". Takeoff reads the board and picks each move on your PC, without asking the AI. If it cannot see a board, it opens play2048.co. It stops at the 2048 tile; say "keep playing" to go on.

## Limits and privacy

- **Free limits.** Google lists 300 speech requests a day; the Flash limits for your account are in the AI Studio dashboard. To stretch them, Takeoff sends a text list of the window's controls and adds a screenshot only when that is not enough. It uses Gemini 3.5 Flash-Lite, and Gemini 3.8 Flash as a backup when that is busy or over its limit; speech moves to local Whisper.
- **Google uses free-tier content to improve its products.** That includes your speech and screenshots, so avoid sensitive windows.
- **What goes to Google:** your speech, what Takeoff says aloud (when Speak replies is on), the title and visible controls of the current window (including text in fields, never password fields), the text of pages in Takeoff's browser, including emails open there, and sometimes a screenshot of that monitor. Windows of common password managers are blacked out; browser extensions are not.
- **Connectors** you add send your lookups to their own service, and what they find to Google.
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
  window, spoken replies                          ws://127.0.0.1:8765, token required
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
- **Teams calls** are written down on this PC with the larger `small.en` speech model (a 480 MB download the first time). It needs about 5 seconds per sentence, and 10 to 30 or more while a game or something else keeps the PC busy.
- **Local speech is slow:** set `TAKEOFF_LOCAL_WHISPER=tiny.en` (faster, less accurate).
