"""SQLite-backed persistent cache for competition and price history data."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .backtest import EXACT_SCORE_KEYS, MarketBacktestData, MatchBacktestData
from .models import PricePoint, TradePoint


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _datetime(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value).astimezone(UTC) if value else None


@dataclass(frozen=True, slots=True)
class CachedCompetition:
    series_id: str
    sport_code: str
    title: str
    slug: str
    season_start: datetime | None
    active: bool
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class CachedMatch:
    match_id: str
    game_id: str
    competition_id: str
    exact_score_event_id: str
    title: str
    kickoff: datetime
    finished_time: datetime | None
    final_score: str | None
    ended: bool
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class CachedMarket:
    market_id: str
    match_id: str
    score: str
    token_id: str
    settlement_value: float | None
    closed: bool
    closed_time: datetime | None


@dataclass(frozen=True, slots=True)
class SyncState:
    scope_key: str
    updated_at: datetime
    completed: bool
    error: str | None


@dataclass(frozen=True, slots=True)
class CacheStats:
    competitions: int
    matches: int
    frozen_matches: int
    price_points: int
    trade_points: int = 0


class CacheRepository:
    """Persist normalized API data and expose backtest-ready records."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > 5:
                raise RuntimeError(f"不支持的缓存数据库版本：{version}")
            if version == 0:
                self._create_v2_schema(connection)
                version = 2
            if version == 1:
                self._migrate_v1_to_v2(connection)
                version = 2
            if version == 2:
                self._migrate_v2_to_v3(connection)
                version = 3
            if version == 3:
                self._migrate_v3_to_v4(connection)
                version = 4
            if version == 4:
                self._migrate_v4_to_v5(connection)

    @staticmethod
    def _create_market_tables(connection: sqlite3.Connection) -> None:
        allowed_scores = ", ".join(f"'{score}'" for score in EXACT_SCORE_KEYS)
        connection.execute(
            f"""
            CREATE TABLE markets (
                market_id TEXT PRIMARY KEY,
                match_id TEXT NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
                score TEXT NOT NULL CHECK (score IN ({allowed_scores})),
                token_id TEXT NOT NULL UNIQUE,
                settlement_value REAL,
                closed INTEGER NOT NULL,
                history_complete INTEGER NOT NULL DEFAULT 0,
                UNIQUE (match_id, score)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE price_points (
                token_id TEXT NOT NULL REFERENCES markets(token_id) ON DELETE CASCADE,
                timestamp INTEGER NOT NULL,
                price REAL NOT NULL,
                PRIMARY KEY (token_id, timestamp)
            )
            """
        )

    def _create_v2_schema(self, connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            CREATE TABLE competitions (
                series_id TEXT PRIMARY KEY,
                sport_code TEXT NOT NULL,
                title TEXT NOT NULL,
                slug TEXT NOT NULL,
                season_start TEXT,
                active INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE matches (
                match_id TEXT PRIMARY KEY,
                game_id TEXT NOT NULL,
                competition_id TEXT NOT NULL REFERENCES competitions(series_id),
                exact_score_event_id TEXT NOT NULL,
                title TEXT NOT NULL,
                kickoff TEXT NOT NULL,
                finished_time TEXT,
                final_score TEXT,
                ended INTEGER NOT NULL,
                frozen INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                UNIQUE (competition_id, game_id)
            );
            """
        )
        self._create_market_tables(connection)
        connection.executescript(
            """
            CREATE TABLE sync_state (
                scope_key TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                completed INTEGER NOT NULL,
                error TEXT
            );
            PRAGMA user_version = 2;
            """
        )

    def _migrate_v1_to_v2(self, connection: sqlite3.Connection) -> None:
        connection.commit()
        connection.execute("PRAGMA foreign_keys = OFF")
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("ALTER TABLE price_points RENAME TO price_points_v1")
            connection.execute("ALTER TABLE markets RENAME TO markets_v1")
            self._create_market_tables(connection)
            connection.execute(
                """
                INSERT INTO markets (
                    market_id, match_id, score, token_id, settlement_value,
                    closed, history_complete
                )
                SELECT
                    market_id, match_id, score, token_id, settlement_value,
                    closed, history_complete
                FROM markets_v1
                """
            )
            connection.execute(
                """
                INSERT INTO price_points (token_id, timestamp, price)
                SELECT token_id, timestamp, price FROM price_points_v1
                """
            )
            connection.execute("UPDATE matches SET frozen = 0")
            connection.execute("DROP TABLE price_points_v1")
            connection.execute("DROP TABLE markets_v1")
            connection.execute("PRAGMA user_version = 2")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.execute("PRAGMA foreign_keys = ON")

    @staticmethod
    def _migrate_v2_to_v3(connection: sqlite3.Connection) -> None:
        connection.execute(
            "ALTER TABLE markets ADD COLUMN trades_complete INTEGER NOT NULL DEFAULT 0"
        )
        connection.execute(
            """
            CREATE TABLE trade_points (
                token_id TEXT NOT NULL REFERENCES markets(token_id) ON DELETE CASCADE,
                timestamp INTEGER NOT NULL,
                price REAL NOT NULL,
                side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
                size REAL NOT NULL,
                transaction_hash TEXT NOT NULL,
                PRIMARY KEY (
                    token_id, timestamp, price, side, size, transaction_hash
                )
            )
            """
        )
        connection.execute("UPDATE matches SET frozen = 0")
        connection.execute("PRAGMA user_version = 3")

    @staticmethod
    def _migrate_v3_to_v4(connection: sqlite3.Connection) -> None:
        connection.execute(
            "ALTER TABLE markets ADD COLUMN trades_scanned_through INTEGER"
        )
        connection.execute("PRAGMA user_version = 4")

    @staticmethod
    def _migrate_v4_to_v5(connection: sqlite3.Connection) -> None:
        connection.execute("ALTER TABLE markets ADD COLUMN closed_time TEXT")
        connection.execute(
            "ALTER TABLE markets ADD COLUMN history_scanned_through INTEGER"
        )
        connection.execute("UPDATE markets SET history_complete = 0")
        connection.execute("UPDATE matches SET frozen = 0")
        connection.execute("PRAGMA user_version = 5")

    def upsert_competitions(self, competitions: list[CachedCompetition]) -> None:
        with self._connection() as connection:
            connection.executemany(
                """
                INSERT INTO competitions (
                    series_id, sport_code, title, slug, season_start, active, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(series_id) DO UPDATE SET
                    sport_code=excluded.sport_code,
                    title=excluded.title,
                    slug=excluded.slug,
                    season_start=excluded.season_start,
                    active=excluded.active,
                    updated_at=excluded.updated_at
                """,
                [
                    (
                        item.series_id,
                        item.sport_code,
                        item.title,
                        item.slug,
                        _iso(item.season_start),
                        int(item.active),
                        _iso(item.updated_at),
                    )
                    for item in competitions
                ],
            )
    def list_competitions(self) -> list[CachedCompetition]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM competitions ORDER BY title, series_id"
            ).fetchall()
        return [
            CachedCompetition(
                series_id=row["series_id"],
                sport_code=row["sport_code"],
                title=row["title"],
                slug=row["slug"],
                season_start=_datetime(row["season_start"]),
                active=bool(row["active"]),
                updated_at=_datetime(row["updated_at"]),  # type: ignore[arg-type]
            )
            for row in rows
        ]

    def upsert_match(self, match: CachedMatch) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO matches (
                    match_id, game_id, competition_id, exact_score_event_id, title,
                    kickoff, finished_time, final_score, ended, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(match_id) DO UPDATE SET
                    game_id=excluded.game_id,
                    competition_id=excluded.competition_id,
                    exact_score_event_id=excluded.exact_score_event_id,
                    title=excluded.title,
                    kickoff=excluded.kickoff,
                    finished_time=excluded.finished_time,
                    final_score=excluded.final_score,
                    ended=excluded.ended,
                    updated_at=excluded.updated_at
                """,
                (
                    match.match_id,
                    match.game_id,
                    match.competition_id,
                    match.exact_score_event_id,
                    match.title,
                    _iso(match.kickoff),
                    _iso(match.finished_time),
                    match.final_score,
                    int(match.ended),
                    _iso(match.updated_at),
                ),
            )

    def upsert_markets(self, markets: list[CachedMarket]) -> None:
        with self._connection() as connection:
            connection.executemany(
                """
                INSERT INTO markets (
                    market_id, match_id, score, token_id, settlement_value, closed,
                    closed_time
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(market_id) DO UPDATE SET
                    match_id=excluded.match_id,
                    score=excluded.score,
                    token_id=excluded.token_id,
                    settlement_value=excluded.settlement_value,
                    closed=excluded.closed,
                    history_complete=CASE
                        WHEN excluded.closed_time IS NOT NULL
                             AND (
                                markets.history_scanned_through IS NULL
                                OR markets.history_scanned_through < CAST(
                                    strftime('%s', excluded.closed_time) AS INTEGER
                                )
                             )
                        THEN 0
                        ELSE markets.history_complete
                    END,
                    closed_time=COALESCE(excluded.closed_time, markets.closed_time)
                """,
                [
                    (
                        item.market_id,
                        item.match_id,
                        item.score,
                        item.token_id,
                        item.settlement_value,
                        int(item.closed),
                        _iso(item.closed_time),
                    )
                    for item in markets
                ],
            )
            for match_id in {item.match_id for item in markets}:
                connection.execute(
                    """
                    UPDATE matches SET frozen = 0
                    WHERE match_id = ?
                      AND frozen = 1
                      AND (
                        (
                            SELECT COUNT(*) FROM markets
                            WHERE match_id = ?
                        ) <> ?
                        OR EXISTS (
                            SELECT 1 FROM markets AS market
                            WHERE market.match_id = ?
                              AND (
                                market.closed <> 1
                                OR market.history_complete <> 1
                                OR market.closed_time IS NULL
                                OR market.history_scanned_through IS NULL
                                OR market.history_scanned_through < CAST(
                                    strftime('%s', market.closed_time) AS INTEGER
                                )
                                OR market.trades_complete <> 1
                                OR market.settlement_value IS NULL
                                OR market.settlement_value NOT IN (0.0, 1.0)
                              )
                        )
                      )
                    """,
                    (match_id, match_id, len(EXACT_SCORE_KEYS), match_id),
                )

    def upsert_price_points(
        self, token_id: str, points: list[PricePoint] | tuple[PricePoint, ...]
    ) -> int:
        unique = {int(point.timestamp_utc.timestamp()): point.probability for point in points}
        if not unique:
            return 0
        placeholders = ",".join("?" for _ in unique)
        with self._connection() as connection:
            existing = connection.execute(
                f"SELECT COUNT(*) FROM price_points "  # noqa: S608 - placeholders only
                f"WHERE token_id = ? AND timestamp IN ({placeholders})",
                (token_id, *unique),
            ).fetchone()[0]
            connection.executemany(
                """
                INSERT INTO price_points (token_id, timestamp, price) VALUES (?, ?, ?)
                ON CONFLICT(token_id, timestamp) DO UPDATE SET price=excluded.price
                """,
                [(token_id, timestamp, price) for timestamp, price in unique.items()],
            )
        return len(unique) - existing

    def last_price_timestamp(self, token_id: str) -> datetime | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT MAX(timestamp) FROM price_points WHERE token_id = ?", (token_id,)
            ).fetchone()
        return datetime.fromtimestamp(row[0], tz=UTC) if row and row[0] is not None else None

    def upsert_trade_points(
        self, token_id: str, points: list[TradePoint] | tuple[TradePoint, ...]
    ) -> int:
        if not points:
            return 0
        values = {
            (
                int(point.timestamp_utc.timestamp()),
                point.price,
                point.side,
                point.size,
                point.transaction_hash,
            )
            for point in points
        }
        with self._connection() as connection:
            before = connection.total_changes
            connection.executemany(
                """
                INSERT OR IGNORE INTO trade_points (
                    token_id, timestamp, price, side, size, transaction_hash
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                [(token_id, *value) for value in values],
            )
            inserted = connection.total_changes - before
        return inserted

    def last_trade_timestamp(self, token_id: str) -> datetime | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT MAX(timestamp) FROM trade_points WHERE token_id = ?", (token_id,)
            ).fetchone()
        return datetime.fromtimestamp(row[0], tz=UTC) if row and row[0] is not None else None

    def mark_trades_scanned(
        self,
        token_id: str,
        through: datetime,
        *,
        complete: bool = False,
    ) -> None:
        timestamp = int(through.timestamp())
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE markets SET
                    trades_scanned_through = CASE
                        WHEN trades_scanned_through IS NULL
                             OR trades_scanned_through < ? THEN ?
                        ELSE trades_scanned_through
                    END,
                    trades_complete = CASE
                        WHEN ? THEN 1 ELSE trades_complete
                    END
                WHERE token_id = ?
                """,
                (timestamp, timestamp, int(complete), token_id),
            )

    def trade_scanned_through(self, token_id: str) -> datetime | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT trades_scanned_through FROM markets WHERE token_id = ?",
                (token_id,),
            ).fetchone()
        if row is None or row["trades_scanned_through"] is None:
            return None
        return datetime.fromtimestamp(row["trades_scanned_through"], tz=UTC)

    def mark_history_complete(self, token_id: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "UPDATE markets SET history_complete = 1 WHERE token_id = ?",
                (token_id,),
            )

    def mark_history_scanned(
        self,
        token_id: str,
        through: datetime,
        *,
        complete: bool = False,
    ) -> None:
        timestamp = int(through.timestamp())
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE markets SET
                    history_scanned_through = CASE
                        WHEN history_scanned_through IS NULL
                             OR history_scanned_through < ? THEN ?
                        ELSE history_scanned_through
                    END,
                    history_complete = CASE
                        WHEN ? THEN 1 ELSE history_complete
                    END
                WHERE token_id = ?
                """,
                (timestamp, timestamp, int(complete), token_id),
            )

    def history_scanned_through(self, token_id: str) -> datetime | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT history_scanned_through FROM markets WHERE token_id = ?",
                (token_id,),
            ).fetchone()
        if row is None or row["history_scanned_through"] is None:
            return None
        return datetime.fromtimestamp(row["history_scanned_through"], tz=UTC)

    def is_history_complete(self, token_id: str) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT history_complete FROM markets WHERE token_id = ?",
                (token_id,),
            ).fetchone()
        return bool(row and row["history_complete"])

    def mark_trades_complete(self, token_id: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "UPDATE markets SET trades_complete = 1 WHERE token_id = ?",
                (token_id,),
            )

    def is_trades_complete(self, token_id: str) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT trades_complete FROM markets WHERE token_id = ?",
                (token_id,),
            ).fetchone()
        return bool(row and row["trades_complete"])

    def freeze_match_if_complete(self, match_id: str) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT
                    m.ended,
                    COUNT(mk.market_id) AS market_count,
                    SUM(
                        mk.closed = 1
                        AND mk.history_complete = 1
                        AND mk.closed_time IS NOT NULL
                        AND mk.history_scanned_through >= CAST(
                            strftime('%s', mk.closed_time) AS INTEGER
                        )
                        AND mk.trades_complete = 1
                        AND mk.settlement_value IN (0.0, 1.0)
                    ) AS complete_count
                FROM matches m
                LEFT JOIN markets mk ON mk.match_id = m.match_id
                WHERE m.match_id = ?
                GROUP BY m.match_id
                """,
                (match_id,),
            ).fetchone()
            complete = bool(
                row
                and row["ended"]
                and row["market_count"] == len(EXACT_SCORE_KEYS)
                and row["complete_count"] == len(EXACT_SCORE_KEYS)
            )
            if complete:
                connection.execute(
                    "UPDATE matches SET frozen = 1 WHERE match_id = ?", (match_id,)
                )
        return complete

    def is_match_frozen(self, match_id: str) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT frozen FROM matches WHERE match_id = ?", (match_id,)
            ).fetchone()
        return bool(row and row["frozen"])

    def upsert_sync_state(self, state: SyncState) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO sync_state (scope_key, updated_at, completed, error)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(scope_key) DO UPDATE SET
                    updated_at=excluded.updated_at,
                    completed=excluded.completed,
                    error=excluded.error
                """,
                (
                    state.scope_key,
                    _iso(state.updated_at),
                    int(state.completed),
                    state.error,
                ),
            )

    def get_sync_state(self, scope_key: str) -> SyncState | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM sync_state WHERE scope_key = ?", (scope_key,)
            ).fetchone()
        if row is None:
            return None
        return SyncState(
            scope_key=row["scope_key"],
            updated_at=_datetime(row["updated_at"]),  # type: ignore[arg-type]
            completed=bool(row["completed"]),
            error=row["error"],
        )

    def cache_stats(self) -> CacheStats:
        with self._connection() as connection:
            competitions = connection.execute(
                "SELECT COUNT(*) FROM competitions"
            ).fetchone()[0]
            matches = connection.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
            frozen_matches = connection.execute(
                "SELECT COUNT(*) FROM matches WHERE frozen = 1"
            ).fetchone()[0]
            price_points = connection.execute(
                "SELECT COUNT(*) FROM price_points"
            ).fetchone()[0]
            trade_points = connection.execute(
                "SELECT COUNT(*) FROM trade_points"
            ).fetchone()[0]
        return CacheStats(
            competitions=competitions,
            matches=matches,
            frozen_matches=frozen_matches,
            price_points=price_points,
            trade_points=trade_points,
        )

    def count_open_matches(
        self,
        competition_ids: tuple[str, ...],
        *,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> int:
        if not competition_ids:
            return 0
        placeholders = ",".join("?" for _ in competition_ids)
        clauses = [f"competition_id IN ({placeholders})", "ended = 0"]
        params: list[object] = list(competition_ids)
        if start_time is not None:
            clauses.append("kickoff >= ?")
            params.append(_iso(start_time))
        if end_time is not None:
            clauses.append("kickoff <= ?")
            params.append(_iso(end_time))
        with self._connection() as connection:
            return connection.execute(
                f"SELECT COUNT(*) FROM matches WHERE {' AND '.join(clauses)}",  # noqa: S608
                params,
            ).fetchone()[0]

    def load_backtest_matches(
        self,
        competition_ids: tuple[str, ...],
        *,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> list[MatchBacktestData]:
        if not competition_ids:
            return []
        placeholders = ",".join("?" for _ in competition_ids)
        clauses = [f"m.competition_id IN ({placeholders})", "m.ended = 1"]
        params: list[object] = list(competition_ids)
        if start_time is not None:
            clauses.append("m.kickoff >= ?")
            params.append(_iso(start_time))
        if end_time is not None:
            clauses.append("m.kickoff <= ?")
            params.append(_iso(end_time))
        with self._connection() as connection:
            match_rows = connection.execute(
                f"""
                SELECT m.*, c.title AS competition_title
                FROM matches m
                JOIN competitions c ON c.series_id = m.competition_id
                WHERE {' AND '.join(clauses)}
                ORDER BY m.kickoff, m.match_id
                """,  # noqa: S608 - placeholders are used for all values
                params,
            ).fetchall()
            result: list[MatchBacktestData] = []
            for match_row in match_rows:
                market_rows = connection.execute(
                    """
                    SELECT * FROM markets WHERE match_id = ? ORDER BY score
                    """,
                    (match_row["match_id"],),
                ).fetchall()
                markets: list[MarketBacktestData] = []
                for market_row in market_rows:
                    price_rows = connection.execute(
                        """
                        SELECT timestamp, price FROM price_points
                        WHERE token_id = ? ORDER BY timestamp
                        """,
                        (market_row["token_id"],),
                    ).fetchall()
                    trade_rows = connection.execute(
                        """
                        SELECT timestamp, price, side, size, transaction_hash
                        FROM trade_points
                        WHERE token_id = ?
                        ORDER BY timestamp, price, side
                        """,
                        (market_row["token_id"],),
                    ).fetchall()
                    markets.append(
                        MarketBacktestData(
                            market_id=market_row["market_id"],
                            score=market_row["score"],
                            token_id=market_row["token_id"],
                            settlement_value=market_row["settlement_value"],
                            prices=tuple(
                                PricePoint(
                                    timestamp_utc=datetime.fromtimestamp(
                                        price_row["timestamp"], tz=UTC
                                    ),
                                    probability=price_row["price"],
                                )
                                for price_row in price_rows
                            ),
                            closed_time=_datetime(market_row["closed_time"]),
                            history_complete=bool(market_row["history_complete"]),
                            trades=tuple(
                                TradePoint(
                                    timestamp_utc=datetime.fromtimestamp(
                                        trade_row["timestamp"], tz=UTC
                                    ),
                                    price=trade_row["price"],
                                    side=trade_row["side"],
                                    size=trade_row["size"],
                                    transaction_hash=trade_row["transaction_hash"],
                                )
                                for trade_row in trade_rows
                            ),
                            trades_complete=bool(market_row["trades_complete"]),
                        )
                    )
                result.append(
                    MatchBacktestData(
                        match_id=match_row["match_id"],
                        competition_id=match_row["competition_id"],
                        competition_title=match_row["competition_title"],
                        title=match_row["title"],
                        kickoff=_datetime(match_row["kickoff"]),  # type: ignore[arg-type]
                        finished_time=_datetime(match_row["finished_time"]),
                        final_score=match_row["final_score"],
                        ended=bool(match_row["ended"]),
                        markets=tuple(markets),
                    )
                )
        return result
