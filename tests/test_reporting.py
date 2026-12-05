"""Unit tests for zola_fx.reporting."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from zola_fx.backtest import BacktestConfig, SMACrossoverStrategy, load_candles_csv, run_backtest
from zola_fx.exceptions import ValidationError
from zola_fx.journal import Trade, TradeJournal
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


@pytest.mark.parametrize("fmt", ["text", "markdown", "json"])
def test_formatters_render_valid_output(sample_journal: TradeJournal, fmt: str) -> None:
    pairs_out = format_pairs_table(list_pairs("major"), output_format=fmt)  # type: ignore[arg-type]
    assert "EUR/USD" in pairs_out

    pip_res = calculate_pip_value("EUR/USD", lots=0.5)
    pip_out = format_pip_value(pip_res, output_format=fmt)  # type: ignore[arg-type]
    assert "EUR/USD" in pip_out

    pos_res = calculate_position_size(
        "EUR/USD",
        account_balance=10_000,
        risk_percent=1.0,
        entry_price=1.0850,
        stop_loss_price=1.0825,
        take_profit_price=1.0900,
        leverage=30.0,
    )
    pos_out = format_position_size(pos_res, output_format=fmt)  # type: ignore[arg-type]
    assert "0.40" in pos_out or "0.4" in pos_out
    if fmt in ("text", "markdown"):
        assert "1.0850 / 1.0825" in pos_out
        assert "1.0900" in pos_out

    metrics = calculate_metrics(sample_journal)
    rep_out = format_performance_report(
        metrics,
        pair_breakdown=breakdown_by_pair(sample_journal),
        strategy_breakdown=breakdown_by_strategy(sample_journal),
        output_format=fmt,  # type: ignore[arg-type]
    )
    if fmt == "json":
        parsed = json.loads(rep_out)
        assert parsed["metrics"]["total_trades"] == 5
        assert "EUR/USD" in parsed["by_pair"]
        assert "breakout" in parsed["by_strategy"]
    else:
        assert "Win Rate" in rep_out
        assert "Breakdown by Pair" in rep_out
        assert "Breakdown by Strategy" in rep_out


def test_zero_loss_report_has_no_negative_zero_and_valid_json() -> None:
    journal = TradeJournal(
        [
            Trade(
                trade_id="W1",
                pair="EUR/USD",
                direction="LONG",
                entry_price=1.08,
                exit_price=1.09,
                lots=0.1,
                pnl=100.0,
            )
        ]
    )
    metrics = calculate_metrics(journal)
    text_out = format_performance_report(metrics, output_format="text")
    assert "-0.00" not in text_out
    assert "inf" in text_out

    json_out = format_performance_report(metrics, output_format="json")
    parsed = json.loads(json_out)
    assert parsed["metrics"]["profit_factor"] is None


def test_invalid_format_raises() -> None:
    with pytest.raises(ValidationError):
        format_pairs_table(list_pairs("major"), output_format="xml")  # type: ignore[arg-type]


@pytest.mark.parametrize("fmt", ["text", "markdown", "json"])
def test_format_backtest_report(examples_dir: Path, fmt: str) -> None:
    candles = load_candles_csv(examples_dir / "sample_eurusd_h4.csv")
    result = run_backtest(
        candles,
        SMACrossoverStrategy(8, 21),
        BacktestConfig(pair="EUR/USD", commission_per_lot=7.0),
    )
    rendered = format_backtest_report(result, output_format=fmt)  # type: ignore[arg-type]
    if fmt == "json":
        parsed = json.loads(rendered)
        assert parsed["strategy"] == "sma-crossover(8,21)"
        assert parsed["candles_processed"] == 240
    else:
        assert "sma-crossover(8,21)" in rendered
        assert "Performance Summary" in rendered
