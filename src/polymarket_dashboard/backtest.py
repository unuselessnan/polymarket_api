"""Pure strategy backtesting for selectable exact-score portfolios."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from typing import Literal

from .history import NEUTRAL_PRICES
from .models import PricePoint, TradePoint

EXACT_SCORE_KEYS = tuple(
    [f"{home}-{away}" for home in range(4) for away in range(4)] + ["other"]
)
DEFAULT_SELECTED_SCORES = ("1-0", "0-1")
DEFAULT_TAKE_PROFIT_PERCENTAGES = tuple(
    (score, 300.0) for score in EXACT_SCORE_KEYS
)

DateMode = Literal["season", "custom"]
StrategyMode = Literal["equal_stake", "equal_payout"]
ExitType = Literal["take_profit", "settlement"]
OutcomeLabel = Literal["Yes", "No"]


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    competition_ids: tuple[str, ...]
    date_mode: DateMode
    start_date: date | None = None
    end_date: date | None = None
    strategy_mode: StrategyMode = "equal_stake"
    selected_scores: tuple[str, ...] = DEFAULT_SELECTED_SCORES
    selected_outcomes: tuple[tuple[str, OutcomeLabel], ...] = ()
    total_match_stake: float = 20.0
    take_profit_percentages: tuple[
        tuple[str, float], ...
    ] = DEFAULT_TAKE_PROFIT_PERCENTAGES
    entry_minutes_before_kickoff: int = 60

    def __post_init__(self) -> None:
        if self.strategy_mode not in ("equal_stake", "equal_payout"):
            raise ValueError("资金策略必须是等量投入或等预期投入")
        if self.total_match_stake <= 0:
            raise ValueError("本场总投入必须大于零")
        if not self.selected_scores:
            raise ValueError("至少选择一个比分")
        if len(set(self.selected_scores)) != len(self.selected_scores):
            raise ValueError("已选比分不能重复")
        unknown = set(self.selected_scores) - set(EXACT_SCORE_KEYS)
        if unknown:
            raise ValueError(f"不支持的比分：{', '.join(sorted(unknown))}")

        outcome_scores = [score for score, _outcome in self.selected_outcomes]
        if len(set(outcome_scores)) != len(outcome_scores):
            raise ValueError("方向比分不能重复")
        unselected_outcomes = set(outcome_scores) - set(self.selected_scores)
        if unselected_outcomes:
            raise ValueError("方向只能配置已选比分")
        for score, outcome in self.selected_outcomes:
            if outcome not in ("Yes", "No"):
                raise ValueError(f"{score} 方向必须是 Yes 或 No")

        target_scores = [score for score, _percent in self.take_profit_percentages]
        if len(target_scores) != len(EXACT_SCORE_KEYS) or set(target_scores) != set(
            EXACT_SCORE_KEYS
        ):
            raise ValueError("必须为全部 17 个比分提供止盈参数")
        if len(set(target_scores)) != len(target_scores):
            raise ValueError("止盈比分不能重复")
        for score, percent in self.take_profit_percentages:
            if percent < 100:
                raise ValueError(f"{score} 止盈必须至少为 100%")

        if self.date_mode == "custom":
            if self.start_date is None or self.end_date is None:
                raise ValueError("自定义日期必须同时提供开始和结束日期")
            if self.start_date > self.end_date:
                raise ValueError("开始日期不能晚于结束日期")

    @property
    def average_stake(self) -> float:
        return self.total_match_stake / len(self.selected_scores)

    def outcome_for_score(self, score: str) -> OutcomeLabel:
        return dict(self.selected_outcomes).get(score, "Yes")


@dataclass(frozen=True, slots=True)
class MarketBacktestData:
    market_id: str
    score: str
    token_id: str
    settlement_value: float | None
    prices: tuple[PricePoint, ...]
    outcome_label: OutcomeLabel = "Yes"
    closed_time: datetime | None = None
    min_tick_size: float | None = None
    history_complete: bool = True
    trades: tuple[TradePoint, ...] = ()
    trades_complete: bool = True
    trade_raw_market_rows: int = 0
    trade_selected_token_rows: int = 0
    trade_accepted_buy_rows: int = 0
    trade_ignored_sell_rows: int = 0
    trade_ignored_other_token_rows: int = 0
    trade_rejected_neutral_rows: int = 0
    history_source: str = "Polymarket CLOB /batch-prices-history"
    history_fetched_at: datetime | None = None
    history_raw_points: int = 0
    history_rejected_neutral_points: int = 0
    history_expected_minutes: int = 0
    history_missing_minutes: int = 0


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
    requested_target_price: float | None = None
    outcome_label: OutcomeLabel = "Yes"


@dataclass(frozen=True, slots=True)
class MatchResult:
    match_id: str
    competition_id: str
    competition_title: str
    title: str
    kickoff: datetime
    final_score: str | None
    strategy_mode: StrategyMode
    equal_payout_amount: float | None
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
    take_profit_hits: int
    take_profit_legs: int
    take_profit_rate: float
    total_pnl: float
    average_pnl: float
    average_roi: float


@dataclass(frozen=True, slots=True)
class ScoreSummary:
    competition_id: str
    competition_title: str
    score: str
    matches: int
    take_profit_hits: int
    take_profit_rate: float
    total_pnl: float
    average_pnl: float
    outcome_label: OutcomeLabel = "Yes"


@dataclass(frozen=True, slots=True)
class BacktestReport:
    summary: BacktestSummary
    competition_summaries: tuple[CompetitionSummary, ...]
    score_summaries: tuple[ScoreSummary, ...]
    matches: tuple[MatchResult, ...]
    exclusions: tuple[ExcludedMatch, ...]


def _target_percent(config: BacktestConfig, score: str) -> float:
    return dict(config.take_profit_percentages)[score]


def maximum_legal_limit_price(min_tick_size: float | None) -> Decimal | None:
    """Return the highest valid CLOB order price for a known positive tick."""
    if min_tick_size is None:
        return None
    tick = Decimal(str(min_tick_size))
    if not tick.is_finite() or tick <= 0:
        return None
    return Decimal("1") - tick


def limit_price_is_unreachable(
    target_price: float,
    min_tick_size: float | None,
) -> bool:
    """Return whether a target cannot be posted on the market's price grid."""
    maximum = maximum_legal_limit_price(min_tick_size)
    target = Decimal(str(target_price))
    if maximum is None:
        return target > Decimal("1")
    return target > maximum


