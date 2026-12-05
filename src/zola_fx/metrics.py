"""Performance analytics engine for FX trade journals and backtests."""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta, timezone
from typing import Any, Literal

from zola_fx.exceptions import ValidationError
from zola_fx.journal import Trade, TradeJournal

SharpeMode = Literal["auto", "daily", "trade"]
SharpeModeUsed = Literal["daily", "trade"]


def _json_num(value: float, digits: int = 4) -> float | None:
    """Convert non-finite floats to ``None`` for RFC 8259 compliant JSON output."""
    if not math.isfinite(value):
        return None
    return round(value, digits)


def _compute_streaks(trades: Sequence[Trade]) -> tuple[int, int]:
    max_wins = 0
    max_losses = 0
    cur_wins = 0
    cur_losses = 0
    for trade in trades:
        if trade.pnl > 0:
            cur_wins += 1
            cur_losses = 0
            if cur_wins > max_wins:
                max_wins = cur_wins
        elif trade.pnl < 0:
            cur_losses += 1
            cur_wins = 0
            if cur_losses > max_losses:
                max_losses = cur_losses
        else:
            cur_wins = 0
            cur_losses = 0
    return max_wins, max_losses


def _per_trade_returns(trades: Sequence[Trade], initial_balance: float) -> list[float]:
    equity = initial_balance
    returns: list[float] = []
    for trade in trades:
        if equity > 0:
            returns.append(trade.pnl / equity)
        equity += trade.pnl
    return returns


def _daily_returns(trades: Sequence[Trade], initial_balance: float) -> list[float]:
    """Aggregate realized PnL by UTC calendar date across FX trading days (Mon–Fri).

    Any weekend date that contains a trade is also included. Idle weekdays
    receive a ``0.0`` return so annualized volatility reflects calendar time.
    """
    daily_pnl: dict[date, float] = defaultdict(float)
    for trade in trades:
        ts = trade.closed_at or trade.opened_at
        if ts is None:
            continue
        ts_utc = (
            ts.replace(tzinfo=timezone.utc)
            if ts.tzinfo is None
            else ts.astimezone(timezone.utc)
        )
        daily_pnl[ts_utc.date()] += trade.pnl

    if len(daily_pnl) < 2:
        return []

    first_day = min(daily_pnl)
    last_day = max(daily_pnl)
    equity = initial_balance
    returns: list[float] = []

    cursor = first_day
    while cursor <= last_day:
        if cursor.weekday() < 5 or cursor in daily_pnl:
            pnl = daily_pnl.get(cursor, 0.0)
            if equity > 0:
                returns.append(pnl / equity)
            equity += pnl
        cursor += timedelta(days=1)

    return returns


def _ratio_stats(
    returns: Sequence[float],
    risk_free_rate: float,
    periods_per_year: float,
) -> tuple[float, float]:
    """Return annualized ``(sharpe_ratio, sortino_ratio)`` for a return series."""
    if len(returns) < 2:
        return 0.0, 0.0

    rf_period = risk_free_rate / periods_per_year
    excess = [r - rf_period for r in returns]
    mean_excess = statistics.fmean(excess)

    std_dev = statistics.stdev(excess)
    scale = math.sqrt(periods_per_year)
    if std_dev == 0.0 or math.isclose(std_dev, 0.0, abs_tol=1e-15):
        sharpe = 0.0
    else:
        sharpe = (mean_excess / std_dev) * scale

    downside_sq = [min(0.0, e) ** 2 for e in excess]
    downside_dev = math.sqrt(sum(downside_sq) / len(excess))
    if downside_dev == 0.0 or math.isclose(downside_dev, 0.0, abs_tol=1e-15):
        sortino = math.inf if mean_excess > 0 else 0.0
    else:
        sortino = (mean_excess / downside_dev) * scale

    return sharpe, sortino


