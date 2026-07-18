from copy import deepcopy
from datetime import UTC, date, datetime, timedelta

from polymarket_dashboard.backtest import EXACT_SCORE_KEYS, BacktestConfig
from polymarket_dashboard.cache import CacheRepository
from polymarket_dashboard.history import HistoryFetchResult
from polymarket_dashboard.models import PricePoint, TradePoint
from polymarket_dashboard.strategy_sync import StrategyDataService, sync_scope_key
from polymarket_dashboard.trades import TradeFetchResult

NOW = datetime(2026, 7, 17, 8, tzinfo=UTC)
KICKOFF = datetime(2026, 7, 5, 20, tzinfo=UTC)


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


def test_competition_catalog_is_dynamic_and_reused_for_twenty_four_hours(tmp_path):
    repository = CacheRepository(tmp_path / "cache.sqlite3")
    gamma = FakeGammaClient()
    service = StrategyDataService(repository, gamma, empty_history, empty_trades)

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
                        "SELL",
                        100.0,
                        f"trade-{token_id}",
                    ),
                )
                for token_id in token_ids
            },
            failures={},
        )


def make_service(tmp_path, *, events=None, history=None, trades=None):
    repository = CacheRepository(tmp_path / "cache.sqlite3")
    gamma = FakeGammaClient()
    gamma.events = events if events is not None else event_payloads()
    loader = history or RecordingHistoryLoader()
    trade_loader = trades or RecordingTradeLoader()
    service = StrategyDataService(repository, gamma, loader, trade_loader)
    service.load_competitions(now=NOW)
    return repository, gamma, loader, trade_loader, service


def test_sync_scope_key_includes_selected_scores():
    first = BacktestConfig(competition_ids=("10188",), date_mode="season")
    second = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_scores=("1-0", "0-1", "other"),
        total_match_stake=30,
    )

    assert sync_scope_key(first) != sync_scope_key(second)
    assert "1-0,0-1" in sync_scope_key(first)
    assert "other" in sync_scope_key(second)


def test_sync_reuses_completed_selected_tokens_without_global_freeze(tmp_path):
    repository, gamma, history, trades, service = make_service(tmp_path)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    first = service.sync(selected, now=NOW)
    second = service.sync(selected, now=NOW + timedelta(minutes=1))

    assert first.discovered_matches == 1
    assert first.updated_matches == 1
    assert first.new_price_points == 4
    assert first.new_trade_points == 2
    assert first.frozen_matches == 0
    assert second.cached_matches == 1
    assert second.updated_matches == 0
    assert len(history.calls) == 1
    assert len(trades.calls) == 1
    assert not repository.is_match_frozen("636329")
    assert repository.is_history_complete("token-1-0")
    assert repository.is_history_complete("token-0-1")
    assert repository.is_trades_complete("token-1-0")
    assert repository.is_trades_complete("token-0-1")
    assert {item.score for item in repository.load_backtest_matches(("10188",))[0].markets} == {
        "1-0",
        "0-1",
    }
    assert repository.get_sync_state(sync_scope_key(selected)).completed
    _, start_time, end_time = gamma.event_calls[0]
    assert start_time == datetime(2026, 6, 30, 16, tzinfo=UTC)
    assert end_time == datetime(2026, 7, 31, 15, 59, 59, tzinfo=UTC)


def test_ended_price_history_runs_to_each_market_close(tmp_path):
    repository, _gamma, history, trades, service = make_service(tmp_path)
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    service.sync(selected, now=NOW)

    one_zero_close = KICKOFF + timedelta(
        hours=3, minutes=EXACT_SCORE_KEYS.index("1-0")
    )
    zero_one_close = KICKOFF + timedelta(
        hours=3, minutes=EXACT_SCORE_KEYS.index("0-1")
    )
    latest_selected_close = max(one_zero_close, zero_one_close)
    assert history.calls[0][2] == int(latest_selected_close.timestamp())
    assert trades.calls[0][2] == int((KICKOFF + timedelta(hours=2)).timestamp())
    assert repository.history_scanned_through("token-1-0") == one_zero_close
    assert repository.history_scanned_through("token-0-1") == zero_one_close
    loaded = repository.load_backtest_matches(("10188",))[0]
    assert {market.score: market.closed_time for market in loaded.markets} == {
        "1-0": one_zero_close,
        "0-1": zero_one_close,
    }


