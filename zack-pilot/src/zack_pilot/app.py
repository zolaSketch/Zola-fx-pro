# app.py — command line: serve, task, benchmark, doctor, keys. `zack-pilot --help`.
"""Examples:
  zack-pilot serve                              # web UI + tray (Ctrl+Shift+Space is the Tauri shell)
  zack-pilot task "Open Notepad and type hello" --dry-run
  zack-pilot benchmark --latency-ms 1200        # or with a real key: --provider openai
  zack-pilot keys set openai                    # prompts, stores in Credential Manager
  zack-pilot doctor
"""
from __future__ import annotations

import argparse
import contextlib
import getpass
import json
import sys
import threading

from .benchmark import format_report, run_benchmark
from .capture import describe_backends
from .config import Config
from .credentials import PROVIDERS, CredentialStore
from .executor import default_executor
from .providers import make_provider
from .server import AppState, serve
from .voice import audio_capability_report


def cmd_doctor(args) -> int:
    cfg = Config()
    creds = CredentialStore()
    print("=== Zack Pilot doctor ===")
    print(f"Settings: {cfg.path}")
    print(f"Key store backend: {creds.backend} | keys present: {creds.present_providers() or 'none'}")
    print("Capture backends:")
    for row in describe_backends():
        print(f"  [{'OK ' if row['ok'] else 'NA '}] {row['backend']}: {row['detail']}")
    print(f"Executor: {default_executor(dry_run=args.dry_run).name}")
    if sys.platform == "win32" and not args.dry_run:
        print("  Note: apps running as administrator need Zack Pilot run as administrator too "
              "(Windows blocks injected input into higher-integrity windows).")
    audio = audio_capability_report()
    print(f"Audio: browser Web Speech {'OK' if audio['browser_web_speech'] else 'NA'}; "
          f"whisper packages: {'OK' if audio.get('faster_whisper') else 'not installed (optional)'}")
    try:
        provider = make_provider(cfg.settings, creds)
        h = provider.health()
        print(f"Provider ({cfg.settings.provider}): {'OK' if h['ok'] else 'CHECK'} — {h['detail']}")
    except Exception as e:  # noqa: BLE001
        print(f"Provider: ERROR {e}")
    return 0


def cmd_keys(args) -> int:
    creds = CredentialStore()
    if args.action == "set":
        provider = args.provider.lower()
        if provider not in PROVIDERS:
            print(f"Providers: {', '.join(PROVIDERS)}")
            return 2
        if provider in ("ollama", "lmstudio", "opencode"):
            print(f"{provider} usually needs no key here "
                  "(local server / OpenCode's own config). Nothing saved.")
            return 0
        key = getpass.getpass(f"Paste your {provider} API key (hidden, Enter to save): ").strip()
        if not key:
            print("Empty key — nothing saved.")
            return 1
        creds.set(provider, key)
        print(f"Saved to: {creds.backend} (never written to settings files).")
        return 0
    if args.action == "list":
        present = creds.present_providers()
        print(f"Keys present: {', '.join(present) if present else 'none'} (backend: {creds.backend})")
        return 0
    if args.action == "delete":
        provider = args.provider.lower()
        print("Deleted." if creds.delete(provider) else "No key stored for that provider.")
        return 0
    return 2


def cmd_task(args) -> int:
    state = AppState(dry_run=args.dry_run)
    if args.provider:
        state.config.settings.provider = args.provider
    started = state.start_task(args.task, mode=args.mode)
    if not started.get("ok"):
        print(f"Could not start: {started.get('error')}")
        return 1
    print(f"Running ({args.mode}, provider={started['provider']}, "
          f"executor={'dry-run recording' if args.dry_run else 'real'})…")
    print("Press Ctrl+C or double-Esc to stop. Irreversible actions need confirmation "
          "(in CLI mode they are DECLINED by default — use the web UI to approve).")
    try:
        assert state.runner_thread is not None
        while state.runner_thread.is_alive():
            state.runner_thread.join(timeout=0.3)
    except KeyboardInterrupt:
        state.stop_task()
        print("\nStopping…")
        if state.runner_thread:
            state.runner_thread.join(timeout=5)
    result = state.last_result or {}
    for line in result.get("log", []):
        print("  " + line)
    print(f"Done in {result.get('wall_s')}s — {result.get('stopped_reason','')}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="zack-pilot",
                                description="Zack Pilot — live-stream computer-use agent (BYOK).")
    sub = p.add_subparsers(dest="cmd")

    sp = sub.add_parser("serve", help="run the web UI (and tray if available)")
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--dry-run", action="store_true",
                    help="record actions instead of moving the real mouse/keyboard")
    sp.add_argument("--no-browser", action="store_true")
    sp.add_argument("--no-tray", action="store_true")

    tp = sub.add_parser("task", help='run one task, e.g. task "Open Notepad and type hello"')
    tp.add_argument("task")
    tp.add_argument("--mode", choices=["live", "screenshot"], default="live")
    tp.add_argument("--provider", default=None)
    tp.add_argument("--dry-run", action="store_true")

    bp = sub.add_parser("benchmark", help="measure screenshot-loop vs live speed (prints the ratio)")
    bp.add_argument("--task", default="Open Notepad and type hello")
    bp.add_argument("--provider", default=None, help="simulated (default) or a real provider name")
    bp.add_argument("--latency-ms", type=int, default=900,
                    help="simulated per-request latency modelling network+model time")
    bp.add_argument("--json", action="store_true")

    dp = sub.add_parser("doctor", help="check capture, executor, audio, provider, key store")
    dp.add_argument("--dry-run", action="store_true")

    kp = sub.add_parser("keys", help="manage API keys (Windows Credential Manager)")
    kp.add_argument("action", choices=["set", "list", "delete"])
    kp.add_argument("provider", nargs="?", default="")

    args = p.parse_args(argv)
    if args.cmd is None:
        sp_args = p.parse_args(["serve"])
        args = sp_args

    if args.cmd == "serve":
        if args.no_tray:
            serve(port=args.port, dry_run=args.dry_run, open_browser=not args.no_browser)
        else:
            # Start server in a thread and the tray on the main thread when available.
            from .server import AppState as _State
            from .tray import run_tray

            state = _State(dry_run=args.dry_run)
            t = threading.Thread(target=_serve_state, args=(state, args.port), daemon=True)
            t.start()
            import time as _time
            _time.sleep(0.6)
            if not run_tray(state, f"http://127.0.0.1:{args.port}/"):
                t.join()
        return 0
    if args.cmd == "task":
        return cmd_task(args)
    if args.cmd == "benchmark":
        report = run_benchmark(task=args.task, provider_name=args.provider,
                               sim_latency_ms=args.latency_ms, creds=CredentialStore())
        print(json.dumps(report, indent=2) if args.json else format_report(report))
        return 0
    if args.cmd == "doctor":
        return cmd_doctor(args)
    if args.cmd == "keys":
        return cmd_keys(args)
    return 2


def _serve_state(state, port: int) -> None:
    from http.server import ThreadingHTTPServer

    from .server import make_handler
    print(f"Zack Pilot: http://127.0.0.1:{port}/  (keys: {state.creds.backend})")
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    checker = threading.Thread(target=state.speculative_checker, daemon=True)
    checker.start()
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())
