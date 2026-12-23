# Building Zack Pilot on Windows 11

Status of verification: the Python core, tests, web UI, benchmark and server
were built and tested in a Linux sandbox (51 tests passing, simulated
provider, synthetic screen). The Windows-only paths (GDI capture, SendInput,
Credential Manager via ctypes, UI Automation) are implemented against the
documented Windows APIs but **must be verified on a real Windows 11 PC** —
none of them could run in the sandbox. The Rust/Tauri shell was not compiled
in the sandbox (no Rust toolchain there). Follow the spec §8 advice: build
one milestone at a time on Windows 11 and test as you go.

## 1. Install prerequisites (once)

1. **Python 3.10+** — https://www.python.org/downloads/ — tick
   *"Add python.exe to PATH"* during setup.
2. **Rust** — https://rustup.rs (only needed for the Tauri MSI shell; the
   portable zip works without it).
3. **Microsoft C++ Build Tools** (for Tauri/WebView2):
   https://visualstudio.microsoft.com/visual-cpp-build-tools/ — choose
   *"Desktop development with C++"*. WebView2 is preinstalled on Windows 11.
4. Optional but recommended: **Ollama** https://ollama.com (free local
   models) and/or **OpenCode** https://opencode.ai if you want the bridge.

## 2. Build

```powershell
cd zack-pilot
powershell -ExecutionPolicy Bypass -File packaging\build_installer.ps1
```

This runs the tests, builds the PyInstaller sidecar, makes
`dist\ZackPilot-portable.zip`, and — when Rust is present — the Tauri
**MSI/NSIS installer** in `rust-tauri\target\release\bundle\`.

Portable-only route (no Rust):

```powershell
python -m venv .venv
.venv\Scripts\pip install -e ".[vision,tray,uia,live,dev]"
pyinstaller packaging\zack_pilot.spec --noconfirm
# run: dist\zack-pilot\zack-pilot.exe serve --dry-run   (try dry-run first!)
```

## 3. Verify on Windows 11 (do these in order)

1. `zack-pilot doctor` — capture backend (Windows GDI) OK, key store =
   `windows-credential-manager`, executor = `windows-sendinput`.
2. `zack-pilot serve` → Settings → choose provider → paste key →
   **Save key** downloads nothing to disk; check Windows Credential Manager
   (search *"Credential Manager" → Generic credentials → `ZackPilot/<provider>`*).
3. **Dry-run first:** `zack-pilot task "Open Notepad and type hello" --dry-run`
   (records actions, moves nothing).
4. **The real test:** with a real key, run the same task *without* `--dry-run`
   and confirm Notepad opens and `hello` appears. Voice: use the 🎤 button
   (Chrome/Edge) and speak the task — watch the first step start early.
5. Stops: STOP button, **Esc twice**, and **moving the mouse** must all take
   control instantly.
6. Safety: ask it to *"send an email to …"* — it must pause and ask you.
7. Benchmark: `zack-pilot benchmark --provider openai` (real, measured) and
   compare modes; also try the simulated one offline.
8. If an app runs as **administrator**, Windows blocks input from a normal
   process — run Zack Pilot as administrator for those apps (expected OS
   behaviour, not a bug).

## 4. Troubleshooting

| Symptom | Fix |
|---|---|
| Black/failed capture | Re-run `zack-pilot doctor`; allow screen recording; try `.[vision]` (Pillow backend) |
| Clicks do nothing in an admin app | Run Zack Pilot as administrator |
| "no API key" | Settings → Save key (or `zack-pilot keys set openai`) |
| 401 from provider | Re-paste the key; check plan/permissions |
| Voice button does nothing | Use Chrome/Edge; allow microphone; or type the task |
| Rust/Tauri build errors | Install C++ Build Tools + WebView2; see https://v2.tauri.app/start/prerequisites/ |

## What the MSI contains

- `rust-tauri/` shell (tray icon, Ctrl+Shift+Space, overlay window) — Rust/Tauri 2.
- The PyInstaller `zack-pilot` sidecar (Python core) next to it as
  `binaries/zack-pilot-<triple>.exe`, started automatically on 127.0.0.1:8765.
- If you skip Rust entirely, the portable zip gives the same agent via the
  browser UI (plus optional `pystray` tray icon) — everything except the
  native overlay window/hotkey shell.