def test_closed_market_without_close_time_fails_only_its_price_history(tmp_path):
    events = event_payloads()
    missing_close = next(
        market
        for market in events[1]["markets"]
        if market["groupItemTitle"] == "0-1"
    )
    missing_close["closedTime"] = None
    repository, _gamma, history, _trades, service = make_service(
        tmp_path, events=events
    )
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    report = service.sync(selected, now=NOW)

    assert report.failed_tokens == 1
    assert [item.token_id for item in history.calls[0][0]] == ["token-1-0"]
    assert repository.is_history_complete("token-1-0")
    assert not repository.is_history_complete("token-0-1")
    assert repository.history_scanned_through("token-0-1") is None


def test_expanding_score_selection_downloads_only_new_tokens_and_parses_other(tmp_path):
    repository, _gamma, history, trades, service = make_service(tmp_path)
    initial = BacktestConfig(competition_ids=("10188",), date_mode="season")
    expanded = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_scores=("1-0", "0-1", "other"),
        total_match_stake=30,
    )

    service.sync(initial, now=NOW)
    report = service.sync(expanded, now=NOW + timedelta(minutes=1))

    assert report.updated_matches == 1
    assert [item.label for item in history.calls[1][0]] == ["other"]
    assert trades.calls[1][0] == ("token-other",)
    assert repository.is_history_complete("token-other")
    assert repository.is_trades_complete("token-other")


def test_sync_persists_match_when_a_selected_market_is_missing(tmp_path):
    events = event_payloads()
    events[1]["markets"] = [
        item
        for item in events[1]["markets"]
        if "Any Other Score" not in item["groupItemTitle"]
    ]
    repository, _gamma, history, _trades, service = make_service(tmp_path, events=events)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_scores=("other",),
        total_match_stake=10,
    )

    report = service.sync(selected, now=NOW)

    assert report.discovered_matches == 1
    assert history.calls == []
    loaded = repository.load_backtest_matches(("10188",))
    assert len(loaded) == 1
    assert loaded[0].markets == ()


def test_missing_selected_market_does_not_block_other_available_leg(tmp_path):
    events = event_payloads()
    events[1]["markets"] = [
        item
        for item in events[1]["markets"]
        if item["groupItemTitle"] != "0-1"
    ]
    repository, gamma, history, trades, service = make_service(
        tmp_path, events=events
    )
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    report = service.sync(selected, now=NOW)

    assert report.discovered_matches == 1
    assert gamma.event_detail_calls == ["636345"]
    assert [item.token_id for item in history.calls[0][0]] == ["token-1-0"]
    assert trades.calls[0][0] == ("token-1-0",)
    assert repository.is_history_complete("token-1-0")
    assert repository.is_trades_complete("token-1-0")
    loaded = repository.load_backtest_matches(("10188",))
    assert [market.score for market in loaded[0].markets] == ["1-0"]


def test_incomplete_series_child_is_refreshed_from_event_detail(tmp_path):
    complete_events = event_payloads()
    nested_events = deepcopy(complete_events)
    nested_events[1]["markets"] = [
        item
        for item in nested_events[1]["markets"]
        if item["groupItemTitle"] != "0-1"
    ]
    repository, gamma, history, trades, service = make_service(
        tmp_path, events=nested_events
    )
    gamma.event_details["636345"] = complete_events[1]
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    service.sync(selected, now=NOW)

    assert gamma.event_detail_calls == ["636345"]
    assert [item.token_id for item in history.calls[0][0]] == [
        "token-1-0",
        "token-0-1",
    ]
    assert trades.calls[0][0] == ("token-1-0", "token-0-1")
    assert repository.is_history_complete("token-0-1")


def test_event_detail_failure_still_syncs_available_market(tmp_path):
    events = event_payloads()
    events[1]["markets"] = [
        item
        for item in events[1]["markets"]
        if item["groupItemTitle"] != "0-1"
    ]
    repository, gamma, history, trades, service = make_service(
        tmp_path, events=events
    )

    def fail_detail(_event_id):
        raise RuntimeError("temporary event detail failure")

    gamma.get_event_by_id = fail_detail
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    report = service.sync(selected, now=NOW)

    assert report.failed_tokens == 0
    assert [item.token_id for item in history.calls[0][0]] == ["token-1-0"]
    assert trades.calls[0][0] == ("token-1-0",)
    assert repository.is_history_complete("token-1-0")


