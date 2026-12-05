"""End-to-end tests for the zola-fx CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from zola_fx import __version__
from zola_fx.cli import main


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_cli_pairs_json(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["pairs", "--category", "major", "--format", "json"])
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data) == 7
    assert any(item["symbol"] == "EUR/USD" for item in data)


def test_cli_pip_value_and_error(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        [
            "pip-value",
            "--pair",
            "EUR/GBP",
            "--lots",
            "0.5",
            "--account",
            "USD",
            "--quote-to-account",
            "1.27",
            "--format",
            "json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["pip_value_account"] == pytest.approx(6.35)

    err_code = main(["pip-value", "--pair", "EUR/GBP", "--account", "USD"])
    assert err_code == 1
    assert "error:" in capsys.readouterr().err


def test_cli_position_size_json(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        [
            "position-size",
            "--pair",
            "USD/JPY",
            "--balance",
            "10000",
            "--risk",
            "1.5",
            "--entry",
            "150.00",
            "--sl",
            "149.60",
            "--tp",
            "150.80",
            "--leverage",
            "50",
            "--format",
            "json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["direction"] == "LONG"
    assert payload["standard_lots"] == pytest.approx(0.56)
    assert payload["risk_reward_ratio"] == pytest.approx(2.0)


def test_cli_report_filters_and_output_file(
    examples_dir: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out_md = tmp_path / "summary.md"
    code = main(
        [
            "report",
            str(examples_dir / "sample_trades.csv"),
            "--balance",
            "10000",
            "--by-pair",
            "--by-strategy",
            "--format",
            "markdown",
            "--output",
            str(out_md),
        ]
    )
    assert code == 0
    assert out_md.is_file()
    content = out_md.read_text(encoding="utf-8")
    assert "## Zola FX Performance Report" in content
    assert "### Breakdown by Pair" in content
    assert "### Breakdown by Strategy" in content
    assert "Report written to" in capsys.readouterr().out

    # Filter to a single pair from JSON file
    code_json = main(
        [
            "report",
            str(examples_dir / "sample_trades.json"),
            "--pair",
            "EUR/USD",
            "--format",
            "json",
        ]
    )
    assert code_json == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["metrics"]["total_trades"] == 2


def test_cli_backtest_with_trade_export(
    examples_dir: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exported_csv = tmp_path / "bt_trades.csv"
    code = main(
        [
            "backtest",
            str(examples_dir / "sample_eurusd_h4.csv"),
            "--strategy",
            "donchian",
            "--lookback",
            "20",
            "--commission",
            "7.0",
            "--export-trades",
            str(exported_csv),
            "--format",
            "json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["strategy"] == "donchian-breakout(20)"
    assert payload["metrics"]["total_trades"] > 0
    assert exported_csv.is_file()

    # Verify exported trades feed seamlessly back into `zola-fx report`
    code_rep = main(["report", str(exported_csv), "--format", "json"])
    assert code_rep == 0
    rep_payload = json.loads(capsys.readouterr().out)
    assert rep_payload["metrics"]["total_trades"] == payload["metrics"]["total_trades"]


def test_cli_missing_file_returns_nonzero(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["report", "does_not_exist.csv"])
    assert code == 1
    assert "error:" in capsys.readouterr().err
