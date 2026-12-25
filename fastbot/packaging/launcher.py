"""FASTBOT frozen-app launcher (PyInstaller entry point).

Playwright needs to find its bundled Chromium. When running as a frozen
app we point PLAYWRIGHT_BROWSERS_PATH at the ``ms-playwright`` folder
shipped next to the executable (created by build_windows.bat via
``playwright install chromium``) unless the user already set the env var
or configured an explicit chromium_path in settings.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def _bundle_dir() -> Path:
    if getattr(sys, "frozen", False):
        # one-dir build: _MEIPASS is the _internal folder next to the exe
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent


def _prepare_playwright_browsers() -> None:
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return
    bundled = _bundle_dir() / "ms-playwright"
    if bundled.is_dir():
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(bundled)


_prepare_playwright_browsers()

from fastbot.ui.__main__ import main  # noqa: E402


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        # Windowed builds have no console: show the failure instead of
        # exiting silently (a silent no-start is the worst support case).
        import traceback

        report = traceback.format_exc()
        shown = False
        if sys.platform.startswith("win"):
            try:
                import ctypes

                ctypes.windll.user32.MessageBoxW(
                    0, report[-1800:], "FASTBOT failed to start", 0x10
                )
                shown = True
            except Exception:
                pass
        if not shown:
            print(report, file=sys.stderr)
        raise SystemExit(1)
