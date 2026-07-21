from copy import deepcopy
from datetime import UTC, date, datetime, timedelta

from polymarket_dashboard.backtest import BacktestConfig, StrategyLegConfig
from polymarket_dashboard.history import HistoryFetchResult
from polymarket_dashboard.models import PricePoint
from polymarket_dashboard.strategy_sync import (
    StrategyDataService,
    StrategyScope,
    totals_discovery_scope_key,
)
from polymarket_dashboard.trades import TradeFetchResult

NOW = datetime(2026, 7, 20, 8, tzinfo=UTC)
KICKOFF = datetime(2026, 7, 5, 20, tzinfo=UTC)


def root(event_id: str, game_id: str, title: str, kickoff: datetime) -> dict:
    return {
        "id": event_id,
        "title": title,
        "gameId": game_id,
        "seriesSlug": "premier-league-2026",
        "startTime": kickoff.isoformat(),
        "closed": True,
        "ended": True,
        "score": "2-1",
        "markets": [
            {
                "id": f"moneyline-{event_id}",
                "sportsMarketType": "moneyline",
                "outcomes": '["Yes", "No"]',
                "clobTokenIds": f'["yes-{event_id}", "no-{event_id}"]',
                "enableOrderBook": True,
            }
        ],
    }


def totals_group(
    event_id: str,
    game_id: str,
    title: str,
    kickoff: datetime,
    lines: tuple[float | None, ...],
) -> dict:
    markets = []
    for index, line in enumerate(lines):
        label = f"O/U {line}" if line is not None else "O/U unknown"
        markets.append(
            {
                "id": f"{event_id}-{index}",
                "groupItemTitle": label,
                "sportsMarketType": "totals",
                "line": line,
                "outcomes": '["Under", "Over"]',
                "clobTokenIds": f'["under-{event_id}-{index}", "over-{event_id}-{index}"]',
                "conditionId": f"condition-{event_id}-{index}",
                "enableOrderBook": True,
                "orderPriceMinTickSize": 0.001,
                "closed": True,
                "closedTime": (kickoff + timedelta(hours=3)).isoformat(),
                "outcomePrices": '["0", "1"]',
            }
        )
    return {
        "id": event_id,
        "title": f"{title} - More Markets",
        "gameId": game_id,
        "seriesSlug": "premier-league-2026",
        "startTime": kickoff.isoformat(),
        "closed": True,
        "ended": True,
        "score": "2-1",
        "markets": markets,
    }


class FakeGammaClient:
    def __init__(self, events: list[dict]):
        self.events = events
        self.details = {str(event["id"]): event for event in events}
        self.event_calls = []
        self.detail_calls: list[str] = []

    def list_events_by_series(self, series_ids, *, start_time_min, start_time_max):
        assert series_ids == ["10188"]
        assert start_time_min is not None
        assert start_time_max is not None
        self.event_calls.append((series_ids, start_time_min, start_time_max))
        return deepcopy(self.events)

    def get_event_by_id(self, event_id):
        self.detail_calls.append(event_id)
        return deepcopy(self.details.get(event_id))

    def get_tag_by_slug(self, slug):
        assert slug == "soccer"
        return {"id": "100350"}

    def get_sports_metadata(self):
        return [{"sport": "epl", "series": "10188", "tags": "100350"}]

    def get_series_by_ids(self, series_ids):
        assert series_ids == ["10188"]
        return [
            {
                "id": "10188",
                "title": "Premier League 2026",
                "slug": "premier-league-2026",
                "active": True,
            }
        ]


def empty_history(_series, _start, _end, _closed):
    return HistoryFetchResult(histories={}, failures={})


def empty_trades(_series, _start, _end, _closed):
    return TradeFetchResult(trades={}, failures={})


class RecordingHistory:
    def __init__(self):
        self.series = []

    def __call__(self, series, _start, _end, _closed):
        self.series.extend(series)
        return HistoryFetchResult(
            histories={
                item.token_id: (
                    PricePoint(KICKOFF - timedelta(minutes=60), 0.25),
                )
                for item in series
            },
            failures={},
        )


def scope() -> StrategyScope:
    return StrategyScope(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )


def test_totals_discovery_returns_sorted_union_and_match_coverage():
    second_kickoff = KICKOFF + timedelta(days=1)
    events = [
        root("root-1", "game-1", "Home vs. Away", KICKOFF),
        totals_group("totals-1", "game-1", "Home vs. Away", KICKOFF, (3.5, 2.5)),
        root("root-2", "game-2", "One vs. Two", second_kickoff),
        totals_group("totals-2", "game-2", "One vs. Two", second_kickoff, (2.5,)),
    ]
    gamma = FakeGammaClient(events)
    service = StrategyDataService(gamma, empty_history, empty_trades)

    result = service.discover_totals(scope(), now=NOW)

    assert result.complete is True
    assert result.discovered_matches == 2
    assert [(line.key, line.label) for line in result.lines] == [
        ("2.5", "O/U 2.5"),
        ("3.5", "O/U 3.5"),
    ]
    assert [line.available_matches for line in result.lines] == [2, 1]
    assert [line.total_matches for line in result.lines] == [2, 2]
    assert gamma.detail_calls == ["totals-1", "totals-2"]
    assert result.scope_key == totals_discovery_scope_key(scope())


