"""Resolve user-provided Polymarket match identifiers."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

from .models import EventGroup, ResolvedMatch


class InvalidReference(ValueError):
    """Raised when a match reference cannot be parsed."""


class AmbiguousReference(InvalidReference):
    """Raised when a number is both an Event ID and a different gameId."""

    def __init__(self, event_match: ResolvedMatch, game_match: ResolvedMatch):
        super().__init__("该数字同时匹配 Event ID 与另一场比赛的 gameId，请选择。")
        self.event_match = event_match
        self.game_match = game_match


@dataclass(frozen=True, slots=True)
class MatchReference:
    kind: Literal["numeric", "slug"]
    value: str


class GammaResolverClient(Protocol):
    def get_event_by_id(self, event_id: str) -> dict[str, Any] | None: ...

    def get_event_by_slug(self, slug: str) -> dict[str, Any] | None: ...

    def list_events_by_game_id(self, game_id: str) -> list[dict[str, Any]]: ...

    def search_events(self, title: str, *, closed: bool) -> list[dict[str, Any]]: ...

    def list_related_events(self, event_id: str, *, closed: bool) -> list[dict[str, Any]]: ...


def parse_match_reference(raw: str) -> MatchReference:
    """Parse an event ID, game ID, event slug, or Polymarket event URL."""
    value = raw.strip()
    if not value:
        raise InvalidReference("请输入 Event ID、gameId、slug 或赛事链接。")

    if value.isdecimal():
        return MatchReference(kind="numeric", value=value)

    parsed = urlparse(value)
    if parsed.scheme or parsed.netloc:
        segments = [segment for segment in parsed.path.split("/") if segment]
        if len(segments) < 2 or segments[0] != "event":
            raise InvalidReference("请输入包含 /event/{slug} 的 Polymarket 赛事链接。")
        value = segments[1]

    if "/" in value or not value:
        raise InvalidReference("赛事 slug 格式无效。")

    return MatchReference(kind="slug", value=value)


def _moneyline_root(payloads: list[dict[str, Any]]) -> EventGroup | None:
    events = [EventGroup.from_api(payload) for payload in payloads]
    return next((event for event in events if event.has_market_type("moneyline")), None)


def _match_from_direct(
    payload: dict[str, Any], client: GammaResolverClient
) -> ResolvedMatch | None:
    direct_event = EventGroup.from_api(payload)
    root: EventGroup | None = None
    if direct_event.game_id:
        root = _moneyline_root(client.list_events_by_game_id(direct_event.game_id))
    if root is None and direct_event.has_market_type("moneyline"):
        root = direct_event
    if root is None:
        base_title = direct_event.title.split(" - ", 1)[0]
        candidates = [
            EventGroup.from_api(candidate)
            for candidate in client.search_events(base_title, closed=direct_event.closed)
        ]
        root = next(
            (
                event
                for event in candidates
                if event.has_market_type("moneyline")
                and event.series_slug == direct_event.series_slug
                and event.start_time == direct_event.start_time
            ),
            None,
        )
    if root is None or not root.game_id:
        return None
    return ResolvedMatch(root_event=root, game_id=root.game_id)


def resolve_match_reference(
    raw: str,
    client: GammaResolverClient,
    *,
    numeric_preference: Literal["event", "game"] | None = None,
    allowed_series_ids: frozenset[str] | None = None,
) -> ResolvedMatch:
    """Resolve a reference to the root football event for a game."""
    reference = parse_match_reference(raw)
    direct: dict[str, Any] | None = None
    game_events: list[dict[str, Any]] = []

    if reference.kind == "numeric":
        direct = client.get_event_by_id(reference.value)
        game_events = client.list_events_by_game_id(reference.value)
    else:
        direct = client.get_event_by_slug(reference.value)

    direct_match = _match_from_direct(direct, client) if direct is not None else None
    game_root = _moneyline_root(game_events)
    game_match = (
        ResolvedMatch(root_event=game_root, game_id=game_root.game_id)
        if game_root is not None and game_root.game_id
        else None
    )

    if direct_match and game_match and direct_match.root_event.id != game_match.root_event.id:
        if numeric_preference == "event":
            match = direct_match
        elif numeric_preference == "game":
            match = game_match
        else:
            raise AmbiguousReference(direct_match, game_match)
    else:
        match = game_match or direct_match
    if match is None:
        raise InvalidReference("无法定位该足球比赛的主盘口事件。")
    if allowed_series_ids is not None:
        if not set(match.root_event.series_ids).intersection(allowed_series_ids):
            raise InvalidReference("该比赛不在官方足球赛事目录中。")
    elif not match.root_event.series_slug.startswith("soccer-"):
        raise InvalidReference("第一版仅支持足球比赛。")
    return match


def discover_related_events(
    match: ResolvedMatch, client: GammaResolverClient
) -> list[EventGroup]:
    """Discover every market group associated with a resolved football match."""
    payloads = [
        *client.list_events_by_game_id(match.game_id),
        *client.list_related_events(match.root_event.id, closed=False),
        *client.list_related_events(match.root_event.id, closed=True),
    ]
    groups: dict[str, EventGroup] = {match.root_event.id: match.root_event}
    for payload in payloads:
        event = EventGroup.from_api(payload)
        existing = groups.get(event.id)
        if existing is None:
            groups[event.id] = event
            continue
        markets = {market.id: market for market in existing.markets}
        markets.update({market.id: market for market in event.markets})
        preferred = event if len(event.markets) > len(existing.markets) else existing
        groups[event.id] = replace(preferred, markets=tuple(markets.values()))
    return sorted(groups.values(), key=lambda event: int(event.id))
