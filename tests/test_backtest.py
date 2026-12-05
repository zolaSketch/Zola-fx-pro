"""Unit tests for zola_fx.backtest."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from zola_fx.backtest import (
    BacktestConfig,
    Candle,
    DonchianBreakoutStrategy,
    Signal,
    SMACrossoverStrategy,
    load_candles_csv,
    run_backtest,
)
from zola_fx.exceptions import BacktestError, ValidationError


class _FixedSignals:
    def __init__(self, signals: list[Signal | None], name: str = "fixed") -> None:
        self._signals = signals
        self.name = name

    def generate_signals(self, candles: Sequence[Candle]) -> list[Signal | None]:
        return list(self._signals)


def _bars(specs: list[tuple[float, float, float, float]]) -> list[Candle]:
    start = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
    return [
        Candle(timestamp=start + timedelta(hours=4 * i), open=o, high=h, low=lo, close=c)
        for i, (o, h, lo, c) in enumerate(specs)
    ]


def test_candle_validation() -> None:
    ts = datetime(2026, 1, 5, tzinfo=timezone.utc)
    with pytest.raises(BacktestError, match="high"):
        Candle(timestamp=ts, open=1.10, high=1.09, low=1.08, close=1.095)
    with pytest.raises(BacktestError, match="low"):
        Candle(timestamp=ts, open=1.10, high=1.11, low=1.105, close=1.102)
    with pytest.raises(BacktestError, match="positive"):
        Candle(timestamp=ts, open=-1.0, high=1.0, low=-2.0, close=0.5)


def test_no_lookahead_and_tp_execution_with_costs() -> None:
    # Signal emitted on bar 0 close -> enters on bar 1 open (1.1000 + 1 pip spread = 1.1001)
    # SL = 1.0981 (20 pips), TP = 1.1041 (40 pips)
    candles = _bars(
        [
            (1.0980, 1.1005, 1.0975, 1.1000),  # bar 0: emits LONG
            (1.1000, 1.1020, 1.0990, 1.1015),  # bar 1: enters at 1.1001
            (1.1015, 1.1045, 1.1010, 1.1030),  # bar 2: hits TP at 1.1041
        ]
    )
    cfg = BacktestConfig(
        pair="EUR/USD",
        initial_balance=10_000.0,
        risk_percent=1.0,
        stop_loss_pips=20.0,
        take_profit_pips=40.0,
        spread_pips=1.0,
        commission_per_lot=7.0,
    )
    res = run_backtest(candles, _FixedSignals(["LONG", None, None]), cfg)
    assert len(res.journal) == 1
    trade = res.journal[0]
    assert trade.opened_at == candles[1].timestamp
    assert trade.closed_at == candles[2].timestamp
    assert trade.entry_price == pytest.approx(1.1001)
    assert trade.exit_price == pytest.approx(1.1041)
    assert trade.lots == pytest.approx(0.50)  # $100 / (20 * $10) = 0.50
    assert trade.commission == pytest.approx(3.50)
    assert trade.pnl == pytest.approx(200.0 - 3.50)
    assert "take_profit" in trade.notes


def test_conservative_tie_breaker_prefers_stop_loss() -> None:
    candles = _bars(
        [
            (1.1000, 1.1005, 1.0995, 1.1000),
            # Bar 1 spans both SL (1.0980) and TP (1.1040)
            (1.1000, 1.1060, 1.0960, 1.1020),
        ]
    )
    cfg = BacktestConfig(
        pair="EUR/USD",
        initial_balance=10_000.0,
        risk_percent=1.0,
        stop_loss_pips=20.0,
        take_profit_pips=40.0,
        spread_pips=0.0,
    )
    res = run_backtest(candles, _FixedSignals(["LONG", None]), cfg)
    assert len(res.journal) == 1
    assert res.journal[0].pnl == pytest.approx(-100.0)
    assert "stop_loss" in res.journal[0].notes


def test_short_trade_spread_and_reversal_vs_no_reversal() -> None:
    candles = _bars(
        [
            (1.1000, 1.1005, 1.0995, 1.1000),  # signal SHORT
            (1.1000, 1.1010, 1.0985, 1.0990),  # enter SHORT at 1.1000, signal LONG
            (1.0990, 1.1000, 1.0980, 1.0995),  # flip to LONG (or hold SHORT)
        ]
    )
    cfg_rev = BacktestConfig(
        pair="EUR/USD",
        stop_loss_pips=50,
        take_profit_pips=100,
        spread_pips=1.0,
        allow_reversal=True,
    )
    res_rev = run_backtest(candles, _FixedSignals(["SHORT", "LONG", None]), cfg_rev)
    assert len(res_rev.journal) == 2
    assert res_rev.journal[0].direction == "SHORT"
    assert res_rev.journal[0].exit_price == pytest.approx(1.0991)  # bid 1.0990 + 1 pip spread
    assert "signal_reversal" in res_rev.journal[0].notes
    assert res_rev.journal[1].direction == "LONG"
    assert "end_of_data" in res_rev.journal[1].notes

    cfg_no_rev = BacktestConfig(
        pair="EUR/USD",
        stop_loss_pips=50,
        take_profit_pips=100,
        spread_pips=1.0,
        allow_reversal=False,
    )
    res_no_rev = run_backtest(candles, _FixedSignals(["SHORT", "LONG", None]), cfg_no_rev)
    assert len(res_no_rev.journal) == 1
    assert res_no_rev.journal[0].direction == "SHORT"


def test_strategy_validation() -> None:
    with pytest.raises(ValidationError):
        SMACrossoverStrategy(fast_period=20, slow_period=10)
    with pytest.raises(ValidationError):
        SMACrossoverStrategy(fast_period=10, slow_period=10)
    with pytest.raises(ValidationError):
        DonchianBreakoutStrategy(lookback=1)


def test_load_candles_csv_errors_and_sorting(tmp_path: Path) -> None:
    p = tmp_path / "ohlc.csv"
    p.write_text(
        "date,o,h,l,c\n"
        "2026-01-06T00:00:00Z,1.102,1.105,1.100,1.104\n"
        "2026-01-05T00:00:00Z,1.100,1.103,1.099,1.102\n",
        encoding="utf-8",
    )
    loaded = load_candles_csv(p)
    assert loaded[0].timestamp < loaded[1].timestamp

    missing_cols = tmp_path / "bad.csv"
    missing_cols.write_text("timestamp,open,close\n2026-01-05,1.1,1.2\n", encoding="utf-8")
    with pytest.raises(BacktestError, match="missing required OHLC columns"):
        load_candles_csv(missing_cols)


def test_flat_signal_closes_open_position() -> None:
    candles = _bars(
        [
            (1.1000, 1.1005, 1.0995, 1.1000),  # emit LONG
            (1.1000, 1.1025, 1.0995, 1.1020),  # enter LONG at 1.1000, emit FLAT
            (1.1020, 1.1030, 1.1010, 1.1015),  # exit LONG at 1.1020 (+20 pips)
        ]
    )
    cfg = BacktestConfig(
        pair="EUR/USD",
        initial_balance=10_000.0,
        risk_percent=1.0,
        stop_loss_pips=50.0,
        take_profit_pips=100.0,
        spread_pips=0.0,
    )
    res = run_backtest(candles, _FixedSignals(["LONG", "FLAT", None]), cfg)
    assert len(res.journal) == 1
    assert res.journal[0].exit_price == pytest.approx(1.1020)
    assert res.journal[0].lots == pytest.approx(0.20)
    assert res.journal[0].pnl == pytest.approx(40.0)
    assert "signal_exit" in res.journal[0].notes


def test_builtin_strategies_on_sample_dataset(examples_dir: Path) -> None:
    candles = load_candles_csv(examples_dir / "sample_eurusd_h4.csv")
    assert len(candles) == 240

    cfg = BacktestConfig(
        pair="EUR/USD",
        initial_balance=10_000.0,
        risk_percent=1.0,
        stop_loss_pips=30.0,
        take_profit_pips=60.0,
        spread_pips=1.0,
        commission_per_lot=7.0,
    )
    sma_res = run_backtest(candles, SMACrossoverStrategy(8, 21), cfg)
    assert sma_res.metrics.total_trades > 0
    assert sma_res.candles_processed == 240

    don_res = run_backtest(candles, DonchianBreakoutStrategy(20), cfg)
    assert don_res.metrics.total_trades > 0
