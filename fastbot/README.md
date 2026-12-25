# FASTBOT

Fully autonomous, AI-driven browser automation for tiny paid microtasks.
Because each task pays a fraction of a cent, **speed is the main requirement**,
enforced as a measured hard requirement — not a nice-to-have.

This repo addition is independent of the existing `zola_fx` package in the
parent repository, which is untouched.

## Step 1 — engine foundation

## Step 2 — text-based reading and fast decisions

No interface yet. Included:

- **Persistent browser** (`src/fastbot/browser/manager.py`): one Playwright
  process started once and reused for every task; heavy resources
  (images/fonts/media) blocked by default; page reading is text +
  ARIA/accessibility snapshot, never screenshots by default.
- **`run_task(url, instruction)`** (`src/fastbot/tasks/engine.py`): takes a link
  plus a plain-language instruction, runs it, returns the final page text.
- **Planner interface with two implementations** (`src/fastbot/agent/`):
  - `DeterministicLocalPlanner` — fast zero-cost local planner (one batched
    "model call" per task) used for the benchmark and, later, pattern replay.
  - `BrowserUsePlanner` — delegates to Browser Use 1.0's `Agent` with
    `Browser(keep_alive=True)`, driven by a real cloud/local LLM. Requires
    `FASTBOT_MODEL_PROVIDER=browseruse`, `FASTBOT_MODEL`, and the provider's
    API key env var; it is **not** exercised by the Step-1 benchmark because
    no model API key exists in the build sandbox (see benchmark notes).
- **Timing module** (`src/fastbot/timing.py`): every task records total seconds,
  navigation/snapshot/model/action seconds separately, model calls, and cost.
- **Benchmark** (`benchmark/run_benchmark.py`): 20 simple page tasks on local
  pages through the single persistent browser, each verified against the
  expected page result, plus slowdown diagnostics. Results in
  `benchmark/results.json`.

### Benchmark result (measured, local pages on 127.0.0.1)

Run 2026-12-25 in the build sandbox. Full per-task table and diagnostics are
in `benchmark/results.json`; headline numbers:

- 20/20 tasks verified correct
- **avg 0.1311 s/task, avg 1.0 model calls/task, avg model time 0.0001 s, $0.00**
  (deterministic local planner — a cloud LLM would add seconds and cost per
  call, which is exactly what later batched-call + pattern-cache steps remove)
- browser startup paid **once**: 0.53 s (a fresh launch costs 0.50 s — about
  4× an entire task — which is why the browser is never relaunched per task)
- pages are localhost, so WAN latency is **not** in these numbers

Top slowdowns measured (detail in the benchmark output): per-task browser
launch (0.50 s) and `networkidle` navigation waits (0.517 s vs 0.018 s for
`load`) dwarf real work; remaining time is Playwright action round-trips
(avg 0.070 s) and page-snapshot reads (avg 0.039 s). Screenshots measured
0.040 s and ~9.7 KB for a trivial page vs 0.003 s for the raw accessibility
tree — hence text-first reading.


Step-2 changes (`browser/page_reader.py`, ID-based planner/executor):

- **Compact page reader**: ONE in-page evaluate returns only clickable/
  fillable elements as a short numbered list (`1: text-input "Name"`,
  `5: button "Submit"`, …) plus a short text excerpt — no whole-page or
  full-ARIA dumps to the model (164 chars for a benchmark form page).
- **Batched ID actions**: the planner returns up to five actions per call
  referencing those numbers; the executor applies the whole batch in one
  in-page script (with read-back verification and a Playwright locator
  fallback), without re-reading the page between actions. The engine
  re-reads/re-plans **only** when the page changed (mid-task navigation)
  or an action failed unexpectedly.
- **Resource blocking**: images/fonts/media always blocked; ad/tracker
  hosts (google-analytics, doubleclick, ads.*, pixel/trackers, …) blocked
  by URL pattern in `browser/manager.py:should_block`.

