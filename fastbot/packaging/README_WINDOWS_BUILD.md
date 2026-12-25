# Building FASTBOT for Windows

FASTBOT ships as a single installable program: **FASTBOT-Setup.exe**, built
with PyInstaller (app) + Inno Setup (installer). PyInstaller cannot
cross-compile, so the build must run **on Windows**. The spec
(`fastbot.spec`) is platform-neutral and was executed end-to-end in the
Linux sandbox during Step 8: it produced a working Linux binary from the
same spec (smoke-tested: `--help` exits 0, `--demo` reaches the app entry
and the guarded Qt path). The same spec + `build_windows.bat` produce the
Windows `.exe` on Windows; the only Windows-only ingredient the sandbox
could not stage is the bundled Chromium download, which the bat fetches
via `playwright install chromium`.

## One-time prerequisites (build machine)

- Windows 10/11, 64-bit
- Python 3.11+ on `PATH` (`python --version`)
- Optional: [Inno Setup 6](https://jrsoftware.org/isdl.php) — only needed for
  the single-file installer; without it you still get a runnable
  `dist\fastbot\fastbot.exe` folder you can zip and ship.

## Build

```bat
cd fastbot\packaging
build_windows.bat
```

That script:

1. Creates `.venv` and installs `packaging\requirements-build.txt`
   (pinned to the exact versions every benchmark was measured with).
2. Downloads Playwright's Chromium **once** into `packaging\ms-playwright`
   (~170 MB) so the shipped app bundles its own browser — end users need no
   separate browser install.
3. Runs PyInstaller from `fastbot.spec` → `dist\fastbot\fastbot.exe`
   (windowed GUI build; a fatal startup error shows a dialog with the
   traceback instead of failing silently).
4. If Inno Setup 6 is present, compiles `fastbot.iss` →
   `dist\FASTBOT-Setup.exe`.

## What end users get

- Per-user install (no admin rights): `%LOCALAPPDATA%\Programs\FASTBOT`,
  Start-menu (and optional desktop) shortcut, standard uninstaller.
- All writable data — vault, pattern cache, learning/checkpoints DBs,
  settings — goes to `%LOCALAPPDATA%\FASTBOT\` (see `data_dir()` in
  `src/fastbot/config.py`), **never** next to the exe, and is preserved
  across installs/uninstalls.
- Nothing on the fast path needs the network: browser, engine and UI are
  all bundled. A cloud model API key (if the user adds one) is the only
  network dependency, and it is optional — the local planner works offline.

## Notes / gotchas

- **Antivirus false positives:** unsigned PyInstaller builds occasionally
  trip heuristics. Signing the exe with an EV/OV code-signing cert (and
  the installer) is the known fix; one-dir builds (what we ship) trigger
  far fewer than one-file builds.
- **Icon:** drop `packaging\fastbot.ico` next to the spec and rebuild; the
  spec picks it up automatically on Windows.
- **Console debugging:** set `console=True` on the `EXE(...)` block in the
  spec for a build that keeps a terminal window (handy for a first-run
  support case), then flip it back for release.
- **Data location override:** `FASTBOT_DATA_DIR` env var forces the data
  folder anywhere (dev machines, portable installs).
