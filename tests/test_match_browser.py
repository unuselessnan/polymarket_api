from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta
from threading import Lock

import pytest

from polymarket_dashboard.match_browser import (
    MatchSearchScope,
    load_match_detail,
    match_search_bounds,
    match_search_scope_key,
    match_status,
    paginate_matches,
    search_matches,
)


def market_payload(market_id: str, *, market_type: str = "moneyline") -> dict[str, object]:
    return {
        "id": market_id,
        "question": market_id,
        "groupItemTitle": market_id,
        "sportsMarketType": market_type,
        "outcomes": '["Yes", "No"]',
        "clobTokenIds": '["yes", "no"]',
        "volumeNum": 1,
        "closed": False,
        "enableOrderBook": True,
    }


def event_payload(
    event_id: str,
    *,
    game_id: str | None = "game-1",
    series_slug: str = "soccer-epl",
    start_time: str | None = "2026-07-01T12:00:00Z",
    volume: float = 100,
    market_types: tuple[str, ...] = ("moneyline",),
    series_ids: tuple[str, ...] = ("competition-1",),
    closed: bool = False,
    ended: bool = False,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": event_id,
        "title": f"Match {event_id}",
        "slug": f"match-{event_id}",
        "seriesSlug": series_slug,
        "series": [{"id": series_id} for series_id in series_ids],
        "closed": closed,
        "ended": ended,
        "volume": volume,
        "markets": [
            market_payload(f"{event_id}-{index}", market_type=market_type)
            for index, market_type in enumerate(market_types)
        ],
    }
    if game_id is not None:
        payload["gameId"] = game_id
    if start_time is not None:
        payload["startTime"] = start_time
    return payload


class FakeGammaClient:
    def __init__(self, *, search_events=None, events_by_id=None, game_events=None, related=None):
        self.search_events = search_events or []
        self.events_by_id = events_by_id or {}
        self.game_events = game_events or {}
        self.related = related or {}
        self.series_calls: list[tuple[list[str], datetime, datetime]] = []
        self.related_calls: list[tuple[str, bool]] = []

    def list_events_by_series(self, series_ids, *, start_time_min=None, start_time_max=None):
        self.series_calls.append((series_ids, start_time_min, start_time_max))
        return self.search_events

    def get_event_by_id(self, event_id):
        return self.events_by_id.get(event_id)

    def list_events_by_game_id(self, game_id):
        return self.game_events.get(game_id, [])

    def list_related_events(self, event_id, *, closed):
        self.related_calls.append((event_id, closed))
        return self.related.get(event_id, [])


def test_scope_validates_competition_and_inclusive_date_order():
    with pytest.raises(ValueError, match="competition"):
        MatchSearchScope("   ", date(2026, 7, 1), date(2026, 7, 1))
    with pytest.raises(ValueError, match="start"):
        MatchSearchScope("123", date(2026, 7, 2), date(2026, 7, 1))


def test_scope_key_is_deterministic_and_bounds_cover_full_shanghai_dates():
    scope = MatchSearchScope(" 123 ", date(2026, 7, 1), date(2026, 7, 3))

    assert scope.competition_id == "123"
    assert match_search_scope_key(scope) == "123:2026-07-01:2026-07-03"
    assert match_search_bounds(scope) == (
        datetime(2026, 6, 30, 16, tzinfo=UTC),
        datetime(2026, 7, 3, 16, tzinfo=UTC),
    )


def test_search_matches_uses_official_bounds_filters_deduplicates_and_sorts():
    scope = MatchSearchScope("competition-1", date(2026, 7, 1), date(2026, 7, 3))
    fewer_markets = event_payload("z-event", game_id="same", volume=999)
    more_markets = event_payload(
        "a-event", game_id="same", volume=1, market_types=("moneyline", "spreads")
    )
    lower_volume = event_payload("c-event", game_id="volume", volume=1)
    higher_volume = event_payload("b-event", game_id="volume", volume=2)
    later = event_payload("later", game_id="later", start_time="2026-07-03T12:00:00Z")
    client = FakeGammaClient(
        search_events=[
            fewer_markets,
            more_markets,
            lower_volume,
            higher_volume,
            later,
            event_payload("non-moneyline", market_types=("totals",)),
            event_payload("no-start", start_time=None),
            event_payload("no-game", game_id=None),
        ]
    )

    result = search_matches(client, scope)

    assert client.series_calls == [
        (
            ["competition-1"],
            datetime(2026, 6, 30, 16, tzinfo=UTC),
            datetime(2026, 7, 3, 16, tzinfo=UTC),
        )
    ]
    assert result.scope_key == "competition-1:2026-07-01:2026-07-03"
    assert [match.id for match in result.matches] == ["later", "a-event", "b-event"]
    assert result.ignored_events == 5


