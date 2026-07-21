"""Competition discovery and direct official-API strategy datasets."""

from __future__ import annotations

import re
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from queue import Empty, Queue
from threading import Lock
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import httpx

from .archive.service import (
    ArchiveCollectionError,
    ArchiveLoadResult,
    MatchArchiveService,
)
from .backtest import (
    BacktestConfig,
    DateMode,
    MarketBacktestData,
    MatchBacktestData,
    OutcomeLabel,
)
from .dashboard import EXACT_SCORE_PATTERN
from .history import HistoryFetchResult
from .models import EventGroup, MarketInfo, MarketSeries, ResolvedMatch
from .trades import TradeFetchResult

SHANGHAI = ZoneInfo("Asia/Shanghai")
MAX_FALLBACK_MATCH_DURATION = timedelta(hours=3)
DEFAULT_MAX_WORKERS = 72

HistoryLoader = Callable[
    [list[MarketSeries], int, int, bool],
    HistoryFetchResult,
]
TradeLoader = Callable[[tuple[MarketSeries, ...], int, int, bool], TradeFetchResult]


def _archived_history_result(
    archive: ArchiveLoadResult,
    series: list[MarketSeries],
    start_ts: int,
    end_ts: int,
) -> HistoryFetchResult:
    token_ids = {item.token_id for item in series}
    start = datetime.fromtimestamp(start_ts, tz=UTC)
    end = datetime.fromtimestamp(end_ts, tz=UTC)
    stored = archive.bundle.history
    return HistoryFetchResult(
        histories={
            token_id: tuple(
                point
                for point in stored.histories.get(token_id, ())
                if start <= point.timestamp_utc <= end
            )
            for token_id in token_ids
            if token_id in stored.histories
        },
        failures={
            token_id: message
            for token_id, message in stored.failures.items()
            if token_id in token_ids
        },
        failed_batches=stored.failed_batches,
        quality={
            token_id: quality
            for token_id, quality in stored.quality.items()
            if token_id in token_ids
        },
    )


def _archived_trade_result(
    archive: ArchiveLoadResult,
    series: tuple[MarketSeries, ...],
    start_ts: int,
    end_ts: int,
) -> TradeFetchResult:
    token_ids = {item.token_id for item in series}
    start = datetime.fromtimestamp(start_ts, tz=UTC)
    end = datetime.fromtimestamp(end_ts, tz=UTC)
    stored = archive.bundle.trades
    return TradeFetchResult(
        trades={
            token_id: tuple(
                point
                for point in stored.trades.get(token_id, ())
                if start <= point.timestamp_utc <= end
            )
            for token_id in token_ids
            if token_id in stored.trades
        },
        failures={
            token_id: message
            for token_id, message in stored.failures.items()
            if token_id in token_ids
        },
        quality={
            token_id: quality
            for token_id, quality in stored.quality.items()
            if token_id in token_ids
        },
    )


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
    updated_matches: int
    downloaded_price_points: int
    failed_tokens: int
    failed_batches: int
    downloaded_trade_points: int = 0
    failed_trade_events: int = 0
    raw_trade_rows: int = 0
    selected_token_trade_rows: int = 0
    ignored_sell_trade_rows: int = 0
    ignored_other_token_trade_rows: int = 0
    rejected_neutral_trade_points: int = 0
    rejected_neutral_points: int = 0
    expected_minutes: int = 0
    missing_minutes: int = 0
    failed_matches: int = 0
    match_failures: tuple[str, ...] = ()
    archive_matches: int = 0
    official_api_matches: int = 0


@dataclass(frozen=True, slots=True)
class SyncProgressEvent:
    """Session-only progress state; never stores prices, trades, or token identifiers."""

    phase: str
    message: str
    match_index: int = 0
    match_total: int = 0
    completed_matches: int = 0


ProgressCallback = Callable[[SyncProgressEvent], None]


def _report_progress(
    progress: ProgressCallback | None,
    phase: str,
    message: str,
    *,
    match_index: int = 0,
    match_total: int = 0,
    completed_matches: int = 0,
) -> None:
    if progress is not None:
        progress(
            SyncProgressEvent(
                phase=phase,
                message=message,
                match_index=match_index,
                match_total=match_total,
                completed_matches=completed_matches,
            )
        )


@dataclass(frozen=True, slots=True)
class StrategyDataset:
    scope_key: str
    matches: tuple[MatchBacktestData, ...]
    report: SyncReport
    open_matches: int


@dataclass(frozen=True, slots=True)
class CompetitionInfo:
    series_id: str
    sport_code: str
    title: str
    slug: str
    season_start: datetime | None
    active: bool
    updated_at: datetime


