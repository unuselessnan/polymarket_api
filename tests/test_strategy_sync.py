from copy import deepcopy
from datetime import UTC, date, datetime, timedelta

import pytest

from polymarket_dashboard.backtest import (
    EXACT_SCORE_KEYS,
    BacktestConfig,
    StrategyLegConfig,
)
from polymarket_dashboard.history import HistoryFetchResult
from polymarket_dashboard.models import PricePoint, TradePoint
from polymarket_dashboard.strategy_sync import StrategyDataService, sync_scope_key
from polymarket_dashboard.trades import TradeFetchResult, TradeQuality

NOW = datetime(2026, 7, 17, 8, tzinfo=UTC)
KICKOFF = datetime(2026, 7, 5, 20, tzinfo=UTC)


def legs(*scores: str, outcomes: dict[str, str] | None = None):
    chosen = outcomes or {}
    return tuple(
        StrategyLegConfig(score, score, chosen.get(score, "Yes"), 300.0)
        for score in scores
    )


class FakeGammaClient:
    def __init__(self):
        self.metadata_calls = 0
        self.event_calls = []
        self.event_detail_calls = []
        self.event_details = {}
        self.events = []

    def get_tag_by_slug(self, slug):
        self.metadata_calls += 1
        assert slug == "soccer"
        return {"id": "100350", "slug": "soccer"}

    def get_sports_metadata(self):
        self.metadata_calls += 1
        return [
            {"sport": "epl", "series": "10188", "tags": "1,100350"},
            {"sport": "nba", "series": "10345", "tags": "1,745"},
        ]

    def get_series_by_ids(self, series_ids):
        self.metadata_calls += 1
        all_series = [
            {
                "id": "10188",
                "title": "Premier League 2025",
                "slug": "premier-league-2025",
                "startDate": "2025-08-15T00:00:00Z",
                "active": True,
            },
            {"id": "10345", "title": "NBA", "slug": "nba"},
        ]
        return [item for item in all_series if item["id"] in series_ids]

    def list_events_by_series(self, series_ids, *, start_time_min, start_time_max):
        self.event_calls.append((series_ids, start_time_min, start_time_max))
        return self.events

    def get_event_by_id(self, event_id):
        self.event_detail_calls.append(event_id)
        if event_id in self.event_details:
            if isinstance(self.event_details[event_id], Exception):
                raise self.event_details[event_id]
            return deepcopy(self.event_details[event_id])
        return next(
            (
                deepcopy(event)
                for event in self.events
                if str(event["id"]) == str(event_id)
            ),
            None,
        )


def empty_history(_series, _start_ts, _end_ts, _closed):
    return HistoryFetchResult(histories={}, failures={})


def empty_trades(series, _start_ts, _end_ts, _closed):
    return TradeFetchResult(
        trades={item.token_id: () for item in series}, failures={}
    )


def test_competition_catalog_is_dynamic_and_reused_in_session_for_twenty_four_hours():
    gamma = FakeGammaClient()
    service = StrategyDataService(gamma, empty_history, empty_trades)

    first = service.load_competitions(now=NOW)
    second = service.load_competitions(now=NOW + timedelta(hours=1))

    assert [(item.series_id, item.title) for item in first] == [
        ("10188", "Premier League 2025")
    ]
    assert second == first
    assert gamma.metadata_calls == 3


def event_payloads(*, ended=True, closed=True):
    root = {
        "id": "636329",
        "title": "United States vs. Bosnia and Herzegovina",
        "slug": "usa-bih",
        "gameId": "90086987",
        "seriesSlug": "premier-league-2025",
        "startTime": KICKOFF.isoformat(),
        "finishedTimestamp": (
            (KICKOFF + timedelta(hours=2)).isoformat() if ended else None
        ),
        "closed": closed,
        "ended": ended,
        "score": "1-0" if ended else None,
        "markets": [
            {
                "id": "moneyline",
                "sportsMarketType": "moneyline",
                "outcomes": '["USA", "Bosnia"]',
                "clobTokenIds": '["home", "away"]',
                "enableOrderBook": True,
                "orderPriceMinTickSize": 0.001,
            }
        ],
    }
    exact_markets = []
    for index, score in enumerate(EXACT_SCORE_KEYS):
        settlement = 1 if score == "1-0" else 0
        label = "Exact Score: Any Other Score" if score == "other" else score
        exact_markets.append(
            {
                "id": f"market-{score}",
                "question": f"Will the score be {label}?",
                "groupItemTitle": label,
                "sportsMarketType": "soccer_exact_score",
                "conditionId": f"condition-{score}",
                "outcomes": '["Yes", "No"]',
                "clobTokenIds": f'["token-{score}", "no-{score}"]',
                "outcomePrices": f'["{settlement}", "{1 - settlement}"]',
                "closed": closed,
                "closedTime": (
                    (KICKOFF + timedelta(hours=3, minutes=index)).isoformat()
                    if closed
                    else None
                ),
                "enableOrderBook": True,
                "orderPriceMinTickSize": 0.001,
            }
        )
    exact = {
        "id": "636345",
        "title": "United States vs. Bosnia and Herzegovina - Exact Score",
        "slug": "usa-bih-exact-score",
        "gameId": "90086987",
        "seriesSlug": "premier-league-2025",
        "startTime": KICKOFF.isoformat(),
        "finishedTimestamp": (
            (KICKOFF + timedelta(hours=2)).isoformat() if ended else None
        ),
        "closed": closed,
        "ended": ended,
        "score": "1-0" if ended else None,
        "markets": exact_markets,
    }
    return [root, exact]


