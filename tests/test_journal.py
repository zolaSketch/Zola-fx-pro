"""Unit tests for zola_fx.journal."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from zola_fx.exceptions import JournalLoadError, ValidationError
from zola_fx.journal import Trade, TradeJournal, normalize_direction, parse_timestamp


def test_direction_and_timestamp_helpers() -> None:
    assert normalize_direction("buy") == "LONG"
    assert normalize_direction("Long") == "LONG"
    assert normalize_direction("s") == "SHORT"
    assert normalize_direction("SELL") == "SHORT"
    with pytest.raises(ValidationError):
        normalize_direction("HOLD")

    dt = parse_timestamp("2026-03-14T15:30:00Z")
    assert dt == datetime(2026, 3, 14, 15, 30, tzinfo=timezone.utc)
    assert parse_timestamp("") is None
    assert parse_timestamp(None) is None
    with pytest.raises(ValidationError):
        parse_timestamp("not-a-date")


def test_trade_properties_and_validation() -> None:
    win = Trade(
        trade_id="1",
        pair="eurusd",
        direction="buy",
        entry_price=1.0800,
        exit_price=1.0850,
        lots=0.5,
        stop_loss=1.0775,
        pnl=250.0,
        opened_at=datetime(2026, 1, 5, 8, 0, tzinfo=timezone.utc),
        closed_at=datetime(2026, 1, 5, 11, 30, tzinfo=timezone.utc),
    )
    assert win.pair == "EUR/USD"
    assert win.direction == "LONG"
    assert win.pips == pytest.approx(50.0)
    assert win.r_multiple == pytest.approx(2.0)  # derived from stop_loss
    assert win.outcome == "WIN"
    assert win.duration is not None
    assert win.duration.total_seconds() == 3.5 * 3600

    short_jpy = Trade(
        trade_id="2",
        pair="USD/JPY",
        direction="SHORT",
        entry_price=150.50,
        exit_price=150.80,
        lots=0.2,
        risk_amount=40.0,
        pnl=-40.0,
    )
    assert short_jpy.pips == pytest.approx(-30.0)
    assert short_jpy.r_multiple == pytest.approx(-1.0)
    assert short_jpy.outcome == "LOSS"

    with pytest.raises(ValidationError, match="closed_at cannot precede opened_at"):
        Trade(
            trade_id="bad",
            pair="EUR/USD",
            direction="LONG",
            entry_price=1.08,
            exit_price=1.09,
            lots=0.1,
            pnl=10.0,
            opened_at=datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc),
            closed_at=datetime(2026, 1, 5, 10, 0, tzinfo=timezone.utc),
        )


def test_load_example_csv_and_json(examples_dir: Path) -> None:
    csv_journal = TradeJournal.from_file(examples_dir / "sample_trades.csv")
    assert len(csv_journal) == 18
    assert csv_journal[0].trade_id == "T001"
    assert csv_journal[0].pair == "EUR/USD"

    json_journal = TradeJournal.from_file(examples_dir / "sample_trades.json")
    assert len(json_journal) == 6
    assert json_journal.account_currency == "USD"
    assert json_journal.initial_balance == pytest.approx(10_000.0)


def test_csv_with_bom_aliases_blank_lines_and_auto_pnl(tmp_path: Path) -> None:
    csv_file = tmp_path / "export.csv"
    content = (
        "\ufeffsymbol,side,open,close,volume,comm,swap\n"
        "EURUSD,buy,1.1000,1.1025,0.40,2.0,0.0\n"
        "\n"
        "USDJPY,sell,150.00,149.00,0.50,3.0,1.0\n"
    )
    csv_file.write_text(content, encoding="utf-8")

    journal = TradeJournal.from_csv(csv_file, account_currency="USD")
    assert len(journal) == 2
    assert journal[0].trade_id == "T0001"
    assert journal[0].pnl == pytest.approx(98.0)  # 25 pips * $4 - $2 comm
    assert journal[1].pnl == pytest.approx((50_000 * 1.0 / 149.0) - 3.0 + 1.0)


def test_csv_cross_pair_without_pnl_raises(tmp_path: Path) -> None:
    csv_file = tmp_path / "cross.csv"
    csv_file.write_text(
        "pair,direction,entry_price,exit_price,lots\nEUR/GBP,LONG,0.8500,0.8550,0.5\n",
        encoding="utf-8",
    )
    with pytest.raises(JournalLoadError, match="row 2"):
        TradeJournal.from_csv(csv_file, account_currency="USD")


def test_json_list_and_invalid_structures(tmp_path: Path) -> None:
    arr_file = tmp_path / "list.json"
    arr_file.write_text(
        json.dumps(
            [
                {
                    "pair": "EUR/USD",
                    "side": "buy",
                    "entry": 1.08,
                    "exit": 1.085,
                    "lots": 0.2,
                    "profit": 100.0,
                }
            ]
        ),
        encoding="utf-8",
    )
    journal = TradeJournal.from_json(arr_file)
    assert len(journal) == 1
    assert journal[0].pnl == pytest.approx(100.0)

    bad_file = tmp_path / "bad.json"
    bad_file.write_text('{"foo": "bar"}', encoding="utf-8")
    with pytest.raises(JournalLoadError, match="JSON root"):
        TradeJournal.from_json(bad_file)

    unknown = tmp_path / "trades.yaml"
    unknown.write_text("[]", encoding="utf-8")
    with pytest.raises(JournalLoadError, match="Unsupported"):
        TradeJournal.from_file(unknown)

    with pytest.raises(JournalLoadError, match="not found"):
        TradeJournal.from_csv(tmp_path / "missing.csv")


def test_round_trip_csv_and_json(sample_journal: TradeJournal, tmp_path: Path) -> None:
    csv_out = sample_journal.to_csv(tmp_path / "out.csv")
    reloaded_csv = TradeJournal.from_csv(csv_out)
    assert len(reloaded_csv) == len(sample_journal)
    assert [t.trade_id for t in reloaded_csv] == [t.trade_id for t in sample_journal]
    assert reloaded_csv[0].tags == ("london", "trend")

    json_out = sample_journal.to_json(tmp_path / "out.json")
    reloaded_json = TradeJournal.from_json(json_out)
    assert len(reloaded_json) == len(sample_journal)
    assert reloaded_json.initial_balance == pytest.approx(10_000.0)
    assert reloaded_json[3].swap == pytest.approx(1.5)


def test_filtering_sorting_and_equity_curve(sample_journal: TradeJournal) -> None:
    eur = sample_journal.filter(pair="eurusd")
    assert len(eur) == 2

    london_long = sample_journal.filter(direction="buy", tag="london")
    assert [t.trade_id for t in london_long] == ["T1", "T4"]

    ranged = sample_journal.filter(start="2026-01-06T00:00:00Z", end="2026-01-08T00:00:00Z")
    assert [t.trade_id for t in ranged] == ["T2", "T3"]

    # Empty timestamp strings act as no-op filters
    assert len(sample_journal.filter(start="", end="")) == 5

    # Equity curve starting at 10,000: +200, -100, -150, +300, 0
    curve = sample_journal.equity_curve()
    assert [pt.equity for pt in curve] == [
        10_000.0,
        10_200.0,
        10_100.0,
        9_950.0,
        10_250.0,
        10_250.0,
    ]
    assert curve[3].drawdown == pytest.approx(250.0)
    assert curve[3].drawdown_pct == pytest.approx((250.0 / 10_200.0) * 100.0)

    # Reverse input order and confirm sorted_trades restores chronological order
    reversed_journal = TradeJournal(list(reversed(sample_journal.trades)))
    assert [t.trade_id for t in reversed_journal.sorted_trades()] == ["T1", "T2", "T3", "T4", "T5"]
