from copy import deepcopy

import pytest

from polymarket_dashboard.resolver import (
    AmbiguousReference,
    InvalidReference,
    discover_related_events,
    resolve_match_reference,
)


def event_payload(
    event_id: str,
    title: str,
    *,
    game_id: str | None = "90086997",
    market_type: str = "moneyline",
    series_slug: str = "soccer-fifwc",
):
    return {
        "id": event_id,
        "title": title,
        "slug": f"event-{event_id}",
        "gameId": game_id,
        "seriesSlug": series_slug,
        "startTime": "2026-07-05T20:00:00Z",
        "finishedTimestamp": "2026-07-05T22:04:23Z",
        "closed": True,
        "ended": True,
        "score": "1-2",
        "volume": 1000,
        "markets": [
            {
                "id": f"market-{event_id}",
                "question": title,
                "groupItemTitle": title,
                "sportsMarketType": market_type,
                "outcomes": '["Yes", "No"]',
                "clobTokenIds": f'["yes-{event_id}", "no-{event_id}"]',
                "volumeNum": 1000,
                "closed": True,
                "enableOrderBook": True,
                "startDate": "2026-07-01T10:00:00Z",
                "closedTime": "2026-07-05T22:15:43Z",
            }
        ],
    }


class FakeGammaClient:
    def __init__(
        self,
        *,
        events_by_id=None,
        events_by_slug=None,
        game_events=None,
        search_results=None,
        related_events=None,
    ):
        self.events_by_id = events_by_id or {}
        self.events_by_slug = events_by_slug or {}
        self.game_events = game_events or {}
        self.search_results = search_results or []
        self.related_events = related_events or {}
        self.related_calls = []

    def get_event_by_id(self, event_id):
        return self.events_by_id.get(event_id)

    def get_event_by_slug(self, slug):
        return self.events_by_slug.get(slug)

    def list_events_by_game_id(self, game_id):
        return self.game_events.get(game_id, [])

    def search_events(self, title, *, closed):
        return self.search_results

    def list_related_events(self, event_id, *, closed):
        self.related_calls.append(closed)
        return self.related_events.get(event_id, [])


def test_resolve_game_id_selects_moneyline_root_event():
    root = event_payload("654615", "Brazil vs. Norway")
    exact = event_payload(
        "654635",
        "Brazil vs. Norway - Exact Score",
        market_type="soccer_exact_score",
    )
    client = FakeGammaClient(game_events={"90086997": [exact, root]})

    match = resolve_match_reference("90086997", client)

    assert match.root_event.id == "654615"
    assert match.game_id == "90086997"
    assert match.score == "1-2"


def test_resolve_child_event_without_game_id_backtracks_to_moneyline_root():
    root = event_payload("654615", "Brazil vs. Norway")
    corners = event_payload(
        "660098",
        "Brazil vs. Norway - Total Corners",
        game_id=None,
        market_type="total_corners",
    )
    client = FakeGammaClient(
        events_by_id={"660098": corners},
        search_results=[corners, root],
    )

    match = resolve_match_reference("660098", client)

    assert match.root_event.id == "654615"
    assert match.game_id == "90086997"


def test_resolve_numeric_reference_reports_event_and_game_id_conflict():
    event_match = event_payload("654615", "Brazil vs. Norway")
    game_match = event_payload("999999", "Another football match", game_id="654615")
    client = FakeGammaClient(
        events_by_id={"654615": event_match},
        game_events={"654615": [game_match], "90086997": [event_match]},
    )

    with pytest.raises(AmbiguousReference) as exc_info:
        resolve_match_reference("654615", client)

    assert exc_info.value.event_match.root_event.id == "654615"
    assert exc_info.value.game_match.root_event.id == "999999"
    assert resolve_match_reference(
        "654615", client, numeric_preference="event"
    ).root_event.id == "654615"


def test_discover_related_events_unions_game_and_parent_results_without_duplicates():
    root = event_payload("654615", "Brazil vs. Norway")
    exact = event_payload(
        "654635",
        "Brazil vs. Norway - Exact Score",
        market_type="soccer_exact_score",
    )
    corners = event_payload(
        "660098",
        "Brazil vs. Norway - Total Corners",
        game_id=None,
        market_type="total_corners",
    )
    client = FakeGammaClient(
        game_events={"90086997": [root, exact]},
        related_events={"654615": [root, exact, corners]},
    )
    match = resolve_match_reference("90086997", client)

    groups = discover_related_events(match, client)

    assert [group.id for group in groups] == ["654615", "654635", "660098"]
    assert sum(len(group.markets) for group in groups) == 3
    assert client.related_calls == [False, True]


def test_discover_related_events_merges_market_ids_from_duplicate_event_payloads():
    root = event_payload("654615", "Brazil vs. Norway")
    exact_from_game = event_payload(
        "654635",
        "Brazil vs. Norway - Exact Score",
        market_type="soccer_exact_score",
    )
    exact_from_parent = deepcopy(exact_from_game)
    exact_from_parent["markets"][0]["id"] = "market-extra-score"
    exact_from_parent["markets"][0]["groupItemTitle"] = "Any Other Score"
    client = FakeGammaClient(
        game_events={"90086997": [root, exact_from_game]},
        related_events={"654615": [exact_from_parent]},
    )

    groups = discover_related_events(resolve_match_reference("90086997", client), client)
    exact = next(group for group in groups if group.id == "654635")

    assert [market.id for market in exact.markets] == [
        "market-654635",
        "market-extra-score",
    ]


def test_resolve_match_rejects_non_soccer_event():
    root = event_payload(
        "777777",
        "Basketball final",
        game_id="445566",
        series_slug="basketball-nba",
    )
    client = FakeGammaClient(game_events={"445566": [root]})

    with pytest.raises(InvalidReference, match="足球"):
        resolve_match_reference("445566", client)


def test_allowed_official_series_overrides_legacy_soccer_slug_heuristic():
    premier_league = event_payload(
        "101", "Premier League match", series_slug="premier-league-2026"
    )
    premier_league["series"] = [{"id": "10188"}]
    client = FakeGammaClient(game_events={"90086997": [premier_league]})

    match = resolve_match_reference(
        "90086997", client, allowed_series_ids=frozenset({"10188"})
    )

    assert match.root_event.id == "101"


def test_allowed_official_series_rejects_a_root_outside_the_catalog():
    premier_league = event_payload(
        "101", "Premier League match", series_slug="premier-league-2026"
    )
    premier_league["series"] = [{"id": "10188"}]
    client = FakeGammaClient(game_events={"90086997": [premier_league]})

    with pytest.raises(InvalidReference, match="官方足球赛事目录"):
        resolve_match_reference(
            "90086997", client, allowed_series_ids=frozenset({"other-series"})
        )


def test_ambiguous_numeric_preference_still_validates_selected_official_series():
    event_root = event_payload("111", "Allowed match", game_id="event-game")
    event_root["series"] = [{"id": "allowed"}]
    game_root = event_payload("222", "Disallowed match", game_id="111")
    game_root["series"] = [{"id": "disallowed"}]
    client = FakeGammaClient(
        events_by_id={"111": event_root},
        game_events={"event-game": [event_root], "111": [game_root]},
    )

    allowed = resolve_match_reference(
        "111",
        client,
        numeric_preference="event",
        allowed_series_ids=frozenset({"allowed"}),
    )

    assert allowed.root_event.id == "111"
    with pytest.raises(InvalidReference, match="官方足球赛事目录"):
        resolve_match_reference(
            "111",
            client,
            numeric_preference="game",
            allowed_series_ids=frozenset({"allowed"}),
        )