Same 20-task benchmark, before vs after (Step-1 baseline preserved in
`benchmark/results_step1.json`; Step-2 runs in `benchmark/results.json`):

| Metric | Step 1 | Step 2 |
|---|---|---|
| Avg seconds/task | 0.1309 s | **0.0324 s (4.04×)** |
| Avg model calls/task | 1.0 | 1.2 (click-through tasks need a 2nd plan after navigation) |
| Avg snapshot seconds | 0.0377 s | 0.0053 s |
| Avg action seconds | 0.0695 s | 0.0032 s |
| Verified correct | 20/20 | 20/20 |

The 3× target (≤0.0436 s) is met on consecutive runs (4.39×, then 4.04×).
Navigation is now ~73% of the average — on localhost that is the ~0.02 s
`goto`/`load` floor; on real sites the resource blocking above attacks
exactly that remaining cost, and later steps (parallel contexts, pattern
cache) hide/remove the rest.


## Step 3 — pattern cache: scripts instead of AI

After any successful task the engine saves the exact executed action
sequence as a reusable script (`agent/pattern_cache.py`, local SQLite at
`data/patterns.db`, `FASTBOT_CACHE_DB` to override, `FASTBOT_CACHE=0` to
disable). Patterns are keyed by **site + path + task template**
(value-free action intent), each stage records the page structure it ran
on, and actions carry selector hints (element id/name/label) captured at
learn time.

- **Repeat task** → script replays by hints in one in-page batch: **zero
  model/planner calls**. If the browser is already on the script's page it
  also skips re-navigation (hints re-verify every element live; a changed
  DOM fails loudly into fallback).
- **Page changed** → replay fails → planner (model) path re-runs the task
  → fixed script saved as a **new version** (unchanged scripts are not
  re-saved). Fresh fill values are rebound from the new instruction.

Cache benchmark (`benchmark/run_cache_benchmark.py`, same task ×10,
fresh DB; full data in `benchmark/results_cache.json`):

| Run | Seconds | Model calls | Outcome |
|---|---|---|---|
| 1st (learn) | 0.0441 s | 1 | learned, v1 |
| 2nd–10th (avg) | **0.0046 s (10.5% of 1st, 9.6×)** | **0** | hit |
| Cold replay (navigated away first) | 0.0457 s | 0 | hit |
| Page changed (ids renamed, Email→E-mail) | 0.0527 s | 1 | replay_failed_fallback → saved v2 |
| After fix | 0.0052 s | 0 | hit, v2 |

Cold replay costs about the same *time* as run 1 locally because both are
dominated by the ~0.02 s localhost navigation and the local planner is
free; the saved resource there is every model call (seconds + cost with a
real LLM). Warm repeats — the queue-of-similar-microtasks case — take
about a tenth of run 1.


## Step 4 — five tasks in parallel, smart queue, human wait list

- **Task queue** (`tasks/queue.py`): fixed worker pool, up to
  `max_concurrent` tasks at once (setting `FASTBOT_MAX_CONCURRENT`,
  default 5), each task in its own isolated browser context. Sessions are
  **pre-created and pooled** (a fresh context per task measured 0.0385s
  each); workers recycle them with a cheap storage/cookie reset, and a
  slot is refilled the instant a task finishes.
- **Human wait list**: captcha/human-check signals (snapshot-detected) and
  money movement (withdraw/deposit clicks are *never* executed by the app)
  pause only that task — checkpointed (page session retained, pending
  actions preserved), slot freed immediately, other tasks keep running.
  `resume_human()` acknowledges the guard and the task resumes exactly
  there; a money click that caused the pause is dropped (the user does it
  manually). Paused time is tracked separately and excluded from active
  task seconds.
- **Rate limiting + routing** (`agent/providers.py`): one shared limiter
  for all tasks (per-provider spacing, `FASTBOT_RATE_PER_MINUTE`),
  automatic retry with short backoff switching across multiple
  keys/providers (`FASTBOT_API_KEYS`, `FASTBOT_CHEAP_MODEL`,
  `FASTBOT_SMART_MODEL`), and a model router — cheap/fast model for simple
  steps, smart model only after a failed step or on a confusing page.
  Wired into the Browser Use planner; unit-tested with fake providers.