def price_reaches_limit(price: float, target_price: float) -> bool:
    """Compare execution and limit prices without binary-float tolerance."""
    return Decimal(str(price)) >= Decimal(str(target_price))


def _limit_prices(
    market: MarketBacktestData,
    config: BacktestConfig,
    entry_price: float,
) -> tuple[float, float]:
    if market.min_tick_size is None:
        raise ValueError(f"{market.score} 缺少有效最小价格步长")
    tick = Decimal(str(market.min_tick_size))
    if not tick.is_finite() or tick <= 0:
        raise ValueError(f"{market.score} 缺少有效最小价格步长")
    requested = (
        Decimal(str(entry_price))
        * Decimal(str(_target_percent(config, market.score)))
        / Decimal("100")
    )
    limit_price = (
        (requested / tick).to_integral_value(rounding=ROUND_CEILING) * tick
    )
    return float(requested), float(limit_price)


def _valid_entry_prices(
    market: MarketBacktestData,
    match: MatchBacktestData,
    config: BacktestConfig,
) -> tuple[PricePoint, ...]:
    entry_at = match.kickoff - timedelta(minutes=config.entry_minutes_before_kickoff)
    entry_minute = int(entry_at.timestamp()) // 60
    points = tuple(
        sorted(
            (
                point
                for point in market.prices
                if int(point.timestamp_utc.timestamp()) // 60 == entry_minute
                and point.probability > 0
                and Decimal(str(point.probability)) not in NEUTRAL_PRICES
            ),
            key=lambda point: point.timestamp_utc,
        )
    )
    return points[-1:]