class CompetitionCatalogCache:
    """Process-shareable, official Gamma competition catalog with a bounded TTL."""

    catalog_ttl = timedelta(hours=24)

    def __init__(self, gamma_client: StrategyGammaClient) -> None:
        self.gamma_client = gamma_client
        self._catalog: tuple[CompetitionInfo, ...] = ()
        self._lock = Lock()

    def load(
        self, *, now: datetime, force: bool = False
    ) -> list[CompetitionInfo]:
        with self._lock:
            if (
                not force
                and self._catalog
                and all(
                    now - item.updated_at < self.catalog_ttl
                    for item in self._catalog
                )
            ):
                return list(self._catalog)

            tag = self.gamma_client.get_tag_by_slug("soccer")
            soccer_tag = str(tag.get("id") or "")
            if not soccer_tag:
                raise ValueError("Polymarket 元数据中没有 soccer 标签")
            sports = self.gamma_client.get_sports_metadata()
            soccer_sports = []
            for sport in sports:
                sport_tags = {
                    value.strip()
                    for value in str(sport.get("tags") or "").split(",")
                }
                if soccer_tag in sport_tags:
                    soccer_sports.append(sport)
            series_ids = list(
                dict.fromkeys(
                    str(sport.get("series") or "") for sport in soccer_sports
                )
            )
            series_by_id = {
                str(item["id"]): item
                for item in self.gamma_client.get_series_by_ids(series_ids)
            }
            competitions: list[CompetitionInfo] = []
            for sport in soccer_sports:
                series_id = str(sport.get("series") or "")
                series = series_by_id.get(series_id)
                if series is None or not series.get("title"):
                    continue
                competitions.append(
                    CompetitionInfo(
                        series_id=series_id,
                        sport_code=str(sport.get("sport") or ""),
                        title=str(series["title"]),
                        slug=str(series.get("slug") or ""),
                        season_start=_datetime(series.get("startDate")),
                        active=bool(series.get("active")),
                        updated_at=now,
                    )
                )
            self._catalog = tuple(competitions)
            return list(self._catalog)


@dataclass(frozen=True, slots=True)
class _MatchLifecycle:
    ended: bool = False
    finished_time: datetime | None = None
    final_score: str | None = None


@dataclass(frozen=True, slots=True)
class _MatchSyncJob:
    match_index: int
    match_total: int
    root: EventGroup
    strategy_group: EventGroup
    related_groups: tuple[EventGroup, ...]
    competition: CompetitionInfo | None
    lifecycle: _MatchLifecycle


@dataclass(frozen=True, slots=True)
class _MatchSyncResult:
    match_index: int
    root_title: str
    match: MatchBacktestData | None
    report: SyncReport
    open_matches: int


@dataclass(frozen=True, slots=True)
class StrategyScope:
    competition_ids: tuple[str, ...]
    date_mode: DateMode
    start_date: date | None = None
    end_date: date | None = None

    def __post_init__(self) -> None:
        if not self.competition_ids:
            raise ValueError("至少选择一个赛事")
        if self.date_mode == "custom":
            if self.start_date is None or self.end_date is None:
                raise ValueError("自定义日期必须同时提供开始和结束日期")
            if self.start_date > self.end_date:
                raise ValueError("开始日期不能晚于结束日期")


@dataclass(frozen=True, slots=True)
class TotalsLineCoverage:
    key: str
    label: str
    available_matches: int
    total_matches: int


@dataclass(frozen=True, slots=True)
class TotalsDiscoveryResult:
    scope_key: str
    lines: tuple[TotalsLineCoverage, ...]
    discovered_matches: int
    failures: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.failures


def _date_bounds(config: BacktestConfig | StrategyScope) -> tuple[datetime | None, datetime | None]:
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


def totals_discovery_scope_key(scope: StrategyScope) -> str:
    competitions = ",".join(sorted(scope.competition_ids))
    start = scope.start_date.isoformat() if scope.start_date else ""
    end = scope.end_date.isoformat() if scope.end_date else ""
    return f"totals|{competitions}|{scope.date_mode}|{start}|{end}"


def sync_scope_key(config: BacktestConfig) -> str:
    competitions = ",".join(sorted(config.competition_ids))
    legs = ",".join(
        f"{leg.key}:{leg.outcome_label}"
        for leg in config.selected_legs
    )
    start = config.start_date.isoformat() if config.start_date else ""
    end = config.end_date.isoformat() if config.end_date else ""
    return (
        f"{config.strategy_kind}|{competitions}|{config.date_mode}|"
        f"{start}|{end}|{legs}"
    )


def _score_market(markets: tuple[MarketInfo, ...], score: str) -> MarketInfo | None:
    for market in markets:
        if score == "other" and "any other score" in market.label.casefold():
            return market
        match = EXACT_SCORE_PATTERN.search(market.label)
        if match and f"{int(match.group(1))}-{int(match.group(2))}" == score:
            return market
    return None


def _totals_market(markets: tuple[MarketInfo, ...], key: str) -> MarketInfo | None:
    matches = [
        market
        for market in markets
        if market.market_type == "totals"
        and market.line is not None
        and _canonical_totals_line(market.line) == key
    ]
    if len(matches) > 1:
        raise ValueError(f"重复总球数盘口 {key}")
    return matches[0] if matches else None


def _strategy_market(
    markets: tuple[MarketInfo, ...],
    config: BacktestConfig,
    key: str,
) -> MarketInfo | None:
    if config.strategy_kind == "exact_score":
        return _score_market(markets, key)
    return _totals_market(markets, key)


