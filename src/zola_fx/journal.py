"""Trade journal models and CSV/JSON persistence for FX trade logs."""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, overload

from zola_fx.exceptions import JournalLoadError, ValidationError
from zola_fx.pairs import get_pair_spec, normalize_currency, normalize_pair

Direction = Literal["LONG", "SHORT"]
Outcome = Literal["WIN", "LOSS", "BREAKEVEN"]

_DIRECTION_ALIASES: dict[str, Direction] = {
    "LONG": "LONG",
    "BUY": "LONG",
    "B": "LONG",
    "SHORT": "SHORT",
    "SELL": "SHORT",
    "S": "SHORT",
}

_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "trade_id": ("trade_id", "id", "ticket", "order_id"),
    "pair": ("pair", "symbol", "instrument", "ticker"),
    "direction": ("direction", "side", "type", "action"),
    "entry_price": ("entry_price", "entry", "open_price", "open"),
    "exit_price": ("exit_price", "exit", "close_price", "close"),
    "lots": ("lots", "lot_size", "size", "volume"),
    "pnl": ("pnl", "net_pnl", "profit", "profit_loss", "net_profit", "pl"),
    "opened_at": ("opened_at", "open_time", "entry_time", "open_date", "opened"),
    "closed_at": ("closed_at", "close_time", "exit_time", "close_date", "closed", "date"),
    "stop_loss": ("stop_loss", "sl", "stop"),
    "take_profit": ("take_profit", "tp", "target"),
    "risk_amount": ("risk_amount", "risk", "initial_risk"),
    "commission": ("commission", "comm", "fee", "fees"),
    "swap": ("swap", "rollover", "financing"),
    "strategy": ("strategy", "setup", "system"),
    "notes": ("notes", "comment", "comments", "note"),
    "tags": ("tags", "tag", "labels"),
}

_CSV_COLUMNS: tuple[str, ...] = (
    "trade_id",
    "pair",
    "direction",
    "opened_at",
    "closed_at",
    "entry_price",
    "exit_price",
    "lots",
    "stop_loss",
    "take_profit",
    "risk_amount",
    "commission",
    "swap",
    "pnl",
    "strategy",
    "tags",
    "notes",
)


def normalize_direction(value: str) -> Direction:
    """Normalize trade direction aliases (``buy``/``long``, ``sell``/``short``)."""
    if not isinstance(value, str):
        raise ValidationError(f"Trade direction must be a string, got {type(value).__name__}.")
    key = value.strip().upper()
    resolved = _DIRECTION_ALIASES.get(key)
    if resolved is None:
        raise ValidationError(
            f"Invalid trade direction {value!r}. Expected 'LONG'/'BUY' or 'SHORT'/'SELL'."
        )
    return resolved


