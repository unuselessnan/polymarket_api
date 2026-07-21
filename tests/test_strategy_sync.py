from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Barrier, Event, Lock, get_ident
from time import sleep

import httpx
import pytest

from polymarket_dashboard.archive.service import (
    ArchiveCollectionError,
    ArchivedMatchBundle,
    ArchiveLoadResult,
    MatchArchiveService,
)
from polymarket_dashboard.backtest import (
    EXACT_SCORE_KEYS,
    BacktestConfig,
    StrategyLegConfig,
    run_backtest,
)
from polymarket_dashboard.history import HistoryFetchResult
from polymarket_dashboard.models import EventGroup, PricePoint, ResolvedMatch, TradePoint
from polymarket_dashboard.strategy_sync import (
    CompetitionCatalogCache,
    StrategyDataService,
    SyncProgressEvent,
    _associated_groups,
    sync_scope_key,
)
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
        self.event_failures = []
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
        if self.event_failures:
            raise self.event_failures.pop(0)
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


def test_competition_catalog_cache_is_shared_across_strategy_sessions():
    gamma = FakeGammaClient()
    catalog = CompetitionCatalogCache(gamma)
    first_service = StrategyDataService(
        gamma,
        empty_history,
        empty_trades,
        competition_catalog=catalog,
    )
    second_service = StrategyDataService(
        gamma,
        empty_history,
        empty_trades,
        competition_catalog=catalog,
    )

    first = first_service.load_competitions(now=NOW)
    second = second_service.load_competitions(now=NOW + timedelta(hours=1))

    assert second == first
    assert gamma.metadata_calls == 3


def test_competition_catalog_cache_refreshes_after_ttl_or_force():
    gamma = FakeGammaClient()
    catalog = CompetitionCatalogCache(gamma)

    catalog.load(now=NOW)
    catalog.load(now=NOW + timedelta(hours=23, minutes=59))
    assert gamma.metadata_calls == 3

    catalog.load(now=NOW + timedelta(hours=24, minutes=1))
    assert gamma.metadata_calls == 6

    catalog.load(now=NOW + timedelta(hours=24, minutes=2), force=True)
    assert gamma.metadata_calls == 9


def test_competition_catalog_cache_coalesces_concurrent_loads():
    started = Event()
    release = Event()

    class BlockingGammaClient(FakeGammaClient):
        def get_tag_by_slug(self, slug):
            started.set()
            assert release.wait(timeout=5)
            return super().get_tag_by_slug(slug)

    gamma = BlockingGammaClient()
    catalog = CompetitionCatalogCache(gamma)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(catalog.load, now=NOW)
        assert started.wait(timeout=5)
        second = executor.submit(catalog.load, now=NOW)
        sleep(0.05)
        release.set()

        first_result = first.result(timeout=5)
        second_result = second.result(timeout=5)

    assert second_result == first_result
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


def multiple_event_payloads(count: int):
    payloads = []
    for index in range(1, count + 1):
        root, exact = deepcopy(event_payloads())
        game_id = f"game-{index}"
        root.update(
            id=f"root-{index}",
            title=f"Home {index} vs. Away {index}",
            slug=f"match-{index}",
            gameId=game_id,
        )
        exact.update(
            id=f"exact-{index}",
            title=f"Home {index} vs. Away {index} - Exact Score",
            slug=f"match-{index}-exact-score",
            gameId=game_id,
        )
        for market in exact["markets"]:
            market["id"] = f'{market["id"]}-{index}'
            market["conditionId"] = f'{market["conditionId"]}-{index}'
            market["clobTokenIds"] = market["clobTokenIds"].replace(
                '"token-', f'"token-{index}-'
            ).replace('"no-', f'"no-{index}-')
        payloads.extend((root, exact))
    return payloads


