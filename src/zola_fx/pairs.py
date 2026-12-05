"""FX currency pair catalog, parsing, and pip calculations."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal

from zola_fx.exceptions import InvalidPairError, ValidationError

PairCategory = Literal["major", "minor", "exotic"]

STANDARD_LOT_UNITS: int = 100_000
MINI_LOT_UNITS: int = 10_000
MICRO_LOT_UNITS: int = 1_000
NANO_LOT_UNITS: int = 100

DEFAULT_PIP_SIZE: float = 0.0001
JPY_PIP_SIZE: float = 0.01

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_PAIR_RE = re.compile(r"^\s*([A-Za-z]{3})\s*[/\-_\s]?\s*([A-Za-z]{3})\s*$")

# Classic 7 G8 major pairs (all include USD).
MAJOR_PAIRS: tuple[str, ...] = (
    "EUR/USD",
    "GBP/USD",
    "USD/JPY",
    "USD/CHF",
    "USD/CAD",
    "AUD/USD",
    "NZD/USD",
)

# Classic 21 G8 minor / cross pairs (no USD).
MINOR_PAIRS: tuple[str, ...] = (
    "EUR/GBP",
    "EUR/JPY",
    "EUR/CHF",
    "EUR/CAD",
    "EUR/AUD",
    "EUR/NZD",
    "GBP/JPY",
    "GBP/CHF",
    "GBP/CAD",
    "GBP/AUD",
    "GBP/NZD",
    "AUD/JPY",
    "AUD/CHF",
    "AUD/CAD",
    "AUD/NZD",
    "NZD/JPY",
    "NZD/CHF",
    "NZD/CAD",
    "CAD/JPY",
    "CAD/CHF",
    "CHF/JPY",
)

# Currencies whose quoted FX pairs conventionally define 1 pip as 0.01.
TWO_DECIMAL_QUOTE_CURRENCIES: frozenset[str] = frozenset({"JPY"})


@dataclass(frozen=True, slots=True)
class PairSpec:
    """Specification describing a tradable FX currency pair."""

    base: str
    quote: str
    pip_size: float = DEFAULT_PIP_SIZE
    contract_size: int = STANDARD_LOT_UNITS
    category: PairCategory = "exotic"

    @property
    def symbol(self) -> str:
        """Canonical slash-separated symbol, e.g. ``'EUR/USD'``."""
        return f"{self.base}/{self.quote}"

    @property
    def compact(self) -> str:
        """Six-character broker symbol without delimiter, e.g. ``'EURUSD'``."""
        return f"{self.base}{self.quote}"

    @property
    def pip_decimals(self) -> int:
        """Number of decimal places for one full pip (4 for EUR/USD, 2 for USD/JPY)."""
        if self.pip_size <= 0:
            return 0
        return max(0, round(-math.log10(self.pip_size)))

    @property
    def price_decimals(self) -> int:
        """Typical fractional-pip quoting precision (5 for EUR/USD, 3 for USD/JPY)."""
        return self.pip_decimals + 1

    def to_dict(self) -> dict[str, str | int | float]:
        """Serialize pair specification to a plain dictionary."""
        return {
            "symbol": self.symbol,
            "compact": self.compact,
            "base": self.base,
            "quote": self.quote,
            "pip_size": self.pip_size,
            "pip_decimals": self.pip_decimals,
            "contract_size": self.contract_size,
            "category": self.category,
        }


def _default_pip_size(quote: str) -> float:
    return JPY_PIP_SIZE if quote in TWO_DECIMAL_QUOTE_CURRENCIES else DEFAULT_PIP_SIZE


def _build_catalog() -> dict[str, PairSpec]:
    catalog: dict[str, PairSpec] = {}
    for symbol in MAJOR_PAIRS:
        base, quote = symbol.split("/")
        catalog[symbol] = PairSpec(
            base=base,
            quote=quote,
            pip_size=_default_pip_size(quote),
            contract_size=STANDARD_LOT_UNITS,
            category="major",
        )
    for symbol in MINOR_PAIRS:
        base, quote = symbol.split("/")
        catalog[symbol] = PairSpec(
            base=base,
            quote=quote,
            pip_size=_default_pip_size(quote),
            contract_size=STANDARD_LOT_UNITS,
            category="minor",
        )
    return catalog


PAIR_CATALOG: dict[str, PairSpec] = _build_catalog()


def normalize_currency(code: str) -> str:
    """Validate and normalize a 3-letter ISO-style currency code."""
    if not isinstance(code, str):
        raise ValidationError(f"Currency code must be a string, got {type(code).__name__}.")
    cleaned = code.strip().upper()
    if not _CURRENCY_RE.match(cleaned):
        raise ValidationError(
            f"Invalid currency code {code!r}. Expected a 3-letter alphabetic code such as 'USD'."
        )
    return cleaned


def parse_pair(pair: str) -> tuple[str, str]:
    """Parse an FX currency pair string into ``(base, quote)`` uppercase codes.

    Accepts formats such as ``'EUR/USD'``, ``'EURUSD'``, ``'eur-usd'``,
    ``'eur_usd'``, or ``'EUR USD'``.
    """
    if not isinstance(pair, str):
        raise InvalidPairError(f"Currency pair must be a string, got {type(pair).__name__}.")
    match = _PAIR_RE.match(pair)
    if not match:
        raise InvalidPairError(
            f"Invalid currency pair {pair!r}. "
            "Expected 6 alphabetic characters such as 'EUR/USD' or 'EURUSD'."
        )
    base, quote = match.group(1).upper(), match.group(2).upper()
    if base == quote:
        raise InvalidPairError(
            f"Invalid currency pair {pair!r}: base and quote currencies cannot be identical."
        )
    return base, quote


def normalize_pair(pair: str) -> str:
    """Return the canonical ``'BASE/QUOTE'`` representation of a currency pair."""
    base, quote = parse_pair(pair)
    return f"{base}/{quote}"


def get_pair_spec(
    pair: str | PairSpec,
    *,
    pip_size: float | None = None,
    contract_size: int | None = None,
) -> PairSpec:
    """Look up a ``PairSpec`` from the catalog or synthesize one for custom/exotic pairs.

    Optional ``pip_size`` and ``contract_size`` overrides allow modeling exotic
    instruments or custom broker contract specifications.
    """
    if isinstance(pair, PairSpec):
        spec = pair
    else:
        base, quote = parse_pair(pair)
        symbol = f"{base}/{quote}"
        spec = PAIR_CATALOG.get(
            symbol,
            PairSpec(
                base=base,
                quote=quote,
                pip_size=_default_pip_size(quote),
                contract_size=STANDARD_LOT_UNITS,
                category="exotic",
            ),
        )

    if pip_size is not None and (not math.isfinite(pip_size) or pip_size <= 0):
        raise ValidationError(f"pip_size must be a finite positive number, got {pip_size!r}.")
    if contract_size is not None and contract_size <= 0:
        raise ValidationError(
            f"contract_size must be a positive integer, got {contract_size!r}."
        )

    if pip_size is None and contract_size is None:
        return spec

    return PairSpec(
        base=spec.base,
        quote=spec.quote,
        pip_size=spec.pip_size if pip_size is None else float(pip_size),
        contract_size=spec.contract_size if contract_size is None else int(contract_size),
        category=spec.category,
    )


def list_pairs(category: PairCategory | None = None) -> list[PairSpec]:
    """Return built-in catalog pairs, optionally filtered by ``'major'`` or ``'minor'``."""
    specs = list(PAIR_CATALOG.values())
    if category is None:
        return specs
    if category not in ("major", "minor", "exotic"):
        raise ValidationError(
            f"Unknown pair category {category!r}. Expected 'major', 'minor', or 'exotic'."
        )
    return [spec for spec in specs if spec.category == category]


def pips_between(
    entry_price: float,
    exit_price: float,
    pair: str | PairSpec,
    *,
    pip_size: float | None = None,
    signed: bool = False,
) -> float:
    """Compute distance in pips between two price levels for a given pair.

    When ``signed=False`` (default), returns the non-negative distance.
    When ``signed=True``, returns ``(exit_price - entry_price) / pip_size``.
    """
    if not math.isfinite(entry_price) or entry_price <= 0:
        raise ValidationError(f"entry_price must be a finite positive number, got {entry_price!r}.")
    if not math.isfinite(exit_price) or exit_price <= 0:
        raise ValidationError(f"exit_price must be a finite positive number, got {exit_price!r}.")
    spec = get_pair_spec(pair, pip_size=pip_size)
    delta = (exit_price - entry_price) / spec.pip_size
    return round(delta, 10) if signed else round(abs(delta), 10)