def parse_timestamp(value: str | datetime | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a ``datetime`` (Python 3.10+ safe)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise ValidationError(f"Timestamp must be an ISO string, got {type(value).__name__}.")
    cleaned = value.strip()
    if not cleaned:
        return None
    # Python 3.10's datetime.fromisoformat does not accept a trailing 'Z'.
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValidationError(
            f"Invalid ISO-8601 timestamp {value!r}. Example: '2026-03-14T15:30:00Z'."
        ) from exc


def _to_utc_key(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_timestamp(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is not None and dt.utcoffset() == timedelta(0):
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return dt.isoformat()


def _parse_float(raw: Any, field_name: str, *, required: bool = False) -> float | None:
    if raw is None:
        if required:
            raise ValidationError(f"Missing required field {field_name!r}.")
        return None
    if isinstance(raw, bool):
        raise ValidationError(f"Field {field_name!r} must be numeric, not boolean.")
    if isinstance(raw, str):
        stripped = raw.strip().replace(",", "")
        if not stripped:
            if required:
                raise ValidationError(f"Missing required field {field_name!r}.")
            return None
        try:
            value = float(stripped)
        except ValueError as exc:
            raise ValidationError(f"Invalid float for {field_name!r}: {raw!r}.") from exc
    elif isinstance(raw, (int, float)):
        value = float(raw)
    else:
        raise ValidationError(f"Field {field_name!r} must be numeric, got {type(raw).__name__}.")
    if not math.isfinite(value):
        raise ValidationError(f"Field {field_name!r} must be finite, got {raw!r}.")
    return value


def _parse_tags(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return ()
        sep = ";" if ";" in cleaned else ("|" if "|" in cleaned else ",")
        return tuple(part.strip() for part in cleaned.split(sep) if part.strip())
    if isinstance(raw, (list, tuple)):
        return tuple(str(item).strip() for item in raw if str(item).strip())
    raise ValidationError(f"Tags must be a string or list, got {type(raw).__name__}.")


def _pick_field(record: Mapping[str, Any], canonical: str) -> Any:
    for alias in _FIELD_ALIASES[canonical]:
        if alias in record:
            val = record[alias]
            if val is not None and not (isinstance(val, str) and not val.strip()):
                return val
    return None


@dataclass(frozen=True, slots=True)
class Trade:
    """Single closed FX trade entry stored in a ``TradeJournal``."""

    trade_id: str
    pair: str
    direction: Direction
    entry_price: float
    exit_price: float
    lots: float
    pnl: float
    opened_at: datetime | None = None
    closed_at: datetime | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    risk_amount: float | None = None
    commission: float = 0.0
    swap: float = 0.0
    strategy: str | None = None
    notes: str = ""
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "pair", normalize_pair(self.pair))
        object.__setattr__(self, "direction", normalize_direction(self.direction))

        if not math.isfinite(self.entry_price) or self.entry_price <= 0:
            raise ValidationError(f"entry_price must be positive, got {self.entry_price!r}.")
        if not math.isfinite(self.exit_price) or self.exit_price <= 0:
            raise ValidationError(f"exit_price must be positive, got {self.exit_price!r}.")
        if not math.isfinite(self.lots) or self.lots <= 0:
            raise ValidationError(f"lots must be positive, got {self.lots!r}.")
        if not math.isfinite(self.pnl):
            raise ValidationError(f"pnl must be finite, got {self.pnl!r}.")
        if not math.isfinite(self.commission) or self.commission < 0:
            raise ValidationError(f"commission must be non-negative, got {self.commission!r}.")
        if not math.isfinite(self.swap):
            raise ValidationError(f"swap must be finite, got {self.swap!r}.")
        if self.stop_loss is not None and (
            not math.isfinite(self.stop_loss) or self.stop_loss <= 0
        ):
            raise ValidationError(f"stop_loss must be positive, got {self.stop_loss!r}.")
        if self.take_profit is not None and (
            not math.isfinite(self.take_profit) or self.take_profit <= 0
        ):
            raise ValidationError(f"take_profit must be positive, got {self.take_profit!r}.")
        if self.risk_amount is not None and (
            not math.isfinite(self.risk_amount) or self.risk_amount <= 0
        ):
            raise ValidationError(f"risk_amount must be positive, got {self.risk_amount!r}.")
        if (
            self.opened_at is not None
            and self.closed_at is not None
            and _to_utc_key(self.closed_at) < _to_utc_key(self.opened_at)
        ):
            raise ValidationError(
                f"Trade {self.trade_id!r}: closed_at cannot precede opened_at."
            )

    @property
    def pips(self) -> float:
        """Signed price move captured by the trade, expressed in pips."""
        spec = get_pair_spec(self.pair)
        delta = (
            self.exit_price - self.entry_price
            if self.direction == "LONG"
            else self.entry_price - self.exit_price
        )
        return round(delta / spec.pip_size, 6)

    @property
    def r_multiple(self) -> float | None:
        """Realized reward-to-risk multiple (R).

        Uses explicit ``risk_amount`` when available (``pnl / risk_amount``);
        otherwise estimates price-based R from ``stop_loss`` distance.
        """
        if self.risk_amount is not None:
            return self.pnl / self.risk_amount
        if self.stop_loss is not None:
            risk_distance = abs(self.entry_price - self.stop_loss)
            if risk_distance > 0:
                move = (
                    self.exit_price - self.entry_price
                    if self.direction == "LONG"
                    else self.entry_price - self.exit_price
                )
                return move / risk_distance
        return None

    @property
    def outcome(self) -> Outcome:
        """Classify trade result as ``'WIN'``, ``'LOSS'``, or ``'BREAKEVEN'``."""
        if self.pnl > 0:
            return "WIN"
        if self.pnl < 0:
            return "LOSS"
        return "BREAKEVEN"

    @property
    def duration(self) -> timedelta | None:
        """Holding duration if both ``opened_at`` and ``closed_at`` are set."""
        if self.opened_at is None or self.closed_at is None:
            return None
        return _to_utc_key(self.closed_at) - _to_utc_key(self.opened_at)

    def to_dict(self) -> dict[str, Any]:
        """Serialize trade to a plain JSON-compatible dictionary."""
        return {
            "trade_id": self.trade_id,
            "pair": self.pair,
            "direction": self.direction,
            "opened_at": _format_timestamp(self.opened_at),
            "closed_at": _format_timestamp(self.closed_at),
            "entry_price": self.entry_price,
            "exit_price": self.exit_price,
            "lots": self.lots,
            "stop_loss": self.stop_loss,
            "take_profit": self.take_profit,
            "risk_amount": self.risk_amount,
            "commission": self.commission,
            "swap": self.swap,
            "pnl": round(self.pnl, 4),
            "strategy": self.strategy,
            "tags": list(self.tags),
            "notes": self.notes,
        }


@dataclass(frozen=True, slots=True)
class EquityPoint:
    """Single point on a cumulative account equity curve."""

    step: int
    trade_id: str | None
    timestamp: datetime | None
    pnl: float
    cumulative_pnl: float
    equity: float
    peak_equity: float
    drawdown: float
    drawdown_pct: float


def _derive_net_pnl(
    pair: str,
    direction: Direction,
    entry_price: float,
    exit_price: float,
    lots: float,
    commission: float,
    swap: float,
    account_currency: str,
) -> float | None:
    """Derive net PnL when omitted in a log for direct or inverse quoted pairs."""
    spec = get_pair_spec(pair)
    units = lots * spec.contract_size
    price_delta = exit_price - entry_price if direction == "LONG" else entry_price - exit_price
    gross_quote = price_delta * units

    if spec.quote == account_currency:
        gross_account = gross_quote
    elif spec.base == account_currency:
        gross_account = gross_quote / exit_price
    else:
        return None
    return gross_account - commission + swap


def _record_to_trade(
    raw_record: Mapping[str, Any],
    index: int,
    account_currency: str,
) -> Trade:
    lowered = {str(k).strip().lower(): v for k, v in raw_record.items() if k is not None}

    raw_id = _pick_field(lowered, "trade_id")
    trade_id = str(raw_id).strip() if raw_id is not None else f"T{index:04d}"

    raw_pair = _pick_field(lowered, "pair")
    if raw_pair is None:
        raise ValidationError("Missing required field 'pair'.")
    pair = normalize_pair(str(raw_pair))

    raw_dir = _pick_field(lowered, "direction")
    if raw_dir is None:
        raise ValidationError("Missing required field 'direction'.")
    direction = normalize_direction(str(raw_dir))

    entry_price = _parse_float(_pick_field(lowered, "entry_price"), "entry_price", required=True)
    exit_price = _parse_float(_pick_field(lowered, "exit_price"), "exit_price", required=True)
    lots = _parse_float(_pick_field(lowered, "lots"), "lots", required=True)
    assert entry_price is not None and exit_price is not None and lots is not None

    commission = _parse_float(_pick_field(lowered, "commission"), "commission") or 0.0
    swap = _parse_float(_pick_field(lowered, "swap"), "swap") or 0.0
    stop_loss = _parse_float(_pick_field(lowered, "stop_loss"), "stop_loss")
    take_profit = _parse_float(_pick_field(lowered, "take_profit"), "take_profit")
    risk_amount = _parse_float(_pick_field(lowered, "risk_amount"), "risk_amount")

    pnl = _parse_float(_pick_field(lowered, "pnl"), "pnl")
    if pnl is None:
        pnl = _derive_net_pnl(
            pair=pair,
            direction=direction,
            entry_price=entry_price,
            exit_price=exit_price,
            lots=lots,
            commission=commission,
            swap=swap,
            account_currency=account_currency,
        )
        if pnl is None:
            raise ValidationError(
                f"Missing required field 'pnl' (cannot auto-derive cross-pair {pair} "
                f"into {account_currency} without a conversion rate)."
            )

    opened_at = parse_timestamp(_pick_field(lowered, "opened_at"))
    closed_at = parse_timestamp(_pick_field(lowered, "closed_at"))
    raw_strategy = _pick_field(lowered, "strategy")
    strategy = str(raw_strategy).strip() if raw_strategy is not None else None
    raw_notes = _pick_field(lowered, "notes")
    notes = str(raw_notes).strip() if raw_notes is not None else ""
    tags = _parse_tags(_pick_field(lowered, "tags"))

    return Trade(
        trade_id=trade_id,
        pair=pair,
        direction=direction,
        entry_price=entry_price,
        exit_price=exit_price,
        lots=lots,
        pnl=pnl,
        opened_at=opened_at,
        closed_at=closed_at,
        stop_loss=stop_loss,
        take_profit=take_profit,
        risk_amount=risk_amount,
        commission=commission,
        swap=swap,
        strategy=strategy,
        notes=notes,
        tags=tags,
    )


class TradeJournal:
    """Collection of closed FX trades with CSV/JSON I/O, filtering, and equity curves."""

    def __init__(
        self,
        trades: Sequence[Trade] = (),
        *,
        account_currency: str = "USD",
        initial_balance: float | None = None,
    ) -> None:
        self.trades: tuple[Trade, ...] = tuple(trades)
        self.account_currency: str = normalize_currency(account_currency)
        if initial_balance is not None:
            if not math.isfinite(initial_balance) or initial_balance <= 0:
                raise ValidationError(
                    f"initial_balance must be a finite positive number, got {initial_balance!r}."
                )
            self.initial_balance: float | None = float(initial_balance)
        else:
            self.initial_balance = None

    def __len__(self) -> int:
        return len(self.trades)

    def __bool__(self) -> bool:
        return bool(self.trades)

    def __iter__(self) -> Iterator[Trade]:
        return iter(self.trades)

    @overload
    def __getitem__(self, index: int) -> Trade: ...

    @overload
    def __getitem__(self, index: slice) -> tuple[Trade, ...]: ...

    def __getitem__(self, index: int | slice) -> Trade | tuple[Trade, ...]:
        return self.trades[index]

    def __repr__(self) -> str:
        return (
            f"TradeJournal(trades={len(self.trades)}, "
            f"account_currency={self.account_currency!r}, "
            f"initial_balance={self.initial_balance!r})"
        )

    def sorted_trades(self) -> list[Trade]:
        """Return trades sorted chronologically by ``closed_at`` (or ``opened_at``).

        Trades without timestamps preserve their input order after timestamped
        trades. If no trades carry timestamps, the original order is returned.
        """
        if not any(t.closed_at or t.opened_at for t in self.trades):
            return list(self.trades)

        indexed = list(enumerate(self.trades))

        def _sort_key(item: tuple[int, Trade]) -> tuple[int, float, int]:
            idx, trade = item
            ts = trade.closed_at or trade.opened_at
            if ts is None:
                return (1, 0.0, idx)
            return (0, _to_utc_key(ts).timestamp(), idx)

        return [trade for _, trade in sorted(indexed, key=_sort_key)]

    def filter(
        self,
        *,
        pair: str | None = None,
        direction: str | None = None,
        strategy: str | None = None,
        tag: str | None = None,
        start: str | datetime | None = None,
        end: str | datetime | None = None,
    ) -> TradeJournal:
        """Return a new ``TradeJournal`` matching all supplied filter criteria."""
        target_pair = normalize_pair(pair) if pair is not None else None
        target_dir = normalize_direction(direction) if direction is not None else None
        target_strategy = strategy.strip().lower() if strategy is not None else None
        target_tag = tag.strip().lower() if tag is not None else None
        parsed_start = parse_timestamp(start)
        parsed_end = parse_timestamp(end)
        start_dt = _to_utc_key(parsed_start) if parsed_start is not None else None
        end_dt = _to_utc_key(parsed_end) if parsed_end is not None else None

        matched: list[Trade] = []
        for trade in self.trades:
            if target_pair is not None and trade.pair != target_pair:
                continue
            if target_dir is not None and trade.direction != target_dir:
                continue
            if target_strategy is not None and (
                trade.strategy is None or trade.strategy.lower() != target_strategy
            ):
                continue
            if target_tag is not None and target_tag not in {t.lower() for t in trade.tags}:
                continue
            if start_dt is not None or end_dt is not None:
                ref = trade.closed_at or trade.opened_at
                if ref is None:
                    continue
                ref_utc = _to_utc_key(ref)
                if start_dt is not None and ref_utc < start_dt:
                    continue
                if end_dt is not None and ref_utc > end_dt:
                    continue
            matched.append(trade)

        return TradeJournal(
            matched,
            account_currency=self.account_currency,
            initial_balance=self.initial_balance,
        )

    def equity_curve(self, initial_balance: float | None = None) -> list[EquityPoint]:
        """Build the cumulative equity and drawdown series starting at step 0."""
        start_bal = (
            initial_balance
            if initial_balance is not None
            else (self.initial_balance if self.initial_balance is not None else 10_000.0)
        )
        if not math.isfinite(start_bal) or start_bal <= 0:
            raise ValidationError(
                f"initial_balance must be a finite positive number, got {start_bal!r}."
            )

        equity = float(start_bal)
        peak = equity
        cumulative = 0.0
        curve: list[EquityPoint] = [
            EquityPoint(
                step=0,
                trade_id=None,
                timestamp=None,
                pnl=0.0,
                cumulative_pnl=0.0,
                equity=equity,
                peak_equity=peak,
                drawdown=0.0,
                drawdown_pct=0.0,
            )
        ]

        for step, trade in enumerate(self.sorted_trades(), start=1):
            cumulative += trade.pnl
            equity += trade.pnl
            if equity > peak:
                peak = equity
            drawdown = peak - equity
            drawdown_pct = (drawdown / peak) * 100.0 if peak > 0 else 0.0
            curve.append(
                EquityPoint(
                    step=step,
                    trade_id=trade.trade_id,
                    timestamp=trade.closed_at or trade.opened_at,
                    pnl=trade.pnl,
                    cumulative_pnl=cumulative,
                    equity=equity,
                    peak_equity=peak,
                    drawdown=drawdown,
                    drawdown_pct=drawdown_pct,
                )
            )
        return curve

    @classmethod
    def from_csv(
        cls,
        path: str | Path,
        *,
        account_currency: str = "USD",
        initial_balance: float | None = None,
    ) -> TradeJournal:
        """Load a trade journal from a CSV file (UTF-8, with optional BOM)."""
        file_path = Path(path)
        if not file_path.is_file():
            raise JournalLoadError(f"Trade log file not found: {file_path}")

        acct = normalize_currency(account_currency)
        trades: list[Trade] = []
        try:
            with file_path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                if reader.fieldnames is None:
                    return cls((), account_currency=acct, initial_balance=initial_balance)
                for row_num, row in enumerate(reader, start=2):
                    # Skip completely blank lines in CSV files.
                    if not any(v is not None and str(v).strip() for v in row.values()):
                        continue
                    try:
                        trades.append(_record_to_trade(row, len(trades) + 1, acct))
                    except ValueError as exc:
                        raise JournalLoadError(
                            f"{file_path.name} row {row_num}: {exc}"
                        ) from exc
        except OSError as exc:
            raise JournalLoadError(f"Unable to read {file_path}: {exc}") from exc

        return cls(trades, account_currency=acct, initial_balance=initial_balance)

    @classmethod
    def from_json(
        cls,
        path: str | Path,
        *,
        account_currency: str | None = None,
        initial_balance: float | None = None,
    ) -> TradeJournal:
        """Load a trade journal from a JSON array or ``{'trades': [...]}`` object."""
        file_path = Path(path)
        if not file_path.is_file():
            raise JournalLoadError(f"Trade log file not found: {file_path}")

        try:
            raw_text = file_path.read_text(encoding="utf-8-sig")
            payload = json.loads(raw_text)
        except (OSError, json.JSONDecodeError) as exc:
            raise JournalLoadError(f"Unable to parse JSON trade log {file_path}: {exc}") from exc

        file_currency = "USD"
        file_balance: float | None = None
        if isinstance(payload, list):
            records = payload
        elif isinstance(payload, dict) and isinstance(payload.get("trades"), list):
            records = payload["trades"]
            if "account_currency" in payload and payload["account_currency"] is not None:
                file_currency = str(payload["account_currency"])
            if "initial_balance" in payload and payload["initial_balance"] is not None:
                file_balance = _parse_float(payload["initial_balance"], "initial_balance")
        else:
            raise JournalLoadError(
                f"{file_path.name}: JSON root must be a list of trade objects or "
                "an object containing a 'trades' list."
            )

        acct = normalize_currency(account_currency or file_currency)
        resolved_balance = initial_balance if initial_balance is not None else file_balance

        trades: list[Trade] = []
        for idx, record in enumerate(records, start=1):
            if not isinstance(record, Mapping):
                raise JournalLoadError(
                    f"{file_path.name} entry {idx}: expected a JSON object, "
                    f"got {type(record).__name__}."
                )
            try:
                trades.append(_record_to_trade(record, idx, acct))
            except ValueError as exc:
                raise JournalLoadError(f"{file_path.name} entry {idx}: {exc}") from exc

        return cls(trades, account_currency=acct, initial_balance=resolved_balance)

    @classmethod
    def from_file(
        cls,
        path: str | Path,
        *,
        account_currency: str | None = None,
        initial_balance: float | None = None,
    ) -> TradeJournal:
        """Load a trade journal from CSV or JSON based on the file extension."""
        file_path = Path(path)
        suffix = file_path.suffix.lower()
        if suffix == ".csv":
            return cls.from_csv(
                file_path,
                account_currency=account_currency or "USD",
                initial_balance=initial_balance,
            )
        if suffix == ".json":
            return cls.from_json(
                file_path,
                account_currency=account_currency,
                initial_balance=initial_balance,
            )
        raise JournalLoadError(
            f"Unsupported trade log format {suffix!r} for {file_path.name}. "
            "Use '.csv' or '.json'."
        )

    def to_csv(self, path: str | Path) -> Path:
        """Write trades to a UTF-8 CSV file and return the destination path."""
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(_CSV_COLUMNS))
            writer.writeheader()
            for trade in self.trades:
                row = trade.to_dict()
                row["tags"] = ";".join(trade.tags)
                writer.writerow(
                    {col: ("" if row[col] is None else row[col]) for col in _CSV_COLUMNS}
                )
        return dest

    def to_json(self, path: str | Path, *, indent: int = 2) -> Path:
        """Write trades and journal metadata to a UTF-8 JSON file."""
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "account_currency": self.account_currency,
            "trades": [trade.to_dict() for trade in self.trades],
        }
        if self.initial_balance is not None:
            payload["initial_balance"] = self.initial_balance
        dest.write_text(json.dumps(payload, indent=indent) + "\n", encoding="utf-8")
        return dest
