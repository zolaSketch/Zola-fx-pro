# FASTBOT on the real internet — step-by-step guide

Simple version, in order. Three setup jobs (about 30–45 minutes total):

1. **Add your AI key** — so FASTBOT has a brain (a cloud model).
2. **Connect a test Gmail account** — optional, for email codes.
3. **Build the Windows app** — one installer file to share/run.

Then one command runs **10 real tasks** and prints honest numbers
(seconds, model seconds, calls, cost, success) for each task.

> **Safety rules (always):** only use FASTBOT on websites that allow
> automation test sites like the ones in Part 4, and only with accounts
> that are yours. Never type your API key into chat, email, or any
> website — it goes only into FASTBOT's own settings on your machine.

---

## Part 1 — Add your AI API key

You need a key from an AI provider (OpenAI, Anthropic, Google...).
FASTBOT works with any of them through its "browseruse" provider.

**Step 1. Get a key (2 minutes).**

- OpenAI: <https://platform.openai.com/api-keys> → sign up → *Create new
  secret key* → copy it once (it looks like `sk-...`).
- Anthropic: <https://console.anthropic.com/settings/keys> → *Create Key*.
- Add a small billing limit (e.g. $5) on the provider's billing page so
  you can never overspend by accident.

**Step 2. Paste it into FASTBOT — pick ONE way:**

### Way A — inside the desktop app (easiest)

