# Orbyn

Orbyn is a **local-first Windows desktop guide** that watches the screen, works
out the next step toward your stated goal, and shows you **where to act** with a
transparent overlay. It can also **perform approved steps for you** in any
application — only after you approve the whole plan, only on a control it
actually observed, asking before risky ones, and ESC always stops it.

Local Brain and work files stay on the machine. Configured cloud models and web
research can receive request text and selected context; screen-derived text is
scrubbed through the tainted-input path, while embedded-secret redaction for
other remote text depends on policy or caller settings. (Code name and package:
`ghostcursor`.)

> Status: pre-1.0 (`0.2.2`). Teach works across observed Windows applications.
> Act runs through the same harness; live Act measurement and packaged release
> acceptance remain open. See **Honest scope** below.

## The two modes

**Teach** — you state a goal, Orbyn observes the live application, points at one
real, observed control, and waits for you to act, then verifies the resulting
state. It draws only at a control it actually saw — never a model-guessed
position — and a pointer that is shown is a pointer at a real control.

**Act** — the same plan, but Orbyn performs the steps. It acts **only after you
approve the whole plan**, only on controls the harness observed, still asks
before risky controls (delete, send, pay, submit, overwrite...), and ESC/Stop
halt a running session promptly. All input synthesis lives in **one auditable
module** (`ghostcursor/harness/act.py`); a test fails if any other module can
synthesize input. There are no per-app plugins: the same harness works in any
application (D193).

## What else is in the box

