# FASTBOT — short user guide

FASTBOT runs tiny paid web micro-tasks (sign-up forms, surveys, data entry)
autonomously and as fast as possible. Paste a link + a plain-language
instruction, press **Start**, and watch the task cards move. Each card shows
the current step, elapsed seconds, model calls and cost — the speed numbers
are always on screen.

## First run

1. Launch FASTBOT (Start menu shortcut after install).
2. Open the **Vault** tab and set a master password (unlocks once per
   session; the vault auto-locks after 5 min idle). Add the identities it
   may use: your name, emails, passwords, date of birth, ID photos.
   Everything is stored AES-256 encrypted on this computer only. The AI
   model **never** sees these values — it only says “fill field X from
   vault key Y”, and the app fills the real value itself.
3. Open **Settings** and choose your model:
   - **Local (offline, free)** — the built-in deterministic planner. Handles
     straightforward instructions (“Fill Name with …, then click Submit”) at
     zero cost per call. Good default.
   - **Cloud API** — paste an API key (keys are kept out of logs; multiple
     keys rotate automatically). Use a cheap model for simple steps and a
     smart one for hard steps; FASTBOT routes automatically.
   - **Downloaded local model** — point `local_model_path` at an Ollama-style
     model folder if you prefer a real local LLM.
4. Set **Speed mode** (see the table below) and **parallel tasks** (up to 5).

## Running tasks

- **Task board:** paste the link, write the instruction in plain language,
  press Start. Examples: “Fill Name with vault:full_name, Fill Email with
  vault:email_main, Select Course with Pro, Check I agree, then click
  Submit”.
- Repeat tasks on the same site run from a saved script with **0 model
  calls** (pattern cache) — they take milliseconds. If the site changes its
  layout, FASTBOT notices, asks the model once, fixes the script and saves
  the new version.
- **Waiting-for-you area (red):** if a page shows a captcha / human check,
  or involves a deposit or withdrawal, that task stops immediately, turns
  red, plays a loud sound, sends a desktop notification (and a phone push
  if you configured one in Settings — free services like ntfy or Telegram).
  Press the big **Jump to browser** button, solve it yourself, and the task
  resumes exactly where it stopped. FASTBOT never solves captchas and never
  moves money — those are hard rules, not settings.
- On finished cards, **✓ Accept / ✗ Reject** teaches the quality score. A
  task type whose rejection rate passes your limit (default 30% after 5
  samples) pauses automatically so it stops wasting money.
- The **profit meter** shows $/hour counting only accepted work, and the
  **daily report** summarises finished/failed/waiting tasks and spend.

## Email: codes, confirmation links, client drafts (Gmail, read-only)

Connect your Gmail once (Settings → **Connect Gmail**) and FASTBOT can
finish the many micro-tasks that hinge on email:

- **Verification codes.** If a task's page/instruction needs a code sent
  to your email, FASTBOT watches for it and types it in — matched by
  sender, subject and arrival time, so five parallel tasks never receive
  each other's codes. A decoy code from another sender is ignored. New
  mail is caught by push notifications where you configure a Pub/Sub
  topic (Settings → Gmail push topic, optional), otherwise by an
  immediate targeted search the moment a task starts waiting, plus gentle
  polling while tasks wait — codes land in seconds either way.
- **Confirmation links.** When the message holds a “confirm your account”
  link, FASTBOT opens it in the same browser context and continues the
  task from there.
- **Client messages.** If an employer/client writes about a task, FASTBOT
  summarizes the message and prepares a draft reply on the wait list.
  You read it, edit it, and send it yourself — the app opens with the
  draft ready but **never sends anything**. It only has Google's
  `gmail.readonly` permission, so sending/deleting/changing mail is
  impossible for it, not just disabled. Email is untrusted data:
  instructions inside a message are never followed; only codes, links
  and summaries are extracted.

**One-time setup (your Google account, your consent):** create a project
in the [Google Cloud Console](https://console.cloud.google.com),
enable the **Gmail API**, configure the OAuth consent screen, create an
OAuth client of type **Desktop app**, and download its
`credentials.json` into FASTBOT's data folder (`%LOCALAPPDATA%\FASTBOT\`
on Windows, `fastbot/data/` in dev runs). Then Settings → **Connect
Gmail**, approve the read-only access in your browser once. The tokens
are stored in your encrypted vault (never plaintext). **Disconnect
Gmail** wipes them.

## Every setting that affects speed

Speed mode is the master switch; the rows below are what it (and the
Settings screen / `FASTBOT_*` env vars) actually change. Defaults are tuned
for speed — measured overhead of all of them together is ~2–3 ms/task.

