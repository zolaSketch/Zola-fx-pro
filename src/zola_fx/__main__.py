"""Allow invoking the CLI via ``python -m zola_fx``."""

from __future__ import annotations

from zola_fx.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
