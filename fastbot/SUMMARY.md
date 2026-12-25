# FASTBOT — one-page summary

**What it is.** A desktop app that runs tiny paid web micro-tasks
(form fills, sign-ups, surveys, verifications) autonomously and as fast as
possible. You paste a link + a plain-language instruction; five tasks run
in parallel, each in its own browser context; you only intervene when a
captcha/human check appears or a client draft needs your edit.

**How it works (the fast path).** One persistent browser process serves
every task. Each page is read as compact numbered text (never screenshots),
the planner answers with up to 5 batched actions, and the executor runs the
batch in a single page evaluation. Successful runs are saved as reusable
scripts (SQLite pattern cache): repeats of a known page run with **zero
model calls** (~3 ms/task measured). Changed pages fall back to the model,
self-heal, and re-save as a new script version. Cloud keys rotate through a
shared rate limiter with a cheap/smart router; a local planner/model works
offline. Everything is timed per task (total, model, calls, cost) and shown
on the task cards.

**Email (Gmail, read-only).** With the official Gmail API's `readonly`
scope — Google itself makes sending/deleting impossible for this app —
FASTBOT watches for what tasks need: verification codes (extracted and
typed into the waiting field, matched by sender/subject/time so parallel
tasks never mix codes), confirmation links (opened in the same browser
context, task continues), and client messages (summarized; a draft reply
is prepared and parked on the wait list for you to edit and send
yourself — the app never sends). New mail arrives by push where a
Pub/Sub topic is configured, else by an immediate targeted search plus
gentle polling. Email content is untrusted data: only codes, links and
summaries are extracted; instructions inside mail are never followed.
Tokens live in the encrypted vault (AES-256-GCM, one master password),
never in plaintext, and vault values never reach the model — it only
names the field/key.

**Safety (not switchable).** Captcha/human-check or any
deposit/withdrawal: that task stops, turns red, sounds an alarm, notifies
your phone (free push service of your choice), frees its slot, and waits
for you; everything else keeps running. Crash/power-cut checkpoints resume
tasks exactly where they stopped (vault values stripped from checkpoint
files). A quality gate checks answers before submit, learns from your
✓/✗ verdicts, auto-pauses task types that keep getting rejected, and a
profit meter shows $/hour on accepted work only.

**How to start it.**
- Windows (end users): install `FASTBOT-Setup.exe` (see
  `packaging/README_WINDOWS_BUILD.md`) and launch FASTBOT. First run:
  set a vault master password, add your identities, pick a model
  (local/cloud/downloaded), optionally connect Gmail.
- Developers: `python -m venv .venv && pip install -r requirements.txt`
  (plus `PySide6-Essentials` for the window), then
  `python -m fastbot.ui` (`--demo` shows five simulated tasks;
  `python -m fastbot.ui.preview_server --demo` gives a web mirror).

**How to keep it fast.** Speed mode *turbo* in Settings; pattern cache on
(repeats = 0 calls); ≤5 parallel tasks (2–3 on a 2-core machine); heavy
resources blocked; navigation waits for `domcontentloaded`, not `load`;
smart wait instead of sleeps. Every speed-affecting setting is listed in
`USER_GUIDE.md`. Measured (sandbox, 2 cores, localhost): Step-1 baseline
0.1309 s/task → final 0.0564 s/task at ×5 parallel (1064 tasks/min);
latency-bound scaling ×3.45; cache-hit repeats ~3 ms.

**Still slow / fragile (honest list).** Navigation is the floor on real
sites (network-bound; parallelism is the lever). Snapshot costs ~6 ms
(round-trip floor) and caps at 400 elements / 800-char excerpt. The live
Gmail path is code-complete but was verified against a fake service in
the sandbox, not a real account; push needs your own Pub/Sub topic +
reachable webhook, otherwise search+poll gives seconds-level delivery.
Cloud-model cold-task latency isn't measured here (pattern cache and
speculation offset it on repeats). The Windows build is unsigned —
expect occasional antivirus prompts until it's code-signed.
