"""Fetch and normalize public executed trades for selected score tokens."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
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


def fetch_trade_histories(
    series: tuple[MarketSeries, ...],
    *,
    start_ts: int,
    end_ts: int,
    client: MarketTradeClient,
) -> TradeFetchResult:
    """Return selected-outcome SELL executions without coupling score failures."""
    trades: dict[str, tuple[TradePoint, ...]] = {}
    failures: dict[str, str] = {}
    for item in series:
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

        points = [
            TradePoint(
                timestamp_utc=datetime.fromtimestamp(int(row["timestamp"]), tz=UTC),
                price=float(row["price"]),
                side="SELL",
                size=float(row.get("size") or 0),
                transaction_hash=str(row.get("transactionHash") or ""),
            )
            for row in rows
            if str(row.get("asset") or "") == item.token_id
            and str(row.get("side") or "").upper() == "SELL"
            and Decimal(str(row.get("price"))) not in NEUTRAL_PRICES
        ]
        trades[item.token_id] = tuple(
            sorted(points, key=lambda point: point.timestamp_utc)
        )
    return TradeFetchResult(
        trades=trades,
        failures=failures,
    )
