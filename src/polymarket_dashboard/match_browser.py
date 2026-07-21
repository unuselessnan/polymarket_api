"""Official-Gamma match-search and authoritative-detail helpers."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from .models import EventGroup, ResolvedMatch
from .resolver import discover_related_events

SHANGHAI = ZoneInfo("Asia/Shanghai")
MATCH_SEARCH_WINDOW_DAYS = 31
MATCH_SEARCH_WORKERS = 6


class MatchBrowserGammaClient(Protocol):
    """The official Gamma operations needed for match browsing."""

    def list_events_by_series(
        self,
        series_ids: list[str],
        *,
        start_time_min: datetime | None = None,
        start_time_max: datetime | None = None,
    ) -> list[dict[str, Any]]: ...

    def get_event_by_id(self, event_id: str) -> dict[str, Any] | None: ...

    def list_events_by_game_id(self, game_id: str) -> list[dict[str, Any]]: ...

    def list_related_events(
        self, event_id: str, *, closed: bool
    ) -> list[dict[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class MatchSearchScope:
    competition_id: str
    start_date: date
    end_date: date

    def __post_init__(self) -> None:
        competition_id = self.competition_id.strip()
        if not competition_id:
            raise ValueError("competition_id must not be blank")
        if self.start_date > self.end_date:
            raise ValueError("start_date must not be after end_date")
        object.__setattr__(self, "competition_id", competition_id)


@dataclass(frozen=True, slots=True)
class MatchSearchResult:
    scope_key: str
    matches: tuple[EventGroup, ...]
    ignored_events: int


def match_search_scope_key(scope: MatchSearchScope) -> str:
    return f"{scope.competition_id}:{scope.start_date.isoformat()}:{scope.end_date.isoformat()}"


def match_search_bounds(scope: MatchSearchScope) -> tuple[datetime, datetime]:
    start = datetime.combine(scope.start_date, time.min, tzinfo=SHANGHAI).astimezone(UTC)
    end = datetime.combine(
        scope.end_date + timedelta(days=1), time.min, tzinfo=SHANGHAI
    ).astimezone(UTC)
    return start, end


def _match_search_windows(scope: MatchSearchScope) -> tuple[tuple[datetime, datetime], ...]:
    search_start, search_end = match_search_bounds(scope)
    windows: list[tuple[datetime, datetime]] = []
    window_start = search_start
    while window_start < search_end:
        window_end = min(window_start + timedelta(days=MATCH_SEARCH_WINDOW_DAYS), search_end)
        windows.append((window_start, window_end))
        window_start = window_end
    return tuple(windows)


def _is_match_root(event: EventGroup, competition_id: str) -> bool:
    return (
        event.has_market_type("moneyline")
        and event.start_time is not None
        and bool(event.game_id)
        and competition_id in event.series_ids
    )


def _is_preferred(candidate: EventGroup, existing: EventGroup) -> bool:
    candidate_quality = (len(candidate.markets), candidate.volume)
    existing_quality = (len(existing.markets), existing.volume)
    return candidate_quality > existing_quality or (
        candidate_quality == existing_quality and candidate.id < existing.id
    )


def search_matches(
    client: MatchBrowserGammaClient, scope: MatchSearchScope
) -> MatchSearchResult:
    """Fetch and normalize root football matches from official Gamma data."""
    windows = _match_search_windows(scope)

    def fetch_window(window: tuple[datetime, datetime]) -> list[dict[str, Any]]:
        start_time_min, start_time_max = window
        return client.list_events_by_series(
            [scope.competition_id],
            start_time_min=start_time_min,
            start_time_max=start_time_max,
        )

    with ThreadPoolExecutor(max_workers=min(MATCH_SEARCH_WORKERS, len(windows))) as executor:
        window_payloads = executor.map(fetch_window, windows)

    payloads: list[dict[str, Any]] = []
    seen_event_ids: set[str] = set()
    for window_events in window_payloads:
        for payload in window_events:
            event_id = payload.get("id")
            if event_id is not None:
                normalized_event_id = str(event_id)
                if normalized_event_id in seen_event_ids:
                    continue
                seen_event_ids.add(normalized_event_id)
            payloads.append(payload)

    by_game_id: dict[str, EventGroup] = {}
    ignored_events = 0
    search_start, search_end = match_search_bounds(scope)

    for payload in payloads:
        try:
            event = EventGroup.from_api(payload)
        except (KeyError, TypeError, ValueError):
            ignored_events += 1
            continue
        if (
            not _is_match_root(event, scope.competition_id)
            or not search_start <= event.start_time < search_end
        ):
            ignored_events += 1
            continue

        existing = by_game_id.get(event.game_id)
        if existing is None:
            by_game_id[event.game_id] = event
            continue

        ignored_events += 1
        if _is_preferred(event, existing):
            by_game_id[event.game_id] = event

    ordered_matches = sorted(by_game_id.values(), key=lambda event: event.id)
    ordered_matches.sort(key=lambda event: event.start_time, reverse=True)
    matches = tuple(ordered_matches)
    return MatchSearchResult(
        scope_key=match_search_scope_key(scope),
        matches=matches,
        ignored_events=ignored_events,
    )


def match_status(event: EventGroup, now: datetime) -> str:
    if event.ended or event.closed:
        return "已结束"
    if event.start_time is not None and event.start_time > now:
        return "未开始"
    return "进行中"


def paginate_matches(
    matches: tuple[EventGroup, ...], page: int, page_size: int = 20
) -> tuple[tuple[EventGroup, ...], int, int]:
    if page_size <= 0:
        raise ValueError("page_size must be positive")
    page_count = max(1, (len(matches) + page_size - 1) // page_size)
    current_page = min(max(page, 0), page_count - 1)
    start = current_page * page_size
    return matches[start : start + page_size], current_page, page_count


def load_match_detail(
    client: MatchBrowserGammaClient,
    event_id: str,
    expected_game_id: str,
    expected_competition_id: str,
) -> tuple[ResolvedMatch, tuple[EventGroup, ...]]:
    """Reload a selected root event before finding all related event groups."""
    payload = client.get_event_by_id(event_id)
    if payload is None:
        raise RuntimeError(f"Gamma event detail {event_id} returned no data")
    try:
        root_event = EventGroup.from_api(payload)
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Gamma event detail {event_id} is invalid") from error

    if not root_event.has_market_type("moneyline"):
        raise ValueError(f"Gamma event detail {event_id} has no moneyline markets")
    if expected_competition_id not in root_event.series_ids:
        raise ValueError(
            f"Gamma event detail {event_id} is not in expected series "
            f"{expected_competition_id}"
        )
    if not root_event.game_id or root_event.game_id != expected_game_id:
        raise ValueError(f"Gamma event detail {event_id} has an unexpected gameId")

    match = ResolvedMatch(root_event=root_event, game_id=root_event.game_id)
    return match, tuple(discover_related_events(match, client))
