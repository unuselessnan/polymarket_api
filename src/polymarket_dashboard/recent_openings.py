"""Discover newly opened football and esports matches from official Gamma data."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

SPORT_TAGS = (("soccer", "足球"), ("esports", "电竞"))
DEFAULT_WINDOW = timedelta(hours=12)


class RecentOpeningGammaClient(Protocol):
    def get_tag_by_slug(self, slug: str) -> dict[str, Any]: ...

    def list_markets_opened_since(
        self, tag_id: str, *, cutoff: datetime
    ) -> list[dict[str, Any]]: ...

    def get_event_by_id(self, event_id: str) -> dict[str, Any] | None: ...


@dataclass(frozen=True, slots=True)
class RecentOpening:
    event_id: str
    title: str
    slug: str
    sports: tuple[str, ...]
    competition: str
    opened_at: datetime
    kickoff: datetime | None
    recent_market_count: int
    market_types: tuple[str, ...]
    liquidity: float

    @property
    def url(self) -> str:
        return f"https://polymarket.com/event/{self.slug}"


@dataclass(frozen=True, slots=True)
class RecentOpeningResult:
    observed_at: datetime
    cutoff: datetime
    matches: tuple[RecentOpening, ...]
    ignored_records: int


@dataclass(slots=True)
class _CandidateGroup:
    sports: set[str] = field(default_factory=set)
    market_ids: set[str] = field(default_factory=set)
    market_types: set[str] = field(default_factory=set)


def _datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _canonical_event_id(
    payload: dict[str, Any], *, use_parent: bool
) -> str | None:
    events = payload.get("events")
    if not isinstance(events, list):
        return None
    event = next(
        (
            item
            for item in events
            if isinstance(item, dict) and item.get("id") not in (None, "")
        ),
        None,
    )
    if event is None:
        return None
    value = (
        event.get("parentEventId") or event.get("id")
        if use_parent
        else event.get("id")
    )
    return str(value) if value not in (None, "") else None


def _is_tradable(payload: dict[str, Any]) -> bool:
    return (
        payload.get("active") is True
        and payload.get("closed") is not True
        and payload.get("enableOrderBook") is True
        and payload.get("acceptingOrders") is True
    )


def _root_opened_at(payload: dict[str, Any]) -> datetime | None:
    markets = payload.get("markets")
    if not isinstance(markets, list):
        return None
    timestamps = [
        timestamp
        for market in markets
        if isinstance(market, dict)
        and (timestamp := _datetime(market.get("acceptingOrdersTimestamp"))) is not None
    ]
    return min(timestamps, default=None)


def _competition(payload: dict[str, Any]) -> str:
    metadata = payload.get("eventMetadata")
    if isinstance(metadata, dict) and str(metadata.get("league") or "").strip():
        return str(metadata["league"]).strip()
    series = payload.get("series")
    if isinstance(series, list):
        for item in series:
            if isinstance(item, dict) and str(item.get("title") or "").strip():
                return str(item["title"]).strip()
    return str(payload.get("seriesSlug") or "—").strip() or "—"


def _liquidity(payload: dict[str, Any]) -> float:
    value = payload.get("liquidity")
    if value in (None, ""):
        value = payload.get("liquidityClob")
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def discover_recent_openings(
    client: RecentOpeningGammaClient,
    *,
    now: datetime,
    window: timedelta = DEFAULT_WINDOW,
) -> RecentOpeningResult:
    """Return official matches whose root market opened in the rolling window."""
    if now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if window <= timedelta(0):
        raise ValueError("window must be positive")
    observed_at = now.astimezone(UTC)
    cutoff = observed_at - window
    groups: dict[str, _CandidateGroup] = {}
    event_by_market_id: dict[str, str] = {}
    ignored_records = 0

    for tag_slug, sport_label in SPORT_TAGS:
        tag = client.get_tag_by_slug(tag_slug)
        tag_id = tag.get("id") if isinstance(tag, dict) else None
        if tag_id in (None, ""):
            raise ValueError(f"official Gamma tag {tag_slug!r} has no id")
        markets = client.list_markets_opened_since(str(tag_id), cutoff=cutoff)
        for market in markets:
            if not isinstance(market, dict) or not _is_tradable(market):
                ignored_records += 1
                continue
            opened_at = _datetime(market.get("acceptingOrdersTimestamp"))
            if opened_at is None or not cutoff <= opened_at <= observed_at:
                ignored_records += 1
                continue
            market_id = str(market.get("id") or "").strip()
            discovered_event_id = _canonical_event_id(
                market, use_parent=tag_slug == "soccer"
            )
            if not market_id or discovered_event_id is None:
                ignored_records += 1
                continue
            event_id = event_by_market_id.setdefault(market_id, discovered_event_id)
            group = groups.setdefault(event_id, _CandidateGroup())
            group.sports.add(sport_label)
            group.market_ids.add(market_id)
            market_type = str(market.get("sportsMarketType") or "").strip()
            if market_type:
                group.market_types.add(market_type)

    matches: list[RecentOpening] = []
    for event_id in sorted(groups):
        payload = client.get_event_by_id(event_id)
        if not isinstance(payload, dict):
            ignored_records += 1
            continue
        slug = str(payload.get("slug") or "").strip()
        if (
            payload.get("active") is not True
            or payload.get("closed") is True
            or payload.get("archived") is True
            or not slug
        ):
            ignored_records += 1
            continue
        opened_at = _root_opened_at(payload)
        if opened_at is None or not cutoff <= opened_at <= observed_at:
            ignored_records += 1
            continue
        group = groups[event_id]
        sports = tuple(
            label for _tag_slug, label in SPORT_TAGS if label in group.sports
        )
        matches.append(
            RecentOpening(
                event_id=event_id,
                title=str(payload.get("title") or event_id),
                slug=slug,
                sports=sports,
                competition=_competition(payload),
                opened_at=opened_at,
                kickoff=_datetime(payload.get("startTime") or payload.get("startDate")),
                recent_market_count=len(group.market_ids),
                market_types=tuple(sorted(group.market_types)),
                liquidity=_liquidity(payload),
            )
        )

    matches.sort(key=lambda item: item.event_id)
    matches.sort(key=lambda item: item.opened_at, reverse=True)
    matches.sort(key=lambda item: item.liquidity, reverse=True)
    return RecentOpeningResult(
        observed_at=observed_at,
        cutoff=cutoff,
        matches=tuple(matches),
        ignored_records=ignored_records,
    )
