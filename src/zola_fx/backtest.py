"""Lightweight OHLC bar backtesting engine integrated with position sizing and analytics."""

from __future__ import annotations

import csv
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Protocol

from zola_fx.exceptions import BacktestError, ValidationError
from zola_fx.journal import Direction, Trade, TradeJournal, parse_timestamp
from zola_fx.metrics import PerformanceMetrics, calculate_metrics
from zola_fx.pairs import get_pair_spec, normalize_currency
from zola_fx.position import calculate_pip_value, calculate_position_size

Signal = Literal["LONG", "SHORT", "FLAT"]

_CANDLE_ALIASES: dict[str, tuple[str, ...]] = {
    "timestamp": ("timestamp", "datetime", "date", "time"),
    "open": ("open", "o"),
    "high": ("high", "h"),
    "low": ("low", "l"),
    "close": ("close", "c"),
    "volume": ("volume", "vol", "tick_volume"),
}


@dataclass(frozen=True, slots=True)
class Candle:
    """Single bid-quoted OHLC(V) price bar."""

    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    def __post_init__(self) -> None:
        for field_name in ("open", "high", "low", "close"):
            val = getattr(self, field_name)
            if not math.isfinite(val) or val <= 0:
                raise BacktestError(f"Candle {field_name} must be positive, got {val!r}.")
        if self.high < max(self.open, self.close):
            raise BacktestError(
                f"Candle at {self.timestamp.isoformat()}: high ({self.high}) is below open/close."
            )
        if self.low > min(self.open, self.close):
            raise BacktestError(
                f"Candle at {self.timestamp.isoformat()}: low ({self.low}) is above open/close."
            )
        if not math.isfinite(self.volume) or self.volume < 0:
            raise BacktestError(f"Candle volume must be non-negative, got {self.volume!r}.")


def load_candles_csv(path: str | Path, *, sort: bool = True) -> list[Candle]:
    """Load OHLC(V) bars from a CSV file (UTF-8, optional BOM)."""
    file_path = Path(path)
    if not file_path.is_file():
        raise BacktestError(f"Candle CSV file not found: {file_path}")

    candles: list[Candle] = []
    try:
        with file_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames is None:
                raise BacktestError(f"Candle CSV file is empty: {file_path}")

            header_map = {h.strip().lower(): h for h in reader.fieldnames if h is not None}
            resolved: dict[str, str] = {}
            for canonical, aliases in _CANDLE_ALIASES.items():
                for alias in aliases:
                    if alias in header_map:
                        resolved[canonical] = header_map[alias]
                        break

            missing = [
                k for k in ("timestamp", "open", "high", "low", "close") if k not in resolved
            ]
            if missing:
                raise BacktestError(
                    f"{file_path.name}: missing required OHLC columns: {', '.join(missing)}."
                )

            for row_num, row in enumerate(reader, start=2):
                if not any(v is not None and str(v).strip() for v in row.values()):
                    continue
                try:
                    ts = parse_timestamp(row[resolved["timestamp"]])
                    if ts is None:
                        raise ValidationError("Empty timestamp value.")
                    vol_col = resolved.get("volume")
                    raw_vol = row[vol_col].strip() if vol_col and row.get(vol_col) else ""
                    volume = float(raw_vol) if raw_vol else 0.0
                    candles.append(
                        Candle(
                            timestamp=ts,
                            open=float(row[resolved["open"]]),
                            high=float(row[resolved["high"]]),
                            low=float(row[resolved["low"]]),
                            close=float(row[resolved["close"]]),
                            volume=volume,
                        )
                    )
                except ValueError as exc:
                    raise BacktestError(f"{file_path.name} row {row_num}: {exc}") from exc
    except OSError as exc:
        raise BacktestError(f"Unable to read candle file {file_path}: {exc}") from exc

    if not candles:
        raise BacktestError(f"No candle rows found in {file_path.name}.")

    if sort:
        candles.sort(
            key=lambda c: (
                c.timestamp.replace(tzinfo=timezone.utc)
                if c.timestamp.tzinfo is None
                else c.timestamp.astimezone(timezone.utc)
            )
        )
    return candles


