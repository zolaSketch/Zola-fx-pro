# Zack Pilot ✈️

**Open-source, bring-your-own-key, real-time computer-use agent for Windows.**
Tell it what to do by voice or text and watch it click, type and navigate —
while it keeps *watching* the screen the whole time.

Zack Pilot is inspired by OpenAI's **Skydive** (Dec 2026) but is **not** a
screenshot loop: a capture thread streams the screen continuously, only
changed regions are sent, model replies are **streamed** so each action runs
the moment it arrives, and the agent can start reversible first steps while
you are still talking. It works with **your** API key from Anthropic, OpenAI,
Google Gemini, OpenRouter, a local model (Ollama / LM Studio), or keys you
already configured in **OpenCode**.

> Honesty note: OpenAI reports Skydive is 17× (Default) / 26× (Fastest)
> faster than its older computer use — for *their* model on *their* stack.
> Zack Pilot never invents a number: it ships a **built-in benchmark** that
> runs the same task in screenshot-loop mode and live mode on *your* machine
> and prints the measured ratio (see `zack-pilot benchmark`).

## Quick start (Windows 11, non-technical)

1. **Install** Python 3.10+ from https://www.python.org (tick *"Add to PATH"*).
2. Download/unzip this project (or `git clone`), open a terminal in the
   `zack-pilot` folder, and run:
   ```powershell
   python -m venv .venv
   .venv\Scripts\activate
   pip install -e ".[vision,tray,uia,live]"
   zack-pilot serve
   ```
   (Prefer an installer? See `packaging\BUILD_WINDOWS.md` — one script builds
   a portable zip and, with Rust installed, an MSI.)
3. Your browser opens the Zack Pilot page at `http://127.0.0.1:8765`.
4. In **Settings**, choose your AI provider (OpenAI, Claude, Gemini,
   OpenRouter…), paste your API key, click **Save key**.
   The key goes into **Windows Credential Manager** — never a plain file.
5. Click **🎤 Talk** (Chrome/Edge) or type a task such as
   *"Open Notepad and type hello"* → **▶ Run live**.
6. **You stay in control:** press **Esc twice**, **move your mouse**, or hit
   **■ STOP** any time. Zack Pilot always asks before sending messages,
   paying, deleting files or installing software.

First run tips: try `zack-pilot task "Open Notepad and type hello" --dry-run`
(actions are recorded, nothing is really clicked) and `zack-pilot doctor`
(checks capture, key store, provider and audio).

Full step-by-step help: **[USER_GUIDE.md](USER_GUIDE.md)**.

## The one test to try yourself

> With a real provider key saved: open the Zack Pilot page, click 🎤, say
> **"Open Notepad and type hello"**.
> Notepad should open and the word `hello` should appear — starting while
> you are still speaking. Move your mouse to take over instantly if you
> want to stop it.

## How it works

```
Windows screen ──capture thread (15–30 fps)──► change detector ──► rolling feed
        ▲                                          (keyframe / changed crop only)
        │                                                     │
        │                                            planner (smart model, once)
        │                                            actor (fast model, streamed)
        │                                                     │ actions as they arrive
   executor ◄── safety gate (confirm irreversible, app lists, Esc-Esc, mouse override)
   UI Automation by element id first; SendInput pixels as fallback
```

- **Not a screenshot loop.** Capture never pauses while the model thinks or
  actions run. Providers with a native live channel (Google Gemini Live)
  receive continuous video over one WebSocket; all others use the rolling
  streamed feed above with frames sent only when the screen changes.
- **Planner + actor split.** One strong model plans; a small fast model
  picks each next action from the newest frame. Set them separately.
- **Speculative voice.** Partial speech transcripts start *reversible* steps
  (open app, focus, scroll) immediately; corrections cancel them.
  Irreversible actions are never speculative.
- **Exact targeting.** When the optional `uiautomation` package is present,
  the model receives the foreground window's element list and clicks by
  element id; pixels (SendInput) are the fallback.
- **Safety first.** Mandatory confirmation for send/pay/delete/install,
  per-app allow/deny lists, Esc-Esc + mouse-move takeover, on-screen text
  treated as untrusted data (prompt-injection resistant), nothing recorded
  to disk by default, audit log stores action *types* only.
- **Bring your own key.** Anthropic, OpenAI, Google, OpenRouter, Ollama,
  LM Studio, OpenCode bridge — add/change providers in Settings any time.

## Benchmark (measured, never invented)

