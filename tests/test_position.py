"""Unit tests for zola_fx.position (pip-value and position sizing)."""

from __future__ import annotations

import pytest

from zola_fx.exceptions import MissingConversionRateError, ValidationError
from zola_fx.position import calculate_pip_value, calculate_position_size


class TestPipValue:
    def test_direct_quote_usd_account(self) -> None:
        res = calculate_pip_value("EUR/USD", lots=1.0, account_currency="USD")
        assert res.pip_value_quote == pytest.approx(10.0)
        assert res.pip_value_account == pytest.approx(10.0)
        assert res.pip_value_per_standard_lot == pytest.approx(10.0)
        assert res.units == pytest.approx(100_000.0)

        mini = calculate_pip_value("GBPUSD", lots=0.1, account_currency="USD")
        assert mini.pip_value_account == pytest.approx(1.0)

    def test_indirect_quote_jpy_and_cad(self) -> None:
        jpy = calculate_pip_value("USD/JPY", lots=1.0, account_currency="USD", exchange_rate=150.0)
        assert jpy.pip_value_quote == pytest.approx(1000.0)
        assert jpy.pip_value_account == pytest.approx(1000.0 / 150.0)

        cad = calculate_pip_value("USD/CAD", lots=0.5, account_currency="USD", exchange_rate=1.35)
        assert cad.pip_value_account == pytest.approx(5.0 / 1.35)

    def test_indirect_quote_eur_account(self) -> None:
        res = calculate_pip_value("EUR/GBP", lots=1.0, account_currency="EUR", exchange_rate=0.85)
        assert res.pip_value_account == pytest.approx(10.0 / 0.85)

    def test_cross_pair_quote_to_account_rate(self) -> None:
        # EUR/GBP in USD account using GBP/USD = 1.2700
        res = calculate_pip_value(
            "EUR/GBP",
            lots=1.0,
            account_currency="USD",
            quote_to_account_rate=1.27,
        )
        assert res.pip_value_quote == pytest.approx(10.0)
        assert res.pip_value_account == pytest.approx(12.70)

    def test_cross_pair_account_to_quote_rate(self) -> None:
        # EUR/JPY in USD account using USD/JPY = 150.00
        res = calculate_pip_value(
            "EUR/JPY",
            lots=1.0,
            account_currency="USD",
            account_to_quote_rate=150.0,
        )
        assert res.pip_value_account == pytest.approx(1000.0 / 150.0)

    def test_cross_pair_via_rates_map_direct_inverse_and_bridged(self) -> None:
        r_direct = calculate_pip_value(
            "EUR/GBP", account_currency="USD", rates={"gbpusd": 1.27}
        )
        assert r_direct.pip_value_account == pytest.approx(12.70)

        r_inverse = calculate_pip_value(
            "GBP/JPY", account_currency="USD", rates={"USD/JPY": 150.0}
        )
        assert r_inverse.pip_value_account == pytest.approx(1000.0 / 150.0)

        # Bridge EUR/JPY -> EUR -> USD using EUR/JPY = 162.0 and EUR/USD = 1.08
        r_bridged = calculate_pip_value(
            "EUR/JPY",
            account_currency="USD",
            exchange_rate=162.0,
            rates={"EUR/USD": 1.08},
        )
        assert r_bridged.pip_value_account == pytest.approx(1000.0 / 162.0 * 1.08)

    def test_non_usd_jpy_account(self) -> None:
        res = calculate_pip_value("USD/JPY", lots=1.0, account_currency="JPY")
        assert res.pip_value_account == pytest.approx(1000.0)

    def test_missing_conversion_rates_raise_clear_error(self) -> None:
        with pytest.raises(MissingConversionRateError, match="USD/JPY"):
            calculate_pip_value("USD/JPY", account_currency="USD")

        with pytest.raises(MissingConversionRateError, match="GBP/USD"):
            calculate_pip_value("EUR/GBP", account_currency="USD")

    def test_conflicting_conversion_args_rejected(self) -> None:
        with pytest.raises(ValidationError, match="not both"):
            calculate_pip_value(
                "EUR/GBP",
                quote_to_account_rate=1.27,
                account_to_quote_rate=0.78,
            )