Parallel benchmark (`benchmark/run_parallel_benchmark.py`, 50 tasks):

| Metric | Sequential (1×) | Parallel (5 slots) |
|---|---|---|
| Avg active sec/task | 0.0293 s | 0.0998 s (inflated, see below) |
| Tasks/min | 2049 | 2507 (wall 1.197s / 50) |
| Verified | 10/10 baseline | **50/50**, peak concurrent = 5 |
| Cost/task | $0.00 | $0.00 (local planner) |

**Bottleneck hunt (measured, not assumed):** the first version (fresh
context per task) took 2.89s wall (0.61×). Pooling pre-created contexts
cut that to 1.17s. The remaining cap is this sandbox's **2 CPU cores**:
throughput plateaus at ~30 tasks/s from 2 workers upward, a raw
goto+snapshot+batch loop with no engine at all caps at ~50/s even with 1
worker, separate server processes/files/multi-browser variants don't help,
and CPU sampling shows 200% saturation across Chromium browser+driver+
renderers. On localhost every task is pure Chromium CPU, so 5 slots can't
multiply throughput — the same code on a multi-core desktop scales with
cores. Under realistic network latency (400ms/page phase in the benchmark)
the identical queue achieves **4.16×** (sequential 0.4377s/task, parallel
wall 2.63s/25), i.e. close to the 5× target when tasks are latency-bound
as real sites are. The human-phase check passes: captcha task parked on
the wait list while other tasks completed, then resumed and finished.

## Setup

```bash
cd fastbot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install -e .
.venv/bin/playwright install chromium   # normal desktop installs
```

Sandbox note: where the Playwright CDN is unreachable, set
`FASTBOT_CHROMIUM_PATH=/path/to/chromium` (the engine also auto-discovers
`.browsers/sparticuz/chromium` if present).

## Run the benchmark / tests

```bash
.venv/bin/python benchmark/run_benchmark.py
.venv/bin/python -m unittest discover -s tests -v
```

## Use the engine

```python
import asyncio
from fastbot import TaskEngine

async def main():
    async with TaskEngine() as engine:      # browser starts once
        result = await engine.run_task(
            "https://example.com/form",
            "Fill Name with Ada Lovelace, then click Submit.",
        )
        print(result.output)
        print(engine.collector.summary())   # avg sec/call/cost for every task

asyncio.run(main())
```

## Step 5: encrypted vault + automatic form filling (done)

Personal data now lives in an encrypted vault, unlocked once at startup with a
master password. Filling a form with vault data costs **zero model calls for
the values** — the model only names the field and the vault key; the app
inserts the real value locally, immediately before execution.

**Encryption (`fastbot/src/fastbot/vault/`, stdlib + `cryptography`):**

- AES-256-GCM (via `AESGCM` from the `cryptography` package) with a fresh
  random 12-byte nonce per save, key derived from the master password with
  **PBKDF2-HMAC-SHA256, 600,000 iterations**, random 16-byte salt, on disk as
  JSON (`format`/`version`/`kdf`/`iterations`/`salt`/`nonce`/`ciphertext`).
- Atomic saves (`os.replace`); wrong password → `VaultUnlockError`; changing
  the password re-encrypts everything; `lock()` wipes key material.
- Entry kinds: `name`, `email`, `password`, `dob`, `photo` (bytes stored
  base64 *inside* the encrypted payload), `text`. `list_entries()` returns
  metadata only — values never shown.
- Config: `FASTBOT_VAULT_PATH`, `FASTBOT_VAULT_IDLE_LOCK_S` (0 = never). The
  master password is **never** read from env/config — typed once at start
  (`unlock_vault_at_start` prompts once; create on first run).