def test_search_matches_splits_long_ranges_and_deduplicates_window_boundaries():
    scope = MatchSearchScope("competition-1", date(2026, 1, 1), date(2026, 3, 5))
    client = FakeGammaClient(
        search_events=[event_payload("only-match", start_time="2026-02-01T12:00:00Z")]
    )

    result = search_matches(client, scope)

    calls = sorted(client.series_calls, key=lambda call: call[1])
    full_start, full_end = match_search_bounds(scope)
    assert len(calls) > 1
    assert calls[0][1] == full_start
    assert calls[-1][2] == full_end
    assert all(end - start <= timedelta(days=31) for _, start, end in calls)
    assert all(
        current[2] == following[1]
        for current, following in zip(calls[:-1], calls[1:], strict=True)
    )
    assert [match.id for match in result.matches] == ["only-match"]
    assert result.ignored_events == 0


def test_search_matches_fetches_date_windows_concurrently():
    class ConcurrentClient(FakeGammaClient):
        def __init__(self):
            super().__init__()
            self.active_calls = 0
            self.max_active_calls = 0
            self.lock = Lock()

        def list_events_by_series(
            self, series_ids, *, start_time_min=None, start_time_max=None
        ):
            with self.lock:
                self.active_calls += 1
                self.max_active_calls = max(self.max_active_calls, self.active_calls)
            time.sleep(0.05)
            with self.lock:
                self.active_calls -= 1
            return []

    client = ConcurrentClient()

    search_matches(
        client,
        MatchSearchScope("competition-1", date(2026, 1, 1), date(2026, 3, 5)),
    )

    assert client.max_active_calls >= 2


def test_search_matches_does_not_drop_fractional_seconds_between_windows():
    scope = MatchSearchScope("competition-1", date(2026, 1, 1), date(2026, 3, 5))
    search_start, _ = match_search_bounds(scope)
    event_time = search_start + timedelta(days=31) - timedelta(microseconds=500_000)
    event = event_payload("fractional", start_time=event_time.isoformat())

    class BoundaryClient(FakeGammaClient):
        def list_events_by_series(
            self, series_ids, *, start_time_min=None, start_time_max=None
        ):
            if start_time_min <= event_time <= start_time_max:
                return [event]
            return []

    result = search_matches(BoundaryClient(), scope)

    assert [match.id for match in result.matches] == ["fractional"]


def test_search_matches_post_filters_the_exclusive_end_of_the_shanghai_range():
    scope = MatchSearchScope("competition-1", date(2026, 7, 1), date(2026, 7, 3))
    _, search_end = match_search_bounds(scope)
    inside = event_payload(
        "inside",
        game_id="inside",
        start_time=(search_end - timedelta(microseconds=1)).isoformat(),
    )
    outside = event_payload(
        "outside",
        game_id="outside",
        start_time=search_end.isoformat(),
    )
    client = FakeGammaClient(search_events=[inside, outside])

    result = search_matches(client, scope)

    assert [match.id for match in result.matches] == ["inside"]
    assert result.ignored_events == 1


def test_search_matches_uses_event_id_as_deterministic_duplicate_tiebreaker():
    client = FakeGammaClient(
        search_events=[
            event_payload("z-event", game_id="same", volume=1),
            event_payload("a-event", game_id="same", volume=1),
        ]
    )

    result = search_matches(
        client,
        MatchSearchScope("competition-1", date(2026, 7, 1), date(2026, 7, 1)),
    )

    assert [match.id for match in result.matches] == ["a-event"]
    assert result.ignored_events == 1


def test_search_matches_accepts_official_soccer_series_without_soccer_prefix():
    client = FakeGammaClient(
        search_events=[event_payload("100", series_slug="premier-league-2026")]
    )

    result = search_matches(
        client,
        MatchSearchScope("competition-1", date(2026, 7, 1), date(2026, 7, 1)),
    )

    assert [match.id for match in result.matches] == ["100"]
    assert result.ignored_events == 0


def test_search_matches_sorts_equal_kickoffs_by_nonnumeric_event_id_ascending():
    client = FakeGammaClient(
        search_events=[
            event_payload("z-event", game_id="game-z"),
            event_payload("a-event", game_id="game-a"),
        ]
    )

    result = search_matches(
        client,
        MatchSearchScope("competition-1", date(2026, 7, 1), date(2026, 7, 1)),
    )

    assert [match.id for match in result.matches] == ["a-event", "z-event"]


