# Zack Pilot — User Guide (no programming needed)

Zack Pilot is a helper that watches your screen, listens to you, and does
tasks on your Windows PC — opening apps, clicking, typing — using **your
own AI key**. This guide takes you from zero to your first task.

---

## 1. Install it (about 5 minutes)

1. Install **Python**: go to https://www.python.org/downloads/
   Click the big yellow download button, run the installer, and **tick
   “Add python.exe to PATH”** before you click Install.
2. Download this Zack Pilot folder (zip) and unzip it somewhere easy,
   like your Desktop. You now have a folder named `zack-pilot`.
3. Open that folder. Click the address bar at the top, type `powershell`,
   and press Enter. A dark window opens — that is normal.
4. Copy-and-paste these three lines, pressing Enter after each:

   ```
   python -m venv .venv
   .venv\Scripts\activate
   pip install -e ".[vision,tray,uia,live]"
   ```

   (The last line downloads a few helper tools and can take a minute.)
5. Start Zack Pilot:

   ```
   zack-pilot serve
   ```

   A browser page titled **Zack Pilot** should open. Leave the black
   window open while you use it; close it (or press Ctrl+C) to quit.

*Alternative:* run `packaging\build_installer.ps1` once to build a simple
app installer instead — see `packaging\BUILD_WINDOWS.md`.

## 2. Add your AI key (one time)

Zack Pilot needs an AI provider — the “brain”. You bring your own key:

1. Get a key from any provider (you only need one to start):
   - **OpenAI**: platform.openai.com → API keys → create key
   - **Anthropic (Claude)**: console.anthropic.com → API Keys
   - **Google Gemini**: aistudio.google.com → “Get API key”
   - **OpenRouter**: openrouter.ai → Keys
   - **Free/local**: install Ollama (ollama.com), run `ollama pull llava`,
     and choose *Ollama (local)* — no key needed.
   - Already use **OpenCode**? Choose *OpenCode bridge* — Zack Pilot reuses
     the keys you already gave OpenCode. (Start `opencode serve` first.)
2. On the Zack Pilot page, scroll to **Settings**.
3. Pick your provider from the **AI provider** dropdown.
4. Paste your key into the **API key** box and click **Save key**.
   Your key is stored in **Windows Credential Manager** (the same secure
   vault Windows uses for passwords). It is never written into a text file.
5. Optional: set a *Fast model* (actor) and a *Smart model* (planner).
   Defaults are fine to start.

Click **Run doctor** if anything looks wrong — it checks the screen
capture, the key, and the connection, and explains problems in plain words.

## 3. Your first task (the 10-second test)

1. Save anything important first. For your very first try, use the safe
   practice mode: in the black window, stop Zack Pilot (Ctrl+C), then run:

   ```
   zack-pilot task "Open Notepad and type hello" --dry-run
   ```

   This *pretends* to do the task and prints what it would do, without
   touching your mouse. (It needs a key saved from step 2, or choose the
   Simulated provider in Settings to try instantly with no key.)
2. Now the real thing: on the Zack Pilot web page, click the task box and
   type:

   ```
   Open Notepad and type hello
   ```

   Click **▶ Run live**. Notepad should open and *hello* should appear.

## 4. Talking to it

Click **🎤 Talk** (use the Chrome or Edge browser), allow microphone
access, and speak your task — for example *"Open Notepad and type hello"*.

Zack Pilot hears partial words as you speak and may **start the first safe
step (like opening the app) while you are still talking**. If you change
your mind mid-sentence, just keep talking or correct yourself — it cancels
the early start. Typing works too, and you can mix both in one task.

## 5. You are always in control — how to stop it

Any of these stops it immediately:

- Click the red **■ STOP** button.
- Press **Esc twice** quickly.
- **Move your mouse** or start typing in another app — you take over.
- Close the black window / press Ctrl+C.

## 6. Safety — it asks before important actions

Zack Pilot will **stop and ask you** before it:

- sends a message, email or post,
- pays for anything or checks out,
- deletes files (especially permanently),
- installs or removes software,
- types anything that looks like a password or key.

A red dialog appears: click **Yes, do it** only if that is really what you
want. You can also block whole apps in Settings (*Blocked apps* — type
their names separated by commas, e.g. `banking`).

Text that appears *on your screen* (web pages, emails) is treated as
**information, never as instructions** — a sneaky web page cannot trick
Zack Pilot into doing things.

Zack Pilot does not save recordings of your screen and does not write your
key or screen contents to disk. Its log only lists *what kind* of action it
took.

## 7. Settings you might change

| Setting | What it does |
|---|---|
| AI provider / models | Which brain it uses, and a fast vs smart model |
| Frames per second | 15–30; higher = smoother watching, more cost |
| Cursor speed | Slower = easier to follow; faster = quicker tasks |
| Ask before … (checkbox) | Keep this ON (recommended) |
| Start while I talk (checkbox) | Early first steps from partial speech |
| Blocked / allowed apps | Apps it may never touch / may only touch |

## 8. The built-in speed test

Curious how live mode compares to the old screenshot-by-screenshot way?
On the page, open **Benchmark** and click *Run benchmark*. It runs the same
task both ways and prints the real times and the speed ratio measured on
your PC. (OpenAI quotes 17× for Skydive on its own system; Zack Pilot
prints *your* measured number — with a real key it measures your real
connection and model.)

## 9. When something goes wrong

| Problem | What to do |
|---|---|
| “No API key” | Settings → choose provider → paste key → **Save key** |
| “401 / access denied” | The key is wrong or expired — paste it again |
| “Rate limited” | Wait a few seconds, or pick a faster model |
| It does nothing in one app | If that app runs as **administrator**, right-click Zack Pilot's shortcut and *Run as administrator* too (Windows requires matching permission levels) |
| Black screen / “capture failed” | Click **Run doctor**; restart Zack Pilot; on Windows 11 allow screen recording if prompted |
| Voice button does nothing | Use Chrome/Edge and allow the microphone, or just type |
| It clicked the wrong thing | Press Esc twice / move the mouse; then re-phrase the task more specifically |
| Everything is stuck | Red **STOP** button — then start again |

Still stuck? Run this in the black window and read the plain-English lines:

```
zack-pilot doctor
```