def test_associated_groups_keeps_title_match_without_game_id_alongside_game_matches():
    root_payload, exact_payload = event_payloads()
    exact_payload.pop("gameId")
    halftime_payload = {
        **deepcopy(root_payload),
        "id": "halftime",
        "title": f'{root_payload["title"]} - Halftime Result',
    }
    root = EventGroup.from_api(root_payload)
    candidates = [
        EventGroup.from_api(halftime_payload),
        EventGroup.from_api(exact_payload),
    ]

    associated = _associated_groups(root, candidates, set())

    assert [group.id for group in associated] == ["halftime", "636345"]


def test_associated_groups_rejects_title_match_with_different_official_series_id():
    root_payload, exact_payload = event_payloads()
    root_payload["series"] = [{"id": "root-series"}]
    exact_payload.pop("gameId")
    exact_payload["id"] = "foreign-exact"
    exact_payload["series"] = [{"id": "other-series"}]
    halftime_payload = {
        **deepcopy(root_payload),
        "id": "halftime",
        "title": f'{root_payload["title"]} - Halftime Result',
    }
    root = EventGroup.from_api(root_payload)
    candidates = [
        EventGroup.from_api(halftime_payload),
        EventGroup.from_api(exact_payload),
    ]

    associated = _associated_groups(root, candidates, set())

    assert [group.id for group in associated] == ["halftime"]


def test_associated_groups_rejects_different_series_slug_when_ids_are_missing():
    root_payload, exact_payload = event_payloads()
    exact_payload.pop("gameId")
    exact_payload["id"] = "foreign-exact"
    exact_payload["seriesSlug"] = "another-competition"
    root = EventGroup.from_api(root_payload)

    associated = _associated_groups(
        root,
        [EventGroup.from_api(exact_payload)],
        set(),
    )

    assert associated == []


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
    assert "1-0:Yes" in sync_scope_key(first)
    assert "other" in sync_scope_key(second)


def test_sync_scope_key_ignores_local_calculation_parameters():
    original = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_legs=legs("1-0"),
        total_match_stake=10,
    )
    changed = replace(
        original,
        strategy_mode="equal_payout",
        selected_legs=(StrategyLegConfig("1-0", "1-0", "Yes", 450.0),),
        total_match_stake=100,
    )

    assert sync_scope_key(changed) == sync_scope_key(original)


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
    assert first.report.archive_matches == 0
    assert first.report.official_api_matches == 1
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
    assert len(gamma.event_calls) == 1
    assert [market.prices for market in second.matches[0].markets] == [
        market.prices for market in first.matches[0].markets
    ]


def test_terminal_archive_hit_skips_detail_history_and_trades_and_omits_rejected_leg():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    root_payload, exact_payload = deepcopy(gamma.events)
    exact_payload["markets"] = [
        market
        for market in exact_payload["markets"]
        if market["groupItemTitle"] == "1-0"
    ]
    exact_payload["markets"][0]["outcomes"] = '["Yes"]'
    exact_payload["markets"][0]["clobTokenIds"] = '["token-1-0"]'
    exact_payload["markets"][0]["outcomePrices"] = '["1"]'
    root = EventGroup.from_api(root_payload)
    exact = EventGroup.from_api(exact_payload)
    cached = ArchiveLoadResult(
        bundle=ArchivedMatchBundle(
            ResolvedMatch(root, root.game_id or ""),
            (root, exact),
            HistoryFetchResult(
                histories={
                    "token-1-0": (
                        PricePoint(KICKOFF - timedelta(minutes=30), 0.3),
                    )
                },
                failures={},
            ),
            TradeFetchResult(
                trades={
                    "token-1-0": (
                        TradePoint(KICKOFF, 0.8, "BUY", 10.0, "trade-1"),
                    )
                },
                failures={},
            ),
        ),
        source="archive",
        path=Path("D:/poly_data/archive"),
        exclusions=(),
    )

    class Archive:
        def __init__(self):
            self.calls = []

        def load_complete(self, competition_id, kickoff_year, match_id):
            self.calls.append((competition_id, kickoff_year, match_id))
            return cached

    archive = Archive()
    history = RecordingHistoryLoader()
    trades = RecordingTradeLoader()
    service = StrategyDataService(
        gamma, history, trades, archive_service=archive
    )
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    progress = []
    dataset = service.fetch_dataset(selected, now=NOW, progress=progress.append)

    assert archive.calls == [("10188", 2026, "636329")]
    assert gamma.event_detail_calls == []
    assert history.calls == []
    assert trades.calls == []
    assert [market.market_key for market in dataset.matches[0].markets] == ["1-0"]
    assert dataset.matches[0].markets[0].prices[0].probability == 0.3
    assert dataset.report.archive_matches == 1
    assert dataset.report.official_api_matches == 0
    progress_text = "\n".join(event.message for event in progress)
    assert "正在读取本地归档盘口" in progress_text
    assert "正在获取官方盘口详情" not in progress_text


