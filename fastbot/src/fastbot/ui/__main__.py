"""Launch the FASTBOT desktop app.

    python -m fastbot.ui            # real engine (headed browser recommended)
    python -m fastbot.ui --demo     # five simulated tasks, no browser/model

The engine runs on its own thread (``EngineBridge``); this process' main
thread only runs the Qt event loop rendering snapshots.
"""
from __future__ import annotations

import argparse
import sys

from fastbot.config import PROJECT_ROOT, data_dir
from fastbot.ui.app_controller import (
    AlertService,
    AppController,
    DesktopNotifier,
    PhoneNotifier,
    SettingsStore,
    SoundPlayer,
)
from fastbot.ui.engine_bridge import EngineBridge, FakeEngineBridge
from fastbot.ui.main_window import MainWindow
from fastbot.ui.vault_screen import VaultScreenController


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fastbot-ui", description="FASTBOT desktop app")
    parser.add_argument("--demo", action="store_true",
                        help="simulate five tasks instead of running the real engine")
    parser.add_argument("--headless", action="store_true",
                        help="run the browser headless (default: from settings)")
    args = parser.parse_args(argv)

    if MainWindow is None:
        print(
            "PySide6 widgets are unavailable in this environment (missing Qt/OpenGL "
            "system libraries).\nOn a normal desktop: pip install -e \".[ui]\" then "
            "`python -m fastbot.ui`.\nHeadless preview of the same controller: "
            "`python -m fastbot.ui.preview_server --demo`"
        )
        return 2

    from PySide6.QtWidgets import QApplication

    store = SettingsStore()
    settings = store.load()
    if args.headless:
        settings.headless = True

    bridge = FakeEngineBridge(settings) if args.demo else EngineBridge(settings).start()
    alerts = AlertService(
        sound=SoundPlayer(),
        desktop=DesktopNotifier(),
        phone=PhoneNotifier(lambda: settings),
    )
    if args.demo:
        from fastbot.agent.learning import LearningStore

        learning = LearningStore(settings.learning_db_path)
    else:
        learning = getattr(bridge._engine, "learning", None) if bridge._engine else None
    controller = AppController(bridge, alerts, learning_store=learning,
                               settings=settings, settings_store=store)

    vault_path = settings.vault_path or str(data_dir() / "vault.json")
    vault_controller = VaultScreenController(vault_path, idle_timeout_s=settings.vault_idle_lock_seconds)

    app = QApplication(sys.argv[:1])
    window = MainWindow(controller, store, settings, vault_controller)
    # Wire the vault into the engine once unlocked (values stay local).
    vault_screen = window.tabs.widget(1)  # Vault tab
    if hasattr(vault_screen, "unlocked"):
        vault_screen.unlocked.connect(lambda: bridge.set_vault(vault_controller.vault))
    if args.demo:
        bridge.submit_demo_tasks()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
