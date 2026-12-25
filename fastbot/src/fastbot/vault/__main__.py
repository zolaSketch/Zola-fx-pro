"""Terminal app-start unlock demo: prompt once, list entry *names* only.

    python -m fastbot.vault [vault_path]

Prints keys/kinds (never values), then locks and exits.
"""
from __future__ import annotations

import getpass
import sys
from pathlib import Path

from fastbot.config import PROJECT_ROOT, data_dir
from fastbot.vault.vault import unlock_vault_at_start


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else data_dir() / "vault.json"
    password = getpass.getpass("FASTBOT master password: ")
    try:
        vault = unlock_vault_at_start(path, password)
    except Exception as exc:
        print(f"Unlock failed: {exc}")
        return 1
    finally:
        password = ""
    try:
        entries = vault.list_entries()
        print(f"Vault unlocked: {len(entries)} entr{'y' if len(entries) == 1 else 'ies'}")
        for meta in entries:
            suffix = f" ({meta['filename']})" if meta.get("filename") else ""
            print(f"  {meta['key']} — {meta['kind']}{suffix}")
    finally:
        vault.lock()
        print("Vault locked.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
