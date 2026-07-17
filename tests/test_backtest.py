from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from polymarket_dashboard.backtest import (
    BacktestConfig,
    MarketBacktestData,
    MatchBacktestData,
    run_backtest,
)
from polymarket_dashboard.models import PricePoint

KICKOFF = datetime(2026, 7, 5, 20, tzinfo=UTC)


def point(minutes_from_kickoff: int, price: float) -> PricePoint:
    return PricePoint(
        timestamp_utc=KICKOFF + timedelta(minutes=minutes_from_kickoff),
        probability=price,
    )


def market(
    score: str,
    prices: tuple[PricePoint, ...],
    *,
    settlement: float | None = 0.0,
) -> MarketBacktestData:
    return MarketBacktestData(
        market_id=f"market-{score}",
        score=score,
        token_id=f"token-{score}",
        settlement_value=settlement,
        prices=prices,
    )


def match(*markets: MarketBacktestData, ended: bool = True) -> MatchBacktestData:
    return MatchBacktestData(
        match_id="match-1",
        competition_id="11433",
        competition_title="FIFA World Cup",
        title="Brazil vs. Norway",
        kickoff=KICKOFF,
        finished_time=KICKOFF + timedelta(hours=2),
        final_score="2-2",
        ended=ended,
        markets=markets,
    )


def config(**overrides: object) -> BacktestConfig:
    values = {
        "competition_ids": ("11433",),
        "date_mode": "custom",
        "start_date": date(2026, 7, 1),
        "end_date": date(2026, 7, 31),
    }
    values.update(overrides)
    return BacktestConfig(**values)  # type: ignore[arg-type]


def test_run_backtest_sells_each_leg_independently_at_three_times_entry_price():
    selected = match(
        market(
            "1-0",
            (point(-61, 0.08), point(-59, 0.10), point(-30, 0.31)),
        ),
        market(
            "0-1",
            (point(-60, 0.20), point(-20, 0.59), point(-10, 0.60)),
        ),
    )

    report = run_backtest([selected], config())

    assert report.summary.valid_matches == 1
    assert report.summary.total_invested == pytest.approx(20)
    assert report.summary.total_pnl == pytest.approx(40)
    assert report.summary.average_pnl == pytest.approx(40)
    assert report.summary.average_roi == pytest.approx(2)
    result = report.matches[0]
    assert [leg.exit_type for leg in result.legs] == ["take_profit", "take_profit"]
    assert [leg.entry_price for leg in result.legs] == pytest.approx([0.10, 0.20])
    assert [leg.exit_price for leg in result.legs] == pytest.approx([0.30, 0.60])
    assert [leg.pnl for leg in result.legs] == pytest.approx([20, 20])


def test_run_backtest_builds_per_competition_summaries():
    world_cup = match(
        market("1-0", (point(-60, 0.10), point(-30, 0.30))),
        market("0-1", (point(-60, 0.20), point(-30, 0.60))),
    )
    premier_league = replace(
        match(
            market(
                "1-0",
                (replace(point(-60, 0.25), timestamp_utc=KICKOFF + timedelta(hours=23)),),
                settlement=1.0,
            ),
            market(
                "0-1",
                (replace(point(-60, 0.25), timestamp_utc=KICKOFF + timedelta(hours=23)),),
                settlement=0.0,
            ),
        ),
        match_id="match-2",
        competition_id="10188",
        competition_title="Premier League",
        kickoff=KICKOFF + timedelta(days=1),
        finished_time=KICKOFF + timedelta(days=1, hours=2),
    )

    report = run_backtest([world_cup, premier_league], config())

    by_id = {item.competition_id: item for item in report.competition_summaries}
    assert by_id["11433"].matches == 1
    assert by_id["11433"].take_profit_hits_1_0 == 1
    assert by_id["11433"].take_profit_hits_0_1 == 1
    assert by_id["11433"].total_pnl == pytest.approx(40)
    assert by_id["10188"].matches == 1
    assert by_id["10188"].take_profit_hits_1_0 == 0
    assert by_id["10188"].take_profit_hits_0_1 == 0
    assert by_id["10188"].total_pnl == pytest.approx(20)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"per_leg_stake": 0}, "每腿投入"),
        ({"take_profit_percent_1_0": 99}, "1-0 止盈"),
        ({"take_profit_percent_0_1": 50}, "0-1 止盈"),
        ({"start_date": None}, "自定义日期"),
        ({"start_date": date(2026, 8, 1)}, "开始日期"),
    ],
)
def test_backtest_config_rejects_invalid_strategy_inputs(overrides, message):
    with pytest.raises(ValueError, match=message):
        config(**overrides)


def test_target_above_one_is_held_to_official_settlement():
    selected = match(
        market("1-0", (point(-60, 0.40), point(-10, 0.99)), settlement=1.0),
        market("0-1", (point(-60, 0.30), point(-10, 0.90)), settlement=0.0),
    )

    report = run_backtest(
        [selected],
        config(take_profit_percent_1_0=300, take_profit_percent_0_1=400),
    )

    assert [leg.target_price for leg in report.matches[0].legs] == pytest.approx(
        [1.20, 1.20]
    )
    assert [leg.exit_type for leg in report.matches[0].legs] == [
        "settlement",
        "settlement",
    ]
    assert report.matches[0].pnl == pytest.approx(5)


def test_one_hundred_percent_target_exits_immediately_at_entry():
    selected = match(
        market("1-0", (point(-60, 0.10),), settlement=0.0),
        market("0-1", (point(-60, 0.20),), settlement=0.0),
    )

    report = run_backtest(
        [selected],
        config(take_profit_percent_1_0=100, take_profit_percent_0_1=100),
    )

    assert all(leg.exit_type == "take_profit" for leg in report.matches[0].legs)
    assert all(leg.exit_time == leg.entry_time for leg in report.matches[0].legs)
    assert report.matches[0].pnl == pytest.approx(0)


def test_entry_price_must_be_strictly_before_kickoff():
    selected = match(
        market("1-0", (point(0, 0.10),), settlement=1.0),
        market("0-1", (point(-60, 0.20),), settlement=0.0),
    )

    report = run_backtest([selected], config())

    assert report.summary.valid_matches == 0
    assert report.summary.excluded_matches == 1
    assert "1-0" in report.exclusions[0].reason


@pytest.mark.parametrize(
    ("broken_market", "reason"),
    [
        (market("0-1", (), settlement=0.0), "0-1 缺少赛前买入价"),
        (market("0-1", (point(-60, 0.20),), settlement=None), "0-1 尚未完成结算"),
    ],
)
def test_missing_or_unsettled_leg_excludes_the_entire_match(broken_market, reason):
    selected = match(
        market("1-0", (point(-60, 0.10),), settlement=0.0),
        broken_market,
    )

    report = run_backtest([selected], config())

    assert report.summary.valid_matches == 0
    assert report.summary.excluded_matches == 1
    assert report.exclusions[0].reason == reason


def test_open_matches_are_completely_ignored():
    selected = match(
        market("1-0", (point(-60, 0.10),), settlement=None),
        market("0-1", (point(-60, 0.20),), settlement=None),
        ended=False,
    )

    report = run_backtest([selected], config())

    assert report.summary.valid_matches == 0
    assert report.summary.excluded_matches == 0
    assert report.matches == ()
    assert report.exclusions == ()
