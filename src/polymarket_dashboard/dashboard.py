"""Presentation-oriented market selection helpers."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timedelta

from .models import EventGroup, MarketInfo, MarketSeries

EXACT_SCORE_PATTERN = re.compile(r"\b(\d+)\s*-\s*(\d+)\b")
DEFAULT_EXACT_SCORES = frozenset(
    {(0, 0), (0, 1), (1, 0), (1, 1), (2, 0), (0, 2)}
)


def choose_default_group(groups: list[EventGroup]) -> EventGroup:
    exact = next(
        (group for group in groups if group.has_market_type("soccer_exact_score")),
        None,
    )
    if exact is not None:
        return exact
    moneyline = next((group for group in groups if group.has_market_type("moneyline")), None)
    if moneyline is not None:
        return moneyline
    if not groups:
        raise ValueError("比赛没有关联盘口")
    return groups[0]


def choose_default_market_type(group: EventGroup) -> str:
    volumes: dict[str, float] = defaultdict(float)
    for market in group.markets:
        volumes[market.market_type] += market.volume
    if not volumes:
        raise ValueError("盘口组没有市场")
    return max(volumes, key=lambda market_type: (volumes[market_type], market_type))


def default_selected_market_ids(
    markets: tuple[MarketInfo, ...], market_type: str
) -> tuple[str, ...]:
    """Return the initial market selection without overriding later user choices."""
    available = tuple(market.id for market in markets)
    if market_type != "soccer_exact_score":
        return available
    selected = tuple(
        market.id
        for market in markets
        if (match := EXACT_SCORE_PATTERN.search(market.label)) is not None
        and (int(match.group(1)), int(match.group(2))) in DEFAULT_EXACT_SCORES
    )
    return selected or available


def markets_for_type(
    group: EventGroup, market_type: str
) -> tuple[MarketInfo, ...]:
    """Return one market type, with official totals sorted by numeric line."""
    markets = tuple(
        market for market in group.markets if market.market_type == market_type
    )
    if market_type != "totals":
        return markets
    return tuple(
        sorted(
            markets,
            key=lambda market: (
                market.line is None,
                market.line if market.line is not None else float("inf"),
                market.label,
                market.id,
            ),
        )
    )


def _outcome_index(market: MarketInfo, outcome_label: str) -> int | None:
    indexes = [
        index
        for index, label in enumerate(market.outcomes)
        if label.strip().casefold() == outcome_label.strip().casefold()
        and index in market.available_outcome_indexes
    ]
    return indexes[0] if len(indexes) == 1 else None


def build_market_series(
    group: EventGroup,
    *,
    market_type: str,
    selected_market_ids: tuple[str, ...],
    outcome_label: str,
) -> list[MarketSeries]:
    selected = set(selected_market_ids)
    result: list[MarketSeries] = []
    for market in markets_for_type(group, market_type):
        if market.id not in selected:
            continue
        outcome_index = _outcome_index(market, outcome_label)
        if outcome_index is None:
            continue
        result.append(
            market.to_series(outcome_index, event_id=group.id, event_title=group.title)
        )
    return result


def history_window(
    group: EventGroup,
    *,
    selected_market_ids: tuple[str, ...],
    now: datetime,
    kickoff: datetime | None = None,
    finished: datetime | None = None,
    match_closed: bool | None = None,
) -> tuple[int, int] | None:
    """Return the official match window: thirty minutes pre-kickoff through full time."""
    selected = [market for market in group.markets if market.id in set(selected_market_ids)]
    if not selected:
        raise ValueError("请至少选择一个盘口")
    starts = [market.start_time for market in selected if market.start_time is not None]
    closes = [market.closed_time for market in selected if market.closed_time is not None]
    match_start = kickoff or group.start_time
    if match_start is not None:
        start = match_start - timedelta(minutes=30)
    elif starts:
        start = min(starts)
    else:
        start = now

    is_closed = group.closed if match_closed is None else match_closed
    if is_closed:
        end = finished or group.finished_time
        if end is None:
            end = max(closes) if closes else now
    else:
        end = now

    if end <= start:
        return None
    return int(start.timestamp()), int(end.timestamp())