- **Company Brain** — a private, local knowledge graph. Facts carry their
  source, are scoped per tenant (one tenant's facts never leak to another),
  age, and surface conflicts instead of silently resolving them. Candidates
  stay candidates until you review them.
- **Models, your choice** — a configured cloud provider may be the default;
  local Ollama remains supported. An organization policy can only *lower* what
  may leave the machine.
- **Voice dictation** — speak text with spoken punctuation and formatting
  commands; it saves to a file or the Brain, and never types into an app on its
  own (that stays behind the Act gate).
- **Talk, no commands** — the chat is the one main view (History behind
  the clock, Settings behind the gear). After a reply Orbyn may ask "Want me to look this up on the web,
  with sources?"; a plain yes (a fixed list of words, never a model's guess)
  starts it, anything else is an ordinary message (D200). Nothing on the
  screen moves without its own approval.
- **Tools** — one button in the message box opens every tool once, under one
  name, with a find box (D201).
- **Show me / Do it** — type or say what you want and press one of the two: the
  steps appear as a card in the chat, for the app last in front, and **Show me**
  points while **Do it for me** asks for your yes and then does them (D214).
- **Open, close, type** — say or type "open PowerPoint", "close it" or "open
  Notepad and type hello" and it is done, no plan needed (D215). Closing still
  lets the app ask about unsaved work; typing never presses Enter.
  In the chat, put the words to type in quotes, or press Do it. Also "volume to
  40%", "pause the music", "minimise it", "lock my PC", "search YouTube for ..."
  and "what time is it" (D217); "search the web for ..." answers with sources.
- **Your projects** — add the folder your projects are in once. The start
  screen shows the ones you worked on last; press one, or say "work on
  MarketHub", and it opens with where you left off. The chat then knows that
  project from its notes and Git history, never its code; "Keep private" stops
  its notes going to any model (D216).
- **Work on it with Claude Code** — press it on a project, or say "work on
  MarketHub with Claude Code and add a price chart". Claude Code works inside
  Orbyn: you see each step, answer its questions, and allow or refuse what it
  asks to do. When it ends, Orbyn compares what you asked with what it really
  did (files changed, commands, tests) and says done, partly done or not done.
  Then tell it what to do next, or use one of its own / commands. Stop or Esc
  ends it. Not for a private project.
- **Hey Bro** — say it at any time while Orbyn runs, window open or not. Two soft
  notes mean it heard you; or say the whole thing in one go. "Hey Bro, stop"
  stops. Settings › This computer turns it off.
- **Replies aloud** — the speaker button says replies in a natural voice made
  on this PC (Settings › Setup › This computer to get it, about 70 MB).
- **Speak** — press the microphone and talk; it stops by itself when you pause
  and puts your words in the box (a command like the ones above is just done). Or hold Ctrl+Alt+Space.
- **History** — today (when there is something on it), recent runs with Undo,
  saved plans, research, and the folded routines and reusable agents. Unfinished work is marked interrupted after restart.
- **Settings** — Memory (with an Add box; a key or password is refused),
  Setup (the account first, the rest folded: privacy, this computer, doing
  things for you, connections, working with others, checks), and Company
  when a Company Brain exists.
- **Background research** — start cited research, deep research (which also
  files cited claims to the Brain for you to review) or a crew (a goal split
  into read-only steps) in History, close the window, and return to a locally
  saved answer. Download a finished result as Markdown
  directly from its card, ask a one-off follow-up about it (Orbyn sends only
  the parts that match your question), or Keep up to five important results at the top of
  History so new jobs do not evict them. Archive hides a finished result until you
  choose Show archived; unkept archived results still age out of the 20-job
  inbox. One workspace job runs at a time;
  Stop cancels it cooperatively. A crash marks it interrupted without retry.
- **Routines** — schedule hourly, daily, weekday or weekly research from History. Enabled
  routines run while Orbyn and the PC are awake, even with the window closed;
  pause, resume, run now, delete or Quit Orbyn there. A missed time runs once
  after wake, with no catch-up burst. A failed run (say a network blip) tries
  again after 5 minutes, then waits longer each time up to an hour, and the
  count survives a restart. A crash may skip an occurrence rather than repeat
  it. A question researched twice is offered as a routine. Results land in the
  local job inbox.
- **GitHub, read only** — connect a GitHub access token in Settings › Setup › Connections (fine-grained
  recommended) to view a
  bounded repository list and open issues. The token stays in Windows
  Credential Manager; disconnect removes it locally. Repository text does
  not enter model prompts or routines. Organization no-egress policy blocks
  GitHub requests. Orbyn cannot change GitHub content.
- **Check a document** — judge one PDF, Word or text file against a checklist;
  a verdict stands only when its quote is really in the document.
- **Rewrite** — a draft in your own voice, warning when a number or date changed.
- **Ask a file** — choose a text, code, PDF or Word file from Tools and ask one
  question about it. The answer stays in that sheet; the file and question are
  not added to the Brief or Brain. Text may go to the configured model provider.

## Privacy and safety, by construction

- No window handles, process IDs, credentials, keys, executable paths, or
  screenshots leave the device. The local stores (Brain, Company Brain,
  briefs) never sync, except a team bundle the owner signs and publishes.
- Text bound for a remote model goes through a scrub that masks emails, keys,
  card/account numbers and the like; a managed machine can force redaction on.
- Telemetry and sync are not production paths in this build.
- The kill switch (ESC, Stop, and the session time limit) always stops a
  session; the model can never synthesize ESC to defeat your stop key.

## Install

Windows, system Python 3.12 (`py -3.12`).

```powershell
py -3.12 -m pip install -r requirements.txt
py -3.12 -m pip install -r requirements-voice.txt   # optional: voice/dictation
```

A packaged desktop build (PyInstaller onedir) is produced with:

```powershell
pwsh -File tools/build_orbyn.ps1          # -> dist/Orbyn/Orbyn.exe
```

`tools/Install-Orbyn.ps1` installs the built app for the current user with Start
Menu and Desktop shortcuts. Close Orbyn before updating. It stages the new
build and restores the prior install if the switch fails; uninstall keeps the
workspace data under `%LOCALAPPDATA%\GhostCursor`. The app and installer are
not yet code-signed or on an automatic update channel.
The packaged Work interface, including Chat, Plan, Brain, background research,
routines and a live read-only GitHub connection, has a recorded functional run
in `docs/evidence/workspace-live-acceptance-2026-10-26.md`.

## Run

```powershell
py -3.12 -m ghostcursor.workspace.app <topic>          # compact desktop island
py -3.12 -m ghostcursor.workspace.app --window <topic> # full floating workspace
py -3.12 -m ghostcursor.workspace.app --dock <topic>   # right-side workspace
```

Orbyn.cmd launches a small, draggable, always-on-top island. **Ask** (or
**Ctrl+Alt+O**) unfolds a box under it: type, press Enter, and the reply shows
on a card there; type again to follow up, **Esc** folds it. It uses the same
Chat and model as the full workspace. **Research** switches the box to cited
answers, **Talk** takes a spoken question, finished background research shows
on the same card, and the bar steps aside for full-screen apps. The island expands while
work runs and briefly when a background job ends. **Hide** dismisses it
while idle; **Ctrl+Alt+O**, or resting the pointer where it was, recalls it.
Work and new results reveal a hidden island and it tucks away again
afterwards; **Open** goes to History while a job runs or has a new result. Orbyn's
face stays beside your pointer; clicks go through it. While it works or listens
it says what it is doing ("Listening", "Thinking"), never your question. Settings ›
Setup › This computer › Companion shows it only then. **Stop** signals the
current run; **Quit** exits Orbyn. If the shortcut is already taken, Hide stays
unavailable. The full workspace remains local behind a per-launch token.
With no account connected, Chat shows a short getting-started guide. Check
setup opens Settings › Setup; Start typing focuses the message box. The guide
hides once an account is connected and remembers dismissal in the local
browser profile.
`--target` narrows which window Orbyn binds; when several windows still
match it lists them and refuses rather than guessing.

## Tests

The suite is split by environment so a hung window or a slow pixel/UIA walk
cannot contaminate the fast lane. The hermetic lane runs before every commit:

```powershell
py -3.12 -m pytest tests -m "not interactive and not pixel and not hung" `
  --basetemp=.tmp\pytest-hermetic -p no:cacheprovider
```

Measured 2026-12-29: 2,600 hermetic tests pass on a clean clone (67 desktop tests are left out of this lane).
Close Orbyn first: the installer test fails while the app is running, because the installer refuses to update a running copy.

GitHub Actions runs this lane on Windows for every push to the working branch
and every pull request (`.github/workflows/hermetic.yml`).

Desktop lanes (`interactive`, `pixel`) need a real Windows desktop; the
hung-window lane runs one file at a time with nothing else active. Exact
commands are in `CLAUDE.md`.

## Honest scope

- **Act is not release-accepted yet.** It runs through the app-agnostic
  harness; live Act measurement across applications is still open. The earlier
  per-app plugin path (signed PowerPoint, Excel and VS Code bundles) was retired
  in D193; its measured evidence stays in `docs/evidence/`.
- Reusable agents and the console's `/crew` are foreground, sequential
  workspace operations. Work can continue a read-only research, deep-research
  or crew job, or a scheduled routine, after the window closes. None of them
  can run desktop actions.
- Deferred: a signed installer and auto-update, tray/startup automation, the
  VLM pointing tier, and broader counted Act acceptance across applications.
- This is pre-1.0 software under active development. Measured results and their
  limitations live under `docs/evidence/`; architecture in `FLOW.md`; the rules
  that bind every change in `CLAUDE.md`.