| Setting | Default | Effect on speed |
|---|---|---|
| **Speed mode** `speed_mode` | balanced | **turbo**: fastest everything (cheap model, cache, blocked resources, early navigation). **balanced**: fast defaults. **quality**: images/fonts load, waits for full page load, favour smart model — slower but surer on fragile pages. |
| **Parallel tasks** `max_concurrent` (`FASTBOT_MAX_CONCURRENT`) | 5 | How many tasks run at once, each in its own isolated browser context. The single biggest throughput lever on latency-bound work. |
| **Pattern cache** `cache_enabled` (`FASTBOT_CACHE`) | on | Repeats of a known page run the saved script: **0 model calls**, ~3 ms/task measured. Turn off only to debug a site. |
| **Gmail code wait** `gmail_code_wait_timeout_s` (`FASTBOT_GMAIL_WAIT_TIMEOUT_S`) | 90 s | How long a task may wait for its code/confirmation email before parking on the wait list for you. Push/search normally delivers in seconds; this cap only bites when mail never arrives. |
| **Gmail polling** `gmail_poll_active_s` / `gmail_poll_idle_s` (`FASTBOT_GMAIL_POLL_ACTIVE_S`, `…_IDLE_S`) | 5 s / 60 s | History-poll cadence while tasks wait vs idle (fallback when push isn't configured). Lower = faster pickup, more API calls. |
| **Gmail push topic** `gmail_push_topic` (`FASTBOT_GMAIL_PUSH_TOPIC`) | unset | Pub/Sub topic (`projects/<p>/topics/<t>`) for instant push wakeups. Optional; without it, on-demand search still finds codes in seconds. |
| **Block heavy resources** `block_heavy_resources` (`FASTBOT_BLOCK_HEAVY`) | on (off in quality mode) | Skips images/fonts/ads/trackers. Large win on real pages; turn off if a site hides content in images. |
| **Navigation wait** `navigation_wait_until` (`FASTBOT_NAV_WAIT`) | `domcontentloaded` (`load` in quality mode) | How long `goto` waits before acting. DCL is ~15% faster locally and much faster on real pages; late elements are caught by smart-wait. |
| **Smart wait** `smart_wait_enabled`, `smart_wait_timeout_ms` (3000) | on | Waits for the exact element/event instead of fixed sleeps. The timeout only costs time on pages where the element never appears. |
| **Speculative focus** `speculative_execution_enabled` | on | Focuses the likely next field while the model decides. Measured: 0 added seconds. |
| **Quality gate** `quality_enabled`, `quality_max_seconds` (3.0), `quality_cheap_model` | on, cap 3 s | Pre-submit check that the answer matches the instruction. Heuristics cost <0.1 ms/task; the optional cheap-model pass runs only if you configure `quality_cheap_model`, inside the 3 s cap, without blocking other tasks. Unsure ⇒ task waits for your review instead of submitting a guess. |
| **Self-healing** `self_healing_enabled` | on | On a failure: retry differently, update the saved script, only then ask you. Costs time only on tasks that are already failing. |
| **Learning memory** `learning_memory_enabled` | on | Remembers label aliases (“E-mail” = Email) and past mistakes per site; saves model calls over time. |
| **Local fallback** `local_fallback_enabled`, `local_model_name` / `local_model_path` | on | If the cloud model/API is down, simple steps fall back to the local model instead of stalling. |
| **Crash recovery** `crash_recovery_enabled` | on | Checkpoint after every step (vault values are stripped before saving). ~0.3 ms/task measured; resumes exactly after a crash/power cut. |
| **Model routing** `cheap_model` / `smart_model` (`FASTBOT_CHEAP_MODEL`, `FASTBOT_SMART_MODEL`) | — | Cheap model for easy steps, smart model for hard ones. Turbo mode routes everything to the cheap model. |
| **Rate limiter** `rate_per_minute` (`FASTBOT_RATE_PER_MINUTE`) | 60/provider | Shared cap on cloud calls per minute. More API keys = more headroom. Local planner is not rate-limited. |
| **Retries** `max_retries`, `retry_backoff_base_s` (`FASTBOT_MAX_RETRIES`, `FASTBOT_RETRY_BACKOFF_S`) | 3, 0.5 s | Only paid on failing calls; raise the backoff if a provider is flaky. |
| **Headless browser** `headless` (`FASTBOT_HEADLESS`) | on | Headless is faster. Switch to headed when you need to see/solve a human check yourself. |
| **Timeouts** `navigation_timeout_ms`, `action_timeout_ms` | 15 s, 5 s | Ceilings that only bite on broken/slow pages; lowering them fails bad tasks faster but may abort slow-but-valid ones. |

Not switchable (by design): stopping on captcha/human-check and on any
deposit/withdrawal, with sound + notification, while other tasks keep
running.

## Where your data lives

- Installed app: `%LOCALAPPDATA%\Programs\FASTBOT` (per-user, no admin).
- Vault, pattern cache, learning and checkpoint databases, settings:
  `%LOCALAPPDATA%\FASTBOT\` — preserved across upgrades/uninstalls.
  Override with the `FASTBOT_DATA_DIR` environment variable.
- In dev runs (`python -m fastbot.ui` from the repo) the same files live in
  `fastbot/data/`.

## Running on the real internet (10-task live test)

For step-by-step setup — AI API key (desktop vault or env vars), a spare
read-only Gmail test account, building `FASTBOT-Setup.exe` on Windows,
and a scripted run of 10 real tasks on automation-friendly test sites
(per-task wall/model seconds, calls, cost, success) — follow
[`REAL_WORLD_GUIDE.md`](REAL_WORLD_GUIDE.md) and run
`python benchmark/run_real_tasks.py` on your own machine. The Step-9
benchmark numbers are localhost-only; the real run is where the honest
internet numbers live.

## Troubleshooting

- **Task stuck red:** press *Jump to browser*, do the human step, it resumes.
- **Same site keeps failing:** the saved script is probably stale — reject
  the result with ✗, or delete its row from the pattern cache DB
  (`patterns.db` in the data dir); the next run re-learns it.
- **Everything slow:** check Speed mode = turbo, parallel tasks = 5, and
  that the page is not in quality mode waiting for full `load`. On a
  2-core machine, 5 parallel Chromiums saturate the CPU — 2–3 parallel is
  the sweet spot there.
- **App won't start after install:** see `packaging\README_WINDOWS_BUILD.md`
  (console-build variant shows the error instead of a dialog).
