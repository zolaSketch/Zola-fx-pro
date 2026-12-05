# zola-fx

[![Release v0.1.0](https://img.shields.io/badge/release-v0.1.0-0969DA.svg)](https://github.com/zolaSketch/Zola-fx-pro/releases/tag/v0.1.0)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-2EA44F.svg)](LICENSE)
[![Dependencies: none](https://img.shields.io/badge/dependencies-none%20%28stdlib%29-2EA44F.svg)](pyproject.toml)

A lightweight, zero-dependency Python toolkit from **Zola Trading FX** for FX risk management, position sizing, trade journal analytics, and bar-level strategy backtesting.

Everything runs on the Python 3.10+ standard library, so you can install it quickly in scripts, CI pipelines, or trading notebooks without pulling in heavy numerical stacks.

## What's included

- **FX pair catalog & pip math (`zola_fx.pairs`)** — Built-in specifications for all 28 G8 major (7) and minor/cross (21) pairs, plus custom/exotic pair support with optional pip-size and contract-size overrides. Accepts flexible symbol formats (`EUR/USD`, `EURUSD`, `eur-usd`, `eur_usd`).
- **Pip-value & position size calculator (`zola_fx.position`)** — Supports direct quotes (`EUR/USD` in USD), indirect quotes (`USD/JPY` in USD), and cross pairs in any 3-letter account currency (`--quote-to-account`, `--account-to-quote`, or a `rates` lookup map with automatic inversion and base-currency bridging). Floors lot sizes with `Decimal` arithmetic by default so actual risk never quietly exceeds your target percentage.
- **Trade journal loader (`zola_fx.journal`)** — Reads and writes CSV (including UTF-8 BOM Excel/broker exports) and JSON trade logs, normalizes common header aliases, auto-derives net PnL when omitted on direct/indirect pairs, filters by pair/direction/strategy/tag/date range, and builds cumulative equity curves.
- **Performance metrics (`zola_fx.metrics`)** — Computes win rate, profit factor, payoff ratio, average/largest win and loss, dollar and R-multiple expectancy, max drawdown (absolute, percentage, duration), recovery factor, annualized & per-trade Sharpe ratio, Sortino ratio, win/loss streaks, holding duration, and per-pair / per-strategy breakdowns.
- **OHLC backtesting engine (`zola_fx.backtest`)** — Event-driven bar-by-bar backtester wired directly into dynamic fixed-fractional position sizing and performance reporting. Includes `SMACrossoverStrategy` and `DonchianBreakoutStrategy`, plus a simple `Strategy` protocol for custom rules. Models bid/ask spread, slippage, commissions, gap fills, and avoids look-ahead bias (signals close on bar *i*, fill on bar *i + 1* open).
- **CLI & formatters (`zola_fx.cli`, `zola_fx.reporting`)** — Clean `argparse` CLI (`zola-fx` or `python -m zola_fx`) with aligned `text`, `markdown`, and strict RFC 8259 `json` output.

## Installation

Requires **Python 3.10 or newer**.

```bash
git clone https://github.com/zolaSketch/Zola-fx-pro.git
cd Zola-fx-pro

# Create and activate a virtual environment (recommended)
python3 -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install the package and the `zola-fx` CLI
pip install -e .

# Or install with development & test tools (pytest, pytest-cov, ruff)
pip install -e ".[dev]"
```

You can also inspect `requirements.txt` (zero runtime dependencies) and `requirements-dev.txt`:

```bash
pip install -r requirements-dev.txt
```

## CLI usage

Run `zola-fx --help` or `zola-fx <command> --help` to see all options.

### 1. List supported currency pairs

```bash
zola-fx pairs --category major
zola-fx pairs --category minor --format markdown
```

### 2. Calculate pip value

Direct quote (`EUR/USD` in a USD account):

```bash
zola-fx pip-value --pair EUR/USD --lots 0.50 --account USD
```

Indirect quote (`USD/JPY` in a USD account — supply spot `--rate`):

```bash
zola-fx pip-value --pair USD/JPY --lots 1.0 --account USD --rate 150.00
```

Cross pairs (use `--quote-to-account` for `QUOTE/ACCOUNT` or `--account-to-quote` for `ACCOUNT/QUOTE`):

```bash
# EUR/GBP traded in a USD account (GBP/USD = 1.2700)
zola-fx pip-value --pair EUR/GBP --lots 1.0 --account USD --quote-to-account 1.2700

# EUR/JPY traded in a USD account (USD/JPY = 150.00)
zola-fx pip-value --pair EUR/JPY --lots 1.0 --account USD --account-to-quote 150.00
```

### 3. Calculate position size

Size from stop-loss pips:

```bash
zola-fx position-size --pair EUR/USD --balance 10000 --risk 1.0 --sl-pips 25
```

Or size directly from planned entry, stop-loss, and take-profit prices (with optional leverage to estimate margin):

```bash
zola-fx position-size \
  --pair EUR/USD \
  --balance 10000 \
  --risk 1.0 \
  --entry 1.0850 \
  --sl 1.0825 \
  --tp 1.0900 \
  --leverage 30
```

Example output:

```text
==================================================
Position Sizing — EUR/USD [LONG]
==================================================
Account Balance                      10,000.00 USD
Target Risk                     1.00% (100.00 USD)
Stop Loss                               25.00 pips
Entry / Stop Price                 1.0850 / 1.0825
Take Profit Price                           1.0900
--------------------------------------------------
Recommended Size                0.40 standard lots
Mini / Micro Lots         4.00 mini  |  40.0 micro
Units                                       40,000
Exact (Unrounded) Lots              0.4000 (floor)
--------------------------------------------------
Pip Value (1.00 lot)                   10.0000 USD
Pip Value (Position)                    4.0000 USD
Actual Risk                     1.00% (100.00 USD)
Take Profit                             50.00 pips
Risk / Reward                             1 : 2.00
Potential Profit                       +200.00 USD
Notional Value                       43,400.00 USD
Est. Margin (30:1)                    1,446.67 USD
Conversion               direct (quote == account)
==================================================
```

For indirect pairs (`USD/JPY`, `USD/CAD`, etc.), `--entry` is automatically reused as the spot conversion rate when `--rate` is omitted. Add `--format json` for machine-readable output.

### 4. Generate a trade journal report

> Note: The files under `examples/` contain synthetic sample data for demonstration purposes.

```bash
# Terminal summary with pair and strategy breakdowns
zola-fx report examples/sample_trades.csv --balance 10000 --by-pair --by-strategy

# Filter by strategy and export a Markdown report
zola-fx report examples/sample_trades.csv \
  --strategy trend-pullback \
  --format markdown \
  --output reports/trend_pullback.md

# Read a JSON trade log and output JSON metrics
zola-fx report examples/sample_trades.json --format json
```

### 5. Run a backtest on OHLC CSV data

```bash
# SMA crossover with spread and round-turn commission
zola-fx backtest examples/sample_eurusd_h4.csv \
  --pair EUR/USD \
  --strategy sma \
  --fast 8 \
  --slow 21 \
  --balance 10000 \
  --risk 1.0 \
  --sl-pips 30 \
  --tp-pips 60 \
  --spread 1.0 \
  --commission 7.0

# Donchian breakout and export simulated trades to feed into `zola-fx report`
zola-fx backtest examples/sample_eurusd_h4.csv \
  --strategy donchian \
  --lookback 20 \
  --export-trades /tmp/donchian_trades.csv
```

## Python API examples

### Position sizing & pip value

```python
from zola_fx import calculate_pip_value, calculate_position_size

pip = calculate_pip_value(
    "EUR/JPY",
    lots=1.0,
    account_currency="USD",
    rates={"USD/JPY": 150.0},
)
print(f"Pip value: {pip.pip_value_account:.4f} {pip.account_currency}")

sizing = calculate_position_size(
    "GBP/USD",
    account_balance=25_000,
    risk_percent=1.0,
    entry_price=1.2720,
    stop_loss_price=1.2690,
    take_profit_price=1.2780,
    leverage=30,
)
print(sizing.standard_lots, sizing.actual_risk_amount, sizing.risk_reward_ratio)
```

### Trade journal & performance analytics

```python
from zola_fx import TradeJournal, breakdown_by_pair, calculate_metrics

journal = TradeJournal.from_file("examples/sample_trades.csv", initial_balance=10_000)
london_trades = journal.filter(tag="london")

metrics = calculate_metrics(london_trades, risk_free_rate=0.02)
print(f"Win rate:      {metrics.win_rate:.2f}%")
print(f"Profit factor: {metrics.profit_factor:.2f}")
print(f"Expectancy:    {metrics.expectancy:+.2f} USD ({metrics.expectancy_r:+.2f}R)")
print(f"Max drawdown:  {metrics.max_drawdown:.2f} USD ({metrics.max_drawdown_pct:.2f}%)")
print(f"Sharpe ratio:  {metrics.sharpe_ratio:.2f} ({metrics.sharpe_mode_used})")

for pair, summary in breakdown_by_pair(journal).items():
    print(f"{pair}: {summary.trades} trades, net {summary.net_profit:+.2f} USD")
```

### Custom backtesting strategy

Any class with a `name` property and a `generate_signals(candles)` method returning `"LONG"`, `"SHORT"`, `"FLAT"`, or `None` per bar works with `run_backtest`:

```python
from collections.abc import Sequence
from zola_fx import BacktestConfig, Candle, load_candles_csv, run_backtest
from zola_fx.backtest import Signal


class ThreeBarMomentum:
    name = "three-bar-momentum"

    def generate_signals(self, candles: Sequence[Candle]) -> list[Signal | None]:
        signals: list[Signal | None] = [None] * len(candles)
        for i in range(3, len(candles)):
            if candles[i].close > candles[i - 1].close > candles[i - 2].close:
                signals[i] = "LONG"
            elif candles[i].close < candles[i - 1].close < candles[i - 2].close:
                signals[i] = "SHORT"
        return signals


candles = load_candles_csv("examples/sample_eurusd_h4.csv")
config = BacktestConfig(
    pair="EUR/USD",
    initial_balance=10_000,
    risk_percent=1.0,
    stop_loss_pips=25,
    take_profit_pips=50,
    spread_pips=1.0,
)
result = run_backtest(candles, ThreeBarMomentum(), config)
print(result.metrics.total_trades, round(result.metrics.net_profit, 2))
```

## Input file formats

### Trade log CSV

Headers are case-insensitive and whitespace is stripped. Required columns:

| Canonical name | Accepted aliases | Notes |
| :--- | :--- | :--- |
| `pair` | `symbol`, `instrument`, `ticker` | e.g. `EUR/USD` or `EURUSD` |
| `direction` | `side`, `type`, `action` | `LONG`/`BUY`/`B` or `SHORT`/`SELL`/`S` |
| `entry_price` | `entry`, `open_price`, `open` | Positive float |
| `exit_price` | `exit`, `close_price`, `close` | Positive float |
| `lots` | `lot_size`, `size`, `volume` | Standard lots (`0.01` = 1 micro lot) |
| `pnl` | `net_pnl`, `profit`, `profit_loss`, `net_profit`, `pl` | Net PnL in account currency (optional for direct/indirect pairs — derived automatically if omitted) |

Optional columns: `trade_id` (`id`, `ticket`), `opened_at` (`open_time`, `entry_time`), `closed_at` (`close_time`, `exit_time`, `date`), `stop_loss` (`sl`), `take_profit` (`tp`), `risk_amount` (`risk`), `commission` (`comm`, `fee`), `swap` (`rollover`), `strategy` (`setup`), `tags` (semicolon-, pipe-, or comma-separated), `notes` (`comment`).

### Trade log JSON

Accepts either a plain JSON array of trade objects `[ { ... }, ... ]` or a wrapper object with optional metadata:

```json
{
  "account_currency": "USD",
  "initial_balance": 10000.0,
  "trades": [
    {
      "trade_id": "J001",
      "pair": "EUR/USD",
      "direction": "LONG",
      "entry_price": 1.0820,
      "exit_price": 1.0870,
      "lots": 0.40,
      "pnl": 197.20
    }
  ]
}
```

### OHLC CSV (backtester)

Bid-quoted bars with headers `timestamp` (`datetime`, `date`, `time`), `open` (`o`), `high` (`h`), `low` (`l`), `close` (`c`), and optional `volume` (`vol`, `tick_volume`). Timestamps must be ISO-8601.

## Metric & execution notes

- **Percentages** (`win_rate`, `loss_rate`, `total_return_pct`, `max_drawdown_pct`, `risk_percent`) use a `0–100` scale.
- **Sharpe & Sortino ratios** default to `--sharpe-mode auto`: when trades contain timestamps across two or more distinct UTC dates, realized PnL is aggregated across Monday–Friday FX trading days (idle weekdays count as `0.0%` return) and annualized by `sqrt(252)`. Without timestamps, per-trade equity returns are used.
- **Non-finite ratios** (e.g. `profit_factor` when there are winning trades and zero losses) are represented as `math.inf` in Python, `inf` in text/Markdown reports, and `null` in JSON output so output remains strictly valid JSON.
- **Backtest tie-breaking**: if both stop-loss and take-profit fall within the same candle's high–low range, stop-loss is assumed to execute first.

## Project layout

```text
src/zola_fx/
├── __init__.py      # Public package exports
├── __main__.py      # `python -m zola_fx` entry point
├── exceptions.py    # Domain exception hierarchy
├── pairs.py         # 28-pair catalog, normalization, pip math
├── position.py      # Pip-value & position size calculators
├── journal.py       # Trade model & CSV/JSON persistence
├── metrics.py       # Performance metrics & group breakdowns
├── backtest.py      # OHLC bar backtester & built-in strategies
├── reporting.py     # Text, Markdown, and JSON formatters
└── cli.py           # argparse CLI
tests/               # pytest unit & CLI integration suite
examples/            # Synthetic CSV/JSON sample logs & H4 candles
CONTRIBUTING.md      # Development setup & PR guidelines
CHANGELOG.md         # Release history
.github/             # Issue templates (bug report & feature request)
```

*(The repository also contains an unrelated standalone PWA under `kidase/`.)*

## Running tests & linting

```bash
pytest
pytest --cov=zola_fx --cov-report=term-missing
ruff check src tests
```

## Contributing & releases

- See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, code conventions, and pull request instructions.
- See [CHANGELOG.md](CHANGELOG.md) for version history and release notes.
- Report bugs or suggest features via [GitHub Issues](https://github.com/zolaSketch/Zola-fx-pro/issues).

## Disclaimer

This project is provided for educational, analytical, and software development purposes only. Nothing in this repository constitutes financial advice or a recommendation to trade foreign exchange or any leveraged financial instrument.

## License

MIT License — see [LICENSE](LICENSE).