@dataclass(frozen=True, slots=True)
class GroupSummary:
    """Condensed performance summary for a single pair or strategy bucket."""

    label: str
    trades: int
    wins: int
    losses: int
    breakevens: int
    win_rate: float
    net_profit: float
    gross_profit: float
    gross_loss: float
    profit_factor: float
    total_pips: float
    expectancy: float
    average_r: float | None

    def to_dict(self, *, json_safe: bool = True) -> dict[str, Any]:
        """Serialize group breakdown into a dictionary."""
        pf = _json_num(self.profit_factor, 4) if json_safe else self.profit_factor
        return {
            "label": self.label,
            "trades": self.trades,
            "wins": self.wins,
            "losses": self.losses,
            "breakevens": self.breakevens,
            "win_rate": round(self.win_rate, 2),
            "net_profit": round(self.net_profit, 2),
            "gross_profit": round(self.gross_profit, 2),
            "gross_loss": round(self.gross_loss, 2),
            "profit_factor": pf,
            "total_pips": round(self.total_pips, 2),
            "expectancy": round(self.expectancy, 2),
            "average_r": round(self.average_r, 4) if self.average_r is not None else None,
        }


@dataclass(frozen=True, slots=True)
class PerformanceMetrics:
    """Comprehensive risk-adjusted trading performance summary.

    Conventions
    -----------
    - ``win_rate``, ``loss_rate``, ``total_return_pct``, and ``max_drawdown_pct``
      are percentages on a ``0..100`` scale (e.g. ``62.5`` means ``62.5%``).
    - ``gross_loss``, ``average_loss``, and ``max_drawdown`` are non-negative
      magnitudes; ``largest_loss`` retains its negative sign when losses exist.
    - ``profit_factor``, ``payoff_ratio``, ``recovery_factor``, and
      ``sortino_ratio`` may be ``math.inf`` when there are profits with zero
      downside. ``to_dict(json_safe=True)`` serializes non-finite values as
      ``None`` (JSON ``null``).
    """

    account_currency: str
    initial_balance: float
    final_balance: float
    net_profit: float
    total_return_pct: float
    total_trades: int
    winning_trades: int
    losing_trades: int
    breakeven_trades: int
    win_rate: float
    loss_rate: float
    gross_profit: float
    gross_loss: float
    total_commission: float
    total_swap: float
    profit_factor: float
    average_win: float
    average_loss: float
    largest_win: float
    largest_loss: float
    payoff_ratio: float
    expectancy: float
    expectancy_r: float | None
    max_drawdown: float
    max_drawdown_pct: float
    max_drawdown_duration_trades: int
    recovery_factor: float
    sharpe_ratio: float
    sharpe_ratio_per_trade: float
    sharpe_mode_used: SharpeModeUsed
    sortino_ratio: float
    risk_free_rate: float
    periods_per_year: float
    total_pips: float
    average_pips: float
    max_consecutive_wins: int
    max_consecutive_losses: int
    average_trade_duration_hours: float | None

    def to_dict(self, *, json_safe: bool = True) -> dict[str, Any]:
        """Serialize metrics into a plain dictionary."""
        num = _json_num if json_safe else (lambda v, d=4: round(v, d) if math.isfinite(v) else v)
        return {
            "account_currency": self.account_currency,
            "initial_balance": round(self.initial_balance, 2),
            "final_balance": round(self.final_balance, 2),
            "net_profit": round(self.net_profit, 2),
            "total_return_pct": round(self.total_return_pct, 2),
            "total_trades": self.total_trades,
            "winning_trades": self.winning_trades,
            "losing_trades": self.losing_trades,
            "breakeven_trades": self.breakeven_trades,
            "win_rate": round(self.win_rate, 2),
            "loss_rate": round(self.loss_rate, 2),
            "gross_profit": round(self.gross_profit, 2),
            "gross_loss": round(self.gross_loss, 2),
            "total_commission": round(self.total_commission, 2),
            "total_swap": round(self.total_swap, 2),
            "profit_factor": num(self.profit_factor, 4),
            "average_win": round(self.average_win, 2),
            "average_loss": round(self.average_loss, 2),
            "largest_win": round(self.largest_win, 2),
            "largest_loss": round(self.largest_loss, 2),
            "payoff_ratio": num(self.payoff_ratio, 4),
            "expectancy": round(self.expectancy, 2),
            "expectancy_r": (
                round(self.expectancy_r, 4) if self.expectancy_r is not None else None
            ),
            "max_drawdown": round(self.max_drawdown, 2),
            "max_drawdown_pct": round(self.max_drawdown_pct, 2),
            "max_drawdown_duration_trades": self.max_drawdown_duration_trades,
            "recovery_factor": num(self.recovery_factor, 4),
            "sharpe_ratio": num(self.sharpe_ratio, 4),
            "sharpe_ratio_per_trade": num(self.sharpe_ratio_per_trade, 4),
            "sharpe_mode_used": self.sharpe_mode_used,
            "sortino_ratio": num(self.sortino_ratio, 4),
            "risk_free_rate": self.risk_free_rate,
            "periods_per_year": self.periods_per_year,
            "total_pips": round(self.total_pips, 2),
            "average_pips": round(self.average_pips, 2),
            "max_consecutive_wins": self.max_consecutive_wins,
            "max_consecutive_losses": self.max_consecutive_losses,
            "average_trade_duration_hours": (
                round(self.average_trade_duration_hours, 2)
                if self.average_trade_duration_hours is not None
                else None
            ),
        }


