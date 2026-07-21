"""Typed domain models for Gamma and CLOB market data."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite
from typing import Any


def _array(value: Any) -> tuple[str, ...]:
    if value is None or value == "":
        return ()
    parsed = json.loads(value) if isinstance(value, str) else value
    return tuple(str(item) for item in parsed)


def _datetime(value: Any) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def _positive_float(value: Any) -> float | None:
    try:
        parsed = _float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed is not None and isfinite(parsed) and parsed > 0 else None


@dataclass(frozen=True, slots=True)
class MarketSeries:
    market_id: str
    event_id: str
    event_title: str
    market_type: str
    label: str
    outcome_index: int
    outcome_label: str
    token_id: str
    condition_id: str = ""
    closed_time: datetime | None = None
    min_tick_size: float | None = None


@dataclass(frozen=True, slots=True)
class PricePoint:
    timestamp_utc: datetime
    probability: float


@dataclass(frozen=True, slots=True)
class TradePoint:
    """A public Data API execution for one outcome token."""

    timestamp_utc: datetime
    price: float
    side: str
    size: float
    transaction_hash: str


@dataclass(frozen=True, slots=True)
class MarketInfo:
    id: str
    condition_id: str
    question: str
    label: str
    market_type: str
    line: float | None
    outcomes: tuple[str, ...]
    token_ids: tuple[str, ...]
    outcome_prices: tuple[str, ...]
    volume: float
    closed: bool
    order_book_enabled: bool
    start_time: datetime | None
    closed_time: datetime | None
    min_tick_size: float | None
    unavailable_reason: str | None

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> MarketInfo:
        outcomes = _array(payload.get("outcomes"))
        token_ids = _array(payload.get("clobTokenIds"))
        if not token_ids:
            unavailable_reason = "缺少 CLOB token"
        elif len(outcomes) != len(token_ids):
            unavailable_reason = "outcomes 与 clobTokenIds 数量不一致"
        elif not payload.get("enableOrderBook"):
            unavailable_reason = "订单簿未启用"
        else:
            unavailable_reason = None

        return cls(
            id=str(payload["id"]),
            condition_id=str(payload.get("conditionId") or ""),
            question=str(payload.get("question") or ""),
            label=str(payload.get("groupItemTitle") or payload.get("question") or payload["id"]),
            market_type=str(payload.get("sportsMarketType") or "unknown"),
            line=_positive_float(payload.get("line")),
            outcomes=outcomes,
            token_ids=token_ids,
            outcome_prices=_array(payload.get("outcomePrices")),
            volume=float(payload.get("volumeNum") or payload.get("volume") or 0),
            closed=bool(payload.get("closed")),
            order_book_enabled=bool(payload.get("enableOrderBook")),
            start_time=_datetime(payload.get("startDate")),
            closed_time=_datetime(payload.get("closedTime")),
            min_tick_size=_positive_float(payload.get("orderPriceMinTickSize")),
            unavailable_reason=unavailable_reason,
        )

    @property
    def available_outcome_indexes(self) -> tuple[int, ...]:
        if self.unavailable_reason:
            return ()
        return tuple(range(len(self.outcomes)))

    def to_series(self, outcome_index: int, *, event_id: str, event_title: str) -> MarketSeries:
        if outcome_index not in self.available_outcome_indexes:
            raise ValueError(self.unavailable_reason or "outcome 索引无效")
        outcome_label = self.outcomes[outcome_index]
        label = self.label if outcome_label == "Yes" else f"{self.label} · {outcome_label}"
        return MarketSeries(
            market_id=self.id,
            event_id=event_id,
            event_title=event_title,
            market_type=self.market_type,
            label=label,
            outcome_index=outcome_index,
            outcome_label=outcome_label,
            token_id=self.token_ids[outcome_index],
            condition_id=self.condition_id,
            closed_time=self.closed_time,
            min_tick_size=self.min_tick_size,
        )


@dataclass(frozen=True, slots=True)
class EventGroup:
    id: str
    title: str
    slug: str
    game_id: str | None
    series_slug: str
    series_ids: tuple[str, ...]
    start_time: datetime | None
    finished_time: datetime | None
    closed: bool
    ended: bool
    score: str | None
    volume: float
    markets: tuple[MarketInfo, ...]

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> EventGroup:
        unique_markets: dict[str, MarketInfo] = {}
        for market_payload in payload.get("markets") or []:
            market = MarketInfo.from_api(market_payload)
            unique_markets[market.id] = market
        return cls(
            id=str(payload["id"]),
            title=str(payload.get("title") or payload["id"]),
            slug=str(payload.get("slug") or ""),
            game_id=str(payload["gameId"]) if payload.get("gameId") is not None else None,
            series_slug=str(payload.get("seriesSlug") or ""),
            series_ids=tuple(
                str(item["id"])
                for item in payload.get("series") or []
                if isinstance(item, dict) and item.get("id") not in (None, "")
            ),
            start_time=_datetime(payload.get("startTime") or payload.get("startDate")),
            finished_time=_datetime(payload.get("finishedTimestamp")),
            closed=bool(payload.get("closed")),
            ended=bool(payload.get("ended")),
            score=str(payload["score"]) if payload.get("score") is not None else None,
            volume=float(payload.get("volume") or 0),
            markets=tuple(unique_markets.values()),
        )

    def has_market_type(self, market_type: str) -> bool:
        return any(market.market_type == market_type for market in self.markets)


@dataclass(frozen=True, slots=True)
class ResolvedMatch:
    root_event: EventGroup
    game_id: str

    @property
    def score(self) -> str | None:
        return self.root_event.score
