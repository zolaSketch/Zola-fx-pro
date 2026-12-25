# FASTBOT — PyInstaller spec (build on Windows for the .exe; the same spec
# builds a Linux binary on Linux — PyInstaller never cross-compiles).
#
#   pyinstaller packaging/fastbot.spec --noconfirm
#
# Output: dist/fastbot/ (one-dir; wrap with Inno Setup -> FASTBOT-Setup.exe,
# see fastbot.iss). One-dir chosen over one-file: faster cold start and far
# fewer antivirus false positives.
from __future__ import annotations

import os
import sys

from PyInstaller.utils.hooks import collect_all

SPECPATH = os.path.dirname(os.path.abspath(SPEC))  # packaging/
ROOT = os.path.dirname(SPECPATH)  # fastbot/
SRC = os.path.join(ROOT, "src")

datas = []
binaries = []
hiddenimports = [
    "fastbot.agent.browseruse_planner",  # imported lazily by the engine
    "fastbot.ui.preview_server",
    "playwright.async_api",
    "browser_use",
]

for pkg in ("playwright", "browser_use", "PySide6", "googleapiclient", "google_auth_oauthlib"):
    try:
        pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg)
    except Exception as exc:  # pragma: no cover - build-machine dependent
        print(f"WARNING: collect_all({pkg!r}) failed: {exc}")
        continue
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

# Bundled Chromium (created by build_windows.bat:
#   set PLAYWRIGHT_BROWSERS_PATH=%CD%\packaging\ms-playwright
#   playwright install chromium
# launcher.py points Playwright at it via the env var at runtime).
_browsers = os.path.join(SPECPATH, "ms-playwright")
if os.path.isdir(_browsers):
    datas.append((_browsers, "ms-playwright"))
else:
    print("WARNING: packaging/ms-playwright not found - the build will have "
          "no bundled Chromium. Run: playwright install chromium "
          "(with PLAYWRIGHT_BROWSERS_PATH=packaging/ms-playwright) first.")

a = Analysis(
    [os.path.join(SPECPATH, "launcher.py")],
    pathex=[SRC],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="fastbot",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # windowed desktop app; launcher shows a dialog on fatal errors
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="fastbot",
)

# Windows icon: drop packaging/fastbot.ico next to this spec to use it.
if sys.platform.startswith("win") and os.path.isfile(os.path.join(SPECPATH, "fastbot.ico")):
    exe.icon = os.path.join(SPECPATH, "fastbot.ico")
