from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

import polymarket_dashboard.take_profit_grid as grid_module
from polymarket_dashboard.backtest import (
    BacktestConfig,
    MarketBacktestData,
    MatchBacktestData,
    StrategyLegConfig,
    run_backtest,
)
from polymarket_dashboard.models import PricePoint, TradePoint
from polymarket_dashboard.take_profit_grid import run_take_profit_grid

KICKOFF = datetime(2026, 7, 5, 20, tzinfo=UTC)


def _point(minutes_from_kickoff: int, price: float) -> PricePoint:
    return PricePoint(KICKOFF + timedelta(minutes=minutes_from_kickoff), price)


def _trade(minutes_from_kickoff: int, price: float, *, side: str = "BUY") -> TradePoint:
    return TradePoint(
        KICKOFF + timedelta(minutes=minutes_from_kickoff),
        price,
        side,
        100.0,
        f"trade-{minutes_from_kickoff}-{price}-{side}",
    )


def _market(
    key: str,
    *,
    entry_price: float,
    settlement: float = 0.0,
    tick: float = 0.001,
    trades: tuple[TradePoint, ...] = (),
    outcome: str = "Yes",
    history_expected_minutes: int = 0,
    history_missing_minutes: int = 0,
) -> MarketBacktestData:
    return MarketBacktestData(
        market_id=f"market-{key}",
        market_key=key,
        market_label=key,
        outcome_label=outcome,  # type: ignore[arg-type]
        token_id=f"token-{key}-{outcome}",
        settlement_value=settlement,
        prices=(_point(-60, entry_price),),
        min_tick_size=tick,
        trades=trades,
        history_expected_minutes=history_expected_minutes,
        history_missing_minutes=history_missing_minutes,
    )


def _match(match_id: str, *markets: MarketBacktestData) -> MatchBacktestData:
    return MatchBacktestData(
        match_id=match_id,
        competition_id="11433",
        competition_title="世界杯（FIFA World Cup）",
        title=f"Match {match_id}",
        kickoff=KICKOFF,
        finished_time=KICKOFF + timedelta(hours=2),
        final_score="2-2",
        ended=True,
        markets=markets,
    )