def test_sync_all_seventeen_tokens_freezes_match_and_second_run_is_cached(tmp_path):
    repository, _gamma, history, trades, service = make_service(tmp_path)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_scores=EXACT_SCORE_KEYS,
        total_match_stake=170,
    )

    first = service.sync(selected, now=NOW)
    second = service.sync(selected, now=NOW + timedelta(minutes=1))

    assert len(history.calls[0][0]) == 17
    assert len(trades.calls[0][0]) == 17
    assert first.frozen_matches == 1
    assert second.cached_matches == 1
    assert len(history.calls) == 1
    assert repository.is_match_frozen("636329")


def test_frozen_match_refetches_a_market_when_its_close_time_is_extended(tmp_path):
    repository, gamma, history, _trades, service = make_service(tmp_path)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_scores=EXACT_SCORE_KEYS,
        total_match_stake=170,
    )
    service.sync(selected, now=NOW)
    assert repository.is_match_frozen("636329")

    updated_events = event_payloads()
    one_zero = next(
        market
        for market in updated_events[1]["markets"]
        if market["groupItemTitle"] == "1-0"
    )
    extended_close = KICKOFF + timedelta(hours=5)
    one_zero["closedTime"] = extended_close.isoformat()
    gamma.events = updated_events

    service.sync(selected, now=NOW + timedelta(minutes=1))

    assert len(history.calls) == 2
    assert [item.token_id for item in history.calls[1][0]] == ["token-1-0"]
    assert history.calls[1][2] == int(extended_close.timestamp())
    assert repository.history_scanned_through("token-1-0") == extended_close
    assert repository.is_match_frozen("636329")


class FailSecondHistoryLoader(RecordingHistoryLoader):
    def __call__(self, series, start_ts, end_ts, closed):
        self.calls.append((series, start_ts, end_ts, closed))
        if len(self.calls) == 2:
            return HistoryFetchResult(
                histories={},
                failures={item.token_id: "temporary" for item in series},
                failed_batches=1,
            )
        return HistoryFetchResult(
            histories={
                item.token_id: (
                    PricePoint(KICKOFF - timedelta(minutes=60), 0.1),
                )
                for item in series
            },
            failures={},
        )


def test_extended_close_time_stays_incomplete_until_refetch_succeeds(tmp_path):
    history = FailSecondHistoryLoader()
    repository, gamma, _loader, _trades, service = make_service(
        tmp_path, history=history
    )
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_scores=EXACT_SCORE_KEYS,
        total_match_stake=170,
    )
    service.sync(selected, now=NOW)

    updated_events = event_payloads()
    one_zero = next(
        market
        for market in updated_events[1]["markets"]
        if market["groupItemTitle"] == "1-0"
    )
    extended_close = KICKOFF + timedelta(hours=5)
    one_zero["closedTime"] = extended_close.isoformat()
    gamma.events = updated_events

    failed = service.sync(selected, now=NOW + timedelta(minutes=1))

    assert failed.failed_tokens == 1
    assert not repository.is_history_complete("token-1-0")
    assert not repository.is_match_frozen("636329")

    recovered = service.sync(selected, now=NOW + timedelta(minutes=2))

    assert recovered.failed_tokens == 0
    assert len(history.calls) == 3
    assert repository.is_history_complete("token-1-0")
    assert repository.history_scanned_through("token-1-0") == extended_close
    assert repository.is_match_frozen("636329")

def test_sync_updates_open_matches_from_one_minute_before_last_cached_point(tmp_path):
    repository, _gamma, history, trades, service = make_service(
        tmp_path, events=event_payloads(ended=False, closed=False)
    )
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    first = service.sync(selected, now=NOW)
    second = service.sync(selected, now=NOW + timedelta(minutes=1))

    assert first.frozen_matches == 0
    assert second.cached_matches == 0
    assert len(history.calls) == 2
    assert len(trades.calls) == 2
    assert history.calls[0][3] is False
    assert history.calls[1][1] == int((NOW - timedelta(minutes=1)).timestamp())
    assert trades.calls[1][1] == int((NOW - timedelta(minutes=1)).timestamp())
    assert repository.load_backtest_matches(("10188",)) == []


