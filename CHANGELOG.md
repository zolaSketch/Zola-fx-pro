# Changelog

All notable changes to **zola-fx** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2026-12-05

Initial open-source release of **zola-fx** (Zola Trading FX Risk Management, Position Sizing & Backtesting Toolkit).

### Added
- **FX pair catalog (`zola_fx.pairs`)**: Built-in specifications for all 28 G8 pairs (7 majors, 21 minors/crosses), exotic/custom pair fallback, optional `pip_size` / `contract_size` overrides, flexible symbol parsing, currency validation, and `pips_between()`.
- **Pip-value & position size calculators (`zola_fx.position`)**: Direct, indirect, and cross-pair conversion via `exchange_rate`, `quote_to_account_rate`, `account_to_quote_rate`, or a `rates` mapping (with inversion and base-currency bridging). Conservative `Decimal` floor rounding (`floor`, `nearest`, `none`), price-based sizing with direction inference, risk-reward ratio, potential profit, and optional leverage/margin estimation.
- **Trade journal (`zola_fx.journal`)**: `Trade` and `TradeJournal` with UTF-8/BOM CSV and JSON I/O, flexible header aliases, automatic net PnL derivation for direct/indirect pairs, multi-criteria filtering, chronological sorting, and cumulative `equity_curve()`.
- **Performance analytics (`zola_fx.metrics`)**: Win rate, profit factor, payoff ratio, average/largest win and loss, dollar and R-multiple expectancy, max drawdown (absolute, percentage, duration in trades), recovery factor, annualized and per-trade Sharpe ratio (`auto`, `daily`, and `trade` modes), Sortino ratio, win/loss streaks, average holding duration, and `breakdown_by_pair()` / `breakdown_by_strategy()`.
- **OHLC backtester (`zola_fx.backtest`)**: Bar-by-bar simulation with dynamic fixed-fractional position sizing, next-bar open execution (no look-ahead bias), bid/ask spread, slippage, round-turn commission, gap fills, and conservative SL-first tie-breaking. Ships with `Strategy` protocol, `SMACrossoverStrategy`, and `DonchianBreakoutStrategy`.
- **CLI & reporting (`zola_fx.cli`, `zola_fx.reporting`)**: Zero-dependency `argparse` CLI (`zola-fx` and `python -m zola_fx`) with `pairs`, `pip-value`, `position-size`, `report`, and `backtest` subcommands, rendering aligned `text`, `markdown`, and RFC 8259 `json` output, file export (`--output`), and simulated trade log export (`--export-trades`).
- **Examples, packaging & tests**: Synthetic demo datasets in `examples/` (`sample_trades.csv`, `sample_trades.json`, `sample_eurusd_h4.csv`), PEP 621/639 `pyproject.toml`, `requirements.txt`, `requirements-dev.txt`, MIT `LICENSE`, PEP 561 `py.typed` marker, `README.md`, and 73 `pytest` unit/CLI tests.
- **Community documentation**: `CONTRIBUTING.md`, `CHANGELOG.md`, and GitHub issue templates for bug reports and feature requests.

[Unreleased]: https://github.com/zolaSketch/Zola-fx-pro/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/zolaSketch/Zola-fx-pro/releases/tag/v0.1.0
