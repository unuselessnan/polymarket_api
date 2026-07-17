from copy import deepcopy
from datetime import UTC, date, datetime, timedelta

from polymarket_dashboard.backtest import BacktestConfig
from polymarket_dashboard.cache import CacheRepository
from polymarket_dashboard.history import HistoryFetchResult
from polymarket_dashboard.models import PricePoint
from polymarket_dashboard.strategy_sync import StrategyDataService, sync_scope_key

NOW = datetime(2026, 7, 17, 8, tzinfo=UTC)
KICKOFF = datetime(2026, 7, 5, 20, tzinfo=UTC)


class FakeGammaClient:
    def __init__(self):
        self.metadata_calls = 0
        self.event_calls = []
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


def empty_history(_series, _start_ts, _end_ts, _closed):
    return HistoryFetchResult(histories={}, failures={})


def test_competition_catalog_is_dynamic_and_reused_for_twenty_four_hours(tmp_path):
    repository = CacheRepository(tmp_path / "cache.sqlite3")
    gamma = FakeGammaClient()
    service = StrategyDataService(repository, gamma, empty_history)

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
    for score, settlement in (("1-0", 1), ("0-1", 0)):
        exact_markets.append(
            {
                "id": f"market-{score}",
                "question": f"Will the score be {score}?",
                "groupItemTitle": score,
                "sportsMarketType": "soccer_exact_score",
                "outcomes": '["Yes", "No"]',
                "clobTokenIds": f'["token-{score}", "no-{score}"]',
                "outcomePrices": f'["{settlement}", "{1 - settlement}"]',
                "closed": closed,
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


def test_sync_persists_and_freezes_completed_matches_without_refetching_history(tmp_path):
    repository = CacheRepository(tmp_path / "cache.sqlite3")
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    history = RecordingHistoryLoader()
    service = StrategyDataService(repository, gamma, history)
    service.load_competitions(now=NOW)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    first = service.sync(selected, now=NOW)
    second = service.sync(selected, now=NOW + timedelta(minutes=1))

    assert first.discovered_matches == 1
    assert first.cached_matches == 0
    assert first.updated_matches == 1
    assert first.downloaded_price_points == 4
    assert first.new_price_points == 4
    assert first.frozen_matches == 1
    assert first.failed_tokens == 0
    assert second.cached_matches == 1
    assert len(history.calls) == 1
    assert history.calls[0][3] is True
    assert repository.is_match_frozen("636329")
    assert len(repository.load_backtest_matches(("10188",))) == 1
    assert repository.get_sync_state(sync_scope_key(selected)).completed
    _, start_time, end_time = gamma.event_calls[0]
    assert start_time == datetime(2026, 6, 30, 16, tzinfo=UTC)
    assert end_time == datetime(2026, 7, 31, 15, 59, 59, tzinfo=UTC)


def test_sync_updates_open_matches_from_one_minute_before_last_cached_point(tmp_path):
    repository = CacheRepository(tmp_path / "cache.sqlite3")
    gamma = FakeGammaClient()
    gamma.events = event_payloads(ended=False, closed=False)
    history = RecordingHistoryLoader()
    service = StrategyDataService(repository, gamma, history)
    service.load_competitions(now=NOW)
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    first = service.sync(selected, now=NOW)
    second = service.sync(selected, now=NOW + timedelta(minutes=1))

    assert first.frozen_matches == 0
    assert second.cached_matches == 0
    assert len(history.calls) == 2
    assert history.calls[0][3] is False
    assert history.calls[1][1] == int(
        (KICKOFF - timedelta(minutes=31)).timestamp()
    )
    assert repository.load_backtest_matches(("10188",)) == []


class PartialFailureHistoryLoader:
    def __init__(self):
        self.calls = 0

    def __call__(self, series, start_ts, end_ts, closed):
        self.calls += 1
        histories = {
            item.token_id: (PricePoint(KICKOFF - timedelta(minutes=60), 0.1),)
            for item in series
        }
        failures = {"token-0-1": "temporary"} if self.calls == 1 else {}
        return HistoryFetchResult(
            histories=histories,
            failures=failures,
            failed_batches=1 if failures else 0,
        )


def test_sync_retries_failed_tokens_before_freezing_completed_match(tmp_path):
    repository = CacheRepository(tmp_path / "cache.sqlite3")
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    history = PartialFailureHistoryLoader()
    service = StrategyDataService(repository, gamma, history)
    service.load_competitions(now=NOW)
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    first = service.sync(selected, now=NOW)
    second = service.sync(selected, now=NOW + timedelta(minutes=1))

    assert first.failed_tokens == 1
    assert first.failed_batches == 1
    assert first.frozen_matches == 0
    assert second.failed_tokens == 0
    assert second.frozen_matches == 1
    assert history.calls == 2
    assert repository.is_match_frozen("636329")


def test_sync_correlates_exact_score_child_without_game_id_by_title_and_kickoff(
    tmp_path,
):
    repository = CacheRepository(tmp_path / "cache.sqlite3")
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    gamma.events[1]["gameId"] = None
    history = RecordingHistoryLoader()
    service = StrategyDataService(repository, gamma, history)
    service.load_competitions(now=NOW)
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    report = service.sync(selected, now=NOW)

    assert report.discovered_matches == 1
    assert report.frozen_matches == 1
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
        score = item["groupItemTitle"]
        item["id"] = f"ucl-market-{score}"
        item["clobTokenIds"] = f'["ucl-token-{score}", "ucl-no-{score}"]'
    gamma.events = premier_league + champions_league
    service = StrategyDataService(repository, gamma, RecordingHistoryLoader())
    service.load_competitions(now=NOW)
    selected = BacktestConfig(
        competition_ids=("10188", "10204"), date_mode="season"
    )

    report = service.sync(selected, now=NOW)

    assert report.discovered_matches == 2
    loaded = repository.load_backtest_matches(("10188", "10204"))
    assert {item.competition_id for item in loaded} == {"10188", "10204"}