1. Open FASTBOT → **Settings** tab.
2. *AI provider* → choose **`browseruse`**.
3. *Model name* → type the model, for example `openai/gpt-4o-mini`
   (the format is `provider/model`). Fast + cheap choices:
   - `openai/gpt-4o-mini` — $0.15 per million input tokens [1](https://developers.openai.com/api/docs/models/gpt-4o-mini)
   - `anthropic/claude-haiku-5-5` — $0.10 / $0.50 per million [1](https://platform.claude.com/docs/en/about-claude/pricing)
4. *API keys (vault only)* → paste your key (comma-separated if several).
   The field hides what you typed. Press **Save**.
   The key is stored **inside your encrypted vault**, never in a plain
   settings file. After saving, the field just says "Saved in vault ✓".

### Way B — environment variables (for the Part 4 test script)

Open PowerShell in the `fastbot` folder and type:

```powershell
$env:FASTBOT_MODEL_PROVIDER="browseruse"
$env:FASTBOT_MODEL="openai/gpt-4o-mini"
$env:OPENAI_API_KEY="paste-your-key-here"
$env:FASTBOT_COST_PER_CALL_USD="0.0002"
```

(Mac/Linux: same lines with `export NAME=value` instead of `$env:NAME="value"`,
and `ANTHROPIC_API_KEY` / `GOOGLE_API_KEY` if you picked those providers.)
These settings last for that PowerShell window only — fine for the test run.

**What one task costs:** a task uses roughly 2,000–6,000 input tokens.
At the prices above that is a fraction of a cent per task — the whole
10-task test in Part 4 should cost well under one cent.

**If a key ever leaks:** delete it on the provider's website and make a
new one. FASTBOT will never show you the saved key again by design.

---

## Part 2 — Connect a real Gmail *test* account (optional)

FASTBOT only ever gets Google's **read-only** permission: it can read
mail, it physically cannot send, delete, or change anything.

> Make a **separate spare Google account** for tests
> (<https://accounts.google.com/signup>). Do not connect your main
> personal mailbox.

**Step 1. Turn on the Gmail API in your Google project (5 minutes).**

1. Go to <https://console.cloud.google.com> → top bar → project menu →
   *New Project* → name it `fastbot-test` → *Create*.
2. Left menu → *APIs & Services* → *Library* → search **Gmail API** →
   *Enable*.
3. *APIs & Services* → *OAuth consent screen* → *External* → fill:
   App name `FASTBOT`, your spare account's email in the support and
   developer-contact fields → *Save and Continue* through the scopes
   page (leave scopes empty — FASTBOT asks for read-only itself).
4. On the *Test users* page add your spare account's email → *Save*.
   (Google only lets listed test users connect until an app is
   "verified" — for your own test account that is exactly right.)

**Step 2. Download the client file.**

1. *APIs & Services* → *Credentials* → *Create Credentials* →
   *OAuth client ID* → Application type **Desktop app** → *Create*.
2. Click the download icon → save the file → rename it to
   **`credentials.json`**.
3. Put it in FASTBOT's data folder:
   - Windows app: `%LOCALAPPDATA%\FASTBOT\`
   - Running from source: `fastbot\data\`

**Step 3. Connect inside FASTBOT.**

1. Settings → Gmail section → **Connect Gmail**.
2. Your browser opens Google's sign-in → sign in with the **spare**
   account → tick allow for read-only access.
3. Back in FASTBOT the status line shows your spare address. Connected.

The tokens are saved in your encrypted vault. **Disconnect Gmail**
(same section) wipes them instantly.

**One Google quirk:** test-mode apps get refresh tokens that expire
after 7 days. If Gmail status ever shows "disconnected", just repeat
Step 3 — it takes 30 seconds.

**Test it:** run a task that needs an email code on a site that allows
automation and sends codes to addresses you own — FASTBOT finds the
code and types it for you. Client emails about a task appear as a
summary + draft on the wait list; you always send replies yourself.

---

## Part 3 — Build the Windows app

FASTBOT ships as `FASTBOT-Setup.exe` (installer) built with PyInstaller.
It must be built **on Windows** (the tool cannot cross-compile).

**Step 1. Install Python.** From <https://www.python.org/downloads/>
get Python 3.11 or newer (64-bit). During install, tick
**"Add python.exe to PATH"**. Check with `python --version` in a new
Command Prompt.

**Step 2. Get the code.** On this project's GitHub page choose
*Code → Download ZIP* (or `git clone`), unzip anywhere.

**Step 3. Build.** Open a Command Prompt in the `fastbot\packaging`
folder and run:

```bat
build_windows.bat
```

It will (1) create a virtual environment and install the exact pinned
packages, (2) download Chromium **once** (~170 MB — the shipped app
includes its own browser, end users install nothing extra),
(3) build `dist\fastbot\fastbot.exe`. If the free Inno Setup 6 is also
installed, you additionally get `dist\FASTBOT-Setup.exe` — a normal
per-user installer (no admin rights). Without Inno Setup, zip the
`dist\fastbot` folder and ship that; it runs as-is.

**Step 4. First run.** Launch FASTBOT → set a **vault master password**
(choose something memorable; it encrypts your vault on this machine and
never leaves it) → add your identities → Settings: provider `browseruse`
+ model + API key (Part 1, Way A). All data (vault, cache, settings)
lives in `%LOCALAPPDATA%\FASTBOT\` and survives reinstalls.

**Heads-up:** the build is unsigned, so Windows SmartScreen or an
antivirus may warn on first launch. That is normal for unsigned indie
builds — choose *More info → Run anyway* on a file you built yourself.
(Code-signing is the known fix; one-dir builds like this already trip
fewer false alarms than one-file builds.)

Full build details: `packaging/README_WINDOWS_BUILD.md`.

---

## Part 4 — Run the 10 real tasks

These run on public **test sites built for automation practice**
(`the-internet.herokuapp.com`, `saucedemo.com`) using only demo logins
those sites publish. No real accounts, no orders, no payments.

**Step 1.** In PowerShell, in the `fastbot` folder, set the four lines
from Part 1 Way B (same window).

**Step 2.** Run:

```powershell
.venv\Scripts\python benchmark\run_real_tasks.py
```

(macOS/Linux: `.venv/bin/python benchmark/run_real_tasks.py`.)
First run also downloads nothing extra — the venv from Part 3 (or
`pip install -r requirements.txt`) already has everything.

**Step 3.** Read the output. Per task you get exactly:

```
PASS login-demo        wall   4.21s  model   2.87s  calls  3  cost $0.000600  [miss] ...
```

- **wall** = real seconds on the clock for that task.
- **model** = seconds spent waiting for the AI provider.
- **calls** = model calls the agent really made (honest count).
- **cost** = estimated $ (uses `FASTBOT_COST_PER_CALL_USD`).
- **PASS/FAIL** = task finished *and* the expected text appeared.

Results are also saved to `benchmark\results_real.json`.

**The 10 tasks:**

| # | Site | What FASTBOT must do | Success text |
|---|------|----------------------|--------------|
| 1 | the-internet `/login` | Log in as demo user `tomsmith` | "You logged in successfully" |
| 2 | the-internet `/forgot_password` | Submit the forgot-password form | "Your e-mail's been sent!" |
| 3 | the-internet `/add_remove_elements/` | Click *Add Element* 3 times | "Delete" buttons appear |
| 4 | the-internet `/dynamic_loading/1` | Click *Start*, wait for the late text | "Hello World!" |
| 5 | the-internet `/keypresses` | Type the letter A | "You entered: A" |
| 6 | the-internet `/dropdown` | Select *Option 1* and report it | "Option 1" |
| 7 | saucedemo.com | Log in as demo user `standard_user` | "Products" page |
| 8 | the-internet `/tables` | Read the table, report a last name | "Smith" |
| 9 | the-internet `/status_codes/200` | Read the page, report the code | "200" |
| 10 | the-internet `/typos` | Read the page, report what's wrong | "typo" |

**Step 4.** Send me `results_real.json` (it contains no keys or secrets).
I will compare it with the benchmark below and fix the biggest real
slowdowns from *your* numbers — no guessing.

---

## Part 5 — Benchmark vs real life (fill in after your run)

The Step-9 benchmark (50 tasks, fake local pages, built-in local
planner — **not** real sites, kept here only as the baseline):

| | Avg sec/task | Tasks/min | Calls/task | Verified |
|---|---|---|---|---|
| Step-9 benchmark, sequential | 0.1333 | 450 | 1.06 | 50/50 |
| Step-9 benchmark, parallel ×5 | 0.0564 | 1064.4 | 1.10 | 50/50 |
| **Your real run (Part 4)** | — fill in — | — | — | — /10 |

Expect real tasks to be slower: real pages load over the internet and a
real model answers in ~0.5–3 s per call (the benchmark's planner answers
in ~0.03 ms). That gap is normal — the point of Part 4 is to measure it
precisely, per task, so fixes target the true bottlenecks.

## Troubleshooting (short list)

- **"model/provider error"** — the key's provider must match the model
  prefix: `openai/...` needs `OPENAI_API_KEY`, `anthropic/...` needs
  `ANTHROPIC_API_KEY`. Re-check Part 1 Way B in the *same* PowerShell window.
- **Task sits in "waiting for you" (red)** — the page showed a captcha or
  human check. That is by design: solve it in the browser yourself and
  the task resumes. FASTBOT never solves captchas.
- **Gmail says disconnected after a week** — normal test-app expiry;
  repeat Part 2 Step 3.
- **Windows blocks the exe** — unsigned-build warning; see Part 3 Step 4.
- **Everything is slow on a 2-core PC** — set *Parallel tasks* to 2–3 in
  Settings; 5 is for stronger machines.