class RecordingHistoryLoader:
    def __init__(self):
        self.calls = []

    def __call__(self, series, start_ts, end_ts, closed):
        self.calls.append((series, start_ts, end_ts, closed))
        return HistoryFetchResult(
            histories={
                item.token_id: (
                    PricePoint(KICKOFF - timedelta(minutes=60), 0.1),
                    PricePoint(KICKOFF - timedelta(minutes=30), 0.3),
                )
                for item in series
            },
            failures={},
        )


class RecordingTradeLoader:
    def __init__(self):
        self.calls = []

    def __call__(self, series, start_ts, end_ts, closed):
        token_ids = tuple(item.token_id for item in series)
        self.calls.append((token_ids, start_ts, end_ts, closed))
        return TradeFetchResult(
            trades={
                token_id: (
                    TradePoint(
                        KICKOFF - timedelta(minutes=30),
                        0.3,
                        "BUY",
                        100.0,
                        f"trade-{token_id}",
                    ),
                )
                for token_id in token_ids
            },
            failures={},
            quality={
                token_id: TradeQuality(
                    raw_market_rows=5,
                    selected_token_rows=4,
                    accepted_buy_rows=1,
                    ignored_sell_rows=2,
                    ignored_other_token_rows=1,
                    rejected_neutral_rows=1,
                )
                for token_id in token_ids
            },
        )


def test_sync_scope_key_includes_selected_market_legs():
    first = BacktestConfig(competition_ids=("10188",), date_mode="season")
    second = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_legs=legs("1-0", "0-1", "other"),
        total_match_stake=30,
    )

    assert sync_scope_key(first) != sync_scope_key(second)
    assert "1-0:Yes:300" in sync_scope_key(first)
    assert "other" in sync_scope_key(second)


def test_sync_scope_key_changes_when_a_selected_outcome_changes():
    selected_yes = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_legs=legs("1-0"),
        total_match_stake=10,
    )
    selected_no = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_legs=legs("1-0", outcomes={"1-0": "No"}),
        total_match_stake=10,
    )

    assert sync_scope_key(selected_yes) != sync_scope_key(selected_no)
    assert "1-0:Yes" in sync_scope_key(selected_yes)
    assert "1-0:No" in sync_scope_key(selected_no)


def test_fetch_dataset_reads_everything_directly_without_a_repository():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    history = RecordingHistoryLoader()
    trades = RecordingTradeLoader()
    service = StrategyDataService(gamma, history, trades)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    first = service.fetch_dataset(selected, now=NOW)
    second = service.fetch_dataset(selected, now=NOW + timedelta(minutes=1))

    assert first.scope_key == sync_scope_key(selected)
    assert first.report.downloaded_price_points == 4
    assert first.report.downloaded_trade_points == 2
    assert first.report.raw_trade_rows == 10
    assert first.report.selected_token_trade_rows == 8
    assert first.report.ignored_sell_trade_rows == 4
    assert first.report.ignored_other_token_trade_rows == 2
    assert first.report.rejected_neutral_trade_points == 2
    assert first.open_matches == 0
    assert len(first.matches) == 1
    assert {market.market_key for market in first.matches[0].markets} == {"1-0", "0-1"}
    assert {market.min_tick_size for market in first.matches[0].markets} == {0.001}
    assert {market.trade_raw_market_rows for market in first.matches[0].markets} == {5}
    assert {market.trade_accepted_buy_rows for market in first.matches[0].markets} == {1}
    assert len(history.calls) == 2
    assert len(trades.calls) == 2
    assert gamma.event_detail_calls == ["636345", "636345"]
    assert [market.prices for market in second.matches[0].markets] == [
        market.prices for market in first.matches[0].markets
    ]


