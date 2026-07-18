"""Fetch and normalize public executed trades for selected score tokens."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from math import isfinite
from typing import Any, Protocol

from .history import NEUTRAL_PRICES
from .models import MarketSeries, TradePoint


class MarketTradeClient(Protocol):
    def get_market_trades(
        self,
        condition_id: str,
        *,
        start_ts: int,
        end_ts: int,
    ) -> list[dict[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class TradeFetchResult:
    trades: dict[str, tuple[TradePoint, ...]]
    failures: dict[str, str]
    rejected_neutral_points: int = 0


def aggregate_executed_minutes(
    trades: tuple[TradePoint, ...],
) -> tuple[TradePoint, ...]:
    """Keep the final valid execution in each UTC minute.

    Input order is deliberately part of the tie-break: Data API rows with the
    same official timestamp retain the last response row.
    """
    latest: dict[int, tuple[datetime, int, TradePoint]] = {}
    for order, trade in enumerate(trades):
        if (
            trade.side not in {"BUY", "SELL"}
            or trade.price <= 0
            or not isfinite(trade.price)
            or Decimal(str(trade.price)) in NEUTRAL_PRICES
        ):
            continue
        minute = int(trade.timestamp_utc.timestamp()) // 60
        candidate = (trade.timestamp_utc, order, trade)
        current = latest.get(minute)
        if current is None or candidate[:2] >= current[:2]:
            latest[minute] = candidate
    return tuple(latest[minute][2] for minute in sorted(latest))


def fetch_trade_histories(
    series: tuple[MarketSeries, ...],
    *,
    start_ts: int,
    end_ts: int,
    client: MarketTradeClient,
) -> TradeFetchResult:
    """Return selected Yes executions without coupling independent failures."""
    trades: dict[str, tuple[TradePoint, ...]] = {}
    failures: dict[str, str] = {}
    rejected_neutral_points = 0
    for item in series:
        if item.outcome_label != "Yes":
            failures[item.token_id] = "selected token is not the Yes outcome"
            continue
        if not item.condition_id:
            failures[item.token_id] = "缺少 conditionId"
            continue
        try:
            rows = client.get_market_trades(
                item.condition_id,
                start_ts=start_ts,
                end_ts=end_ts,
            )
        except Exception as error:  # noqa: BLE001 - preserve other score successes
            failures[item.token_id] = str(error) or error.__class__.__name__
            continue

        points: list[TradePoint] = []
        invalid_row: str | None = None
        for row in rows:
            if str(row.get("asset") or "") != item.token_id:
                continue
            try:
                timestamp = datetime.fromtimestamp(int(row["timestamp"]), tz=UTC)
                price = float(row["price"])
                size = float(row["size"])
                side = str(row["side"]).upper()
                if side not in {"BUY", "SELL"}:
                    raise ValueError("side must be BUY or SELL")
                if not isfinite(price) or not 0 < price <= 1:
                    raise ValueError("price must be finite and between 0 and 1")
                if not isfinite(size) or size <= 0:
                    raise ValueError("size must be finite and positive")
            except (KeyError, TypeError, ValueError, OverflowError) as error:
                invalid_row = str(error) or error.__class__.__name__
                break
            if Decimal(str(price)) in NEUTRAL_PRICES:
                rejected_neutral_points += 1
                continue
            points.append(
                TradePoint(
                    timestamp_utc=timestamp,
                    price=price,
                    side=side,
                    size=size,
                    transaction_hash=str(row.get("transactionHash") or ""),
                )
            )
        if invalid_row is not None:
            failures[item.token_id] = f"malformed selected-token trade: {invalid_row}"
            continue
        trades[item.token_id] = tuple(points)
    return TradeFetchResult(
        trades=trades,
        failures=failures,
        rejected_neutral_points=rejected_neutral_points,
    )