def test_terminal_strategy_miss_collects_all_related_events_then_reuses_archive(tmp_path):
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    gamma.events[0]["markets"][0]["conditionId"] = "condition-moneyline"

    class Clob:
        def __init__(self):
            self.calls = []

        def get_batch_price_history(
            self, token_ids, *, start_ts, end_ts, fidelity
        ):
            self.calls.append((tuple(token_ids), start_ts, end_ts, fidelity))
            return {
                token_id: [
                    {"t": timestamp, "p": "0.3"}
                    for timestamp in range(start_ts, end_ts + 1, 60)
                ]
                for token_id in token_ids
            }

    class Data:
        def __init__(self):
            self.calls = []

        def get_market_trades(self, condition_id, *, start_ts, end_ts):
            self.calls.append((condition_id, start_ts, end_ts))
            return []

    clob = Clob()
    data = Data()
    archive = MatchArchiveService(clob, data, root=tmp_path)
    history = RecordingHistoryLoader()
    trades = RecordingTradeLoader()
    service = StrategyDataService(
        gamma, history, trades, archive_service=archive
    )
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    first = service.fetch_dataset(selected, now=NOW)
    detail_calls_after_first = list(gamma.event_detail_calls)
    clob_calls_after_first = list(clob.calls)
    data_calls_after_first = list(data.calls)
    second = service.fetch_dataset(selected, now=NOW + timedelta(minutes=1))

    assert set(detail_calls_after_first) == {"636329", "636345"}
    assert gamma.event_detail_calls == detail_calls_after_first
    assert len(clob_calls_after_first) == 2
    assert all(call[3] == 1 and len(call[0]) <= 20 for call in clob_calls_after_first)
    assert clob.calls == clob_calls_after_first
    assert data.calls == data_calls_after_first
    assert history.calls == []
    assert trades.calls == []
    assert first.matches == second.matches


def test_all_low_quality_archive_tokens_are_omitted_from_strategy_dataset(tmp_path):
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    gamma.events[0]["markets"][0]["conditionId"] = "condition-moneyline"

    class EmptyClob:
        def get_batch_price_history(
            self, token_ids, *, start_ts, end_ts, fidelity
        ):
            return {token_id: [] for token_id in token_ids}

    class NoTrades:
        def get_market_trades(self, condition_id, *, start_ts, end_ts):
            raise AssertionError("trades must not be fetched for rejected tokens")

    history = RecordingHistoryLoader()
    trades = RecordingTradeLoader()
    service = StrategyDataService(
        gamma,
        history,
        trades,
        archive_service=MatchArchiveService(EmptyClob(), NoTrades(), root=tmp_path),
    )
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    dataset = service.fetch_dataset(selected, now=NOW)

    assert dataset.matches == ()
    assert history.calls == []
    assert trades.calls == []
    assert not (tmp_path / "dataset").exists()