- **Idle auto-lock:** every `get_*` call checks elapsed idle time and raises
  `VaultLockedError` after the timeout; the vault screen re-locks itself and
  every entry action is refused until unlocked again.

**How a value flows (and never leaks):**

1. Model/planner says e.g. `Fill Email with vault:email_main`
   (`Action.vault_key`, deterministic parser supported). For Browser Use,
   the keys are handed to its `sensitive_data` mechanism: the LLM sees only
   key names and `<secret>…</secret>` placeholders.
2. The engine resolves the real value locally via `vault.get_text(key)`
   *immediately before* executing that action — never at plan time, never
   in the request.
3. The resolved value is recorded in memory only
   (`timing.vault_secrets_used`, excluded from serialization) so
   `output_preview`s are redacted before logging; fill/select failure
   messages never include field values.
4. Successful tasks persist the mapping in the Step-3 pattern cache with
   **only the vault key** (`vault_key` field) — repeat runs replay with
   **0 model calls** and the value is resolved locally each time. Locked
   vault at replay → task fails fast with a clear error, nothing filled.
5. Photo entries: engine passes the temp file path to the executor; the
   real bytes stay in the encrypted vault.

**Vault screen (`fastbot/src/fastbot/ui/vault_screen.py`):** PySide6 desktop
screen (optional `ui` extra) with unlock/create, add/edit/delete, photo
picker, lock-now, and configurable idle auto-lock (defaults 300 s in UI,
`FASTBOT_VAULT_IDLE_LOCK_S` for headless). Stored values are never displayed;
leaving the value box blank on edit keeps the existing secret. A pure-Python
`VaultScreenController` holds all logic so it is testable headless.
`python -m fastbot.vault` gives a terminal unlock/list demo (metadata only).

**Test proof (`test_step5.py`, 6 tests — no leak):** an end-to-end run fills
a 4-field signup form from the vault, then asserts every secret is absent
from: all planner/model request payloads, all log records, serialized
timing JSON, the vault file bytes, and the pattern-cache DB bytes — while
the form still receives the correct values. Run 2 replays the learned script
with **0 model calls**; run 3 with a locked vault fails without filling.
Vault crypto, wrong-password, password-change, deletion persistence, idle
auto-lock, and controller add/edit/delete are covered too. The PySide6
widget test self-skips where Qt/OpenGL is unavailable (CI/sandbox); it runs
on a real desktop.

Full suite: **28 tests, passing** (1 widget test skipped in sandbox — no
Qt/libGL). No regression to Steps 1–4.

## Step 6: desktop app interface (done)

Dark desktop window (`python -m fastbot.ui`, or the `fastbot` console
script; optional `ui` extra installs PySide6). Screens: **Tasks** (paste a
link + instruction, press Start; live cards per task showing status,
current step, elapsed seconds, model calls and cost; a red **“Needs you”**
area for human-wait tasks with a big **🎯 Jump to browser window** button
plus Resume), **Vault** (the Step-5 screen embedded), and **Settings**
(AI provider: local / cloud Browser Use / local model path; API keys;
cheap + smart models; parallel task count 1–10; speed mode
turbo/balanced/quality; browser headed/headless; cost-per-call estimate;
phone-push choice).

**The interface never slows the engine.** The engine's asyncio loop runs
on its own thread (`ui/engine_bridge.py`); `submit`/`focus`/`resume` only
schedule coroutines and return immediately, and the UI timer (250 ms)
only *reads* plain-data snapshots (`TaskCardState`) built from the
queue's fields — no awaits, no locks shared with workers. The engine
labels each task's current phase on `timing.current_step` (Opening page →
Reading page → Asking model → Running actions → …) with a plain string
assignment. ``AppController.poll()`` records its own tick cost and the
header shows it live.

