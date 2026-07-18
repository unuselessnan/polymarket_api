import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from polymarket_dashboard.backtest import EXACT_SCORE_KEYS
from polymarket_dashboard.cache import (
    CachedCompetition,
    CachedMarket,
    CachedMatch,
    CacheRepository,
    SyncState,
)
from polymarket_dashboard.models import PricePoint, TradePoint

KICKOFF = datetime(2026, 7, 5, 20, tzinfo=UTC)
CLOSED_TIME = KICKOFF + timedelta(hours=3)


def competition() -> CachedCompetition:
    return CachedCompetition(
        series_id="11433",
        sport_code="fifwc",
        title="FIFA World Cup",
        slug="soccer-fifwc",
        season_start=datetime(2026, 6, 11, tzinfo=UTC),
        active=True,
        updated_at=datetime(2026, 7, 17, tzinfo=UTC),
    )


def cached_match(*, ended: bool = True) -> CachedMatch:
    return CachedMatch(
        match_id="636329",
        game_id="90086987",
        competition_id="11433",
        exact_score_event_id="636345",
        title="United States vs. Bosnia and Herzegovina",
        kickoff=KICKOFF,
        finished_time=KICKOFF + timedelta(hours=2),
        final_score="1-0",
        ended=ended,
        updated_at=datetime(2026, 7, 17, tzinfo=UTC),
    )


def cached_market(score: str, settlement: float) -> CachedMarket:
    return CachedMarket(
        market_id=f"market-{score}",
        match_id="636329",
        score=score,
        token_id=f"token-{score}",
        settlement_value=settlement,
        closed=True,
        closed_time=CLOSED_TIME,
    )


def test_cache_persists_normalized_backtest_data_and_deduplicates_prices(tmp_path):
    path = tmp_path / "cache.sqlite3"
    repository = CacheRepository(path)
    repository.upsert_competitions([competition()])
    repository.upsert_match(cached_match())
    repository.upsert_markets(
        [cached_market("1-0", 1.0), cached_market("0-1", 0.0)]
    )
    prices = [
        PricePoint(KICKOFF - timedelta(minutes=60), 0.10),
        PricePoint(KICKOFF - timedelta(minutes=30), 0.30),
    ]

    assert repository.upsert_price_points("token-1-0", prices) == 2
    assert repository.upsert_price_points("token-1-0", prices) == 0
    repository.upsert_price_points(
        "token-0-1", [PricePoint(KICKOFF - timedelta(minutes=60), 0.20)]
    )
    trades = [
        TradePoint(
            KICKOFF - timedelta(minutes=30),
            0.30,
            "SELL",
            100.0,
            "0xtrade",
        )
    ]
    assert repository.upsert_trade_points("token-1-0", trades) == 1
    assert repository.upsert_trade_points("token-1-0", trades) == 0
    repository.mark_history_scanned("token-1-0", CLOSED_TIME, complete=True)
    repository.mark_trades_scanned("token-1-0", KICKOFF, complete=True)

    reopened = CacheRepository(path)
    assert reopened.list_competitions() == [competition()]
    loaded = reopened.load_backtest_matches(("11433",))
    assert len(loaded) == 1
    assert loaded[0].match_id == "636329"
    assert {market.score for market in loaded[0].markets} == {"1-0", "0-1"}
    one_zero = next(item for item in loaded[0].markets if item.score == "1-0")
    zero_one = next(item for item in loaded[0].markets if item.score == "0-1")
    assert one_zero.prices == tuple(prices)
    assert one_zero.trades == tuple(trades)
    assert one_zero.closed_time == CLOSED_TIME
    assert one_zero.history_complete
    assert one_zero.trades_complete
    assert not zero_one.history_complete
    assert not zero_one.trades_complete
    assert reopened.last_price_timestamp("token-1-0") == prices[-1].timestamp_utc
    assert reopened.last_trade_timestamp("token-1-0") == trades[-1].timestamp_utc
    assert reopened.trade_scanned_through("token-1-0") == KICKOFF
    assert reopened.history_scanned_through("token-1-0") == CLOSED_TIME

    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 5
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"