def test_fetch_dataset_refreshes_lifecycle_while_reusing_cached_event_list():
    gamma = FakeGammaClient()
    gamma.events = event_payloads(ended=False, closed=False)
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
    refreshed_finished_time = KICKOFF + timedelta(hours=1, minutes=55)
    refreshed_exact = event_payloads(ended=True, closed=True)[1]
    refreshed_exact["finishedTimestamp"] = refreshed_finished_time.isoformat()
    refreshed_exact["score"] = "2-1"
    gamma.event_details["636345"] = refreshed_exact

    second = service.fetch_dataset(selected, now=NOW + timedelta(minutes=1))
    stale_finished_time = KICKOFF + timedelta(hours=1, minutes=30)
    stale_exact = event_payloads(ended=False, closed=False)[1]
    stale_exact["finishedTimestamp"] = stale_finished_time.isoformat()
    stale_exact["score"] = "1-0"
    gamma.event_details["636345"] = stale_exact

    third = service.fetch_dataset(selected, now=NOW + timedelta(minutes=2))
    corrected_finished_time = KICKOFF + timedelta(hours=2, minutes=5)
    corrected_exact = event_payloads(ended=True, closed=True)[1]
    corrected_exact["finishedTimestamp"] = corrected_finished_time.isoformat()
    corrected_exact["score"] = "3-2"
    gamma.event_details["636345"] = corrected_exact

    fourth = service.fetch_dataset(selected, now=NOW + timedelta(minutes=3))

    assert first.open_matches == 1
    assert first.matches[0].ended is False
    assert second.open_matches == 0
    assert second.matches[0].ended is True
    assert second.matches[0].final_score == "2-1"
    assert second.matches[0].finished_time == refreshed_finished_time
    assert third.open_matches == 0
    assert third.matches[0].ended is True
    assert third.matches[0].final_score == "2-1"
    assert third.matches[0].finished_time == refreshed_finished_time
    assert fourth.open_matches == 0
    assert fourth.matches[0].ended is True
    assert fourth.matches[0].final_score == "3-2"
    assert fourth.matches[0].finished_time == corrected_finished_time
    assert len(gamma.event_calls) == 1
    assert gamma.event_detail_calls == ["636345"] * 4
    assert [call[3] for call in history.calls] == [False, True, True, True]
    assert [call[3] for call in trades.calls] == [False, True, True, True]


def test_fetch_dataset_reuses_cached_event_groups_and_reports_cache_hit():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    service = StrategyDataService(gamma, empty_history, empty_trades)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )
    progress: list[SyncProgressEvent] = []

    service.fetch_dataset(selected, now=NOW, progress=progress.append)
    service.fetch_dataset(selected, now=NOW, progress=progress.append)

    assert len(gamma.event_calls) == 1
    assert any(
        event.phase == "catalog" and event.message == "正在复用当前会话赛事列表…"
        for event in progress
    )


