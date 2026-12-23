# PROGRESS.md — Zack Pilot build log (updated per milestone)

Read this first if you are continuing in a new chat: everything below says
exactly what exists, what was tested, and what still needs a Windows PC.
No placeholders, stubs, fake functions or TODO comments were left in the
Python core; anything that could not be verified is listed honestly under
"Needs Windows verification".

## Research (done first, before code)

- `RESEARCH.md` written from the official Skydive pages (launch post,
  feature page, help article, system-card appendix, API computer-use guide)
  plus Dec-2026 reviews/demos. Confirmed behaviour vs Zack Pilot's own
  design is separated line by line.

## Milestones — status

### Milestone 1 — capture + single provider + click/type executor ✅ (core)
- Capture backends: Windows GDI via pure ctypes, Pillow ImageGrab, mss,
  synthetic headless backend (`capture.py`). Backend auto-probing included.
- Executor: Windows SendInput via ctypes (mouse absolute, unicode typing,
  hotkeys, wheel, drag, open-app), UI Automation layer when the optional
  package exists, RecordingExecutor for dry-run/tests (`executor.py`).
- Provider layer with streaming SSE parsing (`providers/`).

### Milestone 2 — voice input + partial transcripts + early action ✅ (core)
- Browser Web Speech partials → server → speculative reversible prep steps
  (`voice.py`, `server.py`, `planner.py`); divergence cancels speculation.
- Optional local Whisper mic source (`.[voice]` extra).
- Providers with native audio: Gemini Live path accepts frames continuously;
  raw-audio streaming is provider-SDK territory (see limitations).

### Milestone 3 — change detection, planner/actor split, UI Automation ✅ (core)
- Change detector: keyframes + changed-crop packets, stats (`change_detector.py`).
- Planner (once, smart model) + actor (fast model, streamed) (`planner.py`).
- UIA element snapshot/invoke + compact element ids to the model (`executor.py`).
- Layout cache (element names/coords only, no images/text) (`planner.py`).

### Milestone 4 — multi-provider adapters + local models ✅ (core)
- Anthropic, OpenAI, Google Gemini (REST streaming + native Live WebSocket
  session when `websockets` is installed), OpenRouter, Ollama, LM Studio —
  one OpenAI-compatible adapter for the last four endpoints — plus the
  OpenCode bridge (reuses OpenCode's configured providers/keys, no second key).
- Keys in Windows Credential Manager via ctypes; env-var override; dev
  fallback only off-Windows (`credentials.py`). Settings file holds no keys.

### Milestone 5 — safety gate, overlay UI, settings, installer ✅ (core) / ⚠️ shell unbuilt
- Safety gate: confirm-before-irreversible, app allow/deny lists, Esc-Esc,
  mouse-move override, injection wrapping, type-only audit log (`safety.py`).
- Web UI: task box, push-to-talk, live overlay feed + `/overlay` page,
  STOP button, confirmation dialogs, settings + key entry, benchmark panel
  (`web/`, `server.py`). Tray via optional pystray (`tray.py`).
- Packaging: PyInstaller spec + `build_installer.ps1` (portable zip always;
  MSI/NSIS via Tauri when Rust exists) (`packaging/`).
- Rust/Tauri shell (`rust-tauri/`): tray, Ctrl+Shift+Space, transparent
  overlay window, sidecar launcher. **Written, not compiled in the sandbox**
  (no Rust toolchain / not Windows there) — build it with
  `packaging/build_installer.ps1` on Windows 11.

### Milestone 6 — benchmark + polish + release prep ✅ (core)
- Built-in benchmark: same task, screenshot-loop (one action per round trip,
  full reply awaited) vs live (continuous capture, streamed batched actions);
  prints measured wall time, frames/bytes sent and the ratio. Never invented:
  simulated runs are labelled SIMULATED with a stated latency; `--provider`
  with a saved key measures the real provider (`benchmark.py`).
- Docs: `README.md`, `USER_GUIDE.md` (non-technical), this file.

## What was actually tested (Linux sandbox, 2026-12-23)

- `python -m pytest tests -q` → **51 tests passing**, no network/keys/display:
  PNG/downscale/crop, synthetic + backend probing, change detector
  (unchanged→nothing, small→crop, big→keyframe), action JSON parsing incl.
  streaming splits, safety classification/gate/allow-deny/speculative rules,
  Esc-Esc timing, audit-log hygiene, untrusted-text wrapping, credential
  store (fallback + env precedence), settings-never-store-keys, all provider
  adapters against fake SSE transports, Google Live message builders,
  OpenCode reply extraction, live runner end-to-end (completes
  "Open Notepad and type hello" on the synthetic screen with the recording
  executor), stop-during-run, declined-confirmation blocking, speculative
  prep-only behaviour, benchmark (live faster than screenshot loop; ratio
  printed from measured times), and the HTTP server (state/settings/keys/
  task/events/stop/benchmark endpoints).
- CLI smoke: `zack-pilot doctor`, `zack-pilot benchmark --latency-ms 300/900`
  (simulated ratios ≈6× at both latencies — one-action-per-trip baseline).
- Web UI served locally and exercised via the API tests above.

## Needs Windows verification (cannot run in the sandbox)

1. Windows GDI capture (`WindowsGdiCapture.grab`) on Windows 11.
2. `WindowsSendInputExecutor` moving/clicking/typing for real; admin-app
   integrity behaviour.
3. Credential Manager CredWrite/CredRead/CredDelete via ctypes.
4. `uiautomation` snapshot/invoke/set_text on real apps.
5. Any real provider call with a real key (network + model behaviour),
   incl. Gemini Live WebSocket against Google's endpoint.
6. Rust/Tauri shell compilation + MSI build (`packaging/BUILD_WINDOWS.md`
   has the checklist). The portable zip route needs none of this.

## Known limitations (honest)

- The 17× figure is OpenAI's for Skydive/its stack. Zack Pilot's measured
  simulated ratio is ≈6× (dominated by the one-action-per-trip baseline and
  the modelled latency); real ratios vary with provider latency and task
  length. The benchmark prints your measured number — that is the point.
- Rolling-feed providers (all but Gemini Live) still make one streamed
  request per actor step; the win is pipelining + streaming execution +
  change-only frames + batching, not a literal open video socket.
- Browser voice needs Chrome/Edge; offline Whisper needs the optional
  `.[voice]` packages.
- OpenCode's local HTTP API may vary by version; the bridge discovers
  providers at `/config/providers` and fails with plain instructions.
- macOS/Linux UIA/SendInput equivalents are out of scope (Windows app);
  on non-Windows the executor is the recording/dry-run one and capture
  falls back to Pillow/mss/synthetic.