def test_search_matches_rejects_event_outside_selected_official_series():
    client = FakeGammaClient(
        search_events=[event_payload("100", series_ids=("basketball-nba",))]
    )

    result = search_matches(
        client,
        MatchSearchScope("competition-1", date(2026, 7, 1), date(2026, 7, 1)),
    )

    assert result.matches == ()
    assert result.ignored_events == 1


def test_search_matches_counts_malformed_payload_as_ignored_and_propagates_api_errors():
    scope = MatchSearchScope("competition-1", date(2026, 7, 1), date(2026, 7, 1))
    client = FakeGammaClient(search_events=[{"title": "missing id"}])

    assert search_matches(client, scope).ignored_events == 1

    class FailingClient(FakeGammaClient):
        def list_events_by_series(self, series_ids, *, start_time_min=None, start_time_max=None):
            raise RuntimeError("Gamma unavailable")

    with pytest.raises(RuntimeError, match="Gamma unavailable"):
        search_matches(FailingClient(), scope)


def test_match_status_prioritizes_closed_and_ended_then_kickoff():
    now = datetime(2026, 7, 4, 12, tzinfo=UTC)

    future = event_group(event_payload("future", start_time="2026-07-04T12:01:00Z"))
    live = event_group(event_payload("live", start_time="2026-07-04T12:00:00Z"))
    closed = event_group(
        event_payload("closed", closed=True, start_time="2026-07-04T12:01:00Z")
    )
    ended = event_group(
        event_payload("ended", ended=True, start_time="2026-07-04T12:01:00Z")
    )

    assert match_status(future, now) == "未开始"
    assert match_status(live, now) == "进行中"
    assert match_status(closed, now) == "已结束"
    assert match_status(ended, now) == "已结束"


def test_paginate_matches_clamps_page_and_always_reports_at_least_one_page():
    matches = tuple(
        event_group(event_payload(str(index), game_id=str(index)))
        for index in range(21)
    )

    first, first_page, page_count = paginate_matches(matches, -4)
    last, last_page, last_page_count = paginate_matches(matches, 99)
    empty, empty_page, empty_page_count = paginate_matches((), 4)

    assert ([item.id for item in first], first_page, page_count) == (
        [str(i) for i in range(20)],
        0,
        2,
    )
    assert ([item.id for item in last], last_page, last_page_count) == (["20"], 1, 2)
    assert (empty, empty_page, empty_page_count) == ((), 0, 1)


def test_load_match_detail_refreshes_root_and_discovers_related_event_groups():
    refreshed = event_payload("100", game_id="game-1", market_types=("moneyline", "spreads"))
    child = event_payload("101", game_id="game-1", market_types=("soccer_exact_score",))
    client = FakeGammaClient(
        events_by_id={"100": refreshed},
        game_events={"game-1": [refreshed, child]},
        related={"100": [child]},
    )

    match, groups = load_match_detail(client, "100", "game-1", "competition-1")

    assert match.root_event.id == "100"
    assert match.game_id == "game-1"
    assert [group.id for group in groups] == ["100", "101"]
    assert client.related_calls == [("100", False), ("100", True)]


def test_load_match_detail_accepts_official_soccer_series_without_soccer_prefix():
    refreshed = event_payload("100", series_slug="premier-league-2026")
    client = FakeGammaClient(
        events_by_id={"100": refreshed},
        game_events={"game-1": [refreshed]},
    )

    match, groups = load_match_detail(client, "100", "game-1", "competition-1")

    assert match.root_event.series_slug == "premier-league-2026"
    assert [group.id for group in groups] == ["100"]


@pytest.mark.parametrize(
    ("payload", "expected_game_id", "message"),
    [
        (None, "game-1", "no data"),
        (event_payload("root", market_types=("totals",)), "game-1", "moneyline"),
        (event_payload("root", game_id=None), "game-1", "gameId"),
        (event_payload("root", game_id="different"), "game-1", "gameId"),
        (event_payload("root", series_ids=("basketball-nba",)), "game-1", "series"),
    ],
)
def test_load_match_detail_rejects_missing_or_invalid_authoritative_event(
    payload, expected_game_id, message
):
    client = FakeGammaClient(events_by_id={"root": payload})

    with pytest.raises((RuntimeError, ValueError), match=message):
        load_match_detail(client, "root", expected_game_id, "competition-1")


def event_group(payload):
    from polymarket_dashboard.models import EventGroup

    return EventGroup.from_api(payload)