def _portfolio_entries(
    candidates: dict[str, tuple[PricePoint, ...]],
    config: BacktestConfig,
) -> dict[str, tuple[datetime, float]]:
    if config.strategy_mode == "equal_stake":
        return {
            score: (points[0].timestamp_utc, points[0].probability)
            for score, points in candidates.items()
        }

    decision_time = max(points[0].timestamp_utc for points in candidates.values())
    return {
        score: (
            decision_time,
            next(
                point.probability
                for point in reversed(points)
                if point.timestamp_utc <= decision_time
            ),
        )
        for score, points in candidates.items()
    }


def _stakes(
    entries: dict[str, tuple[datetime, float]],
    config: BacktestConfig,
    scores: tuple[str, ...],
) -> tuple[dict[str, float], float | None]:
    if config.strategy_mode == "equal_stake":
        return (
            {score: config.average_stake for score in scores},
            None,
        )
    price_sum = sum(price for _time, price in entries.values())
    equal_payout = config.total_match_stake / price_sum
    return (
        {
            score: equal_payout * entries[score][1]
            for score in scores
        },
        equal_payout,
    )


def _take_profit_hit_time(
    market: MarketBacktestData,
    match: MatchBacktestData,
    *,
    entry_time: datetime,
    target_price: float,
) -> datetime | None:
    finished = match.finished_time or match.kickoff

    if limit_price_is_unreachable(target_price, market.min_tick_size):
        return None
    hit = next(
        (
            trade
            for trade in sorted(market.trades, key=lambda item: item.timestamp_utc)
            if trade.side == "BUY"
            and Decimal(str(trade.price)) not in NEUTRAL_PRICES
            and entry_time <= trade.timestamp_utc <= finished
            and price_reaches_limit(trade.price, target_price)
        ),
        None,
    )
    return hit.timestamp_utc if hit is not None else None


def _backtest_leg(
    market: MarketBacktestData,
    match: MatchBacktestData,
    config: BacktestConfig,
    *,
    entry_time: datetime,
    entry_price: float,
    stake: float,
    requested_target_price: float,
    target_price: float,
    take_profit_time: datetime | None,
) -> LegResult:
    shares = stake / entry_price
    finished = match.finished_time or match.kickoff

    if take_profit_time is not None:
        exit_type: ExitType = "take_profit"
        exit_time = take_profit_time
        exit_price = target_price
    else:
        if market.settlement_value not in (0.0, 1.0):
            raise ValueError(f"{market.score} 尚未完成结算")
        exit_type = "settlement"
        exit_time = finished
        exit_price = float(market.settlement_value)

    proceeds = shares * exit_price
    return LegResult(
        score=market.score,
        stake=stake,
        entry_time=entry_time,
        entry_price=entry_price,
        shares=shares,
        target_price=target_price,
        exit_type=exit_type,
        exit_time=exit_time,
        exit_price=exit_price,
        proceeds=proceeds,
        pnl=proceeds - stake,
        requested_target_price=requested_target_price,
        outcome_label=market.outcome_label,
    )