**Five fake tasks, smoothness measured** (`benchmark/run_ui_smoothness.py`):
one task parks at its captcha step while the other four finish; alerts
fire exactly once; then focus+resume completes it. Measured while the
fake engine thread ran all five: UI poll **p50 0.082 ms / p95 0.155 ms /
max 1.007 ms**, submit **max 0.045 ms**. A web preview of the identical
controller (`python -m fastbot.ui.preview_server --demo`) shows the same
numbers plus browser fps/frame times, since sandboxes without Qt/OpenGL
cannot render the desktop window.

**Alerts when a task needs the user** (`ui/app_controller.py`): a loud
two-tone sound (stdlib-generated WAV played off-thread), a desktop
notification (tray/notify-send/osascript), and a phone push through a
free service chosen in Settings — **ntfy** (ntfy.sh, no account: install
the app, subscribe to your secret topic) or **Telegram** (free bot:
token + chat id). Every channel is fire-and-forget and failure-isolated.

**Settings & secrets:** `data/settings.json` (0600) stores non-secret
preferences only (provider, models, local model path, parallelism, speed
mode, push provider/server/chat id). API keys, the Telegram bot token
and the ntfy topic are persisted **only inside the encrypted vault**
(entered in password fields, never shown back, blank = keep) — verified
by test: none of them appear in the settings file, and loading without
an unlocked vault yields no secrets.

Jump-to-browser uses Playwright `bring_to_front()` on the task's own
page (works with the headed desktop browser), scheduled on the engine
loop so the click never blocks the UI.

Tests (`test_step6.py`, 9 tests): controller alert-once + focus/resume,
smoothness budgets while 5 fake tasks run, ntfy/Telegram payloads,
push-failure isolation, settings/vault secret separation, speed-mode
mapping, the HTTP preview API end-to-end (demo → waiting → focus →
resume → done), and a real-engine bridge smoke test (captcha page →
wait list → resume → done). Full suite: **37 tests passing** (2 widget
tests skipped — no Qt/libGL in this sandbox; they run on a desktop).
No regression to Steps 1–5.

## Step 7: advanced features + quality layer (done)

Every feature is measured on the task's timing record and switchable off
(`FASTBOT_*` env or the Settings screen). Safety guards are the one
exception: they are **not** switchable — the app always stops and asks
the user before money movement and never tries to solve a captcha
(Step 4, re-verified through the desktop bridge in Step 7 tests).

1. **Self-healing** — a failed replay or step retries differently
   (re-snapshot + replan, smart-wait + rematch, scroll-into-view), fixes
   and re-saves the cached script as a new version, and only then parks
   the task on the user wait list (`step_failed`, with progress kept).
   Measured: crafted broken-hint script healed, **v1 → v2**, user never
   called; exhaustion parks only after retries. `timing.heal_attempts`.
2. **Learning memory** (`agent/learning.py`, SQLite) — sites worked on,
   successes/failures, common mistakes, and label aliases learned from
   healed matches ("Name" labelled "Full name"), injected into each plan
   (`timing.memory_hits`). Repeat task types also hit the Step-3 script
   cache at **0 model calls**.
3. **Speculative execution** — while a model planner decides, the engine
   focuses the first empty field in parallel. Measured with a 0.3 s fake
   model: the field was focused *during* the wait (0 added seconds);
   `timing.speculative_actions`. Deterministic/local plans skip it.
4. **Smart wait** — navigation waits on the exact `framenavigated`
   event, forms on `wait_for_selector`, never fixed sleeps (the only
   `asyncio.sleep` left in engine code is the provider rate limiter).
   Measured: a form rendered at 700 ms is found in 0.84 s waited with
   smart wait ON (done) vs failed-fast OFF.
5. **Profit meter** — per task type: pay/task (Settings: per-type table
   or default), seconds, AI cost, **profit/hour on accepted work only**.
   Losing types are flagged (⚠️) and can be stopped from the panel;
   stopped types are refused at submit with a clear message.
6. **Daily report** — finished/failed/waiting, avg speed, AI spend,
   model calls, slowest steps (per-phase averages) and slowest tasks,
   shown in the app header/panels (`/api/report` in the preview).
