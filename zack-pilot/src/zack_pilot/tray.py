# tray.py — system-tray icon (optional `pystray`): open UI, stop agent, quit.
"""Without pystray this degrades to a clear console message — the web UI and
Esc-Esc stop always work. The Tauri shell (rust-tauri/) provides a native
tray when built on Windows."""
from __future__ import annotations

import threading
import webbrowser


def run_tray(state, url: str = "http://127.0.0.1:8765/") -> bool:
    """Returns True if the tray ran; False if pystray is unavailable."""
    try:
        import pystray
        from PIL import Image, ImageDraw
    except Exception:
        print("System-tray icon needs the optional packages: pip install pystray pillow")
        print(f"Zack Pilot UI is still available at {url}")
        return False

    img = Image.new("RGB", (64, 64), (24, 26, 32))
    d = ImageDraw.Draw(img)
    d.ellipse([10, 18, 54, 46], fill=(79, 140, 255))
    d.text((24, 26), "Z", fill=(255, 255, 255))

    def on_open(icon, item):
        webbrowser.open_new_tab(url)

    def on_stop(icon, item):
        state.stop_task()

    def on_quit(icon, item):
        state.stop_task()
        icon.stop()
        threading.Timer(0.5, lambda: __import__("os")._exit(0)).start()

    menu = pystray.Menu(
        pystray.MenuItem("Open Zack Pilot", on_open, default=True),
        pystray.MenuItem("STOP agent", on_stop),
        pystray.MenuItem("Quit Zack Pilot", on_quit),
    )
    icon = pystray.Icon("ZackPilot", img, "Zack Pilot — live computer-use agent", menu)
    icon.run()
    return True
