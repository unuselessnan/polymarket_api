"""Competition discovery and persistent strategy-data synchronization."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from .backtest import BacktestConfig
from .cache import (
    CachedCompetition,
    CachedMarket,
    CachedMatch,
    CacheRepository,
    SyncState,
)
from .dashboard import EXACT_SCORE_PATTERN
from .history import HistoryFetchResult
from .models import EventGroup, MarketInfo, MarketSeries
from .trades import TradeFetchResult

SHANGHAI = ZoneInfo("Asia/Shanghai")
MAX_FALLBACK_MATCH_DURATION = timedelta(hours=3)

HistoryLoader = Callable[
    [list[MarketSeries], int, int, bool],
    HistoryFetchResult,
]
TradeLoader = Callable[[tuple[MarketSeries, ...], int, int, bool], TradeFetchResult]


class StrategyGammaClient(Protocol):
    def get_event_by_id(self, event_id: str) -> dict[str, Any] | None: ...

    def get_tag_by_slug(self, slug: str) -> dict[str, Any]: ...

    def get_sports_metadata(self) -> list[dict[str, Any]]: ...

    def get_series_by_ids(self, series_ids: list[str]) -> list[dict[str, Any]]: ...

    def list_events_by_series(
        self,
        series_ids: list[str],
        *,
        start_time_min: datetime | None,
        start_time_max: datetime | None,
    ) -> list[dict[str, Any]]: ...


def _datetime(value: Any) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class SyncReport:
    discovered_matches: int
    cached_matches: int
    updated_matches: int
    downloaded_price_points: int
    new_price_points: int
    frozen_matches: int
    failed_tokens: int
    failed_batches: int
    downloaded_trade_points: int = 0
    new_trade_points: int = 0
    failed_trade_events: int = 0


def _date_bounds(config: BacktestConfig) -> tuple[datetime | None, datetime | None]:
    if config.date_mode == "season":
        return None, None
    assert config.start_date is not None
    assert config.end_date is not None
    start = datetime.combine(config.start_date, time.min, tzinfo=SHANGHAI).astimezone(UTC)
    end = (
        datetime.combine(
            config.end_date + timedelta(days=1), time.min, tzinfo=SHANGHAI
        ).astimezone(UTC)
        - timedelta(seconds=1)
    )
    return start, end


def sync_scope_key(config: BacktestConfig) -> str:
    competitions = ",".join(sorted(config.competition_ids))
    scores = ",".join(config.selected_scores)
    start = config.start_date.isoformat() if config.start_date else ""
    end = config.end_date.isoformat() if config.end_date else ""
    return f"{competitions}|{config.date_mode}|{start}|{end}|{scores}"


def _score_market(markets: tuple[MarketInfo, ...], score: str) -> MarketInfo | None:
    for market in markets:
        if score == "other" and "any other score" in market.label.casefold():
            return market
        match = EXACT_SCORE_PATTERN.search(market.label)
        if match and f"{int(match.group(1))}-{int(match.group(2))}" == score:
            return market
    return None


def _settlement_value(market: MarketInfo) -> float | None:
    if not market.closed or not market.outcome_prices:
        return None
    value = float(market.outcome_prices[0])
    return value if value in (0.0, 1.0) else None


def _base_match_title(title: str) -> str:
    return re.sub(r"\s*-\s*Exact Score\s*$", "", title, flags=re.IGNORECASE).casefold()


def _effective_finished_time(
    root: EventGroup,
    exact: EventGroup,
    *,
    ended: bool,
    now: datetime,
) -> datetime | None:
    if not ended or root.start_time is None:
        return root.finished_time
    explicit = root.finished_time or exact.finished_time
    if explicit is not None:
        return explicit

    maximum = root.start_time + MAX_FALLBACK_MATCH_DURATION
    market_closes = [
        market.closed_time
        for market in exact.markets
        if market.closed_time is not None and market.closed_time > root.start_time
    ]
    inferred = min(max(market_closes), maximum) if market_closes else maximum
    return min(inferred, now)


def _history_target(
    market: MarketInfo,
    *,
    ended: bool,
    now: datetime,
) -> tuple[datetime, bool] | None:
    if ended and market.closed:
        if market.closed_time is None:
            return None
        return market.closed_time, True
    return now, False


class StrategyDataService:
    """Keep the competition catalog and selected match histories in SQLite."""

    catalog_ttl = timedelta(hours=24)

    def __init__(
        self,
        repository: CacheRepository,
        gamma_client: StrategyGammaClient,
        history_loader: HistoryLoader,
        trade_loader: TradeLoader,
    ) -> None:
        self.repository = repository
        self.gamma_client = gamma_client
        self.history_loader = history_loader
        self.trade_loader = trade_loader
        self._exact_event_details: dict[str, EventGroup] = {}

    def _complete_exact_group(
        self,
        exact: EventGroup,
        selected_scores: tuple[str, ...],
    ) -> EventGroup:
        """Refresh a possibly abbreviated child event once per service lifetime."""
        selected = {
            score: _score_market(exact.markets, score) for score in selected_scores
        }
        if all(
            market is not None and market.available_outcome_indexes
            for market in selected.values()
        ):
            return exact

        cached = self._exact_event_details.get(exact.id)
        if cached is not None:
            return cached
        try:
            payload = self.gamma_client.get_event_by_id(exact.id)
            refreshed = EventGroup.from_api(payload) if payload is not None else exact
        except Exception:  # noqa: BLE001 - keep syncing markets from the series payload
            return exact
        if not refreshed.has_market_type("soccer_exact_score"):
            refreshed = exact
        self._exact_event_details[exact.id] = refreshed
        return refreshed

    def load_competitions(
        self, *, now: datetime, force: bool = False
    ) -> list[CachedCompetition]:
        cached = self.repository.list_competitions()
        if (
            not force
            and cached
            and all(now - item.updated_at < self.catalog_ttl for item in cached)
        ):
            return cached

        tag = self.gamma_client.get_tag_by_slug("soccer")
        soccer_tag = str(tag.get("id") or "")
        if not soccer_tag:
            raise ValueError("Polymarket 元数据中没有 soccer 标签")
        sports = self.gamma_client.get_sports_metadata()
        soccer_sports = []
        for sport in sports:
            sport_tags = {
                value.strip() for value in str(sport.get("tags") or "").split(",")
            }
            if soccer_tag in sport_tags:
                soccer_sports.append(sport)
        series_ids = list(
            dict.fromkeys(str(sport.get("series") or "") for sport in soccer_sports)
        )
        series_by_id = {
            str(item["id"]): item
            for item in self.gamma_client.get_series_by_ids(series_ids)
        }
        competitions: list[CachedCompetition] = []
        for sport in soccer_sports:
            series_id = str(sport.get("series") or "")
            series = series_by_id.get(series_id)
            if series is None or not series.get("title"):
                continue
            competitions.append(
                CachedCompetition(
                    series_id=series_id,
                    sport_code=str(sport.get("sport") or ""),
                    title=str(series["title"]),
                    slug=str(series.get("slug") or ""),
                    season_start=_datetime(series.get("startDate")),
                    active=bool(series.get("active")),
                    updated_at=now,
                )
            )
        self.repository.upsert_competitions(competitions)
        return self.repository.list_competitions()

    def sync(self, config: BacktestConfig, *, now: datetime) -> SyncReport:
        start_time, end_time = _date_bounds(config)
        payloads = self.gamma_client.list_events_by_series(
            list(config.competition_ids),
            start_time_min=start_time,
            start_time_max=end_time,
        )
        competitions = {
            competition.series_id: competition
            for competition in self.load_competitions(now=now)
        }
        groups = [EventGroup.from_api(payload) for payload in payloads]
        roots = [group for group in groups if group.has_market_type("moneyline")]
        exact_groups = [
            group for group in groups if group.has_market_type("soccer_exact_score")
        ]

        discovered_matches = 0
        cached_matches = 0
        updated_matches = 0
        downloaded_price_points = 0
        new_price_points = 0
        frozen_matches = 0
        failed_tokens = 0
        failed_batches = 0
        downloaded_trade_points = 0
        new_trade_points = 0
        failed_trade_events = 0

        used_exact_ids: set[str] = set()
        for root in roots:
            exact = next(
                (
                    group
                    for group in exact_groups
                    if group.id not in used_exact_ids
                    and (
                        (root.game_id is not None and group.game_id == root.game_id)
                        or (
                            group.start_time == root.start_time
                            and _base_match_title(group.title)
                            == _base_match_title(root.title)
                        )
                    )
                ),
                None,
            )
            if exact is None or root.start_time is None:
                continue
            used_exact_ids.add(exact.id)
            exact = self._complete_exact_group(exact, config.selected_scores)
            game_id = root.game_id or root.id
            competition = next(
                (
                    item
                    for item in competitions.values()
                    if item.slug == root.series_slug
                ),
                None,
            )
            if competition is None and len(config.competition_ids) == 1:
                competition = competitions.get(config.competition_ids[0])
            if competition is None:
                continue

            discovered_matches += 1
            ended = bool(root.ended or (root.closed and root.finished_time is not None))
            finished_time = _effective_finished_time(
                root,
                exact,
                ended=ended,
                now=now,
            )
            cached_match = CachedMatch(
                match_id=root.id,
                game_id=game_id,
                competition_id=competition.series_id,
                exact_score_event_id=exact.id,
                title=root.title,
                kickoff=root.start_time,
                finished_time=finished_time,
                final_score=root.score,
                ended=ended,
                updated_at=now,
            )
            self.repository.upsert_match(cached_match)

            selected_markets = {
                score: _score_market(exact.markets, score)
                for score in config.selected_scores
            }
            typed_markets = {
                score: market
                for score, market in selected_markets.items()
                if market is not None and market.available_outcome_indexes
            }
            cached_markets = [
                CachedMarket(
                    market_id=market.id,
                    match_id=root.id,
                    score=score,
                    token_id=market.token_ids[0],
                    settlement_value=_settlement_value(market),
                    closed=market.closed,
                    closed_time=market.closed_time,
                )
                for score, market in typed_markets.items()
            ]
            self.repository.upsert_markets(cached_markets)
            if not cached_markets:
                continue
            if self.repository.is_match_frozen(root.id):
                cached_matches += 1
                continue

            series = [
                MarketSeries(
                    market_id=market.id,
                    event_id=exact.id,
                    event_title=exact.title,
                    market_type="soccer_exact_score",
                    label=score,
                    outcome_index=0,
                    outcome_label="Yes",
                    token_id=market.token_ids[0],
                    condition_id=market.condition_id,
                    closed_time=market.closed_time,
                )
                for score, market in typed_markets.items()
            ]
            markets_by_token = {
                market.token_ids[0]: market for market in typed_markets.values()
            }
            needed_history_series: list[MarketSeries] = []
            for item in series:
                market = markets_by_token[item.token_id]
                scanned = self.repository.history_scanned_through(item.token_id)
                if (
                    not ended
                    or not self.repository.is_history_complete(item.token_id)
                    or market.closed_time is None
                    or scanned is None
                    or scanned < market.closed_time
                ):
                    needed_history_series.append(item)
            needed_trade_series = [
                item
                for item in series
                if not ended
                or not self.repository.is_trades_complete(item.token_id)
            ]
            if not needed_history_series and not needed_trade_series:
                cached_matches += 1
                if ended and self.repository.freeze_match_if_complete(root.id):
                    frozen_matches += 1
                continue

            window_start = root.start_time - timedelta(minutes=60)
            trade_end = finished_time if ended else now
            updated_matches += 1

            if needed_history_series:
                requested_history_series: list[MarketSeries] = []
                history_starts: list[datetime] = []
                history_targets: dict[str, tuple[datetime, bool]] = {}
                for item in needed_history_series:
                    target_result = _history_target(
                        markets_by_token[item.token_id],
                        ended=ended,
                        now=now,
                    )
                    if target_result is None:
                        failed_tokens += 1
                        continue
                    target, complete = target_result
                    if target <= window_start:
                        failed_tokens += 1
                        continue
                    scanned = self.repository.history_scanned_through(item.token_id)
                    force_closed_refresh = (
                        complete
                        and not self.repository.is_history_complete(item.token_id)
                    )
                    if (
                        scanned is not None
                        and scanned >= target
                        and not force_closed_refresh
                    ):
                        self.repository.mark_history_scanned(
                            item.token_id,
                            scanned,
                            complete=complete,
                        )
                        continue
                    last_point = self.repository.last_price_timestamp(item.token_id)
                    if (
                        force_closed_refresh
                        and scanned is not None
                        and scanned >= target
                    ):
                        anchor = (
                            last_point
                            if last_point is not None and last_point <= target
                            else None
                        )
                    else:
                        anchor = scanned or last_point
                    history_starts.append(
                        max(window_start, anchor - timedelta(minutes=1))
                        if anchor
                        else window_start
                    )
                    requested_history_series.append(item)
                    history_targets[item.token_id] = target_result
                if requested_history_series:
                    history_end = max(
                        target for target, _complete in history_targets.values()
                    )
                    try:
                        result = self.history_loader(
                            requested_history_series,
                            int(min(history_starts).timestamp()),
                            int(history_end.timestamp()),
                            ended,
                        )
                    except Exception as error:  # noqa: BLE001 - isolate match retries
                        message = str(error) or error.__class__.__name__
                        result = HistoryFetchResult(
                            histories={},
                            failures={
                                item.token_id: message
                                for item in requested_history_series
                            },
                            failed_batches=1,
                        )
                    downloaded_price_points += sum(
                        len(points) for points in result.histories.values()
                    )
                    failed_tokens += len(result.failures)
                    failed_batches += result.failed_batches
                    for item in requested_history_series:
                        if item.token_id in result.failures:
                            continue
                        new_price_points += self.repository.upsert_price_points(
                            item.token_id, result.histories.get(item.token_id, ())
                        )
                        target, complete = history_targets[item.token_id]
                        self.repository.mark_history_scanned(
                            item.token_id,
                            target,
                            complete=complete,
                        )

            if (
                needed_trade_series
                and trade_end is not None
                and trade_end > window_start
            ):
                trade_starts = []
                for item in needed_trade_series:
                    last_timestamp = self.repository.trade_scanned_through(item.token_id)
                    trade_starts.append(
                        max(window_start, last_timestamp - timedelta(minutes=1))
                        if last_timestamp
                        else window_start
                    )
                trade_result = self.trade_loader(
                    tuple(needed_trade_series),
                    int(min(trade_starts).timestamp()),
                    int(trade_end.timestamp()),
                    ended,
                )
                failed_trade_events += int(bool(trade_result.failures))
                downloaded_trade_points += sum(
                    len(points) for points in trade_result.trades.values()
                )
                for item in needed_trade_series:
                    if item.token_id in trade_result.failures:
                        continue
                    new_trade_points += self.repository.upsert_trade_points(
                        item.token_id,
                        trade_result.trades.get(item.token_id, ()),
                    )
                    self.repository.mark_trades_scanned(
                        item.token_id,
                        trade_end,
                        complete=ended,
                    )
            if ended and self.repository.freeze_match_if_complete(root.id):
                frozen_matches += 1

        report = SyncReport(
            discovered_matches=discovered_matches,
            cached_matches=cached_matches,
            updated_matches=updated_matches,
            downloaded_price_points=downloaded_price_points,
            new_price_points=new_price_points,
            frozen_matches=frozen_matches,
            failed_tokens=failed_tokens,
            failed_batches=failed_batches,
            downloaded_trade_points=downloaded_trade_points,
            new_trade_points=new_trade_points,
            failed_trade_events=failed_trade_events,
        )
        self.repository.upsert_sync_state(
            SyncState(
                scope_key=sync_scope_key(config),
                updated_at=now,
                completed=failed_tokens == 0 and failed_trade_events == 0,
                error=(
                    None
                    if failed_tokens == 0 and failed_trade_events == 0
                    else (
                        f"{failed_tokens} 个 token、"
                        f"{failed_trade_events} 场成交历史同步失败"
                    )
                ),
            )
        )
        return report
