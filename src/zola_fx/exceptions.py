"""Custom exception hierarchy for zola-fx."""

from __future__ import annotations


class ZolaFXError(Exception):
    """Base exception for all zola-fx domain errors."""


class InvalidPairError(ZolaFXError, ValueError):
    """Raised when a currency pair string cannot be parsed or is invalid."""


class ValidationError(ZolaFXError, ValueError):
    """Raised when numeric or domain input constraints are violated."""


class MissingConversionRateError(ZolaFXError, ValueError):
    """Raised when a required exchange rate to convert quote currency is missing."""


class JournalLoadError(ZolaFXError, ValueError):
    """Raised when a CSV or JSON trade log cannot be read or validated."""


class BacktestError(ZolaFXError, ValueError):
    """Raised when OHLC data or backtest configuration is invalid."""