def test_fetch_dataset_event_cache_isolated_by_bounds_and_competitions():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    service = StrategyDataService(gamma, empty_history, empty_trades)
    base = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )
    changed_bounds = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 2),
        end_date=date(2026, 7, 31),
    )
    changed_competitions = BacktestConfig(
        competition_ids=("10345",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    service.fetch_dataset(base, now=NOW)
    service.fetch_dataset(changed_bounds, now=NOW)
    service.fetch_dataset(changed_competitions, now=NOW)

    assert len(gamma.event_calls) == 3


def test_fetch_dataset_event_cache_normalizes_competition_id_order():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    service = StrategyDataService(gamma, empty_history, empty_trades)
    first = BacktestConfig(
        competition_ids=("10188", "10345"),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )
    second = BacktestConfig(
        competition_ids=("10345", "10188"),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    service.fetch_dataset(first, now=NOW)
    service.fetch_dataset(second, now=NOW)

    assert len(gamma.event_calls) == 1


def test_fetch_dataset_does_not_cache_list_api_failure():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    gamma.event_failures = [RuntimeError("Gamma unavailable")]
    service = StrategyDataService(gamma, empty_history, empty_trades)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    with pytest.raises(RuntimeError, match="Gamma unavailable"):
        service.fetch_dataset(selected, now=NOW)
    service.fetch_dataset(selected, now=NOW)

    assert len(gamma.event_calls) == 2


def test_fetch_dataset_does_not_cache_event_parsing_failure():
    gamma = FakeGammaClient()
    gamma.events = [{}]
    service = StrategyDataService(gamma, empty_history, empty_trades)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    with pytest.raises(KeyError, match="id"):
        service.fetch_dataset(selected, now=NOW)
    gamma.events = event_payloads()
    service.fetch_dataset(selected, now=NOW)

    assert len(gamma.event_calls) == 2


def test_fetch_dataset_reports_live_match_sync_stages():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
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
        selected_legs=legs("1-0", "0-1"),
        total_match_stake=20,
    )
    progress: list[SyncProgressEvent] = []

    service.fetch_dataset(selected, now=NOW, progress=progress.append)

    assert [event.phase for event in progress] == [
        "catalog",
        "match_detail",
        "price_history",
        "trade_history",
        "match_complete",
        "complete",
    ]
    assert all(event.match_total == 1 for event in progress[1:])
    assert progress[1].match_index == 1
    assert "1 / 1" in progress[1].message
    assert "2" in progress[2].message
    assert "2" in progress[3].message


def test_strategy_data_service_rejects_non_positive_worker_count():
    gamma = FakeGammaClient()

    with pytest.raises(ValueError, match="max_workers"):
        StrategyDataService(gamma, empty_history, empty_trades, max_workers=0)


def test_strategy_data_service_defaults_to_documented_worker_capacity():
    service = StrategyDataService(FakeGammaClient(), empty_history, empty_trades)

    assert StrategyDataService.default_max_workers == 72
    assert service.max_workers == StrategyDataService.default_max_workers


def test_fetch_dataset_limits_pool_to_number_of_jobs(monkeypatch):
    observed_workers = []

    class RecordingExecutor:
        def __init__(self, **kwargs):
            observed_workers.append(kwargs["max_workers"])
            self._executor = ThreadPoolExecutor(**kwargs)

        def __enter__(self):
            self._executor.__enter__()
            return self

        def __exit__(self, *args):
            return self._executor.__exit__(*args)

        def submit(self, *args, **kwargs):
            return self._executor.submit(*args, **kwargs)

    monkeypatch.setattr(
        "polymarket_dashboard.strategy_sync.ThreadPoolExecutor", RecordingExecutor
    )
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    service = StrategyDataService(gamma, empty_history, empty_trades, max_workers=2)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_legs=legs("1-0"),
        total_match_stake=10,
    )

    service.fetch_dataset(selected, now=NOW)

    assert observed_workers == [1]


def test_fetch_dataset_skips_executor_when_no_jobs(monkeypatch):
    monkeypatch.setattr(
        "polymarket_dashboard.strategy_sync.ThreadPoolExecutor",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("should not construct")),
    )
    gamma = FakeGammaClient()
    service = StrategyDataService(gamma, empty_history, empty_trades)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_legs=legs("1-0"),
        total_match_stake=10,
    )

    dataset = service.fetch_dataset(selected, now=NOW)

    assert dataset.matches == ()


def test_fetch_dataset_overlaps_matches_without_exceeding_worker_limit():
    class OverlapGammaClient(FakeGammaClient):
        def __init__(self):
            super().__init__()
            self._lock = Lock()
            self._second_started = Event()
            self.active = 0
            self.max_active = 0
            self.detail_calls = 0

        def get_event_by_id(self, event_id):
            with self._lock:
                self.active += 1
                self.max_active = max(self.max_active, self.active)
                self.detail_calls += 1
                call_number = self.detail_calls
                if call_number == 2:
                    self._second_started.set()
            try:
                if call_number == 1 and not self._second_started.wait(timeout=1):
                    raise AssertionError("a second match never overlapped the first")
                return super().get_event_by_id(event_id)
            finally:
                with self._lock:
                    self.active -= 1

    gamma = OverlapGammaClient()
    gamma.events = multiple_event_payloads(5)
    service = StrategyDataService(
        gamma,
        empty_history,
        empty_trades,
        max_workers=2,
    )
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_legs=legs("1-0"),
        total_match_stake=10,
    )

    dataset = service.fetch_dataset(selected, now=NOW)

    assert len(dataset.matches) == 5
    assert gamma.max_active == 2


