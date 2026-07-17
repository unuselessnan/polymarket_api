"""Pure strategy backtesting for the 1-0 and 0-1 exact-score markets."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

from .models import PricePoint

SCORES = ("1-0", "0-1")
DateMode = Literal["season", "custom"]
ExitType = Literal["take_profit", "settlement"]


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    competition_ids: tuple[str, ...]
    date_mode: DateMode
    start_date: date | None = None
    end_date: date | None = None
    per_leg_stake: float = 10.0
    take_profit_percent_1_0: float = 300.0
    take_profit_percent_0_1: float = 300.0
    entry_minutes_before_kickoff: int = 60

    def __post_init__(self) -> None:
        if self.per_leg_stake <= 0:
            raise ValueError("每腿投入必须大于零")
        if self.take_profit_percent_1_0 < 100:
            raise ValueError("1-0 止盈必须至少为 100%")
        if self.take_profit_percent_0_1 < 100:
            raise ValueError("0-1 止盈必须至少为 100%")
        if self.date_mode == "custom":
            if self.start_date is None or self.end_date is None:
                raise ValueError("自定义日期必须同时提供开始和结束日期")
            if self.start_date > self.end_date:
                raise ValueError("开始日期不能晚于结束日期")


@dataclass(frozen=True, slots=True)
class MarketBacktestData:
    market_id: str
    score: str
    token_id: str
    settlement_value: float | None
    prices: tuple[PricePoint, ...]


@dataclass(frozen=True, slots=True)
class MatchBacktestData:
    match_id: str
    competition_id: str
    competition_title: str
    title: str
    kickoff: datetime
    finished_time: datetime | None
    final_score: str | None
    ended: bool
    markets: tuple[MarketBacktestData, ...]


@dataclass(frozen=True, slots=True)
class LegResult:
    score: str
    stake: float
    entry_time: datetime
    entry_price: float
    shares: float
    target_price: float
    exit_type: ExitType
    exit_time: datetime
    exit_price: float
    proceeds: float
    pnl: float


@dataclass(frozen=True, slots=True)
class MatchResult:
    match_id: str
    competition_id: str
    competition_title: str
    title: str
    kickoff: datetime
    final_score: str | None
    legs: tuple[LegResult, ...]
    invested: float
    pnl: float
    roi: float


@dataclass(frozen=True, slots=True)
class ExcludedMatch:
    match_id: str
    competition_id: str
    competition_title: str
    title: str
    kickoff: datetime
    reason: str


@dataclass(frozen=True, slots=True)
class BacktestSummary:
    valid_matches: int
    excluded_matches: int
    total_invested: float
    total_pnl: float
    average_pnl: float
    average_roi: float
    winning_matches: int
    win_rate: float


@dataclass(frozen=True, slots=True)
class CompetitionSummary:
    competition_id: str
    competition_title: str
    matches: int
    take_profit_hits_1_0: int
    take_profit_hits_0_1: int
    total_pnl: float
    average_pnl: float
    average_roi: float


@dataclass(frozen=True, slots=True)
class BacktestReport:
    summary: BacktestSummary
    competition_summaries: tuple[CompetitionSummary, ...]
    matches: tuple[MatchResult, ...]
    exclusions: tuple[ExcludedMatch, ...]


def _target_percent(config: BacktestConfig, score: str) -> float:
    if score == "1-0":
        return config.take_profit_percent_1_0
    return config.take_profit_percent_0_1


def _backtest_leg(
    market: MarketBacktestData,
    match: MatchBacktestData,
    config: BacktestConfig,
) -> LegResult:
    entry_start = match.kickoff - timedelta(minutes=config.entry_minutes_before_kickoff)
    prices = tuple(sorted(market.prices, key=lambda point: point.timestamp_utc))
    entry = next(
        (
            point
            for point in prices
            if entry_start <= point.timestamp_utc < match.kickoff
            and point.probability > 0
        ),
        None,
    )
    if entry is None:
        raise ValueError(f"{market.score} 缺少赛前买入价")

    shares = config.per_leg_stake / entry.probability
    target = entry.probability * (_target_percent(config, market.score) / 100)
    finished = match.finished_time or match.kickoff
    hit = None
    if target <= 1:
        hit = next(
            (
                point
                for point in prices
                if entry.timestamp_utc <= point.timestamp_utc <= finished
                and point.probability + 1e-12 >= target
            ),
            None,
        )
    if hit is not None:
        exit_type: ExitType = "take_profit"
        exit_time = hit.timestamp_utc
        exit_price = target
    else:
        if market.settlement_value not in (0.0, 1.0):
            raise ValueError(f"{market.score} 尚未完成结算")
        exit_type = "settlement"
        exit_time = finished
        exit_price = float(market.settlement_value)

    proceeds = shares * exit_price
    return LegResult(
        score=market.score,
        stake=config.per_leg_stake,
        entry_time=entry.timestamp_utc,
        entry_price=entry.probability,
        shares=shares,
        target_price=target,
        exit_type=exit_type,
        exit_time=exit_time,
        exit_price=exit_price,
        proceeds=proceeds,
        pnl=proceeds - config.per_leg_stake,
    )


def _backtest_match(
    match: MatchBacktestData, config: BacktestConfig
) -> MatchResult:
    markets = {market.score: market for market in match.markets}
    missing = [score for score in SCORES if score not in markets]
    if missing:
        raise ValueError(f"缺少比分盘口：{', '.join(missing)}")
    legs = tuple(_backtest_leg(markets[score], match, config) for score in SCORES)
    invested = sum(leg.stake for leg in legs)
    pnl = sum(leg.pnl for leg in legs)
    return MatchResult(
        match_id=match.match_id,
        competition_id=match.competition_id,
        competition_title=match.competition_title,
        title=match.title,
        kickoff=match.kickoff,
        final_score=match.final_score,
        legs=legs,
        invested=invested,
        pnl=pnl,
        roi=pnl / invested,
    )


def run_backtest(
    matches: list[MatchBacktestData], config: BacktestConfig
) -> BacktestReport:
    """Backtest settled matches and return aggregate and per-match results."""
    results: list[MatchResult] = []
    exclusions: list[ExcludedMatch] = []
    for match in sorted(matches, key=lambda item: item.kickoff):
        if not match.ended:
            continue
        try:
            results.append(_backtest_match(match, config))
        except ValueError as error:
            exclusions.append(
                ExcludedMatch(
                    match_id=match.match_id,
                    competition_id=match.competition_id,
                    competition_title=match.competition_title,
                    title=match.title,
                    kickoff=match.kickoff,
                    reason=str(error),
                )
            )

    total_invested = sum(result.invested for result in results)
    total_pnl = sum(result.pnl for result in results)
    winning_matches = sum(result.pnl > 0 for result in results)
    count = len(results)
    summary = BacktestSummary(
        valid_matches=count,
        excluded_matches=len(exclusions),
        total_invested=total_invested,
        total_pnl=total_pnl,
        average_pnl=total_pnl / count if count else 0.0,
        average_roi=sum(result.roi for result in results) / count if count else 0.0,
        winning_matches=winning_matches,
        win_rate=winning_matches / count if count else 0.0,
    )
    grouped: dict[str, list[MatchResult]] = {}
    for result in results:
        grouped.setdefault(result.competition_id, []).append(result)
    competition_summaries: list[CompetitionSummary] = []
    for competition_id, competition_matches in grouped.items():
        competition_title = competition_matches[0].competition_title
        competition_count = len(competition_matches)
        legs_by_score = {
            score: [
                leg
                for result in competition_matches
                for leg in result.legs
                if leg.score == score
            ]
            for score in SCORES
        }
        competition_pnl = sum(result.pnl for result in competition_matches)
        competition_summaries.append(
            CompetitionSummary(
                competition_id=competition_id,
                competition_title=competition_title,
                matches=competition_count,
                take_profit_hits_1_0=sum(
                    leg.exit_type == "take_profit" for leg in legs_by_score["1-0"]
                ),
                take_profit_hits_0_1=sum(
                    leg.exit_type == "take_profit" for leg in legs_by_score["0-1"]
                ),
                total_pnl=competition_pnl,
                average_pnl=competition_pnl / competition_count,
                average_roi=sum(result.roi for result in competition_matches)
                / competition_count,
            )
        )
    return BacktestReport(
        summary=summary,
        competition_summaries=tuple(
            sorted(
                competition_summaries,
                key=lambda item: (item.competition_title, item.competition_id),
            )
        ),
        matches=tuple(results),
        exclusions=tuple(exclusions),
    )