def _strategy_market_type(config: BacktestConfig) -> str:
    return "soccer_exact_score" if config.strategy_kind == "exact_score" else "totals"


def _outcome_index(market: MarketInfo, outcome_label: OutcomeLabel) -> int:
    indexes = [
        index
        for index, outcome in enumerate(market.outcomes)
        if outcome.strip().casefold() == outcome_label.casefold()
    ]
    if len(indexes) != 1:
        raise ValueError(
            f"Market {market.id} must have exactly one {outcome_label} outcome; "
            f"got {market.outcomes!r}"
        )
    index = indexes[0]
    if index not in market.available_outcome_indexes:
        raise ValueError(
            f"Market {market.id} {outcome_label} outcome is unavailable: "
            f"{market.unavailable_reason}"
        )
    return index


def _settlement_value(market: MarketInfo, outcome_index: int) -> float | None:
    if not market.closed or not market.outcome_prices:
        return None
    if outcome_index >= len(market.outcome_prices):
        raise ValueError(f"Market {market.id} is missing the selected settlement price")
    value = float(market.outcome_prices[outcome_index])
    return value if value in (0.0, 1.0) else None


def _utc_minute_start(value: datetime) -> datetime:
    return datetime.fromtimestamp((int(value.timestamp()) // 60) * 60, tz=UTC)


def _base_match_title(title: str) -> str:
    return re.sub(
        r"\s*-\s*(?:Exact Score|More Markets)\s*$",
        "",
        title,
        flags=re.IGNORECASE,
    ).casefold()


def _series_compatible(root: EventGroup, candidate: EventGroup) -> bool:
    if root.series_ids and candidate.series_ids:
        return not set(root.series_ids).isdisjoint(candidate.series_ids)
    if root.series_slug and candidate.series_slug:
        return root.series_slug.casefold() == candidate.series_slug.casefold()
    return True


def _canonical_totals_line(value: float) -> str:
    return format(Decimal(str(value)).normalize(), "f")


def _associated_groups(
    root: EventGroup,
    candidates: list[EventGroup],
    used_ids: set[str],
) -> list[EventGroup]:
    available = [group for group in candidates if group.id not in used_ids]
    if root.game_id is not None:
        game_matches = [
            group
            for group in available
            if group.game_id is not None and group.game_id == root.game_id
        ]
        if game_matches:
            game_match_ids = {group.id for group in game_matches}
            return [
                group
                for group in available
                if group.id in game_match_ids
                or (
                    group.game_id is None
                    and group.start_time == root.start_time
                    and _base_match_title(group.title) == _base_match_title(root.title)
                    and _series_compatible(root, group)
                )
            ]
    return [
        group
        for group in available
        if group.start_time == root.start_time
        and _base_match_title(group.title) == _base_match_title(root.title)
        and _series_compatible(root, group)
    ]


def _effective_finished_time(
    root: EventGroup,
    exact: EventGroup,
    *,
    refreshed: datetime | None,
    previous: datetime | None,
    ended: bool,
    now: datetime,
) -> datetime | None:
    explicit = refreshed or previous or root.finished_time
    if not ended or root.start_time is None:
        return explicit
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
    """Fetch official strategy data while reusing bounded metadata caches."""

    catalog_ttl = timedelta(hours=24)
    default_max_workers = DEFAULT_MAX_WORKERS

    def __init__(
        self,
        gamma_client: StrategyGammaClient,
        history_loader: HistoryLoader,
        trade_loader: TradeLoader,
        max_workers: int = DEFAULT_MAX_WORKERS,
        archive_service: MatchArchiveService | None = None,
        competition_catalog: CompetitionCatalogCache | None = None,
    ) -> None:
        if max_workers <= 0:
            raise ValueError("max_workers must be greater than zero")
        self.gamma_client = gamma_client
        self.history_loader = history_loader
        self.trade_loader = trade_loader
        self.max_workers = max_workers
        self.archive_service = archive_service
        self.competition_catalog = competition_catalog or CompetitionCatalogCache(
            gamma_client
        )
        self._event_group_cache: dict[
            tuple[tuple[str, ...], datetime | None, datetime | None],
            tuple[EventGroup, ...],
        ] = {}
        self._match_lifecycles: dict[str, _MatchLifecycle] = {}

    def _load_event_groups(
        self,
        competition_ids: tuple[str, ...],
        *,
        start_time: datetime | None,
        end_time: datetime | None,
    ) -> tuple[tuple[EventGroup, ...], bool]:
        """Load immutable event groups for a scope, reusing this session's cache."""
        normalized_competitions = tuple(sorted(competition_ids))
        cache_key = (normalized_competitions, start_time, end_time)
        cached = self._event_group_cache.get(cache_key)
        if cached is not None:
            return cached, True

        payloads = self.gamma_client.list_events_by_series(
            list(normalized_competitions),
            start_time_min=start_time,
            start_time_max=end_time,
        )
        groups = tuple(EventGroup.from_api(payload) for payload in payloads)
        self._event_group_cache[cache_key] = groups
        return groups, False

    def discover_totals(
        self,
        scope: StrategyScope,
        *,
        now: datetime,
    ) -> TotalsDiscoveryResult:
        """Discover official full-match totals lines without fetching histories."""
        del now  # The API scope is fully determined by competitions and dates.
        start_time, end_time = _date_bounds(scope)
        groups, _cache_hit = self._load_event_groups(
            scope.competition_ids,
            start_time=start_time,
            end_time=end_time,
        )
        roots = [
            group
            for group in groups
            if group.start_time is not None and group.has_market_type("moneyline")
        ]
        totals_groups = [
            group for group in groups if group.has_market_type("totals")
        ]
        used_totals_ids: set[str] = set()
        coverage: dict[str, int] = {}
        failures: list[str] = []

        for root in roots:
            candidates = _associated_groups(root, totals_groups, used_totals_ids)
            match_lines: set[str] = set()
            for candidate in candidates:
                used_totals_ids.add(candidate.id)
                try:
                    payload = self.gamma_client.get_event_by_id(candidate.id)
                    if payload is None:
                        raise RuntimeError(
                            f"Gamma event detail {candidate.id} returned no data"
                        )
                    refreshed = EventGroup.from_api(payload)
                except Exception as error:  # noqa: BLE001 - surface scan failures
                    failures.append(
                        f"{root.title} / {candidate.id}："
                        f"{str(error) or error.__class__.__name__}"
                    )
                    continue

                for market in refreshed.markets:
                    if market.market_type != "totals":
                        continue
                    if market.line is None:
                        failures.append(
                            f"{root.title} / Market {market.id} 缺少有效 line"
                        )
                        continue
                    key = _canonical_totals_line(market.line)
                    try:
                        _outcome_index(market, "Over")
                        _outcome_index(market, "Under")
                    except ValueError as error:
                        failures.append(f"{root.title} / {error}")
                        continue
                    if key in match_lines:
                        failures.append(f"{root.title} 重复总球数盘口 {key}")
                        continue
                    match_lines.add(key)

            for key in match_lines:
                coverage[key] = coverage.get(key, 0) + 1

        total_matches = len(roots)
        lines = tuple(
            TotalsLineCoverage(
                key=key,
                label=f"O/U {key}",
                available_matches=available_matches,
                total_matches=total_matches,
            )
            for key, available_matches in sorted(
                coverage.items(), key=lambda item: Decimal(item[0])
            )
        )
        return TotalsDiscoveryResult(
            scope_key=totals_discovery_scope_key(scope),
            lines=lines,
            discovered_matches=total_matches,
            failures=tuple(failures),
        )

    def _complete_strategy_group(
        self,
        group: EventGroup,
        config: BacktestConfig,
    ) -> EventGroup:
        """Fetch and validate the authoritative event for selected strategy legs."""
        payload = self.gamma_client.get_event_by_id(group.id)
        if payload is None:
            raise RuntimeError(f"Gamma event detail {group.id} returned no data")
        refreshed = EventGroup.from_api(payload)
        market_type = _strategy_market_type(config)
        if not refreshed.has_market_type(market_type):
            raise ValueError(
                f"Gamma event detail {group.id} has no {market_type} markets"
            )
        for leg in config.selected_legs:
            market = _strategy_market(refreshed.markets, config, leg.key)
            if market is not None:
                _outcome_index(market, leg.outcome_label)
        return refreshed

    def load_competitions(
        self, *, now: datetime, force: bool = False
    ) -> list[CompetitionInfo]:
        return self.competition_catalog.load(now=now, force=force)

    def _fetch_single_match_dataset(
        self,
        config: BacktestConfig,
        *,
        now: datetime,
        groups: tuple[EventGroup, ...],
        competitions: dict[str, CompetitionInfo],
        match_index: int,
        match_total: int,
        lifecycle: _MatchLifecycle,
        archive_result: ArchiveLoadResult | None = None,
        progress: ProgressCallback | None = None,
    ) -> StrategyDataset:
        """Fetch one pre-associated match without mutating shared sync state."""
        if archive_result is not None:
            groups = archive_result.bundle.groups
            roots = [archive_result.bundle.match.root_event]
        else:
            roots = [group for group in groups if group.has_market_type("moneyline")]
        market_type = _strategy_market_type(config)
        strategy_groups = [
            group for group in groups if group.has_market_type(market_type)
        ]

        matches: list[MatchBacktestData] = []
        discovered_matches = 0
        updated_matches = 0
        downloaded_price_points = 0
        failed_tokens = 0
        failed_batches = 0
        downloaded_trade_points = 0
        failed_trade_events = 0
        raw_trade_rows = 0
        selected_token_trade_rows = 0
        ignored_sell_trade_rows = 0
        ignored_other_token_trade_rows = 0
        rejected_neutral_trade_points = 0
        rejected_neutral_points = 0
        expected_minutes = 0
        missing_minutes = 0
        open_matches = 0
        used_strategy_ids: set[str] = set()
        archive_source = archive_result.source if archive_result is not None else None

        for root in roots:
            strategy_group = next(
                iter(_associated_groups(root, strategy_groups, used_strategy_ids)),
                None,
            )
            if strategy_group is None or root.start_time is None:
                continue
            used_strategy_ids.add(strategy_group.id)
            detail_action = {
                "archive": "正在读取本地归档盘口",
                "official_api": "正在处理新收集的官方盘口",
            }.get(archive_source, "正在获取官方盘口详情")
            _report_progress(
                progress,
                "match_detail",
                f"第 {match_index} / {match_total} 场（{root.title}）：{detail_action}",
                match_index=match_index,
                match_total=match_total,
            )
            if archive_result is None:
                strategy_group = self._complete_strategy_group(strategy_group, config)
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
            detail_terminal = bool(
                strategy_group.ended
                or (strategy_group.closed and strategy_group.finished_time is not None)
            )
            prior_terminal = bool(
                lifecycle.ended
                or root.ended
                or (root.closed and root.finished_time is not None)
            )
            ended = detail_terminal or prior_terminal
            accept_detail_lifecycle = detail_terminal or not prior_terminal
            open_matches += int(not ended)
            finished_time = _effective_finished_time(
                root,
                strategy_group,
                refreshed=(
                    strategy_group.finished_time
                    if accept_detail_lifecycle
                    else None
                ),
                previous=lifecycle.finished_time,
                ended=ended,
                now=now,
            )
            typed_markets: dict[str, MarketInfo] = {}
            outcome_indexes: dict[str, int] = {}
            for leg in config.selected_legs:
                market = _strategy_market(
                    strategy_group.markets,
                    config,
                    leg.key,
                )
                if market is None:
                    continue
                try:
                    outcome_index = _outcome_index(market, leg.outcome_label)
                except ValueError:
                    if archive_result is not None:
                        continue
                    raise
                typed_markets[leg.key] = market
                outcome_indexes[leg.key] = outcome_index
            series = [
                MarketSeries(
                    market_id=market.id,
                    event_id=strategy_group.id,
                    event_title=strategy_group.title,
                    market_type=market_type,
                    label=key,
                    outcome_index=outcome_indexes[key],
                    outcome_label=config.leg_for_key(key).outcome_label,
                    token_id=market.token_ids[outcome_indexes[key]],
                    condition_id=market.condition_id,
                    closed_time=market.closed_time,
                    min_tick_size=market.min_tick_size,
                )
                for key, market in typed_markets.items()
            ]
            window_start = _utc_minute_start(root.start_time - timedelta(minutes=30))
            history_series: list[MarketSeries] = []
            history_targets: dict[str, tuple[datetime, bool]] = {}
            invalid_history_tokens: set[str] = set()
            for item in series:
                target = _history_target(
                    typed_markets[item.label],
                    ended=ended,
                    now=now,
                )
                if target is None or target[0] <= window_start:
                    invalid_history_tokens.add(item.token_id)
                    continue
                history_series.append(item)
                history_targets[item.token_id] = target

            if history_series:
                history_end = max(target for target, _complete in history_targets.values())
                history_action = (
                    "正在读取本地归档中的"
                    if archive_source == "archive"
                    else "正在处理新收集的"
                    if archive_source == "official_api"
                    else "正在拉取"
                )
                _report_progress(
                    progress,
                    "price_history",
                    f"第 {match_index} / {match_total} 场（{root.title}）：{history_action} "
                    f"{len(history_series)} 个盘口的 CLOB 价格历史",
                    match_index=match_index,
                    match_total=match_total,
                )
                if archive_result is not None:
                    history_result = _archived_history_result(
                        archive_result,
                        history_series,
                        int(window_start.timestamp()),
                        int(history_end.timestamp()),
                    )
                else:
                    try:
                        history_result = self.history_loader(
                            history_series,
                            int(window_start.timestamp()),
                            int(history_end.timestamp()),
                            ended,
                        )
                    except Exception as error:  # noqa: BLE001 - report direct API failure
                        message = str(error) or error.__class__.__name__
                        history_result = HistoryFetchResult(
                            histories={},
                            failures=dict.fromkeys(
                                (item.token_id for item in history_series), message
                            ),
                            failed_batches=1,
                        )
            else:
                history_result = HistoryFetchResult(histories={}, failures={})

            trade_end = finished_time if ended else now
            if series and trade_end is not None and trade_end > window_start:
                trade_action = (
                    "正在读取本地归档中的"
                    if archive_source == "archive"
                    else "正在处理新收集的"
                    if archive_source == "official_api"
                    else "正在拉取"
                )
                _report_progress(
                    progress,
                    "trade_history",
                    f"第 {match_index} / {match_total} 场（{root.title}）：{trade_action} "
                    f"{len(series)} 个盘口的 Data API 成交",
                    match_index=match_index,
                    match_total=match_total,
                )
                if archive_result is not None:
                    trade_result = _archived_trade_result(
                        archive_result,
                        tuple(series),
                        int(window_start.timestamp()),
                        int(trade_end.timestamp()),
                    )
                else:
                    try:
                        trade_result = self.trade_loader(
                            tuple(series),
                            int(window_start.timestamp()),
                            int(trade_end.timestamp()),
                            ended,
                        )
                    except Exception as error:  # noqa: BLE001 - report direct API failure
                        message = str(error) or error.__class__.__name__
                        trade_result = TradeFetchResult(
                            trades={},
                            failures=dict.fromkeys(
                                (item.token_id for item in series), message
                            ),
                        )
            else:
                trade_result = TradeFetchResult(trades={}, failures={})

            downloaded_price_points += sum(
                len(points) for points in history_result.histories.values()
            )
            downloaded_trade_points += sum(
                len(points) for points in trade_result.trades.values()
            )
            raw_trade_rows += sum(
                quality.raw_market_rows for quality in trade_result.quality.values()
            )
            selected_token_trade_rows += sum(
                quality.selected_token_rows for quality in trade_result.quality.values()
            )
            ignored_sell_trade_rows += sum(
                quality.ignored_sell_rows for quality in trade_result.quality.values()
            )
            ignored_other_token_trade_rows += sum(
                quality.ignored_other_token_rows
                for quality in trade_result.quality.values()
            )
            rejected_neutral_trade_points += sum(
                quality.rejected_neutral_rows for quality in trade_result.quality.values()
            )
            rejected_neutral_points += sum(
                quality.rejected_neutral_points
                for quality in history_result.quality.values()
            )
            expected_minutes += sum(
                quality.expected_minutes for quality in history_result.quality.values()
            )
            missing_minutes += sum(
                quality.missing_minutes for quality in history_result.quality.values()
            )
            failed_tokens += len(invalid_history_tokens | set(history_result.failures))
            failed_batches += history_result.failed_batches
            failed_trade_events += int(bool(trade_result.failures))
            if series:
                updated_matches += 1

            market_data: list[MarketBacktestData] = []
            for item in series:
                market = typed_markets[item.label]
                quality = history_result.quality.get(item.token_id)
                trade_quality = trade_result.quality.get(item.token_id)
                history_ok = (
                    item.token_id not in invalid_history_tokens
                    and item.token_id not in history_result.failures
                )
                trade_ok = item.token_id not in trade_result.failures
                market_data.append(
                    MarketBacktestData(
                        market_id=market.id,
                        market_key=item.label,
                        market_label=config.leg_for_key(item.label).label,
                        outcome_label=item.outcome_label,
                        token_id=item.token_id,
                        settlement_value=_settlement_value(
                            market, outcome_indexes[item.label]
                        ),
                        prices=history_result.histories.get(item.token_id, ()),
                        closed_time=market.closed_time,
                        min_tick_size=market.min_tick_size,
                        history_complete=history_ok and (not ended or market.closed),
                        trades=trade_result.trades.get(item.token_id, ()),
                        trades_complete=trade_ok and ended,
                        trade_raw_market_rows=(
                            trade_quality.raw_market_rows if trade_quality else 0
                        ),
                        trade_selected_token_rows=(
                            trade_quality.selected_token_rows if trade_quality else 0
                        ),
                        trade_accepted_buy_rows=(
                            trade_quality.accepted_buy_rows if trade_quality else 0
                        ),
                        trade_ignored_sell_rows=(
                            trade_quality.ignored_sell_rows if trade_quality else 0
                        ),
                        trade_ignored_other_token_rows=(
                            trade_quality.ignored_other_token_rows if trade_quality else 0
                        ),
                        trade_rejected_neutral_rows=(
                            trade_quality.rejected_neutral_rows if trade_quality else 0
                        ),
                        history_source=(
                            quality.source
                            if quality is not None
                            else "Polymarket CLOB /batch-prices-history"
                        ),
                        history_fetched_at=(
                            quality.fetched_at_utc if quality is not None else now
                        ),
                        history_raw_points=(quality.raw_points if quality else 0),
                        history_rejected_neutral_points=(
                            quality.rejected_neutral_points if quality else 0
                        ),
                        history_expected_minutes=(
                            quality.expected_minutes if quality else 0
                        ),
                        history_missing_minutes=(
                            quality.missing_minutes if quality else 0
                        ),
                    )
                )

            matches.append(
                MatchBacktestData(
                    match_id=root.id,
                    competition_id=competition.series_id,
                    competition_title=competition.title,
                    title=root.title,
                    kickoff=root.start_time,
                    finished_time=finished_time,
                    final_score=(
                        (
                            strategy_group.score
                            if accept_detail_lifecycle
                            else None
                        )
                        or lifecycle.final_score
                        or root.score
                    ),
                    ended=ended,
                    markets=tuple(market_data),
                )
            )
            _report_progress(
                progress,
                "match_complete",
                f"第 {match_index} / {match_total} 场（{root.title}）同步完成",
                match_index=match_index,
                match_total=match_total,
            )

        report = SyncReport(
            discovered_matches=discovered_matches,
            updated_matches=updated_matches,
            downloaded_price_points=downloaded_price_points,
            failed_tokens=failed_tokens,
            failed_batches=failed_batches,
            downloaded_trade_points=downloaded_trade_points,
            failed_trade_events=failed_trade_events,
            raw_trade_rows=raw_trade_rows,
            selected_token_trade_rows=selected_token_trade_rows,
            ignored_sell_trade_rows=ignored_sell_trade_rows,
            ignored_other_token_trade_rows=ignored_other_token_trade_rows,
            rejected_neutral_trade_points=rejected_neutral_trade_points,
            rejected_neutral_points=rejected_neutral_points,
            expected_minutes=expected_minutes,
            missing_minutes=missing_minutes,
            archive_matches=(
                updated_matches if archive_source == "archive" else 0
            ),
            official_api_matches=(
                updated_matches if archive_source != "archive" else 0
            ),
        )
        dataset = StrategyDataset(
            scope_key=sync_scope_key(config),
            matches=tuple(matches),
            report=report,
            open_matches=open_matches,
        )
        _report_progress(
            progress,
            "complete",
            f"同步完成，共处理 {updated_matches} 场比赛",
            match_index=match_total,
            match_total=match_total,
        )
        return dataset

    def _sync_match(
        self,
        job: _MatchSyncJob,
        config: BacktestConfig,
        *,
        now: datetime,
        progress_events: Queue[SyncProgressEvent],
    ) -> _MatchSyncResult:
        """Run one match in a worker and return an immutable result."""

        def queue_stage(event: SyncProgressEvent) -> None:
            if event.phase not in {"match_complete", "complete"}:
                progress_events.put(event)

        competitions = (
            {job.competition.series_id: job.competition}
            if job.competition is not None
            else {}
        )
        assigned_groups = job.related_groups
        archive_result = None
        if (
            self.archive_service is not None
            and job.competition is not None
            and job.root.start_time is not None
            and (job.root.ended or job.root.closed)
        ):
            archive_result = self.archive_service.load_complete(
                job.competition.series_id,
                job.root.start_time.year,
                job.root.id,
            )
            if archive_result is None:
                refreshed_groups: list[EventGroup] = []
                for group in assigned_groups:
                    payload = self.gamma_client.get_event_by_id(group.id)
                    if payload is None:
                        raise RuntimeError(
                            f"Gamma event detail {group.id} returned no data"
                        )
                    refreshed_groups.append(EventGroup.from_api(payload))
                refreshed_root = next(
                    (
                        group
                        for group in refreshed_groups
                        if group.id == job.root.id
                    ),
                    None,
                )
                if refreshed_root is None:
                    raise RuntimeError(
                        f"Gamma event detail {job.root.id} returned no root event"
                    )
                archive_result = self.archive_service.load_or_collect(
                    job.competition.series_id,
                    ResolvedMatch(
                        refreshed_root,
                        refreshed_root.game_id or job.root.game_id or "",
                    ),
                    tuple(refreshed_groups),
                    now=now,
                )
        dataset = self._fetch_single_match_dataset(
            config,
            now=now,
            groups=assigned_groups,
            competitions=competitions,
            match_index=job.match_index,
            match_total=job.match_total,
            lifecycle=job.lifecycle,
            archive_result=archive_result,
            progress=queue_stage,
        )
        return _MatchSyncResult(
            match_index=job.match_index,
            root_title=job.root.title,
            match=dataset.matches[0] if dataset.matches else None,
            report=dataset.report,
            open_matches=dataset.open_matches,
        )

    @staticmethod
    def _merge_reports(
        results: list[_MatchSyncResult],
        match_failures: tuple[str, ...] = (),
    ) -> SyncReport:
        reports = [result.report for result in results]
        return SyncReport(
            discovered_matches=(
                sum(item.discovered_matches for item in reports)
                + len(match_failures)
            ),
            updated_matches=sum(item.updated_matches for item in reports),
            downloaded_price_points=sum(
                item.downloaded_price_points for item in reports
            ),
            failed_tokens=sum(item.failed_tokens for item in reports),
            failed_batches=sum(item.failed_batches for item in reports),
            downloaded_trade_points=sum(
                item.downloaded_trade_points for item in reports
            ),
            failed_trade_events=sum(item.failed_trade_events for item in reports),
            raw_trade_rows=sum(item.raw_trade_rows for item in reports),
            selected_token_trade_rows=sum(
                item.selected_token_trade_rows for item in reports
            ),
            ignored_sell_trade_rows=sum(
                item.ignored_sell_trade_rows for item in reports
            ),
            ignored_other_token_trade_rows=sum(
                item.ignored_other_token_trade_rows for item in reports
            ),
            rejected_neutral_trade_points=sum(
                item.rejected_neutral_trade_points for item in reports
            ),
            rejected_neutral_points=sum(
                item.rejected_neutral_points for item in reports
            ),
            expected_minutes=sum(item.expected_minutes for item in reports),
            missing_minutes=sum(item.missing_minutes for item in reports),
            failed_matches=(
                sum(item.failed_matches for item in reports) + len(match_failures)
            ),
            match_failures=tuple(
                failure
                for item in reports
                for failure in item.match_failures
            )
            + match_failures,
            archive_matches=sum(item.archive_matches for item in reports),
            official_api_matches=sum(
                item.official_api_matches for item in reports
            ),
        )

    @staticmethod
    def _publish_queued_progress(
        progress_events: Queue[SyncProgressEvent],
        progress: ProgressCallback | None,
        *,
        completed_matches: int,
    ) -> None:
        while True:
            try:
                event = progress_events.get_nowait()
            except Empty:
                return
            if progress is not None:
                progress(replace(event, completed_matches=completed_matches))

    def fetch_dataset(
        self,
        config: BacktestConfig,
        *,
        now: datetime,
        progress: ProgressCallback | None = None,
    ) -> StrategyDataset:
        """Fetch independent matches concurrently and aggregate on this thread."""
        start_time, end_time = _date_bounds(config)
        _report_progress(progress, "catalog", "正在获取 Gamma 比赛列表…")
        groups, cache_hit = self._load_event_groups(
            config.competition_ids,
            start_time=start_time,
            end_time=end_time,
        )
        if cache_hit:
            _report_progress(progress, "catalog", "正在复用当前会话赛事列表…")
        competitions = {
            competition.series_id: competition
            for competition in self.load_competitions(now=now)
        }
        roots = [group for group in groups if group.has_market_type("moneyline")]
        market_type = _strategy_market_type(config)
        strategy_groups = [
            group for group in groups if group.has_market_type(market_type)
        ]

        match_total = len(roots)
        jobs: list[_MatchSyncJob] = []
        used_strategy_ids: set[str] = set()
        for match_index, root in enumerate(roots, start=1):
            strategy_group = next(
                iter(_associated_groups(root, strategy_groups, used_strategy_ids)),
                None,
            )
            if strategy_group is None or root.start_time is None:
                continue
            used_strategy_ids.add(strategy_group.id)
            related_groups = tuple(
                [root]
                + _associated_groups(
                    root,
                    [group for group in groups if group.id != root.id],
                    set(),
                )
            )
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
            jobs.append(
                _MatchSyncJob(
                    match_index=match_index,
                    match_total=match_total,
                    root=root,
                    strategy_group=strategy_group,
                    related_groups=related_groups,
                    competition=competition,
                    lifecycle=self._match_lifecycles.get(
                        root.id, _MatchLifecycle()
                    ),
                )
            )

        progress_events: Queue[SyncProgressEvent] = Queue()
        results: list[_MatchSyncResult] = []
        match_failures: list[str] = []
        completed_matches = 0
        if jobs:
            with ThreadPoolExecutor(
                max_workers=min(len(jobs), self.max_workers),
                thread_name_prefix="strategy-sync",
            ) as executor:
                future_jobs: dict[Future[_MatchSyncResult], _MatchSyncJob] = {
                    executor.submit(
                        self._sync_match,
                        job,
                        config,
                        now=now,
                        progress_events=progress_events,
                    ): job
                    for job in jobs
                }
                pending = set(future_jobs)
                while pending:
                    done, pending = wait(
                        pending,
                        timeout=0.05,
                        return_when=FIRST_COMPLETED,
                    )
                    self._publish_queued_progress(
                        progress_events,
                        progress,
                        completed_matches=completed_matches,
                    )
                    for future in done:
                        job = future_jobs[future]
                        try:
                            result = future.result()
                        except (ArchiveCollectionError, httpx.RequestError) as error:
                            match_failures.append(f"{job.root.title}：{error}")
                            completed_matches += 1
                            _report_progress(
                                progress,
                                "match_failed",
                                f"第 {job.match_index} / {match_total} 场"
                                f"（{job.root.title}）官方数据同步失败，已排除：{error}",
                                match_index=job.match_index,
                                match_total=match_total,
                                completed_matches=completed_matches,
                            )
                            continue
                        results.append(result)
                        completed_matches += 1
                        _report_progress(
                            progress,
                            "match_complete",
                            f"第 {result.match_index} / {match_total} 场"
                            f"（{result.root_title}）同步完成",
                            match_index=result.match_index,
                            match_total=match_total,
                            completed_matches=completed_matches,
                        )
                    self._publish_queued_progress(
                        progress_events,
                        progress,
                        completed_matches=completed_matches,
                    )

        results.sort(key=lambda item: item.match_index)
        for result in results:
            if result.match is None:
                continue
            self._match_lifecycles[result.match.match_id] = _MatchLifecycle(
                ended=result.match.ended,
                finished_time=result.match.finished_time,
                final_score=result.match.final_score,
            )
        report = self._merge_reports(results, tuple(match_failures))
        dataset = StrategyDataset(
            scope_key=sync_scope_key(config),
            matches=tuple(
                result.match for result in results if result.match is not None
            ),
            report=report,
            open_matches=sum(result.open_matches for result in results),
        )
        _report_progress(
            progress,
            "complete",
            f"同步完成，共处理 {report.updated_matches} 场比赛",
            match_index=match_total,
            match_total=match_total,
            completed_matches=match_total,
        )
        return dataset