def test_fetch_dataset_sorts_out_of_order_results_and_reports_on_caller_thread():
    completion_barrier = Barrier(3)

    def delayed_history(series, _start_ts, _end_ts, _closed):
        match_number = int(series[0].event_id.removeprefix("exact-"))
        completion_barrier.wait(timeout=1)
        sleep((3 - match_number) * 0.04)
        return HistoryFetchResult(
            histories={
                item.token_id: (PricePoint(KICKOFF - timedelta(minutes=30), 0.3),)
                for item in series
            },
            failures={},
        )

    gamma = FakeGammaClient()
    gamma.events = multiple_event_payloads(3)
    service = StrategyDataService(
        gamma,
        delayed_history,
        empty_trades,
        max_workers=3,
    )
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_legs=legs("1-0"),
        total_match_stake=10,
    )
    caller_thread = get_ident()
    callback_threads = []
    progress: list[SyncProgressEvent] = []

    def record_progress(event):
        callback_threads.append(get_ident())
        progress.append(event)

    dataset = service.fetch_dataset(selected, now=NOW, progress=record_progress)

    match_complete = [
        event for event in progress if event.phase == "match_complete"
    ]
    assert [match.match_id for match in dataset.matches] == [
        "root-1",
        "root-2",
        "root-3",
    ]
    assert dataset.report.discovered_matches == 3
    assert dataset.report.updated_matches == 3
    assert dataset.report.downloaded_price_points == 3
    assert [event.match_index for event in match_complete] == [3, 2, 1]
    assert [event.completed_matches for event in match_complete] == [1, 2, 3]
    assert callback_threads and set(callback_threads) == {caller_thread}


def test_parallel_dataset_statistics_and_backtest_equal_serial_worker_mode():
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_legs=legs("1-0", "0-1"),
        total_match_stake=20,
    )
    serial_gamma = FakeGammaClient()
    serial_gamma.events = multiple_event_payloads(3)
    parallel_gamma = FakeGammaClient()
    parallel_gamma.events = multiple_event_payloads(3)
    serial_service = StrategyDataService(
        serial_gamma,
        RecordingHistoryLoader(),
        RecordingTradeLoader(),
        max_workers=1,
    )
    parallel_service = StrategyDataService(
        parallel_gamma,
        RecordingHistoryLoader(),
        RecordingTradeLoader(),
        max_workers=3,
    )

    serial_dataset = serial_service.fetch_dataset(selected, now=NOW)
    parallel_dataset = parallel_service.fetch_dataset(selected, now=NOW)

    assert parallel_dataset == serial_dataset
    assert run_backtest(parallel_dataset.matches, selected) == run_backtest(
        serial_dataset.matches,
        selected,
    )


def test_match_history_and_trade_failures_do_not_break_other_parallel_results():
    def partly_failing_history(series, _start_ts, _end_ts, _closed):
        if series[0].event_id == "exact-1":
            raise RuntimeError("history unavailable")
        return HistoryFetchResult(
            histories={
                item.token_id: (PricePoint(KICKOFF - timedelta(minutes=30), 0.3),)
                for item in series
            },
            failures={},
        )

    def partly_failing_trades(series, _start_ts, _end_ts, _closed):
        if series[0].event_id == "exact-1":
            raise RuntimeError("trades unavailable")
        return TradeFetchResult(
            trades={item.token_id: () for item in series},
            failures={},
        )

    gamma = FakeGammaClient()
    gamma.events = multiple_event_payloads(2)
    service = StrategyDataService(
        gamma,
        partly_failing_history,
        partly_failing_trades,
        max_workers=2,
    )
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_legs=legs("1-0"),
        total_match_stake=10,
    )

    dataset = service.fetch_dataset(selected, now=NOW)

    assert [match.match_id for match in dataset.matches] == ["root-1", "root-2"]
    assert dataset.report.failed_tokens == 1
    assert dataset.report.failed_trade_events == 1
    assert dataset.report.downloaded_price_points == 1
    assert dataset.matches[0].markets[0].history_complete is False
    assert dataset.matches[0].markets[0].trades_complete is False
    assert dataset.matches[1].markets[0].history_complete is True
    assert dataset.matches[1].markets[0].trades_complete is True