def _config(*legs: StrategyLegConfig, stake: float = 10.0) -> BacktestConfig:
    return BacktestConfig(
        competition_ids=("11433",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
        strategy_kind="exact_score",
        selected_legs=legs,
        total_match_stake=stake * len(legs),
        entry_minutes_before_kickoff=60,
    )


def _leg(key: str, *, outcome: str = "Yes") -> StrategyLegConfig:
    return StrategyLegConfig(key, key, outcome, 300.0)  # type: ignore[arg-type]


def _series_pnl_at(series, coefficient: int) -> float:
    return next(
        point.average_pnl
        for point in reversed(series.points)
        if point.take_profit_percentage <= coefficient
    )


def test_grid_starts_at_101_and_includes_dynamic_legal_cap() -> None:
    report = run_take_profit_grid(
        [
            _match(
                "one",
                _market(
                    "1-1",
                    entry_price=0.4,
                    tick=0.001,
                    trades=(_trade(-30, 0.999),),
                ),
            )
        ],
        _config(_leg("1-1")),
    )

    series = report.series[0]
    assert series.market_key == "1-1"
    assert series.valid_matches == 1
    assert series.cap_percentage == 249
    assert series.points[0].take_profit_percentage == 101
    assert series.points[-1].take_profit_percentage == 249
    assert len(series.points) == 149


def test_grid_keeps_a_fixed_sample_when_matches_have_different_caps() -> None:
    report = run_take_profit_grid(
        [
            _match(
                "early-cap",
                _market(
                    "1-1",
                    entry_price=0.4,
                    settlement=0.0,
                    tick=0.001,
                    trades=(_trade(-30, 0.999),),
                ),
            ),
            _match(
                "late-cap",
                _market(
                    "1-1",
                    entry_price=0.2,
                    settlement=1.0,
                    tick=0.01,
                ),
            ),
        ],
        _config(_leg("1-1")),
    )

    series = report.series[0]
    by_coefficient = {
        point.take_profit_percentage: point.average_pnl for point in series.points
    }
    assert series.valid_matches == 2
    assert series.cap_percentage == 495
    assert by_coefficient[249] == pytest.approx(27.45)
    assert by_coefficient[250] == pytest.approx(15.0)
    assert by_coefficient[495] == pytest.approx(15.0)


def test_grid_excludes_markets_with_more_than_twenty_percent_missing_history() -> None:
    report = run_take_profit_grid(
        [
            _match(
                "sparse-history",
                _market(
                    "1-1",
                    entry_price=0.2,
                    trades=(_trade(-30, 0.8),),
                    history_expected_minutes=10,
                    history_missing_minutes=3,
                ),
            ),
            _match(
                "complete-history",
                _market(
                    "1-1",
                    entry_price=0.2,
                    trades=(_trade(-30, 0.8),),
                    history_expected_minutes=10,
                    history_missing_minutes=0,
                ),
            ),
        ],
        _config(_leg("1-1")),
    )

    series = report.series[0]
    assert series.valid_matches == 1
    assert [item.match_id for item in report.exclusions] == ["sparse-history"]
    assert "历史分钟缺失超过 20%" in report.exclusions[0].reason


def test_grid_includes_markets_with_exactly_twenty_percent_missing_history() -> None:
    report = run_take_profit_grid(
        [
            _match(
                "boundary-history",
                _market(
                    "1-1",
                    entry_price=0.2,
                    trades=(_trade(-30, 0.8),),
                    history_expected_minutes=10,
                    history_missing_minutes=2,
                ),
            )
        ],
        _config(_leg("1-1")),
    )

    assert report.series[0].valid_matches == 1
    assert not report.exclusions


def test_grid_omits_curve_when_all_samples_exceed_missing_threshold() -> None:
    report = run_take_profit_grid(
        [
            _match(
                "sparse-history",
                _market(
                    "1-1",
                    entry_price=0.2,
                    trades=(_trade(-30, 0.8),),
                    history_expected_minutes=10,
                    history_missing_minutes=3,
                ),
            )
        ],
        _config(_leg("1-1")),
    )

    assert report.series[0].valid_matches == 0
    assert report.series[0].points == ()
    assert report.exclusions[0].match_id == "sparse-history"


def test_grid_reports_invalid_official_data_instead_of_dropping_it_silently() -> None:
    missing_tick = replace(
        _market("1-1", entry_price=0.2),
        min_tick_size=None,
    )

    report = run_take_profit_grid(
        [_match("missing-tick", missing_tick)],
        _config(_leg("1-1")),
    )

    series = report.series[0]
    assert series.valid_matches == 0
    assert series.excluded_matches == 1
    assert series.cap_percentage is None
    assert series.points == ()
    assert len(report.exclusions) == 1
    assert report.exclusions[0].market_key == "1-1"
    assert report.exclusions[0].match_id == "missing-tick"
    assert "最小价格步长" in report.exclusions[0].reason


def test_grid_supports_totals_with_the_selected_official_outcome() -> None:
    config = replace(
        _config(_leg("1-1")),
        strategy_kind="totals",
        selected_legs=(StrategyLegConfig("2.5", "O/U 2.5", "Over", 300.0),),
    )

    report = run_take_profit_grid(
        [
            _match(
                "totals",
                _market(
                    "2.5",
                    entry_price=0.4,
                    outcome="Over",
                    trades=(_trade(-30, 0.999),),
                ),
            )
        ],
        config,
    )

    series = report.series[0]
    assert series.market_key == "2.5"
    assert series.market_label == "O/U 2.5"
    assert series.outcome_label == "Over"
    assert series.valid_matches == 1
    assert series.points[0].take_profit_percentage == 101


def test_grid_requires_a_qualifying_buy_at_the_tick_rounded_limit() -> None:
    report = run_take_profit_grid(
        [
            _match(
                "tick-rounding",
                _market(
                    "1-1",
                    entry_price=0.095,
                    settlement=0.0,
                    tick=0.001,
                    trades=(
                        _trade(-61, 0.9),
                        _trade(-30, 0.5, side="SELL"),
                        _trade(-20, 0.5),
                        _trade(-10, 0.1049),
                        _trade(0, 0.105),
                    ),
                ),
            )
        ],
        _config(_leg("1-1"), stake=9.5),
    )

    by_coefficient = {
        point.take_profit_percentage: point.average_pnl
        for point in report.series[0].points
    }
    assert by_coefficient[110] == pytest.approx(1.0)
    assert by_coefficient[111] == pytest.approx(-9.5)


def test_grid_uses_the_selected_no_outcome_without_synthesizing_prices() -> None:
    report = run_take_profit_grid(
        [
            _match(
                "selected-no",
                _market(
                    "1-1",
                    entry_price=0.1,
                    settlement=0.0,
                    trades=(_trade(-30, 0.9),),
                    outcome="Yes",
                ),
                _market(
                    "1-1",
                    entry_price=0.2,
                    settlement=1.0,
                    trades=(_trade(-30, 0.4),),
                    outcome="No",
                ),
            )
        ],
        _config(_leg("1-1", outcome="No")),
    )

    series = report.series[0]
    point_200 = next(
        point for point in series.points if point.take_profit_percentage == 200
    )
    assert series.outcome_label == "No"
    assert point_200.average_pnl == pytest.approx(10.0)


def test_grid_returns_independent_curves_in_selection_order_using_average_stake() -> None:
    report = run_take_profit_grid(
        [
            _match(
                "two-scores",
                _market(
                    "1-0",
                    entry_price=0.2,
                    trades=(_trade(-30, 0.4),),
                ),
                _market("0-1", entry_price=0.25, settlement=1.0),
            )
        ],
        _config(_leg("1-0"), _leg("0-1"), stake=12.0),
    )

    assert [series.market_key for series in report.series] == ["1-0", "0-1"]
    pnl_at_200 = [_series_pnl_at(series, 200) for series in report.series]
    assert pnl_at_200 == pytest.approx([12.0, 36.0])


def test_grid_omits_points_when_the_highest_legal_coefficient_is_below_101() -> None:
    report = run_take_profit_grid(
        [_match("below-start", _market("1-1", entry_price=0.999, tick=0.01))],
        _config(_leg("1-1")),
    )

    series = report.series[0]
    assert series.valid_matches == 1
    assert series.excluded_matches == 0
    assert series.cap_percentage == 99
    assert series.points == ()


def test_grid_does_not_recalculate_limits_for_every_match_point_pair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    original = grid_module.maker_sell_prices

    def counted_maker_sell_prices(*args: object, **kwargs: object):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(grid_module, "maker_sell_prices", counted_maker_sell_prices)
    report = run_take_profit_grid(
        [
            _match(str(index), _market("3-3", entry_price=0.01, tick=0.001))
            for index in range(5)
        ],
        _config(_leg("3-3")),
    )

    assert [point.take_profit_percentage for point in report.series[0].points] == [
        101,
        9_990,
    ]
    assert calls <= 5


def test_grid_losslessly_compresses_long_constant_coefficient_ranges() -> None:
    report = run_take_profit_grid(
        [_match("tiny-entry", _market("3-3", entry_price=0.0001, tick=0.0001))],
        _config(_leg("3-3")),
    )

    series = report.series[0]
    assert series.cap_percentage == 999_900
    assert [point.take_profit_percentage for point in series.points] == [
        101,
        999_900,
    ]
    assert [point.average_pnl for point in series.points] == pytest.approx(
        [-10.0, -10.0]
    )


def test_optimized_grid_matches_the_full_backtest_at_rounding_and_cap_boundaries() -> None:
    matches = [
        _match(
            "early-cap",
            _market(
                "1-1",
                entry_price=0.4,
                settlement=0.0,
                tick=0.001,
                trades=(_trade(-30, 0.999),),
            ),
        ),
        _match(
            "late-cap",
            _market(
                "1-1",
                entry_price=0.2,
                settlement=1.0,
                tick=0.01,
                trades=(_trade(-30, 0.41),),
            ),
        ),
    ]
    config = _config(_leg("1-1"))
    grid = run_take_profit_grid(matches, config)

    for coefficient in (101, 109, 110, 111, 204, 205, 249, 250, 495):
        backtest_config = replace(
            config,
            selected_legs=(
                replace(
                    config.selected_legs[0],
                    take_profit_percentage=float(coefficient),
                ),
            ),
        )
        expected = run_backtest(matches, backtest_config).summary.average_pnl
        assert _series_pnl_at(grid.series[0], coefficient) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("market_override", "reason"),
    [
        ({"history_complete": False}, "历史数据尚未完整"),
        ({"trades_complete": False}, "成交历史尚未完整"),
        ({"settlement_value": None}, "官方结算值无效"),
        ({"prices": (_point(-59, 0.2),)}, "进场分钟缺少有效价格"),
    ],
)
def test_grid_reports_each_incomplete_fixed_sample_reason(
    market_override: dict[str, object], reason: str
) -> None:
    incomplete = replace(_market("1-1", entry_price=0.2), **market_override)

    report = run_take_profit_grid(
        [_match("incomplete", incomplete)],
        _config(_leg("1-1")),
    )

    assert report.series[0].valid_matches == 0
    assert report.exclusions[0].reason == reason