def test_cache_freezes_only_after_all_seventeen_markets_are_complete(tmp_path):
    repository = CacheRepository(tmp_path / "cache.sqlite3")
    repository.upsert_competitions([competition()])
    repository.upsert_match(cached_match())
    repository.upsert_markets(
        [
            cached_market(score, 1.0 if score == "1-0" else 0.0)
            for score in EXACT_SCORE_KEYS
        ]
    )

    for score in EXACT_SCORE_KEYS[:-1]:
        repository.mark_history_scanned(
            f"token-{score}", CLOSED_TIME, complete=True
        )
        repository.mark_trades_complete(f"token-{score}")
    assert not repository.freeze_match_if_complete("636329")
    assert not repository.is_match_frozen("636329")

    repository.mark_history_complete("token-other")
    repository.mark_trades_complete("token-other")
    assert not repository.freeze_match_if_complete("636329")
    assert not repository.is_match_frozen("636329")

    repository.mark_history_scanned("token-other", CLOSED_TIME, complete=True)
    assert repository.freeze_match_if_complete("636329")
    assert repository.is_match_frozen("636329")


def test_cache_exposes_per_token_history_completion(tmp_path):
    repository = CacheRepository(tmp_path / "cache.sqlite3")
    repository.upsert_competitions([competition()])
    repository.upsert_match(cached_match())
    repository.upsert_markets([cached_market("other", 0.0)])

    assert not repository.is_history_complete("token-other")
    assert not repository.is_trades_complete("token-other")
    repository.mark_history_scanned("token-other", CLOSED_TIME, complete=True)
    repository.mark_trades_complete("token-other")
    assert repository.is_history_complete("token-other")
    assert repository.is_trades_complete("token-other")
    assert repository.history_scanned_through("token-other") == CLOSED_TIME

    repository.mark_history_scanned(
        "token-other", CLOSED_TIME - timedelta(minutes=1)
    )
    assert repository.history_scanned_through("token-other") == CLOSED_TIME


def test_cache_does_not_erase_a_known_close_time_when_metadata_omits_it(tmp_path):
    repository = CacheRepository(tmp_path / "cache.sqlite3")
    repository.upsert_competitions([competition()])
    repository.upsert_match(cached_match())
    market = cached_market("1-0", 1.0)
    repository.upsert_markets([market])

    repository.upsert_markets([replace(market, closed_time=None)])

    loaded = repository.load_backtest_matches(("11433",))[0]
    assert loaded.markets[0].closed_time == CLOSED_TIME