def calculate_metrics(
    journal: TradeJournal,
    *,
    initial_balance: float | None = None,
    risk_free_rate: float = 0.0,
    sharpe_mode: SharpeMode = "auto",
    periods_per_year: float = 252.0,
) -> PerformanceMetrics:
    """Calculate trading performance metrics for a ``TradeJournal``.

    Parameters
    ----------
    journal:
        Closed trades to evaluate.
    initial_balance:
        Starting account balance in ``journal.account_currency``. Defaults to
        ``journal.initial_balance`` if set, otherwise ``10_000.0``.
    risk_free_rate:
        Annualized risk-free return as a decimal (e.g. ``0.04`` for 4% p.a.).
    sharpe_mode:
        ``'daily'`` aggregates PnL across Mon–Fri UTC dates before computing
        annualized Sharpe/Sortino; ``'trade'`` computes directly from per-trade
        returns; ``'auto'`` (default) uses ``'daily'`` when timestamps span at
        least two distinct calendar dates and falls back to ``'trade'`` otherwise.
    periods_per_year:
        Annualization factor (default ``252.0`` trading days per year).
    """
    start_bal = (
        initial_balance
        if initial_balance is not None
        else (journal.initial_balance if journal.initial_balance is not None else 10_000.0)
    )
    if not math.isfinite(start_bal) or start_bal <= 0:
        raise ValidationError(
            f"initial_balance must be a finite positive number, got {start_bal!r}."
        )
    if not math.isfinite(risk_free_rate):
        raise ValidationError(f"risk_free_rate must be finite, got {risk_free_rate!r}.")
    if not math.isfinite(periods_per_year) or periods_per_year <= 0:
        raise ValidationError(
            f"periods_per_year must be a finite positive number, got {periods_per_year!r}."
        )
    if sharpe_mode not in ("auto", "daily", "trade"):
        raise ValidationError(
            f"Invalid sharpe_mode {sharpe_mode!r}. Expected 'auto', 'daily', or 'trade'."
        )

    ordered = journal.sorted_trades()
    total = len(ordered)

    if total == 0:
        resolved_mode: SharpeModeUsed = "daily" if sharpe_mode == "daily" else "trade"
        return PerformanceMetrics(
            account_currency=journal.account_currency,
            initial_balance=float(start_bal),
            final_balance=float(start_bal),
            net_profit=0.0,
            total_return_pct=0.0,
            total_trades=0,
            winning_trades=0,
            losing_trades=0,
            breakeven_trades=0,
            win_rate=0.0,
            loss_rate=0.0,
            gross_profit=0.0,
            gross_loss=0.0,
            total_commission=0.0,
            total_swap=0.0,
            profit_factor=0.0,
            average_win=0.0,
            average_loss=0.0,
            largest_win=0.0,
            largest_loss=0.0,
            payoff_ratio=0.0,
            expectancy=0.0,
            expectancy_r=None,
            max_drawdown=0.0,
            max_drawdown_pct=0.0,
            max_drawdown_duration_trades=0,
            recovery_factor=0.0,
            sharpe_ratio=0.0,
            sharpe_ratio_per_trade=0.0,
            sharpe_mode_used=resolved_mode,
            sortino_ratio=0.0,
            risk_free_rate=float(risk_free_rate),
            periods_per_year=float(periods_per_year),
            total_pips=0.0,
            average_pips=0.0,
            max_consecutive_wins=0,
            max_consecutive_losses=0,
            average_trade_duration_hours=None,
        )

    wins = [t.pnl for t in ordered if t.pnl > 0]
    losses = [t.pnl for t in ordered if t.pnl < 0]
    breakevens = total - len(wins) - len(losses)

    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    net_profit = gross_profit - gross_loss
    final_balance = float(start_bal) + net_profit
    total_return_pct = (net_profit / start_bal) * 100.0

    total_commission = sum(t.commission for t in ordered)
    total_swap = sum(t.swap for t in ordered)

    p_win = len(wins) / total
    p_loss = len(losses) / total
    win_rate = p_win * 100.0
    loss_rate = p_loss * 100.0

    avg_win = gross_profit / len(wins) if wins else 0.0
    avg_loss = gross_loss / len(losses) if losses else 0.0
    largest_win = max(wins) if wins else 0.0
    largest_loss = min(losses) if losses else 0.0

    if gross_loss > 0:
        profit_factor = gross_profit / gross_loss
    elif gross_profit > 0:
        profit_factor = math.inf
    else:
        profit_factor = 0.0

    if avg_loss > 0:
        payoff_ratio = avg_win / avg_loss
    elif avg_win > 0:
        payoff_ratio = math.inf
    else:
        payoff_ratio = 0.0

    expectancy = (p_win * avg_win) - (p_loss * avg_loss)
    r_values = [r for t in ordered if (r := t.r_multiple) is not None]
    expectancy_r = statistics.fmean(r_values) if r_values else None

    # Equity curve and drawdown statistics.
    curve = journal.equity_curve(initial_balance=start_bal)
    max_dd = 0.0
    max_dd_pct = 0.0
    max_dd_dur = 0
    cur_dd_dur = 0
    for point in curve[1:]:
        if point.drawdown > max_dd:
            max_dd = point.drawdown
        if point.drawdown_pct > max_dd_pct:
            max_dd_pct = point.drawdown_pct
        if point.drawdown > 0:
            cur_dd_dur += 1
            if cur_dd_dur > max_dd_dur:
                max_dd_dur = cur_dd_dur
        else:
            cur_dd_dur = 0

    if max_dd > 0:
        recovery_factor = net_profit / max_dd
    elif net_profit > 0:
        recovery_factor = math.inf
    else:
        recovery_factor = 0.0

    # Per-trade unannualized Sharpe (always computed when >= 2 returns exist).
    trade_returns = _per_trade_returns(ordered, float(start_bal))
    sharpe_per_trade, _ = _ratio_stats(trade_returns, risk_free_rate=0.0, periods_per_year=1.0)

    # Annualized Sharpe & Sortino according to selected mode.
    if sharpe_mode == "daily":
        active_returns = _daily_returns(ordered, float(start_bal))
        mode_used: SharpeModeUsed = "daily"
    elif sharpe_mode == "trade":
        active_returns = trade_returns
        mode_used = "trade"
    else:
        daily = _daily_returns(ordered, float(start_bal))
        if len(daily) >= 2:
            active_returns = daily
            mode_used = "daily"
        else:
            active_returns = trade_returns
            mode_used = "trade"

    sharpe_ann, sortino_ann = _ratio_stats(
        active_returns,
        risk_free_rate=float(risk_free_rate),
        periods_per_year=float(periods_per_year),
    )

    total_pips = sum(t.pips for t in ordered)
    average_pips = total_pips / total
    max_consec_wins, max_consec_losses = _compute_streaks(ordered)

    durations_hours = [
        d.total_seconds() / 3600.0 for t in ordered if (d := t.duration) is not None
    ]
    avg_duration_hours = statistics.fmean(durations_hours) if durations_hours else None

    return PerformanceMetrics(
        account_currency=journal.account_currency,
        initial_balance=float(start_bal),
        final_balance=final_balance,
        net_profit=net_profit,
        total_return_pct=total_return_pct,
        total_trades=total,
        winning_trades=len(wins),
        losing_trades=len(losses),
        breakeven_trades=breakevens,
        win_rate=win_rate,
        loss_rate=loss_rate,
        gross_profit=gross_profit,
        gross_loss=gross_loss,
        total_commission=total_commission,
        total_swap=total_swap,
        profit_factor=profit_factor,
        average_win=avg_win,
        average_loss=avg_loss,
        largest_win=largest_win,
        largest_loss=largest_loss,
        payoff_ratio=payoff_ratio,
        expectancy=expectancy,
        expectancy_r=expectancy_r,
        max_drawdown=max_dd,
        max_drawdown_pct=max_dd_pct,
        max_drawdown_duration_trades=max_dd_dur,
        recovery_factor=recovery_factor,
        sharpe_ratio=sharpe_ann,
        sharpe_ratio_per_trade=sharpe_per_trade,
        sharpe_mode_used=mode_used,
        sortino_ratio=sortino_ann,
        risk_free_rate=float(risk_free_rate),
        periods_per_year=float(periods_per_year),
        total_pips=total_pips,
        average_pips=average_pips,
        max_consecutive_wins=max_consec_wins,
        max_consecutive_losses=max_consec_losses,
        average_trade_duration_hours=avg_duration_hours,
    )


