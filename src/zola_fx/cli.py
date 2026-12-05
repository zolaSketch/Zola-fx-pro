"""Command-line interface for the Zola Trading FX toolkit (``zola-fx``)."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from zola_fx import __version__
from zola_fx.backtest import (
    BacktestConfig,
    DonchianBreakoutStrategy,
    SMACrossoverStrategy,
    Strategy,
    load_candles_csv,
    run_backtest,
)
from zola_fx.exceptions import ValidationError, ZolaFXError
from zola_fx.journal import TradeJournal
from zola_fx.metrics import breakdown_by_pair, breakdown_by_strategy, calculate_metrics
from zola_fx.pairs import list_pairs
from zola_fx.position import calculate_pip_value, calculate_position_size
from zola_fx.reporting import (
    format_backtest_report,
    format_pairs_table,
    format_performance_report,
    format_pip_value,
    format_position_size,
)


def _add_format_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-f",
        "--format",
        choices=("text", "markdown", "json"),
        default="text",
        help="Output format (default: text).",
    )


def _add_conversion_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--account",
        default="USD",
        help="3-letter account currency code (default: USD).",
    )
    parser.add_argument(
        "--rate",
        type=float,
        default=None,
        help=(
            "Spot rate of the traded pair (BASE/QUOTE). "
            "Needed for indirect pairs (e.g. USD/JPY in USD)."
        ),
    )
    parser.add_argument(
        "--quote-to-account",
        type=float,
        default=None,
        help="Conversion rate QUOTE/ACCOUNT (e.g. GBP/USD when trading EUR/GBP in USD).",
    )
    parser.add_argument(
        "--account-to-quote",
        type=float,
        default=None,
        help="Conversion rate ACCOUNT/QUOTE (e.g. USD/JPY when trading EUR/JPY in USD).",
    )


def build_parser() -> argparse.ArgumentParser:
    """Construct the top-level ``argparse`` parser for ``zola-fx``."""
    parser = argparse.ArgumentParser(
        prog="zola-fx",
        description=(
            "Zola Trading FX — position sizing, pip-value calculation, "
            "trade journal analytics, and OHLC backtesting toolkit."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    subparsers = parser.add_subparsers(dest="command", metavar="<command>")
    subparsers.required = True

    # -- pairs -----------------------------------------------------------------
    p_pairs = subparsers.add_parser(
        "pairs",
        help="List built-in major and minor FX pairs.",
    )
    p_pairs.add_argument(
        "--category",
        choices=("all", "major", "minor"),
        default="all",
        help="Filter catalog pairs by category (default: all).",
    )
    _add_format_arg(p_pairs)

    # -- pip-value -------------------------------------------------------------
    p_pip = subparsers.add_parser(
        "pip-value",
        help="Calculate the monetary value of one pip.",
    )
    p_pip.add_argument("-p", "--pair", required=True, help="Currency pair, e.g. EUR/USD or USDJPY.")
    p_pip.add_argument(
        "--lots",
        type=float,
        default=1.0,
        help="Position size in standard lots (default: 1.0).",
    )
    _add_conversion_args(p_pip)
    p_pip.add_argument("--pip-size", type=float, default=None, help="Override pip size.")
    p_pip.add_argument(
        "--contract-size",
        type=int,
        default=None,
        help="Override contract units per standard lot (default: 100000).",
    )
    _add_format_arg(p_pip)

    # -- position-size ---------------------------------------------------------
    p_pos = subparsers.add_parser(
        "position-size",
        help="Calculate risk-adjusted lot size from balance, risk %%, and stop loss.",
    )
    p_pos.add_argument(
        "-p",
        "--pair",
        required=True,
        help="Currency pair, e.g. EUR/USD or GBP/JPY.",
    )
    p_pos.add_argument(
        "-b",
        "--balance",
        type=float,
        required=True,
        help="Account balance in account currency.",
    )
    p_pos.add_argument(
        "-r",
        "--risk",
        type=float,
        required=True,
        help="Percentage of account balance to risk (e.g. 1.0 for 1%%).",
    )
    p_pos.add_argument(
        "--sl-pips",
        type=float,
        default=None,
        help="Stop-loss distance in pips (alternative to --entry and --sl).",
    )
    p_pos.add_argument("--entry", type=float, default=None, help="Planned entry price.")
    p_pos.add_argument("--sl", type=float, default=None, help="Planned stop-loss price.")
    p_pos.add_argument("--tp-pips", type=float, default=None, help="Optional take-profit in pips.")
    p_pos.add_argument("--tp", type=float, default=None, help="Optional take-profit price.")
    _add_conversion_args(p_pos)
    p_pos.add_argument(
        "--lot-step",
        type=float,
        default=0.01,
        help="Broker lot increment for rounding (default: 0.01).",
    )
    p_pos.add_argument(
        "--min-lot",
        type=float,
        default=0.01,
        help="Minimum tradable lot size (default: 0.01).",
    )
    p_pos.add_argument(
        "--round-mode",
        choices=("floor", "nearest", "none"),
        default="floor",
        help="Rounding strategy for lot size (default: floor).",
    )
    p_pos.add_argument(
        "--leverage",
        type=float,
        default=None,
        help="Optional leverage ratio (e.g. 30 or 50) to estimate required margin.",
    )
    p_pos.add_argument("--pip-size", type=float, default=None, help="Override pip size.")
    p_pos.add_argument(
        "--contract-size",
        type=int,
        default=None,
        help="Override contract units per standard lot (default: 100000).",
    )
    _add_format_arg(p_pos)

    # -- report ----------------------------------------------------------------
    p_rep = subparsers.add_parser(
        "report",
        help="Generate a performance summary report from a CSV or JSON trade log.",
    )
    p_rep.add_argument("file", help="Path to a .csv or .json trade journal file.")
    p_rep.add_argument(
        "-b",
        "--balance",
        type=float,
        default=None,
        help="Starting account balance (defaults to JSON metadata or 10000).",
    )
    p_rep.add_argument(
        "--account",
        default=None,
        help="Account currency override (defaults to JSON metadata or USD).",
    )
    p_rep.add_argument("--pair", default=None, help="Filter trades by currency pair.")
    p_rep.add_argument(
        "--direction",
        default=None,
        help="Filter trades by direction (LONG/BUY or SHORT/SELL).",
    )
    p_rep.add_argument("--strategy", default=None, help="Filter trades by strategy name.")
    p_rep.add_argument("--tag", default=None, help="Filter trades by tag.")
    p_rep.add_argument("--start", default=None, help="Filter trades closed on/after ISO timestamp.")
    p_rep.add_argument("--end", default=None, help="Filter trades closed on/before ISO timestamp.")
    p_rep.add_argument(
        "--risk-free",
        type=float,
        default=0.0,
        help="Annual risk-free rate as a decimal (e.g. 0.04 for 4%%; default: 0.0).",
    )
    p_rep.add_argument(
        "--sharpe-mode",
        choices=("auto", "daily", "trade"),
        default="auto",
        help="Return aggregation mode for Sharpe/Sortino (default: auto).",
    )
    p_rep.add_argument(
        "--periods-per-year",
        type=float,
        default=252.0,
        help="Annualization factor for Sharpe/Sortino (default: 252).",
    )
    p_rep.add_argument(
        "--by-pair",
        action="store_true",
        help="Include a performance breakdown grouped by currency pair.",
    )
    p_rep.add_argument(
        "--by-strategy",
        action="store_true",
        help="Include a performance breakdown grouped by strategy.",
    )
    _add_format_arg(p_rep)
    p_rep.add_argument(
        "-o",
        "--output",
        default=None,
        help="Write rendered report to a file instead of stdout.",
    )

    # -- backtest --------------------------------------------------------------
    p_bt = subparsers.add_parser(
        "backtest",
        help="Backtest a built-in strategy on OHLC CSV candle data.",
    )
    p_bt.add_argument("file", help="Path to an OHLC(V) CSV file.")
    p_bt.add_argument("-p", "--pair", default="EUR/USD", help="Currency pair (default: EUR/USD).")
    p_bt.add_argument(
        "--strategy",
        choices=("sma", "donchian"),
        default="sma",
        help="Built-in strategy to run (default: sma).",
    )
    p_bt.add_argument(
        "--fast",
        type=int,
        default=10,
        help="Fast moving average period for --strategy sma (default: 10).",
    )
    p_bt.add_argument(
        "--slow",
        type=int,
        default=30,
        help="Slow moving average period for --strategy sma (default: 30).",
    )
    p_bt.add_argument(
        "--lookback",
        type=int,
        default=20,
        help="Channel lookback bars for --strategy donchian (default: 20).",
    )
    p_bt.add_argument(
        "-b",
        "--balance",
        type=float,
        default=10_000.0,
        help="Initial account balance (default: 10000).",
    )
    p_bt.add_argument("--account", default="USD", help="Account currency (default: USD).")
    p_bt.add_argument(
        "-r",
        "--risk",
        type=float,
        default=1.0,
        help="Fixed fractional risk percentage per trade (default: 1.0).",
    )
    p_bt.add_argument(
        "--sl-pips",
        type=float,
        default=30.0,
        help="Stop-loss distance in pips (default: 30).",
    )
    p_bt.add_argument(
        "--tp-pips",
        type=float,
        default=60.0,
        help="Take-profit distance in pips (default: 60).",
    )
    p_bt.add_argument(
        "--spread",
        type=float,
        default=1.0,
        help="Bid/ask spread in pips (default: 1.0).",
    )
    p_bt.add_argument(
        "--slippage",
        type=float,
        default=0.0,
        help="Adverse fill slippage in pips (default: 0.0).",
    )
    p_bt.add_argument(
        "--commission",
        type=float,
        default=0.0,
        help="Round-turn commission per standard lot in account currency (default: 0.0).",
    )
    p_bt.add_argument(
        "--lot-step",
        type=float,
        default=0.01,
        help="Broker lot step (default: 0.01).",
    )
    p_bt.add_argument(
        "--min-lot",
        type=float,
        default=0.01,
        help="Minimum lot size (default: 0.01).",
    )
    p_bt.add_argument(
        "--no-reversal",
        action="store_true",
        help="Ignore opposite signals while a position is open.",
    )
    p_bt.add_argument(
        "--quote-to-account",
        type=float,
        default=None,
        help="Conversion rate QUOTE/ACCOUNT for cross pairs.",
    )
    p_bt.add_argument(
        "--account-to-quote",
        type=float,
        default=None,
        help="Conversion rate ACCOUNT/QUOTE for cross pairs.",
    )
    p_bt.add_argument(
        "--risk-free",
        type=float,
        default=0.0,
        help="Annual risk-free rate as a decimal (default: 0.0).",
    )
    p_bt.add_argument(
        "--export-trades",
        default=None,
        help="Export simulated trades to a .csv or .json file.",
    )
    _add_format_arg(p_bt)
    p_bt.add_argument(
        "-o",
        "--output",
        default=None,
        help="Write rendered report to a file instead of stdout.",
    )

    return parser


def _emit(rendered: str, output_path: str | None) -> None:
    if output_path:
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(rendered + "\n", encoding="utf-8")
        print(f"Report written to {dest}")
    else:
        print(rendered)


def _handle_pairs(args: argparse.Namespace) -> int:
    category = None if args.category == "all" else args.category
    specs = list_pairs(category=category)
    print(format_pairs_table(specs, output_format=args.format))
    return 0


def _handle_pip_value(args: argparse.Namespace) -> int:
    result = calculate_pip_value(
        args.pair,
        lots=args.lots,
        account_currency=args.account,
        exchange_rate=args.rate,
        quote_to_account_rate=args.quote_to_account,
        account_to_quote_rate=args.account_to_quote,
        pip_size=args.pip_size,
        contract_size=args.contract_size,
    )
    print(format_pip_value(result, output_format=args.format))
    return 0


def _handle_position_size(args: argparse.Namespace) -> int:
    result = calculate_position_size(
        args.pair,
        account_balance=args.balance,
        risk_percent=args.risk,
        stop_loss_pips=args.sl_pips,
        entry_price=args.entry,
        stop_loss_price=args.sl,
        take_profit_pips=args.tp_pips,
        take_profit_price=args.tp,
        account_currency=args.account,
        exchange_rate=args.rate,
        quote_to_account_rate=args.quote_to_account,
        account_to_quote_rate=args.account_to_quote,
        lot_step=args.lot_step,
        min_lot=args.min_lot,
        round_mode=args.round_mode,
        leverage=args.leverage,
        pip_size=args.pip_size,
        contract_size=args.contract_size,
    )
    print(format_position_size(result, output_format=args.format))
    return 0


def _handle_report(args: argparse.Namespace) -> int:
    journal = TradeJournal.from_file(
        args.file,
        account_currency=args.account,
        initial_balance=args.balance,
    )
    filtered = journal.filter(
        pair=args.pair,
        direction=args.direction,
        strategy=args.strategy,
        tag=args.tag,
        start=args.start,
        end=args.end,
    )
    metrics = calculate_metrics(
        filtered,
        initial_balance=args.balance,
        risk_free_rate=args.risk_free,
        sharpe_mode=args.sharpe_mode,
        periods_per_year=args.periods_per_year,
    )
    pair_bd = breakdown_by_pair(filtered) if args.by_pair else None
    strat_bd = breakdown_by_strategy(filtered) if args.by_strategy else None

    source_name = Path(args.file).name
    rendered = format_performance_report(
        metrics,
        title=f"Zola FX Performance Report — {source_name}",
        pair_breakdown=pair_bd,
        strategy_breakdown=strat_bd,
        output_format=args.format,
    )
    _emit(rendered, args.output)
    return 0


def _handle_backtest(args: argparse.Namespace) -> int:
    candles = load_candles_csv(args.file)
    strategy: Strategy
    if args.strategy == "sma":
        strategy = SMACrossoverStrategy(fast_period=args.fast, slow_period=args.slow)
    else:
        strategy = DonchianBreakoutStrategy(lookback=args.lookback)

    config = BacktestConfig(
        pair=args.pair,
        initial_balance=args.balance,
        account_currency=args.account,
        risk_percent=args.risk,
        stop_loss_pips=args.sl_pips,
        take_profit_pips=args.tp_pips,
        spread_pips=args.spread,
        slippage_pips=args.slippage,
        commission_per_lot=args.commission,
        lot_step=args.lot_step,
        min_lot=args.min_lot,
        allow_reversal=not args.no_reversal,
        quote_to_account_rate=args.quote_to_account,
        account_to_quote_rate=args.account_to_quote,
        risk_free_rate=args.risk_free,
    )
    result = run_backtest(candles, strategy, config)

    if args.export_trades:
        export_path = Path(args.export_trades)
        suffix = export_path.suffix.lower()
        if suffix == ".csv":
            result.journal.to_csv(export_path)
        elif suffix == ".json":
            result.journal.to_json(export_path)
        else:
            raise ValidationError(
                f"Unsupported --export-trades extension {suffix!r}. Use '.csv' or '.json'."
            )

    rendered = format_backtest_report(result, output_format=args.format)
    _emit(rendered, args.output)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning a POSIX exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    handlers = {
        "pairs": _handle_pairs,
        "pip-value": _handle_pip_value,
        "position-size": _handle_position_size,
        "report": _handle_report,
        "backtest": _handle_backtest,
    }
    try:
        return handlers[args.command](args)
    except ZolaFXError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