```powershell
zack-pilot benchmark                    # simulated latencies (offline, labelled)
zack-pilot benchmark --latency-ms 1500  # model your real network/model latency
zack-pilot benchmark --provider openai  # real measurement with your saved key
```

It runs the same task in classic screenshot-loop mode (one action per round
trip, reply awaited in full) and in live mode (continuous capture, streamed
actions executed immediately, batched), then prints wall times, frames/bytes
sent and the **measured speed ratio**. In the development sandbox (simulated
provider, synthetic screen) the measured ratio was ≈ **6×**, dominated by the
one-action-per-trip baseline; your real ratio depends on provider latency and
task length — the benchmark tells you *your* number.

## Providers & models (Settings)

| Provider | Key needed | Notes |
|---|---|---|
| OpenAI | yes | planner/actor models configurable (defaults gpt-4o / gpt-4o-mini) |
| Anthropic | yes | defaults claude-sonnet-4-5 / claude-haiku-4-5 |
| Google Gemini | yes | native Live video when `websockets` installed; rolling feed otherwise |
| OpenRouter | yes | any model on OpenRouter |
| Ollama | local server | e.g. `llava`, `qwen2.5vl` at 127.0.0.1:11434 |
| LM Studio | local server | load a vision model, set its name |
| OpenCode bridge | none here | reuses providers/keys already set up in OpenCode (`opencode serve`) |
| Simulated | none | benchmark/tests only, always labelled |

## Architecture & layout

```
zack-pilot/
  RESEARCH.md          Skydive research (confirmed facts vs our design)
  USER_GUIDE.md        non-technical step-by-step
  PROGRESS.md          milestone status + what was actually tested
  src/zack_pilot/
    capture.py         Windows GDI (ctypes) / Pillow / mss / synthetic backends
    change_detector.py keyframes + changed-region packets only
    live.py            capture thread + rolling streamed feed; screenshot baseline
    executor.py        UI Automation first, Windows SendInput fallback, dry-run recorder
    safety.py          risk gate, confirmations, app lists, Esc-Esc, mouse override
    credentials.py     Windows Credential Manager (ctypes) — keys never in files
    providers/         Anthropic · OpenAI/OpenRouter/Ollama/LM Studio · Google (Live+REST)
                       OpenCode bridge · Simulated (benchmarks)
    planner.py         planner/actor split, layout cache, speculative voice actions
    voice.py           browser Web Speech partials, optional Whisper mic
    server.py          local web UI + API (127.0.0.1 only): overlay, STOP, confirm dialogs
    benchmark.py       screenshot-loop vs live, measured ratio printed
    tray.py / app.py   tray icon (optional) · CLI (serve/task/benchmark/doctor/keys)
  web/                 single-page UI + overlay page
  rust-tauri/          native Windows shell: tray, Ctrl+Shift+Space, overlay window
  packaging/           PyInstaller spec + build_installer.ps1 (zip + MSI) + BUILD_WINDOWS.md
  tests/               51 automated tests (frames, detector, safety, providers, live, server)
```

## Development / testing (any OS)

The core needs **no third-party packages** (stdlib capture via ctypes on
Windows, PNG via zlib, HTTP/SSE via urllib). Optional extras only speed
things up or add features.

```bash
cd zack-pilot
pip install -e ".[dev,vision]"     # pytest + Pillow for richer tests
python -m pytest tests -q          # 51 tests, no network/keys/display needed
python -m zack_pilot doctor
python -m zack_pilot benchmark --latency-ms 900
```

## Status — what is real, what needs a Windows PC

Built and tested here (Linux sandbox): the full pipeline — capture backends
interface, change detection, provider streaming parsers (mock transport),
planner/actor, safety gate, live & screenshot runners, benchmark, web
server/UI, credential fallback logic — **51 automated tests passing**.

Implemented against the documented Windows APIs but verifiable only on
Windows 11 (see `packaging/BUILD_WINDOWS.md` checklist): GDI capture,
SendInput executor, Credential Manager ctypes, UI Automation layer. The
Rust/Tauri shell is written but was not compiled in the sandbox (no Rust
toolchain there), and no MSI was built here. `PROGRESS.md` is explicit about
each item — nothing is claimed that was not run.

## License

MIT. Inspired by OpenAI Skydive's *public descriptions* only; Zack Pilot is
an independent open-source implementation and is not affiliated with OpenAI.
"Skydive" is OpenAI's product name and is not used in this project's name.