def test_totals_discovery_reports_invalid_and_duplicate_lines():
    events = [
        root("root-1", "game-1", "Home vs. Away", KICKOFF),
        totals_group(
            "totals-1",
            "game-1",
            "Home vs. Away",
            KICKOFF,
            (2.5, 2.5, None),
        ),
    ]
    service = StrategyDataService(
        FakeGammaClient(events), empty_history, empty_trades
    )

    result = service.discover_totals(scope(), now=NOW)

    assert result.complete is False
    assert any("重复总球数盘口 2.5" in failure for failure in result.failures)
    assert any("缺少有效 line" in failure for failure in result.failures)


def test_totals_discovery_reports_non_unique_outcomes_and_bad_token_mapping():
    events = [
        root("root-1", "game-1", "Home vs. Away", KICKOFF),
        totals_group("totals-1", "game-1", "Home vs. Away", KICKOFF, (2.5, 3.5)),
    ]
    events[1]["markets"][0]["outcomes"] = '["Over", "Over"]'
    events[1]["markets"][1]["clobTokenIds"] = '["under-only"]'
    service = StrategyDataService(
        FakeGammaClient(events), empty_history, empty_trades
    )

    result = service.discover_totals(scope(), now=NOW)

    assert result.complete is False
    assert any("exactly one Over outcome" in item for item in result.failures)
    assert any("outcomes 与 clobTokenIds 数量不一致" in item for item in result.failures)


def test_totals_discovery_prefers_game_id_before_title_time_fallback():
    same_title_wrong_game = totals_group(
        "totals-wrong", "game-x", "Home vs. Away", KICKOFF, (1.5,)
    )
    correct_game = totals_group(
        "totals-right", "game-1", "Different title", KICKOFF, (2.5,)
    )
    events = [
        root("root-1", "game-1", "Home vs. Away", KICKOFF),
        same_title_wrong_game,
        correct_game,
    ]
    gamma = FakeGammaClient(events)
    service = StrategyDataService(gamma, empty_history, empty_trades)

    result = service.discover_totals(scope(), now=NOW)

    assert [line.key for line in result.lines] == ["2.5"]
    assert gamma.detail_calls == ["totals-right"]


def test_totals_discovery_uses_title_time_fallback_without_matching_game_id():
    events = [
        root("root-1", "game-1", "Home vs. Away", KICKOFF),
        totals_group("totals-1", "", "Home vs. Away", KICKOFF, (2.5,)),
    ]
    events[1].pop("gameId")
    service = StrategyDataService(
        FakeGammaClient(events), empty_history, empty_trades
    )

    result = service.discover_totals(scope(), now=NOW)

    assert [line.key for line in result.lines] == ["2.5"]


def test_totals_discovery_surfaces_event_detail_api_failure():
    events = [
        root("root-1", "game-1", "Home vs. Away", KICKOFF),
        totals_group("totals-1", "game-1", "Home vs. Away", KICKOFF, (2.5,)),
    ]
    gamma = FakeGammaClient(events)
    gamma.details.pop("totals-1")
    service = StrategyDataService(gamma, empty_history, empty_trades)

    result = service.discover_totals(scope(), now=NOW)

    assert result.complete is False
    assert any("returned no data" in item for item in result.failures)


def test_totals_sync_uses_selected_official_outcome_tokens_and_labels():
    events = [
        root("root-1", "game-1", "Home vs. Away", KICKOFF),
        totals_group("totals-1", "game-1", "Home vs. Away", KICKOFF, (2.5, 3.5)),
    ]
    history = RecordingHistory()
    service = StrategyDataService(FakeGammaClient(events), history, empty_trades)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
        strategy_kind="totals",
        selected_legs=(
            StrategyLegConfig("2.5", "O/U 2.5", "Over", 300.0),
            StrategyLegConfig("3.5", "O/U 3.5", "Under", 200.0),
        ),
    )

    dataset = service.fetch_dataset(selected, now=NOW)

    assert [item.token_id for item in history.series] == [
        "over-totals-1-0",
        "under-totals-1-1",
    ]
    assert [market.market_key for market in dataset.matches[0].markets] == [
        "2.5",
        "3.5",
    ]
    assert [market.market_label for market in dataset.matches[0].markets] == [
        "O/U 2.5",
        "O/U 3.5",
    ]
    assert [market.outcome_label for market in dataset.matches[0].markets] == [
        "Over",
        "Under",
    ]
    assert [market.settlement_value for market in dataset.matches[0].markets] == [
        1.0,
        0.0,
    ]


def test_totals_discovery_and_sync_share_event_group_cache():
    events = [
        root("root-1", "game-1", "Home vs. Away", KICKOFF),
        totals_group("totals-1", "game-1", "Home vs. Away", KICKOFF, (2.5,)),
    ]
    gamma = FakeGammaClient(events)
    service = StrategyDataService(gamma, empty_history, empty_trades)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
        strategy_kind="totals",
        selected_legs=(StrategyLegConfig("2.5", "O/U 2.5", "Over", 300.0),),
    )

    service.discover_totals(scope(), now=NOW)
    service.fetch_dataset(selected, now=NOW)

    assert len(gamma.event_calls) == 1