class EmptyRecordingHistoryLoader:
    def __init__(self):
        self.calls = []

    def __call__(self, series, start_ts, end_ts, closed):
        token_ids = tuple(item.token_id for item in series)
        self.calls.append((token_ids, start_ts, end_ts, closed))
        return HistoryFetchResult(
            histories={token_id: () for token_id in token_ids}, failures={}
        )


def test_open_empty_price_history_advances_persistent_scan_watermark(tmp_path):
    history = EmptyRecordingHistoryLoader()
    repository, _gamma, _loader, _trades, service = make_service(
        tmp_path,
        events=event_payloads(ended=False, closed=False),
        history=history,
    )
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    service.sync(selected, now=NOW)
    service.sync(selected, now=NOW + timedelta(minutes=1))

    assert history.calls[0][1] == int((KICKOFF - timedelta(minutes=60)).timestamp())
    assert history.calls[1][1] == int((NOW - timedelta(minutes=1)).timestamp())
    assert repository.history_scanned_through("token-1-0") == NOW + timedelta(
        minutes=1
    )
    assert not repository.is_history_complete("token-1-0")


class ClosingHistoryLoader:
    def __init__(self):
        self.calls = []

    def __call__(self, series, start_ts, end_ts, closed):
        self.calls.append((series, start_ts, end_ts, closed))
        if len(self.calls) == 1:
            histories = {
                item.token_id: (
                    PricePoint(KICKOFF - timedelta(minutes=60), 0.10),
                )
                for item in series
            }
        else:
            histories = {
                item.token_id: (
                    PricePoint(item.closed_time - timedelta(minutes=1), 0.9995),
                )
                for item in series
                if item.closed_time is not None
            }
        return HistoryFetchResult(histories=histories, failures={})


def test_open_market_performs_a_final_request_when_it_later_closes(tmp_path):
    history = ClosingHistoryLoader()
    repository, gamma, _loader, _trades, service = make_service(
        tmp_path,
        events=event_payloads(ended=False, closed=False),
        history=history,
    )
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    service.sync(selected, now=NOW)
    gamma.events = event_payloads()
    service.sync(selected, now=NOW + timedelta(minutes=1))

    one_zero_close = KICKOFF + timedelta(
        hours=3, minutes=EXACT_SCORE_KEYS.index("1-0")
    )
    assert len(history.calls) == 2
    assert history.calls[1][2] == int(one_zero_close.timestamp())
    assert history.calls[1][1] <= history.calls[1][2]
    assert repository.is_history_complete("token-1-0")
    assert repository.history_scanned_through("token-1-0") == NOW
    assert repository.last_price_timestamp("token-1-0") == (
        one_zero_close - timedelta(minutes=1)
    )


class EmptyRecordingTradeLoader:
    def __init__(self):
        self.calls = []

    def __call__(self, series, start_ts, end_ts, closed):
        token_ids = tuple(item.token_id for item in series)
        self.calls.append((token_ids, start_ts, end_ts, closed))
        return TradeFetchResult(
            trades={token_id: () for token_id in token_ids}, failures={}
        )


def test_open_empty_trade_history_advances_persistent_scan_watermark(tmp_path):
    trades = EmptyRecordingTradeLoader()
    repository, _gamma, _history, _trades, service = make_service(
        tmp_path,
        events=event_payloads(ended=False, closed=False),
        trades=trades,
    )
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    service.sync(selected, now=NOW)
    service.sync(selected, now=NOW + timedelta(minutes=1))

    assert trades.calls[0][1] == int((KICKOFF - timedelta(minutes=60)).timestamp())
    assert trades.calls[1][1] == int((NOW - timedelta(minutes=1)).timestamp())
    assert repository.trade_scanned_through("token-1-0") == NOW + timedelta(
        minutes=1
    )


