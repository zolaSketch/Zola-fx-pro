# Contributing to zola-fx

Thanks for considering a contribution to **zola-fx**. This project aims to stay small, accurate, easy to read, and free of third-party runtime dependencies.

## Development setup

Requires **Python 3.10+**.

```bash
git clone https://github.com/zolaSketch/Zola-fx-pro.git
cd Zola-fx-pro

python3 -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

pip install -e ".[dev]"
```

## Running tests and lint checks

Before opening a pull request, make sure the test suite and linter pass locally:

```bash
# Run the test suite
pytest

# Run tests with line-level coverage
pytest --cov=zola_fx --cov-report=term-missing

# Lint source and test files
ruff check src tests
```

## Project guidelines

- **Zero runtime dependencies:** `src/zola_fx/` uses only the Python standard library. Keep `dependencies = []` in `pyproject.toml`.
- **Type hints & Python 3.10 compatibility:** Use `from __future__ import annotations` and avoid 3.11+-only stdlib features without a fallback (for example, trailing `"Z"` handling in `datetime.fromisoformat`).
- **Financial precision:** Use `Decimal` for broker lot-step rounding and default to conservative floor rounding so actual risk does not exceed the requested risk percentage. Avoid look-ahead bias in backtesting changes.
- **Line length & style:** Configured in `pyproject.toml` (`line-length = 100`, rules `E, F, I, W, UP, B, SIM`).
- **Tests:** Add or update `pytest` cases under `tests/` for every bug fix, metric formula, or CLI option. Verify non-finite values (`inf`, `nan`) stay RFC 8259 safe in JSON output.
- **Unrelated repository files:** Please leave `kidase/` untouched unless your change explicitly targets it.

## Opening a pull request

1. Create a focused branch off `main` (e.g. `feat/atr-position-sizing` or `fix/jpy-swap-parsing`).
2. Keep commits small and descriptive (Conventional Commits style such as `feat:`, `fix:`, `docs:`, `test:`).
3. Update `README.md` if you add or change CLI flags or public APIs, and note user-facing changes under `[Unreleased]` in `CHANGELOG.md`.
4. Open a pull request against `main` describing what changed, why, and how you tested it.

## Reporting issues & proposing features

- Found a bug or calculation mismatch? Open a [Bug Report](https://github.com/zolaSketch/Zola-fx-pro/issues/new?template=bug_report.md) with the exact inputs, expected math, and actual output.
- Have an idea for a metric, strategy, or CLI option? Open a [Feature Request](https://github.com/zolaSketch/Zola-fx-pro/issues/new?template=feature_request.md).
