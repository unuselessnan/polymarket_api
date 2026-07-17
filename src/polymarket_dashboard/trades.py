"""Fetch and normalize public executed trades for selected score tokens."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from .models import TradePoint


class EventTradeClient(Protocol):
    def get_event_trades(
        self,
        event_id: str,
        *,
        start_ts: int,
        end_ts: int,
    ) -> list[dict[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class TradeFetchResult:
    trades: dict[str, tuple[TradePoint, ...]]
    failure: str | None = None


def fetch_trade_histories(
    event_id: str,
    token_ids: tuple[str, ...],
    *,
    start_ts: int,
    end_ts: int,
    client: EventTradeClient,
) -> TradeFetchResult:
    """Return actual taker executions, preserving an event failure for retry."""
    try:
        rows = client.get_event_trades(
            event_id,
            start_ts=start_ts,
            end_ts=end_ts,
        )
    except Exception as error:  # noqa: BLE001 - one event must not discard other syncs
        return TradeFetchResult(
            trades={},
            failure=str(error) or error.__class__.__name__,
        )

    selected = set(token_ids)
    trades: dict[str, list[TradePoint]] = {token_id: [] for token_id in token_ids}
    for row in rows:
        token_id = str(row.get("asset") or "")
        side = str(row.get("side") or "").upper()
        if token_id not in selected or side not in ("BUY", "SELL"):
            continue
        trades[token_id].append(
            TradePoint(
                timestamp_utc=datetime.fromtimestamp(int(row["timestamp"]), tz=UTC),
                price=float(row["price"]),
                side=side,
                size=float(row.get("size") or 0),
                transaction_hash=str(row.get("transactionHash") or ""),
            )
        )
    return TradeFetchResult(
        trades={
            token_id: tuple(sorted(points, key=lambda point: point.timestamp_utc))
            for token_id, points in trades.items()
        }
    )
