"""Pure strategy backtesting for selectable exact-score portfolios."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import Literal

from .history import NEUTRAL_PRICES
from .models import PricePoint, TradePoint

EXACT_SCORE_KEYS = tuple(
    [f"{home}-{away}" for home in range(4) for away in range(4)] + ["other"]
)
DateMode = Literal["season", "custom"]
StrategyMode = Literal["equal_stake", "equal_payout"]
ExitType = Literal["take_profit", "settlement"]
StrategyKind = Literal["exact_score", "totals"]
OutcomeLabel = Literal["Yes", "No", "Over", "Under"]


@dataclass(frozen=True, slots=True)
class StrategyLegConfig:
    key: str
    label: str
    outcome_label: OutcomeLabel
    take_profit_percentage: float


DEFAULT_EXACT_SCORE_LEGS = (
    StrategyLegConfig("1-0", "1-0", "Yes", 300.0),
    StrategyLegConfig("0-1", "0-1", "Yes", 300.0),
)


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    competition_ids: tuple[str, ...]
    date_mode: DateMode
    start_date: date | None = None
    end_date: date | None = None
    strategy_kind: StrategyKind = "exact_score"
    strategy_mode: StrategyMode = "equal_stake"
    selected_legs: tuple[StrategyLegConfig, ...] = DEFAULT_EXACT_SCORE_LEGS
    total_match_stake: float = 20.0
    entry_minutes_before_kickoff: int = 60

    def __post_init__(self) -> None:
        if self.strategy_mode not in ("equal_stake", "equal_payout"):
            raise ValueError("资金策略必须是等量投入或等预期投入")
        if self.strategy_kind not in ("exact_score", "totals"):
            raise ValueError("策略类型必须是精确比分或总球数")
        if self.total_match_stake <= 0:
            raise ValueError("本场总投入必须大于零")
        if not self.selected_legs:
            raise ValueError("至少选择一个盘口")
        keys = [leg.key for leg in self.selected_legs]
        if len(set(keys)) != len(keys):
            raise ValueError("已选盘口不能重复")
        for leg in self.selected_legs:
            if not leg.key or not leg.label:
                raise ValueError("盘口键和显示名称不能为空")
            if leg.take_profit_percentage < 100:
                raise ValueError(f"{leg.label} 止盈必须至少为 100%")
            if self.strategy_kind == "exact_score":
                if leg.key not in EXACT_SCORE_KEYS:
                    raise ValueError(f"不支持的比分：{leg.key}")
                if leg.outcome_label not in ("Yes", "No"):
                    raise ValueError(f"{leg.label} 方向必须是 Yes 或 No")
            else:
                try:
                    line = Decimal(leg.key)
                except InvalidOperation as error:
                    raise ValueError(f"总球数盘口键无效：{leg.key}") from error
                if not line.is_finite() or line <= 0:
                    raise ValueError(f"总球数盘口键无效：{leg.key}")
                if leg.outcome_label not in ("Over", "Under"):
                    raise ValueError(f"{leg.label} 方向必须是 Over 或 Under")

        if self.date_mode == "custom":
            if self.start_date is None or self.end_date is None:
                raise ValueError("自定义日期必须同时提供开始和结束日期")
            if self.start_date > self.end_date:
                raise ValueError("开始日期不能晚于结束日期")

    @property
    def average_stake(self) -> float:
        return self.total_match_stake / len(self.selected_legs)

    @property
    def selected_keys(self) -> tuple[str, ...]:
        return tuple(leg.key for leg in self.selected_legs)

    def leg_for_key(self, key: str) -> StrategyLegConfig:
        try:
            return next(leg for leg in self.selected_legs if leg.key == key)
        except StopIteration as error:
            raise KeyError(key) from error


@dataclass(frozen=True, slots=True)
class MarketBacktestData:
    market_id: str
    market_key: str
    market_label: str
    outcome_label: OutcomeLabel
    token_id: str
    settlement_value: float | None
    prices: tuple[PricePoint, ...]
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
    market_key: str
    market_label: str
    outcome_label: OutcomeLabel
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
class MarketSummary:
    competition_id: str
    competition_title: str
    market_key: str
    market_label: str
    outcome_label: OutcomeLabel
    matches: int
    take_profit_hits: int
    take_profit_rate: float
    total_pnl: float
    average_pnl: float


@dataclass(frozen=True, slots=True)
class BacktestReport:
    summary: BacktestSummary
    competition_summaries: tuple[CompetitionSummary, ...]
    market_summaries: tuple[MarketSummary, ...]
    matches: tuple[MatchResult, ...]
    exclusions: tuple[ExcludedMatch, ...]


def _target_percent(config: BacktestConfig, market_key: str) -> float:
    return config.leg_for_key(market_key).take_profit_percentage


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
        raise ValueError(f"{market.market_label} 缺少有效最小价格步长")
    tick = Decimal(str(market.min_tick_size))
    if not tick.is_finite() or tick <= 0:
        raise ValueError(f"{market.market_label} 缺少有效最小价格步长")
    requested = (
        Decimal(str(entry_price))
        * Decimal(str(_target_percent(config, market.market_key)))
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
            key: (points[0].timestamp_utc, points[0].probability)
            for key, points in candidates.items()
        }

    decision_time = max(points[0].timestamp_utc for points in candidates.values())
    return {
        key: (
            decision_time,
            next(
                point.probability
                for point in reversed(points)
                if point.timestamp_utc <= decision_time
            ),
        )
        for key, points in candidates.items()
    }


def _stakes(
    entries: dict[str, tuple[datetime, float]],
    config: BacktestConfig,
    market_keys: tuple[str, ...],
) -> tuple[dict[str, float], float | None]:
    if config.strategy_mode == "equal_stake":
        return (
            {key: config.average_stake for key in market_keys},
            None,
        )
    price_sum = sum(price for _time, price in entries.values())
    equal_payout = config.total_match_stake / price_sum
    return (
        {
            key: equal_payout * entries[key][1]
            for key in market_keys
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
            raise ValueError(f"{market.market_label} 尚未完成结算")
        exit_type = "settlement"
        exit_time = finished
        exit_price = float(market.settlement_value)

    proceeds = shares * exit_price
    return LegResult(
        market_key=market.market_key,
        market_label=market.market_label,
        outcome_label=market.outcome_label,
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
    )


def _backtest_match(
    match: MatchBacktestData, config: BacktestConfig
) -> MatchResult:
    markets = {market.market_key: market for market in match.markets}
    available_keys = tuple(
        key for key in config.selected_keys if key in markets
    )
    if not available_keys:
        labels = ", ".join(leg.label for leg in config.selected_legs)
        raise ValueError(f"官方未提供已选盘口：{labels}")
    incomplete = [
        key for key in available_keys if not markets[key].history_complete
    ]
    if incomplete:
        labels = ", ".join(markets[key].market_label for key in incomplete)
        raise ValueError(f"历史数据尚未完整：{labels}")

    candidates = {
        key: _valid_entry_prices(markets[key], match, config)
        for key in available_keys
    }
    buyable_keys = tuple(key for key in available_keys if candidates[key])
    if not buyable_keys:
        late_keys = [
            key
            for key in available_keys
            if any(
                point.probability > 0 and point.timestamp_utc >= match.kickoff
                for point in markets[key].prices
            )
        ]
        if len(late_keys) == len(available_keys):
            labels = ", ".join(markets[key].market_label for key in late_keys)
            raise ValueError(
                f"{labels} 官方盘口开盘晚于开赛，"
                "无法按赛前策略买入"
            )
        pregame_keys = [
            key
            for key in available_keys
            if any(point.timestamp_utc < match.kickoff for point in markets[key].prices)
        ]
        labels = ", ".join(markets[key].market_label for key in available_keys)
        if len(pregame_keys) == len(available_keys):
            raise ValueError(f"{labels} 进场分钟缺少有效价格")
        raise ValueError(f"{labels} 缺少赛前买入价")

    incomplete_trades = [
        key
        for key in buyable_keys
        if not markets[key].trades_complete
    ]
    if incomplete_trades:
        labels = ", ".join(markets[key].market_label for key in incomplete_trades)
        raise ValueError(f"成交历史尚未完整：{labels}")

    buyable_candidates = {key: candidates[key] for key in buyable_keys}
    entries = _portfolio_entries(buyable_candidates, config)
    stakes, equal_payout = _stakes(entries, config, buyable_keys)
    target_prices = {
        key: _limit_prices(markets[key], config, entries[key][1])
        for key in buyable_keys
    }
    take_profit_times = {
        key: _take_profit_hit_time(
            markets[key],
            match,
            entry_time=entries[key][0],
            target_price=target_prices[key][1],
        )
        for key in buyable_keys
    }
    legs = tuple(
        _backtest_leg(
            markets[key],
            match,
            config,
            entry_time=entries[key][0],
            entry_price=entries[key][1],
            stake=stakes[key],
            requested_target_price=target_prices[key][0],
            target_price=target_prices[key][1],
            take_profit_time=take_profit_times[key],
        )
        for key in buyable_keys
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
    market_summaries: list[MarketSummary] = []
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
        for selected_leg in config.selected_legs:
            selected_results = [
                leg for leg in legs if leg.market_key == selected_leg.key
            ]
            hit_count = sum(
                leg.exit_type == "take_profit" for leg in selected_results
            )
            market_pnl = sum(leg.pnl for leg in selected_results)
            market_summaries.append(
                MarketSummary(
                    competition_id=competition_id,
                    competition_title=competition_title,
                    market_key=selected_leg.key,
                    market_label=selected_leg.label,
                    outcome_label=selected_leg.outcome_label,
                    matches=len(selected_results),
                    take_profit_hits=hit_count,
                    take_profit_rate=(
                        hit_count / len(selected_results) if selected_results else 0.0
                    ),
                    total_pnl=market_pnl,
                    average_pnl=(
                        market_pnl / len(selected_results) if selected_results else 0.0
                    ),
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
        market_summaries=tuple(
            sorted(
                market_summaries,
                key=lambda item: (
                    item.competition_title,
                    item.competition_id,
                    config.selected_keys.index(item.market_key),
                ),
            )
        ),
        matches=tuple(results),
        exclusions=tuple(exclusions),
    )