class PartialFailureHistoryLoader:
    def __init__(self):
        self.calls = []

    def __call__(self, series, start_ts, end_ts, closed):
        self.calls.append(tuple(item.token_id for item in series))
        histories = {
            item.token_id: (PricePoint(KICKOFF - timedelta(minutes=60), 0.1),)
            for item in series
        }
        failures = {"token-0-1": "temporary"} if len(self.calls) == 1 else {}
        return HistoryFetchResult(
            histories=histories,
            failures=failures,
            failed_batches=1 if failures else 0,
        )


def test_sync_retries_only_failed_tokens(tmp_path):
    history = PartialFailureHistoryLoader()
    repository, _gamma, _loader, _trades, service = make_service(
        tmp_path, history=history
    )
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    first = service.sync(selected, now=NOW)
    second = service.sync(selected, now=NOW + timedelta(minutes=1))

    assert first.failed_tokens == 1
    assert first.failed_batches == 1
    assert second.failed_tokens == 0
    assert history.calls == [("token-1-0", "token-0-1"), ("token-0-1",)]
    assert repository.is_history_complete("token-1-0")
    assert repository.is_history_complete("token-0-1")


class RaiseOnceHistoryLoader:
    def __init__(self):
        self.calls = []

    def __call__(self, series, start_ts, end_ts, closed):
        self.calls.append((tuple(item.token_id for item in series), start_ts, end_ts, closed))
        if len(self.calls) == 1:
            raise RuntimeError("Cannot serialize HistoryFetchResult")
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


def test_unexpected_history_loader_error_does_not_block_later_matches(tmp_path):
    first = event_payloads()
    second = deepcopy(event_payloads())
    second_kickoff = KICKOFF + timedelta(days=1)
    second[0].update(
        {
            "id": "second-root",
            "gameId": "second-game",
            "title": "Second Home vs. Second Away",
            "startTime": second_kickoff.isoformat(),
            "finishedTimestamp": (second_kickoff + timedelta(hours=2)).isoformat(),
        }
    )
    second[1].update(
        {
            "id": "second-exact",
            "gameId": "second-game",
            "title": "Second Home vs. Second Away - Exact Score",
            "startTime": second_kickoff.isoformat(),
            "finishedTimestamp": (second_kickoff + timedelta(hours=2)).isoformat(),
        }
    )
    for market in second[1]["markets"]:
        score = "other" if "Any Other" in market["groupItemTitle"] else market["groupItemTitle"]
        market["id"] = f"second-market-{score}"
        market["conditionId"] = f"second-condition-{score}"
        market["clobTokenIds"] = f'["second-token-{score}", "second-no-{score}"]'
        market["closedTime"] = (
            second_kickoff
            + timedelta(hours=3, minutes=EXACT_SCORE_KEYS.index(score))
        ).isoformat()

    history = RaiseOnceHistoryLoader()
    repository, _gamma, _loader, _trades, service = make_service(
        tmp_path, events=first + second, history=history
    )
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    first_report = service.sync(selected, now=NOW)

    assert first_report.discovered_matches == 2
    assert first_report.failed_tokens == 2
    assert first_report.failed_batches == 1
    assert repository.is_history_complete("second-token-1-0")
    assert repository.is_history_complete("second-token-0-1")
    assert not repository.is_history_complete("token-1-0")

    second_report = service.sync(selected, now=NOW + timedelta(minutes=1))

    assert second_report.failed_tokens == 0
    assert repository.is_history_complete("token-1-0")
    assert repository.is_history_complete("token-0-1")


def test_ended_match_without_finished_timestamp_uses_bounded_close_fallback(tmp_path):
    events = event_payloads()
    events[0]["finishedTimestamp"] = None
    events[1]["finishedTimestamp"] = None
    for market in events[1]["markets"]:
        market["closedTime"] = (KICKOFF + timedelta(hours=6)).isoformat()

    repository, _gamma, history, _trades, service = make_service(
        tmp_path, events=events
    )
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    report = service.sync(selected, now=NOW)

    expected_finished = KICKOFF + timedelta(hours=3)
    assert report.updated_matches == 1
    assert history.calls[0][2] == int((KICKOFF + timedelta(hours=6)).timestamp())
    assert repository.load_backtest_matches(("10188",))[0].finished_time == expected_finished