class Strategy(Protocol):
    """Protocol implemented by strategies passed into :func:`run_backtest`.

    ``generate_signals`` receives the full bar sequence and returns a list of
    equal length where entry ``i`` is the signal emitted on the **close** of
    bar ``i`` (executed by the engine on the **open** of bar ``i + 1`` to avoid
    look-ahead bias).
    """

    @property
    def name(self) -> str: ...

    def generate_signals(self, candles: Sequence[Candle]) -> list[Signal | None]: ...


@dataclass(frozen=True, slots=True)
class SMACrossoverStrategy:
    """Trend-following strategy triggered by fast/slow simple moving average crossovers."""

    fast_period: int = 10
    slow_period: int = 30

    def __post_init__(self) -> None:
        if self.fast_period < 1 or self.slow_period < 2:
            raise ValidationError("SMA periods must satisfy fast_period >= 1 and slow_period >= 2.")
        if self.fast_period >= self.slow_period:
            raise ValidationError(
                f"fast_period ({self.fast_period}) must be strictly less than "
                f"slow_period ({self.slow_period})."
            )

    @property
    def name(self) -> str:
        return f"sma-crossover({self.fast_period},{self.slow_period})"

    def generate_signals(self, candles: Sequence[Candle]) -> list[Signal | None]:
        n = len(candles)
        signals: list[Signal | None] = [None] * n
        if n <= self.slow_period:
            return signals

        closes = [c.close for c in candles]
        prefix = [0.0] * (n + 1)
        for i, price in enumerate(closes):
            prefix[i + 1] = prefix[i] + price

        def _sma(end_idx: int, period: int) -> float:
            return (prefix[end_idx + 1] - prefix[end_idx + 1 - period]) / period

        prev_diff: float | None = None
        for i in range(self.slow_period - 1, n):
            diff = _sma(i, self.fast_period) - _sma(i, self.slow_period)
            if prev_diff is not None:
                if prev_diff <= 0.0 and diff > 0.0:
                    signals[i] = "LONG"
                elif prev_diff >= 0.0 and diff < 0.0:
                    signals[i] = "SHORT"
            prev_diff = diff

        return signals


@dataclass(frozen=True, slots=True)
class DonchianBreakoutStrategy:
    """Channel breakout strategy entering when close clears prior N-bar extremes."""

    lookback: int = 20

    def __post_init__(self) -> None:
        if self.lookback < 2:
            raise ValidationError(f"lookback must be >= 2, got {self.lookback!r}.")

    @property
    def name(self) -> str:
        return f"donchian-breakout({self.lookback})"

    def generate_signals(self, candles: Sequence[Candle]) -> list[Signal | None]:
        n = len(candles)
        signals: list[Signal | None] = [None] * n
        for i in range(self.lookback, n):
            window = candles[i - self.lookback : i]
            upper = max(bar.high for bar in window)
            lower = min(bar.low for bar in window)
            close = candles[i].close
            if close > upper:
                signals[i] = "LONG"
            elif close < lower:
                signals[i] = "SHORT"
        return signals


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    """Configuration controlling risk sizing, execution costs, and trade exits."""

    pair: str = "EUR/USD"
    initial_balance: float = 10_000.0
    account_currency: str = "USD"
    risk_percent: float = 1.0
    stop_loss_pips: float = 30.0
    take_profit_pips: float = 60.0
    spread_pips: float = 1.0
    slippage_pips: float = 0.0
    commission_per_lot: float = 0.0
    lot_step: float = 0.01
    min_lot: float = 0.01
    allow_reversal: bool = True
    quote_to_account_rate: float | None = None
    account_to_quote_rate: float | None = None
    risk_free_rate: float = 0.0

    def __post_init__(self) -> None:
        spec = get_pair_spec(self.pair)
        object.__setattr__(self, "pair", spec.symbol)
        object.__setattr__(self, "account_currency", normalize_currency(self.account_currency))
        if not math.isfinite(self.initial_balance) or self.initial_balance <= 0:
            raise ValidationError("initial_balance must be a finite positive number.")
        if not math.isfinite(self.risk_percent) or not (0 < self.risk_percent <= 100):
            raise ValidationError("risk_percent must be between 0 (exclusive) and 100.")
        if not math.isfinite(self.stop_loss_pips) or self.stop_loss_pips <= 0:
            raise ValidationError("stop_loss_pips must be positive.")
        if not math.isfinite(self.take_profit_pips) or self.take_profit_pips <= 0:
            raise ValidationError("take_profit_pips must be positive.")
        if not math.isfinite(self.spread_pips) or self.spread_pips < 0:
            raise ValidationError("spread_pips must be non-negative.")
        if not math.isfinite(self.slippage_pips) or self.slippage_pips < 0:
            raise ValidationError("slippage_pips must be non-negative.")
        if not math.isfinite(self.commission_per_lot) or self.commission_per_lot < 0:
            raise ValidationError("commission_per_lot must be non-negative.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "pair": self.pair,
            "initial_balance": self.initial_balance,
            "account_currency": self.account_currency,
            "risk_percent": self.risk_percent,
            "stop_loss_pips": self.stop_loss_pips,
            "take_profit_pips": self.take_profit_pips,
            "spread_pips": self.spread_pips,
            "slippage_pips": self.slippage_pips,
            "commission_per_lot": self.commission_per_lot,
            "lot_step": self.lot_step,
            "min_lot": self.min_lot,
            "allow_reversal": self.allow_reversal,
        }