class TestPositionSize:
    def test_direct_pair_from_sl_pips(self) -> None:
        res = calculate_position_size(
            "EUR/USD",
            account_balance=10_000,
            risk_percent=1.0,
            stop_loss_pips=25,
        )
        assert res.target_risk_amount == pytest.approx(100.0)
        assert res.exact_lots == pytest.approx(0.40)
        assert res.standard_lots == pytest.approx(0.40)
        assert res.mini_lots == pytest.approx(4.0)
        assert res.micro_lots == pytest.approx(40.0)
        assert res.units == pytest.approx(40_000.0)
        assert res.actual_risk_amount == pytest.approx(100.0)
        assert res.actual_risk_percent == pytest.approx(1.0)
        assert res.warning is None

    def test_decimal_floor_rounding_avoids_ieee754_bug(self) -> None:
        # In IEEE-754 float: 0.29 / 0.01 == 28.999999999999996
        res = calculate_position_size(
            "EUR/USD",
            account_balance=10_000,
            risk_percent=0.58,
            stop_loss_pips=20,
            lot_step=0.01,
            round_mode="floor",
        )
        assert res.exact_lots == pytest.approx(0.29)
        assert res.standard_lots == pytest.approx(0.29)

    def test_rounding_modes_floor_nearest_none(self) -> None:
        # USD/JPY at 150: pip value = 6.66667, exact lots = 150 / (40 * 6.66667) = 0.5625
        floored = calculate_position_size(
            "USD/JPY",
            account_balance=10_000,
            risk_percent=1.5,
            stop_loss_pips=40,
            exchange_rate=150.0,
            round_mode="floor",
        )
        assert floored.standard_lots == pytest.approx(0.56)
        assert floored.actual_risk_percent <= 1.5

        nearest = calculate_position_size(
            "USD/JPY",
            account_balance=10_000,
            risk_percent=1.5,
            stop_loss_pips=40,
            exchange_rate=150.0,
            lot_step=0.05,
            round_mode="nearest",
        )
        assert nearest.standard_lots == pytest.approx(0.55)

        exact = calculate_position_size(
            "USD/JPY",
            account_balance=10_000,
            risk_percent=1.5,
            stop_loss_pips=40,
            exchange_rate=150.0,
            round_mode="none",
        )
        assert exact.standard_lots == pytest.approx(0.5625)

    def test_below_min_lot_returns_zero_with_warning(self) -> None:
        res = calculate_position_size(
            "EUR/USD",
            account_balance=200,
            risk_percent=1.0,
            stop_loss_pips=50,
            min_lot=0.01,
        )
        assert res.exact_lots == pytest.approx(0.004)
        assert res.standard_lots == 0.0
        assert res.actual_risk_amount == 0.0
        assert res.warning is not None
        assert "below minimum lot size" in res.warning

    def test_price_level_sizing_long_and_short_with_tp_and_margin(self) -> None:
        long_res = calculate_position_size(
            "EUR/USD",
            account_balance=10_000,
            risk_percent=1.0,
            entry_price=1.1000,
            stop_loss_price=1.0975,
            take_profit_price=1.1075,
            leverage=30.0,
        )
        assert long_res.direction == "LONG"
        assert long_res.stop_loss_pips == pytest.approx(25.0)
        assert long_res.take_profit_pips == pytest.approx(75.0)
        assert long_res.risk_reward_ratio == pytest.approx(3.0)
        assert long_res.potential_profit == pytest.approx(300.0)
        assert long_res.notional_value_account == pytest.approx(44_000.0)
        assert long_res.required_margin == pytest.approx(44_000.0 / 30.0)

        # Indirect pair automatically reuses entry_price as exchange_rate
        short_jpy = calculate_position_size(
            "USD/JPY",
            account_balance=10_000,
            risk_percent=1.0,
            entry_price=150.00,
            stop_loss_price=150.50,
            take_profit_price=149.00,
            leverage=50.0,
        )
        assert short_jpy.direction == "SHORT"
        assert short_jpy.stop_loss_pips == pytest.approx(50.0)
        assert short_jpy.standard_lots == pytest.approx(0.30)
        assert short_jpy.notional_value_account == pytest.approx(30_000.0)
        assert short_jpy.required_margin == pytest.approx(600.0)

    def test_cross_pair_margin_calculation(self) -> None:
        res = calculate_position_size(
            "EUR/GBP",
            account_balance=25_000,
            risk_percent=1.0,
            stop_loss_pips=20,
            exchange_rate=0.85,
            quote_to_account_rate=1.27,
            leverage=30.0,
        )
        # pip_val = 12.70, risk = 250, exact = 250 / (20 * 12.70) = 0.98425 -> 0.98 lots
        assert res.standard_lots == pytest.approx(0.98)
        expected_notional = 98_000 * 0.85 * 1.27
        assert res.notional_value_account == pytest.approx(expected_notional)
        assert res.required_margin == pytest.approx(expected_notional / 30.0)

    def test_margin_exceeds_balance_warning(self) -> None:
        res = calculate_position_size(
            "EUR/USD",
            account_balance=1_000,
            risk_percent=5.0,
            stop_loss_pips=5,
            exchange_rate=1.10,
            leverage=5.0,
        )
        assert res.warning is not None
        assert "exceeds account balance" in res.warning

    def test_validation_errors(self) -> None:
        with pytest.raises(ValidationError):
            calculate_position_size(
                "EUR/USD", account_balance=-100, risk_percent=1, stop_loss_pips=20
            )
        with pytest.raises(ValidationError):
            calculate_position_size(
                "EUR/USD", account_balance=1000, risk_percent=120, stop_loss_pips=20
            )
        with pytest.raises(ValidationError):
            calculate_position_size("EUR/USD", account_balance=1000, risk_percent=1)
        with pytest.raises(ValidationError):
            calculate_position_size(
                "EUR/USD",
                account_balance=1000,
                risk_percent=1,
                stop_loss_pips=20,
                entry_price=1.10,
                stop_loss_price=1.09,
            )
        with pytest.raises(ValidationError):
            calculate_position_size(
                "EUR/USD",
                account_balance=1000,
                risk_percent=1,
                entry_price=1.10,
                stop_loss_price=1.10,
            )
        with pytest.raises(ValidationError, match="must be above entry_price"):
            calculate_position_size(
                "EUR/USD",
                account_balance=1000,
                risk_percent=1,
                entry_price=1.1000,
                stop_loss_price=1.0950,
                take_profit_price=1.0980,
            )
        with pytest.raises(ValidationError, match="must be below entry_price"):
            calculate_position_size(
                "EUR/USD",
                account_balance=1000,
                risk_percent=1,
                entry_price=1.1000,
                stop_loss_price=1.1050,
                take_profit_price=1.1020,
            )
        with pytest.raises(ValidationError):
            calculate_position_size(
                "EUR/USD",
                account_balance=True,  # type: ignore[arg-type]
                risk_percent=1,
                stop_loss_pips=20,
            )
