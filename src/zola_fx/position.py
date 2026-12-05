"""Pip-value and risk-based position size calculators for FX trading."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Literal

from zola_fx.exceptions import MissingConversionRateError, ValidationError
from zola_fx.pairs import (
    PairSpec,
    get_pair_spec,
    normalize_currency,
    parse_pair,
    pips_between,
)

RoundMode = Literal["floor", "nearest", "none"]
Direction = Literal["LONG", "SHORT"]


def _require_positive(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{name} must be a number, got {type(value).__name__}.")
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise ValidationError(f"{name} must be a finite positive number, got {value!r}.")
    return result


def _require_non_negative(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"{name} must be a number, got {type(value).__name__}.")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValidationError(f"{name} must be a finite non-negative number, got {value!r}.")
    return result


def _normalize_rates(rates: Mapping[str, float] | None) -> dict[str, float]:
    normalized: dict[str, float] = {}
    if not rates:
        return normalized
    for raw_pair, raw_rate in rates.items():
        base, quote = parse_pair(raw_pair)
        rate = _require_positive(raw_rate, f"rates[{raw_pair!r}]")
        normalized[f"{base}/{quote}"] = rate
    return normalized


def _lookup_rate(rates: Mapping[str, float], base: str, quote: str) -> float | None:
    """Return ``base/quote`` exchange rate from ``rates`` using direct or inverse lookup."""
    direct = rates.get(f"{base}/{quote}")
    if direct is not None:
        return direct
    inverse = rates.get(f"{quote}/{base}")
    if inverse is not None:
        return 1.0 / inverse
    return None


def _resolve_conversion(
    spec: PairSpec,
    account_currency: str,
    *,
    exchange_rate: float | None = None,
    quote_to_account_rate: float | None = None,
    account_to_quote_rate: float | None = None,
    rates: Mapping[str, float] | None = None,
) -> tuple[float, str, float | None]:
    """Resolve multiplier converting 1 unit of ``spec.quote`` into ``account_currency``.

    Returns ``(quote_to_account_factor, conversion_source, resolved_pair_rate)``.
    """
    if quote_to_account_rate is not None and account_to_quote_rate is not None:
        raise ValidationError(
            "Specify either quote_to_account_rate or account_to_quote_rate, not both."
        )

    rate_map = _normalize_rates(rates)
    pair_rate = (
        _require_positive(exchange_rate, "exchange_rate")
        if exchange_rate is not None
        else _lookup_rate(rate_map, spec.base, spec.quote)
    )

    if quote_to_account_rate is not None:
        _require_positive(quote_to_account_rate, "quote_to_account_rate")
    if account_to_quote_rate is not None:
        _require_positive(account_to_quote_rate, "account_to_quote_rate")

    # Case 1: Account currency matches the pair's quote currency (e.g. EUR/USD in USD account).
    if spec.quote == account_currency:
        return 1.0, "direct (quote == account)", pair_rate

    # Case 2: Account currency matches the pair's base currency (e.g. USD/JPY in USD account).
    if spec.base == account_currency:
        if pair_rate is not None:
            return 1.0 / pair_rate, f"inverse ({spec.symbol} = {pair_rate:.6g})", pair_rate
        if account_to_quote_rate is not None:
            return (
                1.0 / account_to_quote_rate,
                f"inverse ({account_currency}/{spec.quote} = {account_to_quote_rate:.6g})",
                account_to_quote_rate,
            )
        if quote_to_account_rate is not None:
            return (
                quote_to_account_rate,
                f"direct ({spec.quote}/{account_currency} = {quote_to_account_rate:.6g})",
                1.0 / quote_to_account_rate,
            )
        raise MissingConversionRateError(
            f"Exchange rate for {spec.symbol} is required when account currency "
            f"is {account_currency}."
        )

    # Case 3: Cross pair — account currency is neither base nor quote.
    if quote_to_account_rate is not None:
        return (
            quote_to_account_rate,
            f"cross ({spec.quote}/{account_currency} = {quote_to_account_rate:.6g})",
            pair_rate,
        )
    if account_to_quote_rate is not None:
        return (
            1.0 / account_to_quote_rate,
            f"cross ({account_currency}/{spec.quote} = {account_to_quote_rate:.6g})",
            pair_rate,
        )

    direct_cross = _lookup_rate(rate_map, spec.quote, account_currency)
    if direct_cross is not None:
        return (
            direct_cross,
            f"cross ({spec.quote}/{account_currency} = {direct_cross:.6g})",
            pair_rate,
        )

    # Bridge via base currency if both BASE/QUOTE and BASE/ACCOUNT (or inverse) are available.
    if pair_rate is not None:
        base_to_account = _lookup_rate(rate_map, spec.base, account_currency)
        if base_to_account is not None:
            factor = base_to_account / pair_rate
            return (
                factor,
                f"bridged via {spec.base} ({spec.base}/{account_currency} / {spec.symbol})",
                pair_rate,
            )

    raise MissingConversionRateError(
        f"Cannot convert pip value from {spec.quote} to {account_currency} for {spec.symbol}. "
        f"Provide {spec.quote}/{account_currency} (quote_to_account_rate) or "
        f"{account_currency}/{spec.quote} (account_to_quote_rate)."
    )


def _round_lots(exact_lots: float, lot_step: float, round_mode: RoundMode) -> float:
    """Round lot size using exact Decimal arithmetic to avoid IEEE-754 drift."""
    if round_mode == "none" or lot_step == 0:
        return exact_lots

    # Clean tiny binary float noise such as 0.28999999999999998 -> 0.29
    dec_exact = Decimal(f"{exact_lots:.12f}")
    dec_step = Decimal(str(lot_step))
    ratio = dec_exact / dec_step

    if round_mode == "floor":
        steps = ratio.to_integral_value(rounding=ROUND_FLOOR)
    elif round_mode == "nearest":
        steps = ratio.to_integral_value(rounding=ROUND_HALF_UP)
    else:
        raise ValidationError(
            f"Invalid round_mode {round_mode!r}. Expected 'floor', 'nearest', or 'none'."
        )

    return float((steps * dec_step).normalize())


@dataclass(frozen=True, slots=True)
class PipValueResult:
    """Computed pip value for an FX pair and lot size."""

    pair: str
    account_currency: str
    quote_currency: str
    lots: float
    units: float
    pip_size: float
    pip_value_quote: float
    pip_value_account: float
    pip_value_per_standard_lot: float
    quote_to_account_rate: float
    conversion_source: str

    def to_dict(self) -> dict[str, str | float]:
        """Serialize pip value calculation into a JSON-friendly dictionary."""
        return {
            "pair": self.pair,
            "account_currency": self.account_currency,
            "quote_currency": self.quote_currency,
            "lots": self.lots,
            "units": self.units,
            "pip_size": self.pip_size,
            "pip_value_quote": round(self.pip_value_quote, 6),
            "pip_value_account": round(self.pip_value_account, 6),
            "pip_value_per_standard_lot": round(self.pip_value_per_standard_lot, 6),
            "quote_to_account_rate": round(self.quote_to_account_rate, 8),
            "conversion_source": self.conversion_source,
        }


@dataclass(frozen=True, slots=True)
class PositionSizeResult:
    """Recommended FX position size and associated risk metrics."""

    pair: str
    account_currency: str
    account_balance: float
    risk_percent: float
    target_risk_amount: float
    stop_loss_pips: float
    pip_value_per_standard_lot: float
    pip_value_position: float
    exact_lots: float
    standard_lots: float
    mini_lots: float
    micro_lots: float
    units: float
    actual_risk_amount: float
    actual_risk_percent: float
    lot_step: float
    round_mode: RoundMode
    conversion_source: str
    direction: Direction | None = None
    entry_price: float | None = None
    stop_loss_price: float | None = None
    take_profit_price: float | None = None
    take_profit_pips: float | None = None
    risk_reward_ratio: float | None = None
    potential_profit: float | None = None
    leverage: float | None = None
    notional_value_account: float | None = None
    required_margin: float | None = None
    warning: str | None = None

    def to_dict(self) -> dict[str, str | float | None]:
        """Serialize position sizing calculation into a JSON-friendly dictionary."""
        return {
            "pair": self.pair,
            "account_currency": self.account_currency,
            "account_balance": round(self.account_balance, 2),
            "risk_percent": round(self.risk_percent, 4),
            "target_risk_amount": round(self.target_risk_amount, 2),
            "stop_loss_pips": round(self.stop_loss_pips, 4),
            "pip_value_per_standard_lot": round(self.pip_value_per_standard_lot, 6),
            "pip_value_position": round(self.pip_value_position, 6),
            "exact_lots": round(self.exact_lots, 6),
            "standard_lots": round(self.standard_lots, 6),
            "mini_lots": round(self.mini_lots, 5),
            "micro_lots": round(self.micro_lots, 4),
            "units": round(self.units, 2),
            "actual_risk_amount": round(self.actual_risk_amount, 2),
            "actual_risk_percent": round(self.actual_risk_percent, 4),
            "lot_step": self.lot_step,
            "round_mode": self.round_mode,
            "conversion_source": self.conversion_source,
            "direction": self.direction,
            "entry_price": self.entry_price,
            "stop_loss_price": self.stop_loss_price,
            "take_profit_price": self.take_profit_price,
            "take_profit_pips": (
                round(self.take_profit_pips, 4) if self.take_profit_pips is not None else None
            ),
            "risk_reward_ratio": (
                round(self.risk_reward_ratio, 4) if self.risk_reward_ratio is not None else None
            ),
            "potential_profit": (
                round(self.potential_profit, 2) if self.potential_profit is not None else None
            ),
            "leverage": self.leverage,
            "notional_value_account": (
                round(self.notional_value_account, 2)
                if self.notional_value_account is not None
                else None
            ),
            "required_margin": (
                round(self.required_margin, 2) if self.required_margin is not None else None
            ),
            "warning": self.warning,
        }


def calculate_pip_value(
    pair: str | PairSpec,
    *,
    lots: float = 1.0,
    account_currency: str = "USD",
    exchange_rate: float | None = None,
    quote_to_account_rate: float | None = None,
    account_to_quote_rate: float | None = None,
    rates: Mapping[str, float] | None = None,
    pip_size: float | None = None,
    contract_size: int | None = None,
) -> PipValueResult:
    """Calculate the monetary value of one pip in both quote and account currency.

    Parameters
    ----------
    pair:
        Currency pair symbol (e.g. ``'EUR/USD'``, ``'USDJPY'``) or ``PairSpec``.
    lots:
        Position size in standard lots (``1.0`` = 100,000 units by default).
    account_currency:
        Three-letter account denomination currency (default ``'USD'``).
    exchange_rate:
        Current spot rate of ``pair`` (``BASE/QUOTE``). Required when
        ``account_currency == base`` (unless supplied via ``rates``).
    quote_to_account_rate:
        Units of ``account_currency`` per 1 unit of ``quote`` currency
        (e.g. ``GBP/USD`` when trading ``EUR/GBP`` in a ``USD`` account).
    account_to_quote_rate:
        Units of ``quote`` currency per 1 unit of ``account_currency``
        (e.g. ``USD/JPY`` when trading ``EUR/JPY`` in a ``USD`` account).
    rates:
        Optional mapping of pair symbols to spot rates for automatic conversion.
    pip_size:
        Optional override for pip increment size.
    contract_size:
        Optional override for units per standard lot.
    """
    spec = get_pair_spec(pair, pip_size=pip_size, contract_size=contract_size)
    acct = normalize_currency(account_currency)
    lots_val = _require_positive(lots, "lots")

    factor, source, _ = _resolve_conversion(
        spec,
        acct,
        exchange_rate=exchange_rate,
        quote_to_account_rate=quote_to_account_rate,
        account_to_quote_rate=account_to_quote_rate,
        rates=rates,
    )

    units = lots_val * spec.contract_size
    pip_value_quote = units * spec.pip_size
    pip_value_account = pip_value_quote * factor
    pip_value_per_lot = spec.contract_size * spec.pip_size * factor

    return PipValueResult(
        pair=spec.symbol,
        account_currency=acct,
        quote_currency=spec.quote,
        lots=lots_val,
        units=units,
        pip_size=spec.pip_size,
        pip_value_quote=pip_value_quote,
        pip_value_account=pip_value_account,
        pip_value_per_standard_lot=pip_value_per_lot,
        quote_to_account_rate=factor,
        conversion_source=source,
    )


def calculate_position_size(
    pair: str | PairSpec,
    *,
    account_balance: float,
    risk_percent: float,
    stop_loss_pips: float | None = None,
    entry_price: float | None = None,
    stop_loss_price: float | None = None,
    take_profit_pips: float | None = None,
    take_profit_price: float | None = None,
    account_currency: str = "USD",
    exchange_rate: float | None = None,
    quote_to_account_rate: float | None = None,
    account_to_quote_rate: float | None = None,
    rates: Mapping[str, float] | None = None,
    lot_step: float = 0.01,
    min_lot: float = 0.01,
    round_mode: RoundMode = "floor",
    leverage: float | None = None,
    pip_size: float | None = None,
    contract_size: int | None = None,
) -> PositionSizeResult:
    """Compute risk-adjusted FX position size in standard, mini, micro lots, and units.

    Provide either ``stop_loss_pips`` OR both ``entry_price`` and ``stop_loss_price``.
    By default, lot size is floored to the nearest micro-lot (``0.01``) so actual
    monetary risk never exceeds ``risk_percent``.
    """
    spec = get_pair_spec(pair, pip_size=pip_size, contract_size=contract_size)
    acct = normalize_currency(account_currency)
    balance = _require_positive(account_balance, "account_balance")
    risk_pct = _require_positive(risk_percent, "risk_percent")
    if risk_pct > 100.0:
        raise ValidationError(f"risk_percent cannot exceed 100%, got {risk_percent!r}.")

    step = _require_non_negative(lot_step, "lot_step")
    minimum = _require_non_negative(min_lot, "min_lot")

    if leverage is not None:
        leverage = _require_positive(leverage, "leverage")

    # Resolve stop-loss distance either from explicit pips or price levels.
    using_prices = entry_price is not None or stop_loss_price is not None
    if stop_loss_pips is not None and using_prices:
        raise ValidationError(
            "Provide either stop_loss_pips or (entry_price and stop_loss_price), not both."
        )

    direction: Direction | None = None
    if using_prices:
        if entry_price is None or stop_loss_price is None:
            raise ValidationError(
                "Both entry_price and stop_loss_price are required when sizing from prices."
            )
        entry_val = _require_positive(entry_price, "entry_price")
        sl_val = _require_positive(stop_loss_price, "stop_loss_price")
        if math.isclose(entry_val, sl_val, rel_tol=0.0, abs_tol=1e-12):
            raise ValidationError("entry_price and stop_loss_price cannot be equal.")
        sl_pips = pips_between(entry_val, sl_val, spec)
        direction = "LONG" if sl_val < entry_val else "SHORT"
        effective_exchange_rate = entry_val if exchange_rate is None else exchange_rate
    else:
        if stop_loss_pips is None:
            raise ValidationError(
                "Provide either stop_loss_pips or both entry_price and stop_loss_price."
            )
        entry_val = None
        sl_val = None
        sl_pips = _require_positive(stop_loss_pips, "stop_loss_pips")
        effective_exchange_rate = exchange_rate

    # Resolve optional take-profit distance.
    if take_profit_pips is not None and take_profit_price is not None:
        raise ValidationError("Provide either take_profit_pips or take_profit_price, not both.")

    tp_pips: float | None = None
    tp_val: float | None = None
    if take_profit_pips is not None:
        tp_pips = _require_positive(take_profit_pips, "take_profit_pips")
    elif take_profit_price is not None:
        if entry_val is None or direction is None:
            raise ValidationError(
                "take_profit_price requires entry_price and stop_loss_price to be provided."
            )
        tp_val = _require_positive(take_profit_price, "take_profit_price")
        if direction == "LONG" and tp_val <= entry_val:
            raise ValidationError(
                f"For a LONG setup (entry={entry_val}, sl={sl_val}), "
                f"take_profit_price ({tp_val}) must be above entry_price."
            )
        if direction == "SHORT" and tp_val >= entry_val:
            raise ValidationError(
                f"For a SHORT setup (entry={entry_val}, sl={sl_val}), "
                f"take_profit_price ({tp_val}) must be below entry_price."
            )
        tp_pips = pips_between(entry_val, tp_val, spec)

    factor, source, resolved_pair_rate = _resolve_conversion(
        spec,
        acct,
        exchange_rate=effective_exchange_rate,
        quote_to_account_rate=quote_to_account_rate,
        account_to_quote_rate=account_to_quote_rate,
        rates=rates,
    )

    pip_value_per_lot = spec.contract_size * spec.pip_size * factor
    target_risk = balance * (risk_pct / 100.0)
    exact_lots = target_risk / (sl_pips * pip_value_per_lot)
    rounded_lots = _round_lots(exact_lots, step, round_mode)

    warning: str | None = None
    if round_mode != "none" and rounded_lots < minimum:
        warning = (
            f"Calculated size ({exact_lots:.4f} lots) is below minimum lot size "
            f"({minimum:.2f} lots); position rounded to 0.00 lots to respect max risk."
        )
        rounded_lots = 0.0

    units = rounded_lots * spec.contract_size
    pip_value_pos = rounded_lots * pip_value_per_lot
    actual_risk = pip_value_pos * sl_pips
    actual_risk_pct = (actual_risk / balance) * 100.0

    rr_ratio: float | None = None
    potential_profit: float | None = None
    if tp_pips is not None:
        rr_ratio = tp_pips / sl_pips
        potential_profit = pip_value_pos * tp_pips

    notional_account: float | None = None
    required_margin: float | None = None
    if spec.base == acct:
        notional_account = units
    elif resolved_pair_rate is not None:
        notional_account = units * resolved_pair_rate * factor

    if leverage is not None and notional_account is not None:
        required_margin = notional_account / leverage
        if required_margin > balance and warning is None:
            warning = (
                f"Estimated margin ({required_margin:,.2f} {acct}) exceeds account balance "
                f"({balance:,.2f} {acct}) at {leverage:g}:1 leverage."
            )

    return PositionSizeResult(
        pair=spec.symbol,
        account_currency=acct,
        account_balance=balance,
        risk_percent=risk_pct,
        target_risk_amount=target_risk,
        stop_loss_pips=sl_pips,
        pip_value_per_standard_lot=pip_value_per_lot,
        pip_value_position=pip_value_pos,
        exact_lots=exact_lots,
        standard_lots=rounded_lots,
        mini_lots=rounded_lots * 10.0,
        micro_lots=rounded_lots * 100.0,
        units=units,
        actual_risk_amount=actual_risk,
        actual_risk_percent=actual_risk_pct,
        lot_step=step,
        round_mode=round_mode,
        conversion_source=source,
        direction=direction,
        entry_price=entry_val,
        stop_loss_price=sl_val,
        take_profit_price=tp_val,
        take_profit_pips=tp_pips,
        risk_reward_ratio=rr_ratio,
        potential_profit=potential_profit,
        leverage=leverage,
        notional_value_account=notional_account,
        required_margin=required_margin,
        warning=warning,
    )