7. **Local model fallback** — `FallbackPlanner`: cloud/API failure falls
   through to the local planner (or the downloaded local model when
   configured) for simple steps; `timing.local_fallback_used`. Measured
   with a simulated outage: task completes, fallback counted.
8. **Safety limits** — unchanged from Step 4 and unconditional: money
   clicks are dropped (user does them), captchas pause the task.
9. **Crash recovery** (`agent/checkpoint_store.py`) — checkpoint after
   every step (post-navigation), vault values stripped (including from
   history signatures — caught by test). After a cut, the app offers
   ♻️ Resume where it stopped. Measured: power-cut after stage 1 →
   fresh browser resumes on page 2 and finishes, page 1 loaded once.

**Quality layer** (`agent/quality.py`, ON by default, switchable) —
before the final submit click (and before returning extracted answers):
(a) re-reads the instruction and checks every requested fill/check;
(b) a cheap pass flags empty/copied/generic/off-topic answers, plus an
optional cheap-model second opinion (hard-capped, vault values
redacted — it only engages when a cheap model is actually configured);
(c) fail/unsure ⇒ the filled form parks on the wait list as
`quality_review` — a guess is never submitted; (d) accepted/rejected
outcomes (auto-provisional from the gate, corrected by ✓/✗ buttons on
finished cards) build quality scores per type and site;
(e) a type whose rejection rate exceeds your limit (default 30% after
5 samples) auto-pauses with a notice. Gate cost: **~0.1 ms** for the
heuristics, hard-capped at `quality_max_seconds` (default 3 s) with a
model. Scores sit next to the profit meter; profit/hour counts only
accepted work. Measured: `Comment = "test"` blocked pre-submit
(submit endpoint untouched), resumed after review; good answer passes.