def test_cache_migrates_v1_markets_and_prices_without_data_loss(tmp_path):
    path = tmp_path / "cache.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE competitions (
                series_id TEXT PRIMARY KEY, sport_code TEXT NOT NULL,
                title TEXT NOT NULL, slug TEXT NOT NULL, season_start TEXT,
                active INTEGER NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE matches (
                match_id TEXT PRIMARY KEY, game_id TEXT NOT NULL,
                competition_id TEXT NOT NULL REFERENCES competitions(series_id),
                exact_score_event_id TEXT NOT NULL, title TEXT NOT NULL,
                kickoff TEXT NOT NULL, finished_time TEXT, final_score TEXT,
                ended INTEGER NOT NULL, frozen INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL, UNIQUE (competition_id, game_id)
            );
            CREATE TABLE markets (
                market_id TEXT PRIMARY KEY,
                match_id TEXT NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
                score TEXT NOT NULL CHECK (score IN ('1-0', '0-1')),
                token_id TEXT NOT NULL UNIQUE, settlement_value REAL,
                closed INTEGER NOT NULL, history_complete INTEGER NOT NULL DEFAULT 0,
                UNIQUE (match_id, score)
            );
            CREATE TABLE price_points (
                token_id TEXT NOT NULL REFERENCES markets(token_id) ON DELETE CASCADE,
                timestamp INTEGER NOT NULL, price REAL NOT NULL,
                PRIMARY KEY (token_id, timestamp)
            );
            CREATE TABLE sync_state (
                scope_key TEXT PRIMARY KEY, updated_at TEXT NOT NULL,
                completed INTEGER NOT NULL, error TEXT
            );
            INSERT INTO competitions VALUES (
                '11433', 'fifwc', 'FIFA World Cup', 'soccer-fifwc', NULL, 1,
                '2026-07-17T00:00:00+00:00'
            );
            INSERT INTO matches VALUES (
                '636329', '90086987', '11433', '636345', 'USA vs Bosnia',
                '2026-07-05T20:00:00+00:00', '2026-07-05T22:00:00+00:00',
                '1-0', 1, 1, '2026-07-17T00:00:00+00:00'
            );
            INSERT INTO markets VALUES (
                'market-1-0', '636329', '1-0', 'token-1-0', 1.0, 1, 1
            );
            INSERT INTO price_points VALUES ('token-1-0', 1783280400, 0.1);
            PRAGMA user_version = 1;
            """
        )

    repository = CacheRepository(path)
    repository.upsert_markets([cached_market("other", 0.0)])

    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 5
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute("SELECT COUNT(*) FROM markets").fetchone()[0] == 2
        assert connection.execute("SELECT COUNT(*) FROM price_points").fetchone()[0] == 1
    assert not repository.is_history_complete("token-1-0")
    assert repository.history_scanned_through("token-1-0") is None
    assert not repository.is_trades_complete("token-1-0")
    assert not repository.is_match_frozen("636329")


def test_cache_migrates_v4_by_reopening_incomplete_history_without_losing_prices(
    tmp_path,
):
    path = tmp_path / "cache.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE matches (
                match_id TEXT PRIMARY KEY,
                frozen INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE markets (
                market_id TEXT PRIMARY KEY,
                match_id TEXT NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
                score TEXT NOT NULL,
                token_id TEXT NOT NULL UNIQUE,
                settlement_value REAL,
                closed INTEGER NOT NULL,
                history_complete INTEGER NOT NULL DEFAULT 0,
                trades_complete INTEGER NOT NULL DEFAULT 0,
                trades_scanned_through INTEGER,
                UNIQUE (match_id, score)
            );
            CREATE TABLE price_points (
                token_id TEXT NOT NULL REFERENCES markets(token_id) ON DELETE CASCADE,
                timestamp INTEGER NOT NULL,
                price REAL NOT NULL,
                PRIMARY KEY (token_id, timestamp)
            );
            INSERT INTO matches VALUES ('636329', 1);
            INSERT INTO markets VALUES (
                'market-1-0', '636329', '1-0', 'token-1-0', 1.0, 1, 1, 1,
                1783288800
            );
            INSERT INTO price_points VALUES ('token-1-0', 1783280400, 0.1);
            PRAGMA user_version = 4;
            """
        )

    CacheRepository(path)

    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 5
        assert connection.execute(
            "SELECT history_complete, history_scanned_through, closed_time FROM markets"
        ).fetchone() == (0, None, None)
        assert connection.execute("SELECT frozen FROM matches").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM price_points").fetchone()[0] == 1


def test_cache_reports_counts_and_persists_sync_state(tmp_path):
    repository = CacheRepository(tmp_path / "cache.sqlite3")
    repository.upsert_competitions([competition()])
    repository.upsert_match(cached_match())
    repository.upsert_markets(
        [cached_market("1-0", 1.0), cached_market("0-1", 0.0)]
    )
    repository.upsert_price_points(
        "token-1-0", [PricePoint(KICKOFF - timedelta(minutes=60), 0.10)]
    )
    state = SyncState(
        scope_key="11433|season",
        updated_at=datetime(2026, 7, 17, 8, tzinfo=UTC),
        completed=False,
        error="token-0-1 temporary",
    )

    repository.upsert_sync_state(state)

    stats = repository.cache_stats()
    assert stats.competitions == 1
    assert stats.matches == 1
    assert stats.frozen_matches == 0
    assert stats.price_points == 1
    assert stats.trade_points == 0
    assert repository.get_sync_state("11433|season") == state

    repository.upsert_match(
        replace(
            cached_match(ended=False),
            match_id="live-match",
            game_id="live-game",
            finished_time=None,
        )
    )
    assert repository.count_open_matches(("11433",)) == 1
    assert (
        repository.count_open_matches(
            ("11433",), end_time=KICKOFF - timedelta(days=1)
        )
        == 0
    )