class PartialFailureTradeLoader:
    def __init__(self):
        self.calls = []

    def __call__(self, series, start_ts, end_ts, closed):
        token_ids = tuple(item.token_id for item in series)
        self.calls.append(token_ids)
        if len(self.calls) == 1:
            return TradeFetchResult(
                trades={},
                failures={token_id: "temporary" for token_id in token_ids},
            )
        return TradeFetchResult(
            trades={token_id: () for token_id in token_ids}, failures={}
        )


def test_sync_retries_failed_trade_event_without_redownloading_prices(tmp_path):
    trades = PartialFailureTradeLoader()
    repository, _gamma, history, _trades, service = make_service(
        tmp_path, trades=trades
    )
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    first = service.sync(selected, now=NOW)
    second = service.sync(selected, now=NOW + timedelta(minutes=1))

    assert first.failed_trade_events == 1
    assert second.failed_trade_events == 0
    assert len(history.calls) == 1
    assert trades.calls == [("token-1-0", "token-0-1")] * 2
    assert repository.is_trades_complete("token-1-0")
    assert repository.is_trades_complete("token-0-1")


class PartialLegFailureTradeLoader:
    def __init__(self):
        self.calls = []

    def __call__(self, series, start_ts, end_ts, closed):
        self.calls.append(tuple(item.token_id for item in series))
        return TradeFetchResult(
            trades={"token-1-0": ()},
            failures={"token-0-1": "temporary"},
        )


def test_sync_keeps_successful_trade_leg_complete_when_other_leg_fails(tmp_path):
    trades = PartialLegFailureTradeLoader()
    repository, _gamma, _history, _trades, service = make_service(
        tmp_path, trades=trades
    )
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    report = service.sync(selected, now=NOW)

    assert report.failed_trade_events == 1
    assert trades.calls == [("token-1-0", "token-0-1")]
    assert repository.is_trades_complete("token-1-0")
    assert not repository.is_trades_complete("token-0-1")


def test_sync_correlates_exact_score_child_without_game_id_by_title_and_kickoff(
    tmp_path,
):
    events = event_payloads()
    events[1]["gameId"] = None
    repository, _gamma, _history, _trades, service = make_service(
        tmp_path, events=events
    )
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    report = service.sync(selected, now=NOW)

    assert report.discovered_matches == 1
    assert len(repository.load_backtest_matches(("10188",))) == 1


def test_sync_assigns_matches_to_each_selected_competition(tmp_path):
    repository = CacheRepository(tmp_path / "cache.sqlite3")
    gamma = FakeGammaClient()
    gamma.get_sports_metadata = lambda: [
        {"sport": "epl", "series": "10188", "tags": "1,100350"},
        {"sport": "ucl", "series": "10204", "tags": "1,100350"},
    ]
    gamma.get_series_by_ids = lambda _ids: [
        {
            "id": "10188",
            "title": "Premier League 2025",
            "slug": "premier-league-2025",
            "active": True,
        },
        {
            "id": "10204",
            "title": "UEFA Champions League 2025",
            "slug": "ucl-2025",
            "active": True,
        },
    ]
    premier_league = event_payloads()
    champions_league = deepcopy(event_payloads())
    champions_league[0].update(
        {
            "id": "ucl-root",
            "gameId": "ucl-game",
            "seriesSlug": "ucl-2025",
            "title": "Bayern vs. Liverpool",
        }
    )
    champions_league[1].update(
        {
            "id": "ucl-exact",
            "gameId": None,
            "seriesSlug": "ucl-2025",
            "title": "Bayern vs. Liverpool - Exact Score",
        }
    )
    for item in champions_league[1]["markets"]:
        score = "other" if "Any Other" in item["groupItemTitle"] else item["groupItemTitle"]
        item["id"] = f"ucl-market-{score}"
        item["clobTokenIds"] = f'["ucl-token-{score}", "ucl-no-{score}"]'
    gamma.events = premier_league + champions_league
    service = StrategyDataService(
        repository,
        gamma,
        RecordingHistoryLoader(),
        RecordingTradeLoader(),
    )
    service.load_competitions(now=NOW)
    selected = BacktestConfig(
        competition_ids=("10188", "10204"), date_mode="season"
    )

    report = service.sync(selected, now=NOW)

    assert report.discovered_matches == 2
    loaded = repository.load_backtest_matches(("10188", "10204"))
    assert {item.competition_id for item in loaded} == {"10188", "10204"}