def _summarize_group(label: str, trades: Sequence[Trade]) -> GroupSummary:
    wins = [t.pnl for t in trades if t.pnl > 0]
    losses = [t.pnl for t in trades if t.pnl < 0]
    total = len(trades)
    breakevens = total - len(wins) - len(losses)
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    net_profit = gross_profit - gross_loss

    if gross_loss > 0:
        pf = gross_profit / gross_loss
    elif gross_profit > 0:
        pf = math.inf
    else:
        pf = 0.0

    r_values = [r for t in trades if (r := t.r_multiple) is not None]
    return GroupSummary(
        label=label,
        trades=total,
        wins=len(wins),
        losses=len(losses),
        breakevens=breakevens,
        win_rate=(len(wins) / total) * 100.0 if total else 0.0,
        net_profit=net_profit,
        gross_profit=gross_profit,
        gross_loss=gross_loss,
        profit_factor=pf,
        total_pips=sum(t.pips for t in trades),
        expectancy=net_profit / total if total else 0.0,
        average_r=statistics.fmean(r_values) if r_values else None,
    )


def breakdown_by_pair(journal: TradeJournal) -> dict[str, GroupSummary]:
    """Return performance summaries grouped by currency pair, sorted by net profit."""
    buckets: dict[str, list[Trade]] = defaultdict(list)
    for trade in journal.trades:
        buckets[trade.pair].append(trade)
    summaries = [_summarize_group(pair, group) for pair, group in buckets.items()]
    summaries.sort(key=lambda item: (-item.net_profit, item.label))
    return {item.label: item for item in summaries}


def breakdown_by_strategy(journal: TradeJournal) -> dict[str, GroupSummary]:
    """Return performance summaries grouped by strategy label, sorted by net profit."""
    buckets: dict[str, list[Trade]] = defaultdict(list)
    for trade in journal.trades:
        key = trade.strategy if trade.strategy else "(unlabeled)"
        buckets[key].append(trade)
    summaries = [_summarize_group(label, group) for label, group in buckets.items()]
    summaries.sort(key=lambda item: (-item.net_profit, item.label))
    return {item.label: item for item in summaries}
