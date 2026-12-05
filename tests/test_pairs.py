"""Unit tests for zola_fx.pairs."""

from __future__ import annotations

import pytest

from zola_fx.exceptions import InvalidPairError, ValidationError
from zola_fx.pairs import (
    MAJOR_PAIRS,
    MINOR_PAIRS,
    PAIR_CATALOG,
    STANDARD_LOT_UNITS,
    get_pair_spec,
    list_pairs,
    normalize_currency,
    normalize_pair,
    parse_pair,
    pips_between,
)


def test_catalog_contains_28_g8_pairs() -> None:
    assert len(MAJOR_PAIRS) == 7
    assert len(MINOR_PAIRS) == 21
    assert len(PAIR_CATALOG) == 28
    assert len(list_pairs()) == 28
    assert len(list_pairs("major")) == 7
    assert len(list_pairs("minor")) == 21
    assert list_pairs("exotic") == []


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("EUR/USD", ("EUR", "USD")),
        ("EURUSD", ("EUR", "USD")),
        ("eur/usd", ("EUR", "USD")),
        ("eur-usd", ("EUR", "USD")),
        ("eur_usd", ("EUR", "USD")),
        ("  gbp jpy ", ("GBP", "JPY")),
    ],
)
def test_parse_pair_accepts_common_formats(raw: str, expected: tuple[str, str]) -> None:
    assert parse_pair(raw) == expected
    assert normalize_pair(raw) == f"{expected[0]}/{expected[1]}"


@pytest.mark.parametrize(
    "bad_pair",
    ["", "EUR", "EURUSDD", "USD/USD", "eurusd1", "123/456", "EU/USD", "EUR//USD"],
)
def test_parse_pair_rejects_invalid_inputs(bad_pair: str) -> None:
    with pytest.raises(InvalidPairError):
        parse_pair(bad_pair)


def test_parse_pair_rejects_non_string() -> None:
    with pytest.raises(InvalidPairError):
        parse_pair(123456)  # type: ignore[arg-type]


def test_normalize_currency() -> None:
    assert normalize_currency(" usd ") == "USD"
    with pytest.raises(ValidationError):
        normalize_currency("US")
    with pytest.raises(ValidationError):
        normalize_currency("US1")


def test_pair_specs_and_overrides() -> None:
    eurusd = get_pair_spec("eurusd")
    assert eurusd.symbol == "EUR/USD"
    assert eurusd.compact == "EURUSD"
    assert eurusd.pip_size == 0.0001
    assert eurusd.pip_decimals == 4
    assert eurusd.price_decimals == 5
    assert eurusd.contract_size == STANDARD_LOT_UNITS
    assert eurusd.category == "major"

    usdjpy = get_pair_spec("USD/JPY")
    assert usdjpy.pip_size == 0.01
    assert usdjpy.pip_decimals == 2
    assert usdjpy.price_decimals == 3

    gbpjpy = get_pair_spec("GBP/JPY")
    assert gbpjpy.category == "minor"
    assert gbpjpy.pip_size == 0.01

    exotic = get_pair_spec("USD/MXN")
    assert exotic.category == "exotic"
    assert exotic.pip_size == 0.0001

    custom = get_pair_spec("USD/MXN", pip_size=0.001, contract_size=50_000)
    assert custom.pip_size == 0.001
    assert custom.contract_size == 50_000

    with pytest.raises(ValidationError):
        get_pair_spec("EUR/USD", pip_size=-0.0001)
    with pytest.raises(ValidationError):
        get_pair_spec("EUR/USD", contract_size=0)


def test_pips_between() -> None:
    assert pips_between(1.0850, 1.0825, "EUR/USD") == pytest.approx(25.0)
    assert pips_between(1.0850, 1.0825, "EUR/USD", signed=True) == pytest.approx(-25.0)
    assert pips_between(150.25, 150.75, "USD/JPY", signed=True) == pytest.approx(50.0)
    assert pips_between(1.08505, 1.08525, "EUR/USD") == pytest.approx(2.0)

    with pytest.raises(ValidationError):
        pips_between(0.0, 1.08, "EUR/USD")
    with pytest.raises(ValidationError):
        list_pairs("crypto")  # type: ignore[arg-type]
