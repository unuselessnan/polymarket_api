"""Competition discovery and direct official-API strategy datasets."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from .backtest import (
    BacktestConfig,
    MarketBacktestData,
    MatchBacktestData,
    OutcomeLabel,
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
    outcomes = ",".join(
        f"{score}:{config.outcome_for_score(score)}" for score in config.selected_scores
    )
    start = config.start_date.isoformat() if config.start_date else ""
    end = config.end_date.isoformat() if config.end_date else ""
    return f"{competitions}|{config.date_mode}|{start}|{end}|{scores}|{outcomes}"


def _score_market(markets: tuple[MarketInfo, ...], score: str) -> MarketInfo | None:
    for market in markets:
        if score == "other" and "any other score" in market.label.casefold():
            return market
        match = EXACT_SCORE_PATTERN.search(market.label)
        if match and f"{int(match.group(1))}-{int(match.group(2))}" == score:
            return market
    return None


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
    """Keep only this session's catalog while fetching market data on demand."""

    catalog_ttl = timedelta(hours=24)

    def __init__(
        self,
        gamma_client: StrategyGammaClient,
        history_loader: HistoryLoader,
        trade_loader: TradeLoader,
    ) -> None:
        self.gamma_client = gamma_client
        self.history_loader = history_loader
        self.trade_loader = trade_loader
        self._competition_catalog: list[CompetitionInfo] = []

    def _complete_exact_group(
        self,
        exact: EventGroup,
        config: BacktestConfig,
    ) -> EventGroup:
        """Fetch and validate the authoritative exact-score event for this request."""
        payload = self.gamma_client.get_event_by_id(exact.id)
        if payload is None:
            raise RuntimeError(f"Gamma event detail {exact.id} returned no data")
        refreshed = EventGroup.from_api(payload)
        if not refreshed.has_market_type("soccer_exact_score"):
            raise ValueError(f"Gamma event detail {exact.id} has no exact-score markets")
        for score in config.selected_scores:
            market = _score_market(refreshed.markets, score)
            if market is not None:
                _outcome_index(market, config.outcome_for_score(score))
        return refreshed

    def load_competitions(
        self, *, now: datetime, force: bool = False
    ) -> list[CompetitionInfo]:
        cached = list(self._competition_catalog)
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
        self._competition_catalog = list(competitions)
        return list(competitions)

    def fetch_dataset(self, config: BacktestConfig, *, now: datetime) -> StrategyDataset:
        """Fetch a complete strategy dataset from official APIs into session memory."""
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
            exact = self._complete_exact_group(exact, config)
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
            open_matches += int(not ended)
            finished_time = _effective_finished_time(
                root,
                exact,
                ended=ended,
                now=now,
            )
            typed_markets = {
                score: market
                for score in config.selected_scores
                if (market := _score_market(exact.markets, score)) is not None
            }
            outcome_indexes = {
                score: _outcome_index(market, config.outcome_for_score(score))
                for score, market in typed_markets.items()
            }
            series = [
                MarketSeries(
                    market_id=market.id,
                    event_id=exact.id,
                    event_title=exact.title,
                    market_type="soccer_exact_score",
                    label=score,
                    outcome_index=outcome_indexes[score],
                    outcome_label=config.outcome_for_score(score),
                    token_id=market.token_ids[outcome_indexes[score]],
                    condition_id=market.condition_id,
                    closed_time=market.closed_time,
                    min_tick_size=market.min_tick_size,
                )
                for score, market in typed_markets.items()
            ]
            window_start = _utc_minute_start(root.start_time - timedelta(minutes=60))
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
                        score=item.label,
                        token_id=item.token_id,
                        settlement_value=_settlement_value(
                            market, outcome_indexes[item.label]
                        ),
                        prices=history_result.histories.get(item.token_id, ()),
                        outcome_label=item.outcome_label,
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
                    final_score=root.score,
                    ended=ended,
                    markets=tuple(market_data),
                )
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
        )
        return StrategyDataset(
            scope_key=sync_scope_key(config),
            matches=tuple(matches),
            report=report,
            open_matches=open_matches,
        )