def test_terminal_archive_collection_failure_excludes_only_failed_match():
    class PartlyFailingArchive:
        def load_complete(self, _competition_id, _kickoff_year, _match_id):
            return None

        def load_or_collect(self, _competition_id, match, _groups, *, now):
            del now
            if match.root_event.id == "root-1":
                raise ArchiveCollectionError("trade API unavailable")
            return None

    gamma = FakeGammaClient()
    gamma.events = multiple_event_payloads(2)
    service = StrategyDataService(
        gamma,
        RecordingHistoryLoader(),
        RecordingTradeLoader(),
        max_workers=2,
        archive_service=PartlyFailingArchive(),
    )
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_legs=legs("1-0"),
        total_match_stake=10,
    )
    progress = []

    dataset = service.fetch_dataset(selected, now=NOW, progress=progress.append)

    assert [match.match_id for match in dataset.matches] == ["root-2"]
    assert dataset.report.discovered_matches == 2
    assert dataset.report.updated_matches == 1
    assert dataset.report.failed_matches == 1
    assert dataset.report.match_failures == (
        "Home 1 vs. Away 1：trade API unavailable",
    )
    assert [event.phase for event in progress].count("match_failed") == 1
    assert progress[-1].phase == "complete"
    assert progress[-1].completed_matches == 2


def test_match_detail_network_failure_excludes_only_failed_match():
    gamma = FakeGammaClient()
    gamma.events = multiple_event_payloads(2)
    gamma.event_details["exact-1"] = httpx.ConnectError(
        "TLS EOF",
        request=httpx.Request(
            "GET", "https://gamma-api.polymarket.com/events/exact-1"
        ),
    )
    service = StrategyDataService(
        gamma,
        RecordingHistoryLoader(),
        RecordingTradeLoader(),
        max_workers=2,
    )
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_legs=legs("1-0"),
        total_match_stake=10,
    )
    progress = []

    dataset = service.fetch_dataset(selected, now=NOW, progress=progress.append)

    assert [match.match_id for match in dataset.matches] == ["root-2"]
    assert dataset.report.discovered_matches == 2
    assert dataset.report.updated_matches == 1
    assert dataset.report.failed_matches == 1
    assert dataset.report.match_failures == ("Home 1 vs. Away 1：TLS EOF",)
    assert [event.phase for event in progress].count("match_failed") == 1
    assert progress[-1].phase == "complete"
    assert progress[-1].completed_matches == 2


def test_parallel_gamma_detail_failure_aborts_without_complete_progress_event():
    gamma = FakeGammaClient()
    gamma.events = multiple_event_payloads(3)
    gamma.event_details["exact-2"] = RuntimeError("Gamma unavailable")
    service = StrategyDataService(
        gamma,
        empty_history,
        empty_trades,
        max_workers=3,
    )
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="season",
        selected_legs=legs("1-0"),
        total_match_stake=10,
    )
    progress = []

    with pytest.raises(RuntimeError, match="Gamma unavailable"):
        service.fetch_dataset(selected, now=NOW, progress=progress.append)

    assert not any(event.phase == "complete" for event in progress)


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


def test_fetch_dataset_requests_history_from_thirty_minutes_before_kickoff():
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

    assert history.calls[0][1] == int((KICKOFF - timedelta(minutes=30)).timestamp())
