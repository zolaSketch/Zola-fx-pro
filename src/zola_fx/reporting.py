"""Text, Markdown, and JSON report formatters for zola-fx outputs."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from zola_fx.backtest import BacktestResult
from zola_fx.exceptions import ValidationError
from zola_fx.metrics import GroupSummary, PerformanceMetrics
from zola_fx.pairs import PairSpec, get_pair_spec
from zola_fx.position import PipValueResult, PositionSizeResult

OutputFormat = Literal["text", "markdown", "json"]


def _validate_format(output_format: str) -> OutputFormat:
    if output_format not in ("text", "markdown", "json"):
        raise ValidationError(
            f"Unsupported output format {output_format!r}. Expected 'text', 'markdown', or 'json'."
        )
    return output_format  # type: ignore[return-value]


def _fmt_ratio(value: float, digits: int = 2) -> str:
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    if math.isnan(value):
        return "n/a"
    return f"{value:.{digits}f}"


def _fmt_money(value: float, currency: str, *, signed: bool = False) -> str:
    fmt = f"{value:+,.2f}" if signed else f"{value:,.2f}"
    return f"{fmt} {currency}"


def _fmt_pct(value: float, *, signed: bool = False) -> str:
    return f"{value:+.2f}%" if signed else f"{value:.2f}%"


def _fmt_loss_mag(value: float) -> str:
    return f"-{value:,.2f}" if value > 0 else "0.00"


def _fmt_price(price: float, pair: str) -> str:
    spec = get_pair_spec(pair)
    pip_dec = spec.pip_decimals
    rounded_pip = round(price, pip_dec)
    if math.isclose(price, rounded_pip, rel_tol=0.0, abs_tol=10 ** -(pip_dec + 4)):
        return f"{price:.{pip_dec}f}"
    return f"{price:.{spec.price_decimals}f}"


def _fmt_kv_text(title: str, rows: Sequence[tuple[str, str]], *, footer: str | None = None) -> str:
    key_width = max((len(k) for k, _ in rows), default=10)
    val_width = max((len(v) for _, v in rows), default=10)
    width = max(len(title), key_width + val_width + 3, 48)
    rule = "=" * width
    sep = "-" * width
    lines = [rule, title, rule]
    for key, val in rows:
        if key == "---":
            lines.append(sep)
        else:
            lines.append(f"{key:<{key_width}}   {val:>{width - key_width - 3}}")
    lines.append(rule)
    if footer:
        lines.append(footer)
    return "\n".join(lines)


def _fmt_kv_markdown(
    title: str,
    rows: Sequence[tuple[str, str]],
    *,
    footer: str | None = None,
) -> str:
    lines = [f"## {title}", "", "| Metric | Value |", "| :--- | ---: |"]
    for key, val in rows:
        if key == "---":
            continue
        lines.append(f"| {key} | {val} |")
    if footer:
        lines.extend(["", f"> {footer}"])
    return "\n".join(lines)


def _fmt_table_text(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    right_align: set[int],
) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def _render_row(cells: Sequence[str]) -> str:
        parts = [
            f"{cell:>{widths[i]}}" if i in right_align else f"{cell:<{widths[i]}}"
            for i, cell in enumerate(cells)
        ]
        return "  ".join(parts)

    lines = [_render_row(headers), "  ".join("-" * w for w in widths)]
    lines.extend(_render_row(row) for row in rows)
    return "\n".join(lines)


def _fmt_table_markdown(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    right_align: set[int],
) -> str:
    header_line = "| " + " | ".join(headers) + " |"
    align_line = (
        "| "
        + " | ".join("---:" if i in right_align else ":---" for i in range(len(headers)))
        + " |"
    )
    body = ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join([header_line, align_line, *body])


def _dumps_json(payload: Any) -> str:
    return json.dumps(payload, indent=2, allow_nan=False)


def format_pairs_table(
    specs: Sequence[PairSpec],
    *,
    output_format: OutputFormat = "text",
) -> str:
    """Render supported currency pairs in text, Markdown, or JSON format."""
    fmt = _validate_format(output_format)
    if fmt == "json":
        return _dumps_json([spec.to_dict() for spec in specs])

    headers = ["Pair", "Compact", "Category", "Pip Size", "Contract Size"]
    rows = [
        [
            spec.symbol,
            spec.compact,
            spec.category,
            f"{spec.pip_size:.4f}" if spec.pip_size < 0.01 else f"{spec.pip_size:.2f}",
            f"{spec.contract_size:,}",
        ]
        for spec in specs
    ]
    right = {3, 4}
    if fmt == "markdown":
        return "## FX Pair Catalog\n\n" + _fmt_table_markdown(headers, rows, right)
    title = f"Zola FX Pair Catalog ({len(specs)} pairs)"
    table = _fmt_table_text(headers, rows, right)
    rule = "=" * max(len(title), max((len(line) for line in table.splitlines()), default=0))
    return "\n".join([rule, title, rule, table, rule])


def format_pip_value(
    result: PipValueResult,
    *,
    output_format: OutputFormat = "text",
) -> str:
    """Render a ``PipValueResult`` in text, Markdown, or JSON format."""
    fmt = _validate_format(output_format)
    if fmt == "json":
        return _dumps_json(result.to_dict())

    title = f"Pip Value — {result.pair} ({result.account_currency} account)"
    rows: list[tuple[str, str]] = [
        ("Pair", result.pair),
        ("Account Currency", result.account_currency),
        ("Lot Size", f"{result.lots:.4f} std ({result.units:,.0f} units)"),
        ("Pip Size", f"{result.pip_size:g}"),
        ("---", ""),
        ("Pip Value (Quote)", f"{result.pip_value_quote:,.4f} {result.quote_currency}"),
        ("Pip Value (Account)", f"{result.pip_value_account:,.4f} {result.account_currency}"),
        (
            "Per Standard Lot (1.00)",
            f"{result.pip_value_per_standard_lot:,.4f} {result.account_currency}",
        ),
        ("Conversion", result.conversion_source),
    ]
    if fmt == "markdown":
        return _fmt_kv_markdown(title, rows)
    return _fmt_kv_text(title, rows)


def format_position_size(
    result: PositionSizeResult,
    *,
    output_format: OutputFormat = "text",
) -> str:
    """Render a ``PositionSizeResult`` in text, Markdown, or JSON format."""
    fmt = _validate_format(output_format)
    if fmt == "json":
        return _dumps_json(result.to_dict())

    acct = result.account_currency
    direction_suffix = f" [{result.direction}]" if result.direction else ""
    title = f"Position Sizing — {result.pair}{direction_suffix}"

    rows: list[tuple[str, str]] = [
        ("Account Balance", _fmt_money(result.account_balance, acct)),
        (
            "Target Risk",
            f"{result.risk_percent:.2f}% ({_fmt_money(result.target_risk_amount, acct)})",
        ),
        ("Stop Loss", f"{result.stop_loss_pips:.2f} pips"),
    ]
    if result.entry_price is not None and result.stop_loss_price is not None:
        rows.append(
            (
                "Entry / Stop Price",
                f"{_fmt_price(result.entry_price, result.pair)} / "
                f"{_fmt_price(result.stop_loss_price, result.pair)}",
            )
        )
    if result.take_profit_price is not None:
        rows.append(("Take Profit Price", _fmt_price(result.take_profit_price, result.pair)))

    rows.extend(
        [
            ("---", ""),
            ("Recommended Size", f"{result.standard_lots:.2f} standard lots"),
            ("Mini / Micro Lots", f"{result.mini_lots:.2f} mini  |  {result.micro_lots:.1f} micro"),
            ("Units", f"{result.units:,.0f}"),
            ("Exact (Unrounded) Lots", f"{result.exact_lots:.4f} ({result.round_mode})"),
            ("---", ""),
            ("Pip Value (1.00 lot)", f"{result.pip_value_per_standard_lot:,.4f} {acct}"),
            ("Pip Value (Position)", f"{result.pip_value_position:,.4f} {acct}"),
            (
                "Actual Risk",
                f"{result.actual_risk_percent:.2f}% "
                f"({_fmt_money(result.actual_risk_amount, acct)})",
            ),
        ]
    )

    if result.take_profit_pips is not None and result.risk_reward_ratio is not None:
        rows.append(("Take Profit", f"{result.take_profit_pips:.2f} pips"))
        rows.append(("Risk / Reward", f"1 : {result.risk_reward_ratio:.2f}"))
        if result.potential_profit is not None:
            rows.append(
                ("Potential Profit", _fmt_money(result.potential_profit, acct, signed=True))
            )

    if result.notional_value_account is not None:
        rows.append(("Notional Value", _fmt_money(result.notional_value_account, acct)))
    if result.required_margin is not None and result.leverage is not None:
        rows.append(
            (
                f"Est. Margin ({result.leverage:g}:1)",
                _fmt_money(result.required_margin, acct),
            )
        )
    rows.append(("Conversion", result.conversion_source))

    footer = f"WARNING: {result.warning}" if result.warning else None
    if fmt == "markdown":
        return _fmt_kv_markdown(title, rows, footer=footer)
    return _fmt_kv_text(title, rows, footer=footer)


def _breakdown_rows(groups: Mapping[str, GroupSummary], currency: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for summary in groups.values():
        avg_r = f"{summary.average_r:+.2f}R" if summary.average_r is not None else "n/a"
        rows.append(
            [
                summary.label,
                str(summary.trades),
                f"{summary.wins}/{summary.losses}/{summary.breakevens}",
                f"{summary.win_rate:.1f}%",
                _fmt_ratio(summary.profit_factor),
                f"{summary.total_pips:+.1f}",
                avg_r,
                _fmt_money(summary.net_profit, currency, signed=True),
            ]
        )
    return rows


def format_performance_report(
    metrics: PerformanceMetrics,
    *,
    title: str = "Zola FX Performance Report",
    pair_breakdown: Mapping[str, GroupSummary] | None = None,
    strategy_breakdown: Mapping[str, GroupSummary] | None = None,
    output_format: OutputFormat = "text",
) -> str:
    """Render a full trade journal performance report in text, Markdown, or JSON."""
    fmt = _validate_format(output_format)
    if fmt == "json":
        payload: dict[str, Any] = {"title": title, "metrics": metrics.to_dict(json_safe=True)}
        if pair_breakdown is not None:
            payload["by_pair"] = {k: v.to_dict(json_safe=True) for k, v in pair_breakdown.items()}
        if strategy_breakdown is not None:
            payload["by_strategy"] = {
                k: v.to_dict(json_safe=True) for k, v in strategy_breakdown.items()
            }
        return _dumps_json(payload)

    c = metrics.account_currency
    rows: list[tuple[str, str]] = [
        ("Initial Balance", _fmt_money(metrics.initial_balance, c)),
        ("Final Balance", _fmt_money(metrics.final_balance, c)),
        (
            "Net Profit",
            f"{_fmt_money(metrics.net_profit, c, signed=True)} "
            f"({_fmt_pct(metrics.total_return_pct, signed=True)})",
        ),
        (
            "Gross Profit / Loss",
            f"+{metrics.gross_profit:,.2f} / {_fmt_loss_mag(metrics.gross_loss)} {c}",
        ),
        (
            "Total Commission / Swap",
            f"{metrics.total_commission:,.2f} / {metrics.total_swap:+,.2f} {c}",
        ),
        ("---", ""),
        (
            "Trades (W / L / BE)",
            f"{metrics.total_trades} ({metrics.winning_trades} / "
            f"{metrics.losing_trades} / {metrics.breakeven_trades})",
        ),
        ("Win Rate", _fmt_pct(metrics.win_rate)),
        ("Profit Factor", _fmt_ratio(metrics.profit_factor)),
        ("Payoff Ratio (Avg W/L)", _fmt_ratio(metrics.payoff_ratio)),
        (
            "Average Win / Loss",
            f"+{metrics.average_win:,.2f} / {_fmt_loss_mag(metrics.average_loss)} {c}",
        ),
        ("Largest Win / Loss", f"+{metrics.largest_win:,.2f} / {metrics.largest_loss:,.2f} {c}"),
        ("Expectancy (per trade)", _fmt_money(metrics.expectancy, c, signed=True)),
    ]
    if metrics.expectancy_r is not None:
        rows.append(("Expectancy (R-multiple)", f"{metrics.expectancy_r:+.3f}R"))

    rows.extend(
        [
            ("---", ""),
            (
                "Max Drawdown",
                f"{_fmt_money(metrics.max_drawdown, c)} ({_fmt_pct(metrics.max_drawdown_pct)})",
            ),
            ("Max DD Duration", f"{metrics.max_drawdown_duration_trades} trades"),
            ("Recovery Factor", _fmt_ratio(metrics.recovery_factor)),
            (
                f"Sharpe Ratio ({metrics.sharpe_mode_used}, ann.)",
                _fmt_ratio(metrics.sharpe_ratio),
            ),
            ("Sharpe Ratio (per trade)", _fmt_ratio(metrics.sharpe_ratio_per_trade)),
            (
                f"Sortino Ratio ({metrics.sharpe_mode_used}, ann.)",
                _fmt_ratio(metrics.sortino_ratio),
            ),
            ("---", ""),
            ("Total / Avg Pips", f"{metrics.total_pips:+.1f} / {metrics.average_pips:+.2f} pips"),
            (
                "Max Win / Loss Streak",
                f"{metrics.max_consecutive_wins} wins / {metrics.max_consecutive_losses} losses",
            ),
        ]
    )
    if metrics.average_trade_duration_hours is not None:
        rows.append(("Avg Hold Duration", f"{metrics.average_trade_duration_hours:.1f} hours"))

    sections: list[str] = [
        _fmt_kv_markdown(title, rows) if fmt == "markdown" else _fmt_kv_text(title, rows)
    ]

    headers = ["Group", "Trades", "W/L/BE", "Win Rate", "PF", "Pips", "Avg R", "Net Profit"]
    right = {1, 2, 3, 4, 5, 6, 7}

    for heading, breakdown in (
        ("Breakdown by Pair", pair_breakdown),
        ("Breakdown by Strategy", strategy_breakdown),
    ):
        if breakdown:
            table_rows = _breakdown_rows(breakdown, c)
            if fmt == "markdown":
                md_table = _fmt_table_markdown(headers, table_rows, right)
                sections.append(f"### {heading}\n\n{md_table}")
            else:
                sections.append(f"{heading}\n" + _fmt_table_text(headers, table_rows, right))

    return "\n\n".join(sections)


def format_backtest_report(
    result: BacktestResult,
    *,
    output_format: OutputFormat = "text",
) -> str:
    """Render a backtest summary combining configuration metadata and performance metrics."""
    fmt = _validate_format(output_format)
    if fmt == "json":
        return _dumps_json(result.to_dict(json_safe=True))

    cfg = result.config
    meta_title = f"Backtest — {cfg.pair} | {result.strategy_name}"
    meta_rows = [
        ("Strategy", result.strategy_name),
        ("Pair / Account", f"{cfg.pair} ({cfg.account_currency})"),
        (
            "Period",
            f"{result.start_timestamp.strftime('%Y-%m-%d')} -> "
            f"{result.end_timestamp.strftime('%Y-%m-%d')} ({result.candles_processed} bars)",
        ),
        ("Risk per Trade", f"{cfg.risk_percent:.2f}% (lot step {cfg.lot_step:g})"),
        ("Stop Loss / Take Profit", f"{cfg.stop_loss_pips:g} / {cfg.take_profit_pips:g} pips"),
        (
            "Spread / Slippage / Comm.",
            f"{cfg.spread_pips:g} / {cfg.slippage_pips:g} pips  |  "
            f"{cfg.commission_per_lot:,.2f} {cfg.account_currency}/lot",
        ),
    ]
    meta_section = (
        _fmt_kv_markdown(meta_title, meta_rows)
        if fmt == "markdown"
        else _fmt_kv_text(meta_title, meta_rows)
    )
    perf_section = format_performance_report(
        result.metrics,
        title="Performance Summary",
        output_format=fmt,
    )
    return f"{meta_section}\n\n{perf_section}"
