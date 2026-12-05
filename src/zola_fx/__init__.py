"""Zola Trading FX — risk management, position sizing, journal & backtesting toolkit."""

from __future__ import annotations

from zola_fx.backtest import (
    BacktestConfig,
    BacktestResult,
    Candle,
    DonchianBreakoutStrategy,
    SMACrossoverStrategy,
    Strategy,
    load_candles_csv,
    run_backtest,
)
from zola_fx.exceptions import (
    BacktestError,
    InvalidPairError,
    JournalLoadError,
    MissingConversionRateError,
    ValidationError,
    ZolaFXError,
)
from zola_fx.journal import (
    EquityPoint,
    Trade,
    TradeJournal,
    normalize_direction,
    parse_timestamp,
)
from zola_fx.metrics import (
    GroupSummary,
    PerformanceMetrics,
    breakdown_by_pair,
    breakdown_by_strategy,
    calculate_metrics,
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
from zola_fx.reporting import (
    format_backtest_report,
    format_pairs_table,
    format_performance_report,
    format_pip_value,
    format_position_size,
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
    "Trade",
    "EquityPoint",
    "TradeJournal",
    "normalize_direction",
    "parse_timestamp",
    "GroupSummary",
    "PerformanceMetrics",
    "calculate_metrics",
    "breakdown_by_pair",
    "breakdown_by_strategy",
    "Candle",
    "Strategy",
    "SMACrossoverStrategy",
    "DonchianBreakoutStrategy",
    "BacktestConfig",
    "BacktestResult",
    "load_candles_csv",
    "run_backtest",
    "format_pairs_table",
    "format_pip_value",
    "format_position_size",
    "format_performance_report",
    "format_backtest_report",
]
