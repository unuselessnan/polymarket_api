from dataclasses import replace
from datetime import UTC, datetime

from polymarket_dashboard.dashboard import (
    build_market_series,
    choose_default_group,
    choose_default_market_type,
    default_selected_market_ids,
    history_window,
    markets_for_type,
)
from polymarket_dashboard.models import EventGroup


def market(
    market_id,
    market_type,
    volume,
    *,
    outcomes='["Yes", "No"]',
    tokens=None,
    line=None,
):
    return {
        "id": market_id,
        "question": market_id,
        "groupItemTitle": market_id,
        "sportsMarketType": market_type,
        "outcomes": outcomes,
        "clobTokenIds": tokens or f'["primary-{market_id}", "reverse-{market_id}"]',
        "line": line,
        "volumeNum": volume,
        "closed": True,
        "enableOrderBook": True,
        "startDate": "2026-07-01T10:00:00Z",
        "closedTime": "2026-07-05T22:15:43Z",
    }


def group(event_id, title, markets):
    return EventGroup.from_api(
        {
            "id": event_id,
            "title": title,
            "slug": f"event-{event_id}",
            "gameId": "90086997",
            "seriesSlug": "soccer-fifwc",
            "startTime": "2026-07-05T20:00:00Z",
            "closed": True,
            "markets": markets,
        }
    )


def test_dashboard_defaults_to_exact_score_and_highest_volume_market_type():
    root = group("654615", "Brazil vs. Norway", [market("moneyline", "moneyline", 100)])
    exact = group(
        "654635",
        "Brazil vs. Norway - Exact Score",
        [market("1-2", "soccer_exact_score", 300)],
    )
    more = group(
        "654708",
        "Brazil vs. Norway - More Markets",
        [market("spread", "spreads", 50), market("total", "totals", 200)],
    )

    assert choose_default_group([root, more, exact]).id == "654635"
    assert choose_default_market_type(more) == "totals"


def test_default_exact_score_selection_uses_requested_available_scores_in_api_order():
    exact = group(
        "654635",
        "Brazil vs. Norway - Exact Score",
        [
            market("1-2", "soccer_exact_score", 1),
            market("0-1", "soccer_exact_score", 1),
            market("2-0", "soccer_exact_score", 1),
            market("0-0", "soccer_exact_score", 1),
            market("3-3", "soccer_exact_score", 1),
        ],
    )

    assert default_selected_market_ids(exact.markets, "soccer_exact_score") == (
        "0-1",
        "2-0",
        "0-0",
    )


def test_default_exact_score_selection_falls_back_when_no_score_is_recognized():
    exact = group(
        "654635",
        "Brazil vs. Norway - Exact Score",
        [market("Any Other Score", "soccer_exact_score", 1)],
    )

    assert default_selected_market_ids(exact.markets, "soccer_exact_score") == (
        "Any Other Score",
    )


def test_default_selection_keeps_all_non_exact_markets():
    totals = group(
        "654700",
        "Brazil vs. Norway - Totals",
        [market("Over 2.5", "totals", 1), market("Under 2.5", "totals", 1)],
    )

    assert default_selected_market_ids(totals.markets, "totals") == (
        "Over 2.5",
        "Under 2.5",
    )


def test_build_market_series_maps_selected_markets_to_primary_or_reverse_outcome():
    exact = group(
        "654635",
        "Brazil vs. Norway - Exact Score",
        [market("0-0", "soccer_exact_score", 100), market("1-2", "soccer_exact_score", 300)],
    )

    primary = build_market_series(
        exact,
        market_type="soccer_exact_score",
        selected_market_ids=("1-2",),
        outcome_label="Yes",
    )
    reverse = build_market_series(
        exact,
        market_type="soccer_exact_score",
        selected_market_ids=("1-2",),
        outcome_label="No",
    )

    assert [item.token_id for item in primary] == ["primary-1-2"]
    assert [item.token_id for item in reverse] == ["reverse-1-2"]


def test_totals_series_resolves_outcome_by_name_and_sorts_numeric_lines():
    totals = group(
        "654700",
        "Brazil vs. Norway - More Markets",
        [
            market(
                "line-3.5", "totals", 1, outcomes='["Under", "Over"]',
                tokens='["under-3.5", "over-3.5"]', line=3.5,
            ),
            market(
                "line-2.5", "totals", 1, outcomes='["Over", "Under"]',
                tokens='["over-2.5", "under-2.5"]', line=2.5,
            ),
        ],
    )

    ordered = markets_for_type(totals, "totals")
    series = build_market_series(
        totals,
        market_type="totals",
        selected_market_ids=("line-3.5", "line-2.5"),
        outcome_label="Under",
    )

    assert [item.line for item in ordered] == [2.5, 3.5]
    assert [item.token_id for item in series] == ["under-2.5", "under-3.5"]
    assert [item.label for item in series] == [
        "line-2.5 · Under",
        "line-3.5 · Under",
    ]


def test_history_window_runs_from_thirty_minutes_before_kickoff_to_final_whistle():
    exact = group(
        "654635",
        "Brazil vs. Norway - Exact Score",
        [market("0-0", "soccer_exact_score", 100), market("1-2", "soccer_exact_score", 300)],
    )

    window = history_window(
        exact,
        selected_market_ids=("0-0", "1-2"),
        now=datetime(2026, 7, 17, tzinfo=UTC),
        kickoff=datetime(2026, 7, 5, 20, tzinfo=UTC),
        finished=datetime(2026, 7, 5, 22, 4, 23, tzinfo=UTC),
        match_closed=True,
    )

    assert window == (
        int(datetime(2026, 7, 5, 19, 30, tzinfo=UTC).timestamp()),
        int(datetime(2026, 7, 5, 22, 4, 23, tzinfo=UTC).timestamp()),
    )


def test_history_window_for_live_match_ends_at_current_time():
    exact = group(
        "654635",
        "Brazil vs. Norway - Exact Score",
        [market("1-2", "soccer_exact_score", 300)],
    )
    now = datetime(2026, 7, 5, 21, 12, tzinfo=UTC)

    window = history_window(
        exact,
        selected_market_ids=("1-2",),
        now=now,
        kickoff=datetime(2026, 7, 5, 20, tzinfo=UTC),
        finished=None,
        match_closed=False,
    )

    assert window == (
        int(datetime(2026, 7, 5, 19, 30, tzinfo=UTC).timestamp()),
        int(now.timestamp()),
    )


def test_history_window_falls_back_to_selected_market_times():
    exact = replace(
        group(
            "654635",
            "Brazil vs. Norway - Exact Score",
            [market("1-2", "soccer_exact_score", 300)],
        ),
        start_time=None,
        finished_time=None,
    )

    window = history_window(
        exact,
        selected_market_ids=("1-2",),
        now=datetime(2026, 7, 17, tzinfo=UTC),
        kickoff=None,
        finished=None,
        match_closed=True,
    )

    assert window == (
        int(datetime(2026, 7, 1, 10, tzinfo=UTC).timestamp()),
        int(datetime(2026, 7, 5, 22, 15, 43, tzinfo=UTC).timestamp()),
    )


def test_history_window_is_empty_before_the_thirty_minute_pre_match_window():
    exact = group(
        "654635",
        "Brazil vs. Norway - Exact Score",
        [market("1-2", "soccer_exact_score", 300)],
    )

    window = history_window(
        exact,
        selected_market_ids=("1-2",),
        now=datetime(2026, 7, 5, 18, 30, tzinfo=UTC),
        kickoff=datetime(2026, 7, 5, 20, tzinfo=UTC),
        finished=None,
        match_closed=False,
    )

    assert window is None