def _backtest_match(
    match: MatchBacktestData, config: BacktestConfig
) -> MatchResult:
    markets = {market.score: market for market in match.markets}
    available_scores = tuple(
        score for score in config.selected_scores if score in markets
    )
    if not available_scores:
        raise ValueError(
            "官方未提供独立比分盘口："
            f"{', '.join(config.selected_scores)}（不能用“其他比分”替代）"
        )
    incomplete = [
        score for score in available_scores if not markets[score].history_complete
    ]
    if incomplete:
        raise ValueError(f"历史数据尚未完整：{', '.join(incomplete)}")

    candidates = {
        score: _valid_entry_prices(markets[score], match, config)
        for score in available_scores
    }
    buyable_scores = tuple(score for score in available_scores if candidates[score])
    if not buyable_scores:
        late_scores = [
            score
            for score in available_scores
            if any(
                point.probability > 0 and point.timestamp_utc >= match.kickoff
                for point in markets[score].prices
            )
        ]
        if len(late_scores) == len(available_scores):
            raise ValueError(
                f"{', '.join(late_scores)} 官方盘口开盘晚于开赛，"
                "无法按赛前策略买入"
            )
        pregame_scores = [
            score
            for score in available_scores
            if any(point.timestamp_utc < match.kickoff for point in markets[score].prices)
        ]
        if len(pregame_scores) == len(available_scores):
            raise ValueError(f"{', '.join(available_scores)} 进场分钟缺少有效价格")
        raise ValueError(f"{', '.join(available_scores)} 缺少赛前买入价")

    incomplete_trades = [
        score
        for score in buyable_scores
        if not markets[score].trades_complete
    ]
    if incomplete_trades:
        raise ValueError(f"成交历史尚未完整：{', '.join(incomplete_trades)}")

    buyable_candidates = {score: candidates[score] for score in buyable_scores}
    entries = _portfolio_entries(buyable_candidates, config)
    stakes, equal_payout = _stakes(entries, config, buyable_scores)
    target_prices = {
        score: _limit_prices(markets[score], config, entries[score][1])
        for score in buyable_scores
    }
    take_profit_times = {
        score: _take_profit_hit_time(
            markets[score],
            match,
            entry_time=entries[score][0],
            target_price=target_prices[score][1],
        )
        for score in buyable_scores
    }
    legs = tuple(
        _backtest_leg(
            markets[score],
            match,
            config,
            entry_time=entries[score][0],
            entry_price=entries[score][1],
            stake=stakes[score],
            requested_target_price=target_prices[score][0],
            target_price=target_prices[score][1],
            take_profit_time=take_profit_times[score],
        )
        for score in buyable_scores
    )
    invested = sum(leg.stake for leg in legs)
    pnl = sum(leg.pnl for leg in legs)
    return MatchResult(
        match_id=match.match_id,
        competition_id=match.competition_id,
        competition_title=match.competition_title,
        title=match.title,
        kickoff=match.kickoff,
        final_score=match.final_score,
        strategy_mode=config.strategy_mode,
        equal_payout_amount=equal_payout,
        legs=legs,
        invested=invested,
        pnl=pnl,
        roi=pnl / invested,
    )


def run_backtest(
    matches: list[MatchBacktestData], config: BacktestConfig
) -> BacktestReport:
    """Backtest settled matches and return aggregate and per-leg results."""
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
    score_summaries: list[ScoreSummary] = []
    for competition_id, competition_matches in grouped.items():
        competition_title = competition_matches[0].competition_title
        competition_count = len(competition_matches)
        legs = [leg for result in competition_matches for leg in result.legs]
        hit_count = sum(leg.exit_type == "take_profit" for leg in legs)
        competition_pnl = sum(result.pnl for result in competition_matches)
        competition_summaries.append(
            CompetitionSummary(
                competition_id=competition_id,
                competition_title=competition_title,
                matches=competition_count,
                take_profit_hits=hit_count,
                take_profit_legs=len(legs),
                take_profit_rate=hit_count / len(legs) if legs else 0.0,
                total_pnl=competition_pnl,
                average_pnl=competition_pnl / competition_count,
                average_roi=sum(result.roi for result in competition_matches)
                / competition_count,
            )
        )
        for score in config.selected_scores:
            score_legs = [leg for leg in legs if leg.score == score]
            score_hits = sum(leg.exit_type == "take_profit" for leg in score_legs)
            score_pnl = sum(leg.pnl for leg in score_legs)
            score_summaries.append(
                ScoreSummary(
                    competition_id=competition_id,
                    competition_title=competition_title,
                    score=score,
                    matches=len(score_legs),
                    take_profit_hits=score_hits,
                    take_profit_rate=(
                        score_hits / len(score_legs) if score_legs else 0.0
                    ),
                    total_pnl=score_pnl,
                    average_pnl=score_pnl / len(score_legs) if score_legs else 0.0,
                    outcome_label=config.outcome_for_score(score),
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
        score_summaries=tuple(
            sorted(
                score_summaries,
                key=lambda item: (
                    item.competition_title,
                    item.competition_id,
                    EXACT_SCORE_KEYS.index(item.score),
                ),
            )
        ),
        matches=tuple(results),
        exclusions=tuple(exclusions),
    )