**Speed accounting (happy path).** Step-2 benchmark with Step 7 ON:
**0.044 s/task** (20/20, ~3× vs Step-1's 0.1309) vs **0.0416 s/task**
with all Step-7 features switched OFF — the layers cost ≈2–3 ms/task
(checkpoint writes 0.3 ms/task after WAL tuning, quality gate 0.1 ms,
rest is Step-3 cache saves already counted). One real regression was
caught and fixed during Step 7: smart wait initially waited 3 s on
text-only pages; it now only engages when the instruction needs
interactive elements. Full suite: **57 tests passing** (3 widget tests
skipped — no Qt/libGL here). Benchmark: `benchmark/run_step7_benchmark.py`
→ `results_step7.json` (PASS on every feature).

## Step 8: final speed audit + packaging (done)

Final benchmark (`benchmark/run_final_benchmark.py` → `results_final.json`):
50 varied tasks (2-field forms, 3-field forms, selects, checkboxes,
reads, two-page funnels, 500 ms-delayed pages, comment boxes), each on a
unique path so the pattern cache starts cold, every result verified
against the expected value read back from the page. Sequential vs
5-in-parallel via `TaskQueue`, plus a latency-bound diagnostic (server
sleeps 300 ms/page — the honest scaling test on this 2-core sandbox).

| run | avg s/task | tasks/min | calls/task | cost/task |
|---|---|---|---|---|
| Step 1 baseline (20 tasks, sequential) | 0.1309 | 458.4 | 1.00 | $0.000000 |
| Step 8 final, sequential (50 varied) | 0.0833 | 720.6 | 1.12 | $0.000000 |
| Step 8 final, parallel x5 (50 varied) | 0.0513 | 1170.3 | 1.12 | $0.000000 |

Verified 50/50 in both modes, peak concurrent 5. Throughput vs Step 1:
**x1.57 sequential, x2.55 parallel** on this CPU-saturated 2-core box
(latency-bound diagnostic: x3.45). Step-2 regression check still passes:
0.0333 s/task = **3.93x** vs Step 1. Solo phase profile (cold simple form):
33 ms/task = navigation 22.6 + snapshot 5.9 + actions 3.7 + everything
else <0.3 ms; pattern-cache hits: ~3 ms/task at 0 calls.

Five slowest operations found and optimized:

1. **Navigation** — `goto` default is now `domcontentloaded` (was
   `load`): ~15% faster locally, much more on real pages; late elements
   are covered by smart-wait. `load` remains the quality-mode choice.
   Never `networkidle`.
2. **Smart wait** — already event-driven; in the final-mix numbers it is
   mostly intrinsic page delay (the 500 ms delayed tasks), not overhead.
   Scoped to instructions that need interactive elements (Step 7).
3. **Snapshot** — labels via `textContent` (was `innerText`), body text
   via a TreeWalker excerpt capped at 800 chars (captcha signals still
   scan full text), element list capped at 400. Measured ~36% faster on
   a synthetic 200-field page (29.3 → 18.8 ms), identical labels.
4. **Actions** — `scrollIntoView` only when the element is actually
   off-screen (both batch scripts).
5. **Pattern-cache save** — SQLite WAL + `synchronous=NORMAL`:
   2.93 → 0.23 ms/task. Plus: learning-store writes batched to one
   commit per task finish, planner instruction parsing LRU-cached
   (~5 parses/task → 0.2 µs), indexed site/outcome lookups.

Nothing was removed from the fast path — the Step-7 layer measured
0.03–0.44 ms/task across its phases; the quality gate is 0.03 ms/task.

Packaging: `packaging/` holds a PyInstaller spec + `build_windows.bat`
+ Inno Setup installer script producing a single `FASTBOT-Setup.exe`
(per-user install, bundled Chromium, data in `%LOCALAPPDATA%\FASTBOT`
via `config.data_dir()`). PyInstaller cannot cross-compile, so the
`.exe` is built on Windows; the identical spec was executed end-to-end
in this Linux sandbox and smoke-tested (`--help`/`--demo`). Details:
`packaging/README_WINDOWS_BUILD.md`. User guide with every
speed-affecting setting: `USER_GUIDE.md`.

Full suite after Step-8 changes: **57 tests passing (3 skipped)**.

## Step 9: Gmail connection (read-only) + final integration (done)

Official Gmail API with the single `gmail.readonly` scope — Google makes
sending/deleting/modifying impossible, and the client classes here
deliberately expose no send/delete/modify methods at all. The user
connects once (installed-app OAuth loopback flow); access + refresh
tokens are stored as one JSON entry inside the encrypted vault (Step 5).

1. **Verification codes** — `gmail/mailbox.py` extracts codes (grouped
   digits, plain runs, alphanumeric, keyword-anchored both ways; dates/
   amounts/order numbers rejected) and the engine waits for the matching
   message, then injects the code engine-side (the model never sees it).
   Wakeup is push-first (`users.watch` → Pub/Sub → local webhook) with an
   immediate targeted search + polite history polling as fallback, so
   codes land in seconds with no fixed polling delay on the happy path.
2. **Confirmation links** — best-scoring link (verify/confirm/token
   keywords, site/sender domain) is opened in the task's own browser
   context and the task continues there.
3. **Client messages** — matched to a running/waiting task by
   sender/subject/brand/time; summarized (heuristic, or the cheap model
   when configured, with the email framed as untrusted data) and a draft
   reply is parked on the Step-4 wait list for the user to edit and send
   personally. The app never sends (it cannot).
4. **No cross-talk** — expectations score sender domain, brand tokens,
   subject keywords, content presence and a time gate; a message
   satisfies at most one expectation (consumed set). Decoy codes from
   other senders are rejected on routing score; stale mail is rejected
   on time.
5. **Untrusted content** — mail is data only: extraction + summary.
   Instructions inside mail are never followed (tested with a hostile
   "ignore instructions…" body; the draft stays a polite template).

Final integration benchmark (`benchmark/run_final_benchmark.py`):
50 varied tasks including 6 email-code, 2 confirmation-link (in-context),
1 client-message (parks with draft, then resumes), 1 captcha
(waits-for-user, slot frees, resumes) — verified **50/50 sequential and
50/50 parallel**, codes **12/12**, links **4/4**, decoy code typed
nowhere, mail sent by app: **0**, quality global **50 accepted / 0
rejected / score 1.0** (per-type table printed by the benchmark).
Parallel ×5: **0.0564 s/task, 1064.4 tasks/min** vs Step-1 458.4/min
(**x2.32**; latency-bound diagnostic x3.45). Sequential wall (450/min)
includes simulated mail-arrival latency on the 8 email tasks. One-page
app summary: `SUMMARY.md`. Full suite: **79 tests passing (3 skipped)**.

## Real-world runs (after Step 9)

`REAL_WORLD_GUIDE.md` walks through, in plain language: adding a cloud
AI key (desktop vault or `FASTBOT_MODEL_PROVIDER=browseruse` + provider
env vars), connecting a spare read-only Gmail test account
(`credentials.json` + OAuth consent screen), building the Windows
installer on Windows (`packaging/build_windows.bat`), and running
`benchmark/run_real_tasks.py` — 10 live tasks on automation-practice
test sites printing per-task wall/model seconds, calls, cost and
success into `results_real.json` for comparison against the Step-9
localhost numbers. Three real-world slowdowns found by inspection and
fixed with locally measured A/Bs: JS-rendered forms no longer waste a
model round (form-control smart-wait; localhost delayed-form test:
failed/4 rounds → done/1 round), snapshots stop visibility checks at
400 and no longer build+lowercase the whole body text for captcha
phrases (28.1→26.4 ms median on a 3000-button page), and the Browser
Use planner now runs text-only (`use_vision=False` — no screenshot per
step) with honest internal step counting via `number_of_steps()`.

## Layout

```text
fastbot/
├── src/fastbot/
│   ├── config.py            settings (env-driven)
│   ├── timing.py            per-task timing + summary
│   ├── browser/manager.py   persistent browser, blocking, snapshots
│   │   └── page_reader.py     compact numbered element list (1 evaluate)
│   ├── agent/
│   │   ├── quality.py       Step-7 quality gate (rules + cheap pass)
│   │   ├── learning.py      Step-7 memory/profit/quality/report store
│   │   ├── checkpoint_store.py  Step-7 crash-recovery checkpoints
│   │   ├── planner.py       Plan/Action + deterministic ID planner
│   │   ├── browseruse_planner.py  Browser Use Agent planner (LLM-driven)
│   │   ├── executor.py      Playwright action execution (+ hint replay)
│   │   └── pattern_cache.py SQLite pattern scripts (Step 3)
│   ├── gmail/               Step-9 read-only Gmail: client (real+fake),
│   │                          mailbox router/matcher/watcher, vault auth
│   ├── tasks/engine.py      TaskEngine.run_task(url, instruction)
│   ├── tasks/queue.py       5-slot scheduler + human wait list
│   └── ui/                  Step-6 desktop app (PySide6) + preview server
│       ├── app_controller.py  snapshots, alerts, settings store (vault secrets)
│       ├── engine_bridge.py   engine thread / fake engine for demos
│       ├── main_window.py     dark window: Tasks / Vault / Settings
│       ├── vault_screen.py    Step-5 vault screen
│       └── preview_server.py  web mirror of the same controller
├── benchmark/run_benchmark.py (20 tasks) + run_cache_benchmark.py (×10 repeats)
│   └── run_final_benchmark.py (Step-8: 50 varied tasks, x1 vs x5, slowest ops)
├── packaging/               PyInstaller spec + build_windows.bat + Inno Setup .iss
├── USER_GUIDE.md            short user guide + every speed-affecting setting
└── tests/test_step1.py … test_step7.py (57 tests)
```

All nine steps are complete. Natural next work (not done): notarised/
signed Windows builds, a real-machine (4+ core) parallel benchmark with a
cloud model to measure end-to-end $/task, and per-site script auto-expiry.
