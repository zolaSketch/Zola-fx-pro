"""Zola Trading FX — risk management, position sizing, journal & backtesting toolkit."""

from __future__ import annotations

from zola_fx.exceptions import (
    BacktestError,
    InvalidPairError,
    JournalLoadError,
    MissingConversionRateError,
    ValidationError,
    ZolaFXError,
)
from zola_fx.pairs import (
    MAJOR_PAIRS,
    MINOR_PAIRS,
    PAIR_CATALOG,
    STANDARD_LOT_UNITS,
    PairSpec,
    get_pair_spec,
    list_pairs,
    normalize_currency,
    normalize_pair,
    parse_pair,
    pips_between,
)
from zola_fx.position import (
    PipValueResult,
    PositionSizeResult,
    calculate_pip_value,
    calculate_position_size,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "ZolaFXError",
    "InvalidPairError",
    "ValidationError",
    "MissingConversionRateError",
    "JournalLoadError",
    "BacktestError",
    "MAJOR_PAIRS",
    "MINOR_PAIRS",
    "PAIR_CATALOG",
    "STANDARD_LOT_UNITS",
    "PairSpec",
    "get_pair_spec",
    "list_pairs",
    "normalize_currency",
    "normalize_pair",
    "parse_pair",
    "pips_between",
    "PipValueResult",
    "PositionSizeResult",
    "calculate_pip_value",
    "calculate_position_size",
]