def test_fetch_dataset_maps_unique_yes_outcome_when_gamma_orders_no_first():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    exact = gamma.events[1]
    selected_market = next(
        market for market in exact["markets"] if market["groupItemTitle"] == "1-0"
    )
    selected_market["outcomes"] = '["No", "Yes"]'
    selected_market["clobTokenIds"] = '["no-1-0", "token-1-0"]'
    selected_market["outcomePrices"] = '["0", "1"]'
    history = RecordingHistoryLoader()
    service = StrategyDataService(gamma, history, RecordingTradeLoader())
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
        selected_legs=legs("1-0"),
        total_match_stake=10,
    )

    dataset = service.fetch_dataset(selected, now=NOW)

    requested_series = history.calls[0][0]
    assert requested_series[0].outcome_index == 1
    assert requested_series[0].outcome_label == "Yes"
    assert requested_series[0].token_id == "token-1-0"
    assert dataset.matches[0].markets[0].settlement_value == 1.0


def test_fetch_dataset_maps_selected_no_outcome_when_gamma_orders_no_first():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    exact = gamma.events[1]
    selected_market = next(
        market for market in exact["markets"] if market["groupItemTitle"] == "1-0"
    )
    selected_market["outcomes"] = '["No", "Yes"]'
    selected_market["clobTokenIds"] = '["no-1-0", "token-1-0"]'
    selected_market["outcomePrices"] = '["0", "1"]'
    history = RecordingHistoryLoader()
    trades = RecordingTradeLoader()
    service = StrategyDataService(gamma, history, trades)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
        selected_legs=legs("1-0", outcomes={"1-0": "No"}),
        total_match_stake=10,
    )

    dataset = service.fetch_dataset(selected, now=NOW)

    requested_series = history.calls[0][0]
    assert requested_series[0].outcome_index == 0
    assert requested_series[0].outcome_label == "No"
    assert requested_series[0].token_id == "no-1-0"
    assert trades.calls[0][0][0] == "no-1-0"
    assert dataset.matches[0].markets[0].outcome_label == "No"
    assert dataset.matches[0].markets[0].settlement_value == 0.0


def test_fetch_dataset_surfaces_exact_event_detail_api_failure():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    gamma.event_details["636345"] = RuntimeError("Gamma unavailable")
    service = StrategyDataService(
        gamma,
        RecordingHistoryLoader(),
        RecordingTradeLoader(),
    )
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
        selected_legs=legs("1-0"),
        total_match_stake=10,
    )

    with pytest.raises(RuntimeError, match="Gamma unavailable"):
        service.fetch_dataset(selected, now=NOW)


def test_fetch_dataset_keeps_officially_available_leg_when_another_is_absent():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    gamma.events[1]["markets"] = [
        market
        for market in gamma.events[1]["markets"]
        if market["groupItemTitle"] != "0-1"
    ]
    history = RecordingHistoryLoader()
    service = StrategyDataService(gamma, history, RecordingTradeLoader())
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    dataset = service.fetch_dataset(selected, now=NOW)

    assert [market.market_key for market in dataset.matches[0].markets] == ["1-0"]
    assert [item.token_id for item in history.calls[0][0]] == ["token-1-0"]


def test_fetch_dataset_preserves_match_when_all_selected_markets_are_absent():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    gamma.events[1]["markets"] = [
        market
        for market in gamma.events[1]["markets"]
        if market["groupItemTitle"] not in {"1-0", "0-1"}
    ]
    history = RecordingHistoryLoader()
    trades = RecordingTradeLoader()
    service = StrategyDataService(gamma, history, trades)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    dataset = service.fetch_dataset(selected, now=NOW)

    assert len(dataset.matches) == 1
    assert dataset.matches[0].markets == ()
    assert history.calls == []
    assert trades.calls == []


def test_fetch_dataset_requests_history_from_entry_utc_minute_start():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    kickoff_with_seconds = KICKOFF + timedelta(seconds=30)
    for event in gamma.events:
        event["startTime"] = kickoff_with_seconds.isoformat()
    history = RecordingHistoryLoader()
    service = StrategyDataService(gamma, history, RecordingTradeLoader())
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
        selected_legs=legs("1-0"),
        total_match_stake=10,
    )

    service.fetch_dataset(selected, now=NOW)

    assert history.calls[0][1] == int((KICKOFF - timedelta(minutes=60)).timestamp())
