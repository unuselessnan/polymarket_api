"""Fetch and normalize public executed trades for selected score tokens."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from time import perf_counter
from typing import Any, Protocol

from .history import NEUTRAL_PRICES
from .models import MarketSeries, TradePoint

logger = logging.getLogger(__name__)


class MarketTradeClient(Protocol):
    def get_market_trades(
        self,
        condition_id: str,
        *,
        start_ts: int,
        end_ts: int,
    ) -> list[dict[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class TradeQuality:
    raw_market_rows: int
    selected_token_rows: int
    accepted_buy_rows: int
    ignored_sell_rows: int
    ignored_other_token_rows: int
    rejected_neutral_rows: int


@dataclass(frozen=True, slots=True)
class TradeFetchResult:
    trades: dict[str, tuple[TradePoint, ...]]
    failures: dict[str, str]
    quality: dict[str, TradeQuality] = field(default_factory=dict)


def fetch_trade_histories(
    series: tuple[MarketSeries, ...],
    *,
    start_ts: int,
    end_ts: int,
    client: MarketTradeClient,
) -> TradeFetchResult:
    """Return selected-token BUY taker executions without coupling score failures."""
    trades: dict[str, tuple[TradePoint, ...]] = {}
    failures: dict[str, str] = {}
    quality: dict[str, TradeQuality] = {}
    leg_total = len(series)
    for leg_index, item in enumerate(series, start=1):
        started = perf_counter()
        logger.info(
            "trade_leg phase=start leg=%s outcome=%s index=%s/%s",
            item.label,
            item.outcome_label,
            leg_index,
            leg_total,
        )
        if not item.condition_id:
            failures[item.token_id] = "缺少 conditionId"
            logger.error(
                "trade_leg phase=failure leg=%s outcome=%s index=%s/%s "
                "error=MissingConditionId elapsed_ms=%s",
                item.label,
                item.outcome_label,
                leg_index,
                leg_total,
                round((perf_counter() - started) * 1000),
            )
            continue
        try:
            rows = client.get_market_trades(
                item.condition_id,
                start_ts=start_ts,
                end_ts=end_ts,
            )
        except Exception as error:  # noqa: BLE001 - preserve other score successes
            failures[item.token_id] = str(error) or error.__class__.__name__
            logger.error(
                "trade_leg phase=failure leg=%s outcome=%s index=%s/%s "
                "error=%s elapsed_ms=%s",
                item.label,
                item.outcome_label,
                leg_index,
                leg_total,
                error.__class__.__name__,
                round((perf_counter() - started) * 1000),
            )
            continue

        selected_rows = [
            row for row in rows if str(row.get("asset") or "") == item.token_id
        ]
        buy_rows = [
            row for row in selected_rows if str(row.get("side") or "").upper() == "BUY"
        ]
        accepted_rows = [
            row
            for row in buy_rows
            if Decimal(str(row.get("price"))) not in NEUTRAL_PRICES
        ]
        points = [
            TradePoint(
                timestamp_utc=datetime.fromtimestamp(int(row["timestamp"]), tz=UTC),
                price=float(row["price"]),
                side="BUY",
                size=float(row.get("size") or 0),
                transaction_hash=str(row.get("transactionHash") or ""),
            )
            for row in accepted_rows
        ]
        trades[item.token_id] = tuple(
            sorted(points, key=lambda point: point.timestamp_utc)
        )
        quality[item.token_id] = TradeQuality(
            raw_market_rows=len(rows),
            selected_token_rows=len(selected_rows),
            accepted_buy_rows=len(accepted_rows),
            ignored_sell_rows=sum(
                str(row.get("side") or "").upper() == "SELL" for row in selected_rows
            ),
            ignored_other_token_rows=len(rows) - len(selected_rows),
            rejected_neutral_rows=len(buy_rows) - len(accepted_rows),
        )
        logger.info(
            "trade_leg phase=success leg=%s outcome=%s index=%s/%s elapsed_ms=%s",
            item.label,
            item.outcome_label,
            leg_index,
            leg_total,
            round((perf_counter() - started) * 1000),
        )
    return TradeFetchResult(
        trades=trades,
        failures=failures,
        quality=quality,
    )
