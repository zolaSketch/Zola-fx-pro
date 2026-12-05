"""Shared fixtures for the zola-fx test suite."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from zola_fx.journal import Trade, TradeJournal

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"


@pytest.fixture
def examples_dir() -> Path:
    return EXAMPLES_DIR


@pytest.fixture
def sample_trades() -> list[Trade]:
    """Deterministic 5-trade sequence with known analytical metrics."""
    return [
        Trade(
            trade_id="T1",
            pair="EUR/USD",
            direction="LONG",
            entry_price=1.1000,
            exit_price=1.1050,
            lots=0.40,
            stop_loss=1.0975,
            risk_amount=100.0,
            commission=2.0,
            pnl=200.0,
            opened_at=datetime(2026, 1, 5, 8, 0, tzinfo=timezone.utc),
            closed_at=datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc),
            strategy="breakout",
            tags=("london", "trend"),
        ),
        Trade(
            trade_id="T2",
            pair="GBP/USD",
            direction="SHORT",
            entry_price=1.2700,
            exit_price=1.2725,
            lots=0.40,
            stop_loss=1.2725,
            risk_amount=100.0,
            commission=2.0,
            pnl=-100.0,
            opened_at=datetime(2026, 1, 6, 9, 0, tzinfo=timezone.utc),
            closed_at=datetime(2026, 1, 6, 11, 0, tzinfo=timezone.utc),
            strategy="breakout",
            tags=("london",),
        ),
        Trade(
            trade_id="T3",
            pair="USD/JPY",
            direction="LONG",
            entry_price=150.00,
            exit_price=149.70,
            lots=0.50,
            stop_loss=149.70,
            risk_amount=100.0,
            commission=2.5,
            pnl=-150.0,
            opened_at=datetime(2026, 1, 7, 13, 0, tzinfo=timezone.utc),
            closed_at=datetime(2026, 1, 7, 17, 0, tzinfo=timezone.utc),
            strategy="pullback",
            tags=("ny",),
        ),
        Trade(
            trade_id="T4",
            pair="EUR/USD",
            direction="LONG",
            entry_price=1.0950,
            exit_price=1.1025,
            lots=0.40,
            stop_loss=1.0925,
            risk_amount=100.0,
            commission=2.0,
            swap=1.5,
            pnl=300.0,
            opened_at=datetime(2026, 1, 8, 8, 0, tzinfo=timezone.utc),
            closed_at=datetime(2026, 1, 8, 16, 0, tzinfo=timezone.utc),
            strategy="pullback",
            tags=("london", "trend"),
        ),
        Trade(
            trade_id="T5",
            pair="AUD/USD",
            direction="SHORT",
            entry_price=0.6600,
            exit_price=0.6600,
            lots=0.25,
            stop_loss=0.6620,
            risk_amount=50.0,
            pnl=0.0,
            opened_at=datetime(2026, 1, 9, 2, 0, tzinfo=timezone.utc),
            closed_at=datetime(2026, 1, 9, 4, 0, tzinfo=timezone.utc),
            strategy="breakout",
            tags=("asia",),
        ),
    ]


@pytest.fixture
def sample_journal(sample_trades: list[Trade]) -> TradeJournal:
    return TradeJournal(sample_trades, account_currency="USD", initial_balance=10_000.0)
