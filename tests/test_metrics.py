"""Unit tests for zola_fx.metrics."""

from __future__ import annotations

import json
import math
import statistics

import pytest

from zola_fx.exceptions import ValidationError
from zola_fx.journal import Trade, TradeJournal
from zola_fx.metrics import breakdown_by_pair, breakdown_by_strategy, calculate_metrics


def _make_trade(trade_id: str, pnl: float, pair: str = "EUR/USD") -> Trade:
    return Trade(
        trade_id=trade_id,
        pair=pair,
        direction="LONG",
        entry_price=1.1000,
        exit_price=1.1010 if pnl >= 0 else 1.0990,
        lots=0.10,
        pnl=pnl,
    )


def test_analytical_metrics_on_sample_journal(sample_journal: TradeJournal) -> None:
    # Trades: +200, -100, -150, +300, 0  (Mon..Fri 2026-01-05..2026-01-09)
    m = calculate_metrics(sample_journal, initial_balance=10_000.0, sharpe_mode="trade")
    assert m.total_trades == 5
    assert m.winning_trades == 2
    assert m.losing_trades == 2
    assert m.breakeven_trades == 1
    assert m.win_rate == pytest.approx(40.0)
    assert m.loss_rate == pytest.approx(40.0)
    assert m.gross_profit == pytest.approx(500.0)
    assert m.gross_loss == pytest.approx(250.0)
    assert m.net_profit == pytest.approx(250.0)
    assert m.final_balance == pytest.approx(10_250.0)
    assert m.total_return_pct == pytest.approx(2.5)
    assert m.profit_factor == pytest.approx(2.0)
    assert m.average_win == pytest.approx(250.0)
    assert m.average_loss == pytest.approx(125.0)
    assert m.largest_win == pytest.approx(300.0)
    assert m.largest_loss == pytest.approx(-150.0)
    assert m.payoff_ratio == pytest.approx(2.0)
    assert m.expectancy == pytest.approx(50.0)
    assert m.expectancy_r == pytest.approx((2.0 - 1.0 - 1.5 + 3.0 + 0.0) / 5.0)
    assert m.max_drawdown == pytest.approx(250.0)
    assert m.max_drawdown_pct == pytest.approx((250.0 / 10_200.0) * 100.0)
    assert m.max_drawdown_duration_trades == 2
    assert m.recovery_factor == pytest.approx(1.0)
    assert m.max_consecutive_wins == 1
    assert m.max_consecutive_losses == 2
    assert m.average_trade_duration_hours == pytest.approx((4 + 2 + 4 + 8 + 2) / 5.0)

    # Hand-verify exact trade-level Sharpe ratio
    rets = [200 / 10_000, -100 / 10_200, -150 / 10_100, 300 / 9_950, 0 / 10_250]
    expected_per_trade = statistics.fmean(rets) / statistics.stdev(rets)
    assert m.sharpe_ratio_per_trade == pytest.approx(expected_per_trade)
    assert m.sharpe_ratio == pytest.approx(expected_per_trade * math.sqrt(252.0))
    assert m.sharpe_mode_used == "trade"


def test_sharpe_auto_selects_daily_when_dates_present(sample_journal: TradeJournal) -> None:
    m_auto = calculate_metrics(sample_journal, sharpe_mode="auto")
    assert m_auto.sharpe_mode_used == "daily"

    # Untimestamped journal falls back to trade mode
    untimestamped = TradeJournal([_make_trade("A", 100.0), _make_trade("B", -50.0)])
    m_fallback = calculate_metrics(untimestamped, sharpe_mode="auto")
    assert m_fallback.sharpe_mode_used == "trade"


def test_risk_free_rate_reduces_sharpe(sample_journal: TradeJournal) -> None:
    m_zero = calculate_metrics(sample_journal, risk_free_rate=0.0)
    m_rf = calculate_metrics(sample_journal, risk_free_rate=0.05)
    assert m_rf.sharpe_ratio < m_zero.sharpe_ratio


def test_edge_cases_empty_single_all_wins_all_losses() -> None:
    empty = calculate_metrics(TradeJournal(), initial_balance=5_000.0)
    assert empty.total_trades == 0
    assert empty.final_balance == 5_000.0
    assert empty.win_rate == 0.0
    assert empty.profit_factor == 0.0
    assert empty.sharpe_ratio == 0.0
    assert empty.expectancy_r is None

    single = calculate_metrics(TradeJournal([_make_trade("1", 150.0)]))
    assert single.sharpe_ratio == 0.0
    assert math.isinf(single.profit_factor)
    assert math.isinf(single.payoff_ratio)
    assert math.isinf(single.recovery_factor)

    all_wins = calculate_metrics(
        TradeJournal([_make_trade("1", 100.0), _make_trade("2", 200.0)])
    )
    assert math.isinf(all_wins.profit_factor)
    assert math.isinf(all_wins.sortino_ratio)
    assert all_wins.max_drawdown == 0.0

    # JSON serialization must never emit non-standard Infinity/NaN tokens
    payload = all_wins.to_dict(json_safe=True)
    assert payload["profit_factor"] is None
    assert payload["sortino_ratio"] is None
    json.dumps(payload, allow_nan=False)

    all_losses = calculate_metrics(
        TradeJournal([_make_trade("1", -100.0), _make_trade("2", -100.0)])
    )
    assert all_losses.profit_factor == 0.0
    assert all_losses.win_rate == 0.0
    assert all_losses.max_consecutive_losses == 2


def test_breakdowns_by_pair_and_strategy(sample_journal: TradeJournal) -> None:
    by_pair = breakdown_by_pair(sample_journal)
    assert list(by_pair.keys())[0] == "EUR/USD"
    assert by_pair["EUR/USD"].trades == 2
    assert by_pair["EUR/USD"].net_profit == pytest.approx(500.0)
    assert math.isinf(by_pair["EUR/USD"].profit_factor)

    by_strat = breakdown_by_strategy(sample_journal)
    assert set(by_strat.keys()) == {"breakout", "pullback"}
    assert by_strat["pullback"].net_profit == pytest.approx(150.0)
    assert by_strat["breakout"].net_profit == pytest.approx(100.0)


def test_metrics_validation_errors(sample_journal: TradeJournal) -> None:
    with pytest.raises(ValidationError):
        calculate_metrics(sample_journal, initial_balance=0)
    with pytest.raises(ValidationError):
        calculate_metrics(sample_journal, periods_per_year=-10)
    with pytest.raises(ValidationError):
        calculate_metrics(sample_journal, sharpe_mode="monthly")  # type: ignore[arg-type]