@dataclass(slots=True)
class _OpenPosition:
    direction: Direction
    entry_price: float
    opened_at: datetime
    lots: float
    stop_loss: float
    take_profit: float
    risk_amount: float


@dataclass(frozen=True, slots=True)
class BacktestResult:
    """Output of a completed backtest run."""

    strategy_name: str
    config: BacktestConfig
    candles_processed: int
    start_timestamp: datetime
    end_timestamp: datetime
    journal: TradeJournal
    metrics: PerformanceMetrics

    def to_dict(self, *, json_safe: bool = True) -> dict[str, Any]:
        """Serialize backtest metadata and metrics into a plain dictionary."""
        return {
            "strategy": self.strategy_name,
            "candles_processed": self.candles_processed,
            "start_timestamp": self.start_timestamp.isoformat(),
            "end_timestamp": self.end_timestamp.isoformat(),
            "config": self.config.to_dict(),
            "metrics": self.metrics.to_dict(json_safe=json_safe),
        }


def run_backtest(
    candles: Sequence[Candle],
    strategy: Strategy,
    config: BacktestConfig,
) -> BacktestResult:
    """Execute a bar-by-bar FX backtest with dynamic fixed-fractional position sizing.

    Execution rules:
    - Signals emitted at the close of bar ``i`` are executed at the open of bar ``i + 1``.
    - OHLC prices are treated as bid quotes; spread is added to ask executions
      (LONG entries and SHORT exits).
    - If both stop-loss and take-profit lie inside a single bar's range,
      stop-loss is filled first (conservative tie-breaker).
    - Any open position at the final bar is closed at that bar's close.
    """
    if len(candles) < 2:
        raise BacktestError("At least 2 OHLC candles are required to run a backtest.")

    signals = strategy.generate_signals(candles)
    if len(signals) != len(candles):
        raise BacktestError(
            f"Strategy {strategy.name!r} returned {len(signals)} signals for "
            f"{len(candles)} candles."
        )

    spec = get_pair_spec(config.pair)
    pip = spec.pip_size
    spread = config.spread_pips * pip
    slippage = config.slippage_pips * pip

    equity = float(config.initial_balance)
    position: _OpenPosition | None = None
    trades: list[Trade] = []

    def _close_position(
        pos: _OpenPosition,
        exit_price: float,
        closed_at: datetime,
        reason: str,
    ) -> float:
        pip_info = calculate_pip_value(
            spec,
            lots=pos.lots,
            account_currency=config.account_currency,
            exchange_rate=exit_price,
            quote_to_account_rate=config.quote_to_account_rate,
            account_to_quote_rate=config.account_to_quote_rate,
        )
        pips_delta = (
            (exit_price - pos.entry_price) / pip
            if pos.direction == "LONG"
            else (pos.entry_price - exit_price) / pip
        )
        gross_pnl = pips_delta * pip_info.pip_value_account
        commission = pos.lots * config.commission_per_lot
        net_pnl = gross_pnl - commission

        trade = Trade(
            trade_id=f"BT{len(trades) + 1:04d}",
            pair=spec.symbol,
            direction=pos.direction,
            entry_price=round(pos.entry_price, spec.price_decimals + 1),
            exit_price=round(exit_price, spec.price_decimals + 1),
            lots=pos.lots,
            pnl=net_pnl,
            opened_at=pos.opened_at,
            closed_at=closed_at,
            stop_loss=round(pos.stop_loss, spec.price_decimals + 1),
            take_profit=round(pos.take_profit, spec.price_decimals + 1),
            risk_amount=pos.risk_amount if pos.risk_amount > 0 else None,
            commission=commission,
            swap=0.0,
            strategy=strategy.name,
            notes=f"exit:{reason}",
            tags=("backtest", reason),
        )
        trades.append(trade)
        return net_pnl

    def _open_position(
        direction: Direction,
        bar: Candle,
        current_equity: float,
    ) -> _OpenPosition | None:
        if current_equity <= 0:
            return None
        if direction == "LONG":
            entry = bar.open + spread + slippage
            sl = entry - config.stop_loss_pips * pip
            tp = entry + config.take_profit_pips * pip
        else:
            entry = bar.open - slippage
            sl = entry + config.stop_loss_pips * pip
            tp = entry - config.take_profit_pips * pip

        if entry <= 0 or sl <= 0 or tp <= 0:
            return None

        sizing = calculate_position_size(
            spec,
            account_balance=current_equity,
            risk_percent=config.risk_percent,
            stop_loss_pips=config.stop_loss_pips,
            account_currency=config.account_currency,
            exchange_rate=entry,
            quote_to_account_rate=config.quote_to_account_rate,
            account_to_quote_rate=config.account_to_quote_rate,
            lot_step=config.lot_step,
            min_lot=config.min_lot,
            round_mode="floor",
        )
        if sizing.standard_lots <= 0:
            return None

        return _OpenPosition(
            direction=direction,
            entry_price=entry,
            opened_at=bar.timestamp,
            lots=sizing.standard_lots,
            stop_loss=sl,
            take_profit=tp,
            risk_amount=sizing.actual_risk_amount,
        )

    pending: Signal | None = None
    for bar, signal in zip(candles, signals, strict=True):
        # 1. Execute prior bar's signal on this bar's open.
        if pending is not None:
            if position is not None:
                if pending == "FLAT":
                    exit_px = (
                        bar.open - slippage
                        if position.direction == "LONG"
                        else bar.open + spread + slippage
                    )
                    equity += _close_position(position, exit_px, bar.timestamp, "signal_exit")
                    position = None
                elif pending != position.direction and config.allow_reversal:
                    exit_px = (
                        bar.open - slippage
                        if position.direction == "LONG"
                        else bar.open + spread + slippage
                    )
                    equity += _close_position(position, exit_px, bar.timestamp, "signal_reversal")
                    position = None

            if position is None and pending in ("LONG", "SHORT"):
                position = _open_position(pending, bar, equity)

        # 2. Check intra-bar stop-loss and take-profit (conservative: SL checked first).
        if position is not None:
            if position.direction == "LONG":
                if bar.low <= position.stop_loss:
                    fill = min(bar.open, position.stop_loss) - slippage
                    equity += _close_position(position, fill, bar.timestamp, "stop_loss")
                    position = None
                elif bar.high >= position.take_profit:
                    fill = max(bar.open, position.take_profit)
                    equity += _close_position(position, fill, bar.timestamp, "take_profit")
                    position = None
            else:
                if bar.high + spread >= position.stop_loss:
                    fill = max(bar.open + spread, position.stop_loss) + slippage
                    equity += _close_position(position, fill, bar.timestamp, "stop_loss")
                    position = None
                elif bar.low + spread <= position.take_profit:
                    fill = min(bar.open + spread, position.take_profit)
                    equity += _close_position(position, fill, bar.timestamp, "take_profit")
                    position = None

        # 3. Queue current bar's close signal for next bar's open.
        pending = signal

    # 4. Mark-to-market close any position still open at the end of the dataset.
    if position is not None:
        last_bar = candles[-1]
        exit_px = (
            last_bar.close - slippage
            if position.direction == "LONG"
            else last_bar.close + spread + slippage
        )
        _close_position(position, exit_px, last_bar.timestamp, "end_of_data")

    journal = TradeJournal(
        trades,
        account_currency=config.account_currency,
        initial_balance=config.initial_balance,
    )
    metrics = calculate_metrics(
        journal,
        initial_balance=config.initial_balance,
        risk_free_rate=config.risk_free_rate,
    )
    return BacktestResult(
        strategy_name=strategy.name,
        config=config,
        candles_processed=len(candles),
        start_timestamp=candles[0].timestamp,
        end_timestamp=candles[-1].timestamp,
        journal=journal,
        metrics=metrics,
    )
