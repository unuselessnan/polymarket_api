"""Take-profit coefficient grid search for independently selected strategy legs."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

from .backtest import (
    BacktestConfig,
    MatchBacktestData,
    OutcomeLabel,
    history_quality_exclusion_reason,
)
from .execution_rules import (
    accepted_buy_trades,
    latest_accepted_entry_point,
    maker_sell_prices,
    maximum_legal_limit_price,
)


@dataclass(frozen=True, slots=True)
class TakeProfitGridPoint:
    take_profit_percentage: int
    average_pnl: float


@dataclass(frozen=True, slots=True)
class TakeProfitGridSeries:
    market_key: str
    market_label: str
    outcome_label: OutcomeLabel
    valid_matches: int
    excluded_matches: int
    cap_percentage: int | None
    points: tuple[TakeProfitGridPoint, ...]


@dataclass(frozen=True, slots=True)
class TakeProfitGridExclusion:
    market_key: str
    market_label: str
    match_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class TakeProfitGridReport:
    series: tuple[TakeProfitGridSeries, ...]
    exclusions: tuple[TakeProfitGridExclusion, ...]


@dataclass(frozen=True, slots=True)
class _GridScenario:
    entry_price: float
    entry_decimal: Decimal
    shares: float
    stake: float
    settlement_value: float
    tick: Decimal
    maximum_legal_price: Decimal
    maximum_buy_price: Decimal | None
    cap_percentage: int


def _scenario(
    match: MatchBacktestData,
    market_key: str,
    outcome_label: OutcomeLabel,
    *,
    stake: float,
    entry_minutes_before_kickoff: int,
) -> _GridScenario | None:
    if not match.ended:
        return None
    keyed_markets = [item for item in match.markets if item.market_key == market_key]
    if not keyed_markets:
        raise ValueError("官方未提供所选比分盘口")
    market = next(
        (item for item in keyed_markets if item.outcome_label == outcome_label),
        None,
    )
    if market is None:
        raise ValueError("官方 outcome 与所选方向不匹配")
    if not market.history_complete:
        raise ValueError("历史数据尚未完整")
    if reason := history_quality_exclusion_reason(market):
        raise ValueError(reason)
    if not market.trades_complete:
        raise ValueError("成交历史尚未完整")
    if market.settlement_value not in (0.0, 1.0):
        raise ValueError("官方结算值无效")
    if market.min_tick_size is None:
        raise ValueError("缺少有效最小价格步长")
    maximum_legal_price = maximum_legal_limit_price(market.min_tick_size)
    if maximum_legal_price is None or maximum_legal_price <= 0:
        raise ValueError("缺少有效最小价格步长")
    tick = Decimal(str(market.min_tick_size))
    entry_point = latest_accepted_entry_point(
        market.prices,
        match.kickoff,
        entry_minutes_before_kickoff,
    )
    if entry_point is None:
        raise ValueError("进场分钟缺少有效价格")
    entry_decimal = Decimal(str(entry_point.probability))
    cap = (maximum_legal_price / entry_decimal * 100).to_integral_value(
        rounding=ROUND_FLOOR
    )
    finished = match.finished_time or match.kickoff
    buy_prices = [Decimal(str(trade.price)) for trade in accepted_buy_trades(
        market.trades,
        entry_time=entry_point.timestamp_utc,
        finished_time=finished,
    )]
    return _GridScenario(
        entry_price=entry_point.probability,
        entry_decimal=entry_decimal,
        shares=stake / entry_point.probability,
        stake=stake,
        settlement_value=float(market.settlement_value),
        tick=tick,
        maximum_legal_price=maximum_legal_price,
        maximum_buy_price=max(buy_prices, default=None),
        cap_percentage=int(cap),
    )


def _filled_pnl_ranges(
    scenario: _GridScenario,
    cap_percentage: int,
):
    if scenario.maximum_buy_price is None:
        return
    maximum_fill_price = min(
        scenario.maximum_buy_price,
        scenario.maximum_legal_price,
    )
    _requested, first_limit_price = maker_sell_prices(
        scenario.entry_price,
        101,
        float(scenario.tick),
    )
    first_tick_index = int(first_limit_price / scenario.tick)
    final_tick_index = int(
        (maximum_fill_price / scenario.tick).to_integral_value(
            rounding=ROUND_FLOOR
        )
    )
    settlement_pnl = (
        scenario.shares * scenario.settlement_value - scenario.stake
    )
    for tick_index in range(first_tick_index, final_tick_index + 1):
        lower_coefficient = (
            Decimal(tick_index - 1)
            * scenario.tick
            * Decimal("100")
            / scenario.entry_decimal
        )
        upper_coefficient = (
            Decimal(tick_index)
            * scenario.tick
            * Decimal("100")
            / scenario.entry_decimal
        )
        start = max(
            101,
            int(lower_coefficient.to_integral_value(rounding=ROUND_FLOOR)) + 1,
        )
        end = min(
            cap_percentage,
            scenario.cap_percentage,
            int(upper_coefficient.to_integral_value(rounding=ROUND_FLOOR)),
        )
        if start > end:
            continue
        take_profit_pnl = (
            scenario.shares * float(Decimal(tick_index) * scenario.tick)
            - scenario.stake
        )
        yield start, end, take_profit_pnl - settlement_pnl


def _grid_points(
    scenarios: list[_GridScenario],
    cap_percentage: int,
) -> tuple[TakeProfitGridPoint, ...]:
    pnl_events: dict[int, float] = {}
    settlement_pnl_sum = sum(
        scenario.shares * scenario.settlement_value - scenario.stake
        for scenario in scenarios
    )
    for scenario in scenarios:
        for start, end, pnl_delta in _filled_pnl_ranges(
            scenario,
            cap_percentage,
        ):
            pnl_events[start] = pnl_events.get(start, 0.0) + pnl_delta
            if end < cap_percentage:
                after_end = end + 1
                pnl_events[after_end] = pnl_events.get(after_end, 0.0) - pnl_delta

    points: list[TakeProfitGridPoint] = []
    active_delta = 0.0
    coefficients = sorted({101, cap_percentage, *pnl_events})
    for coefficient in coefficients:
        active_delta += pnl_events.get(coefficient, 0.0)
        points.append(
            TakeProfitGridPoint(
                take_profit_percentage=coefficient,
                average_pnl=(settlement_pnl_sum + active_delta) / len(scenarios),
            )
        )
    return tuple(points)


def run_take_profit_grid(
    matches: list[MatchBacktestData], config: BacktestConfig
) -> TakeProfitGridReport:
    """Return one independent integer coefficient curve per selected strategy leg."""
    series: list[TakeProfitGridSeries] = []
    exclusions: list[TakeProfitGridExclusion] = []
    for leg in config.selected_legs:
        scenarios: list[_GridScenario] = []
        leg_exclusions = 0
        for match in matches:
            try:
                scenario = _scenario(
                    match,
                    leg.key,
                    leg.outcome_label,
                    stake=config.average_stake,
                    entry_minutes_before_kickoff=config.entry_minutes_before_kickoff,
                )
            except ValueError as error:
                leg_exclusions += 1
                exclusions.append(
                    TakeProfitGridExclusion(
                        market_key=leg.key,
                        market_label=leg.label,
                        match_id=match.match_id,
                        reason=str(error),
                    )
                )
                continue
            if scenario is not None:
                scenarios.append(scenario)
        cap_percentage = max(
            (scenario.cap_percentage for scenario in scenarios), default=None
        )
        points = (
            _grid_points(scenarios, cap_percentage)
            if cap_percentage is not None and cap_percentage >= 101
            else ()
        )
        series.append(
            TakeProfitGridSeries(
                market_key=leg.key,
                market_label=leg.label,
                outcome_label=leg.outcome_label,
                valid_matches=len(scenarios),
                excluded_matches=leg_exclusions,
                cap_percentage=cap_percentage,
                points=points,
            )
        )
    return TakeProfitGridReport(tuple(series), tuple(exclusions))
