from datetime import UTC, date, datetime, timedelta

import pytest

from polymarket_dashboard.backtest import (
    DEFAULT_EXACT_SCORE_LEGS,
    BacktestConfig,
    MarketBacktestData,
    MatchBacktestData,
    StrategyLegConfig,
    run_backtest,
)
from polymarket_dashboard.models import PricePoint


def config(**overrides: object) -> BacktestConfig:
    values = {
        "competition_ids": ("10188",),
        "date_mode": "custom",
        "start_date": date(2026, 7, 1),
        "end_date": date(2026, 7, 31),
    }
    values.update(overrides)
    return BacktestConfig(**values)  # type: ignore[arg-type]


def test_exact_score_config_uses_generic_selected_legs():
    selected = config()

    assert selected.strategy_kind == "exact_score"
    assert selected.selected_legs == DEFAULT_EXACT_SCORE_LEGS
    assert selected.average_stake == 10.0
    assert not hasattr(selected, "selected_scores")


def test_totals_config_accepts_official_line_and_over_under_outcomes():
    selected = config(
        strategy_kind="totals",
        selected_legs=(
            StrategyLegConfig("2.5", "O/U 2.5", "Over", 300.0),
            StrategyLegConfig("3.5", "O/U 3.5", "Under", 200.0),
        ),
    )

    assert selected.selected_keys == ("2.5", "3.5")
    assert selected.leg_for_key("3.5").outcome_label == "Under"
    assert selected.leg_for_key("3.5").take_profit_percentage == 200.0


def test_totals_backtest_keeps_missing_leg_budget_uninvested():
    kickoff = datetime(2026, 7, 5, 20, tzinfo=UTC)
    selected = config(
        strategy_kind="totals",
        selected_legs=(
            StrategyLegConfig("2.5", "O/U 2.5", "Over", 300.0),
            StrategyLegConfig("3.5", "O/U 3.5", "Under", 200.0),
        ),
        total_match_stake=20.0,
    )
    market = MarketBacktestData(
        market_id="totals-2.5",
        market_key="2.5",
        market_label="O/U 2.5",
        outcome_label="Over",
        token_id="over-2.5",
        settlement_value=1.0,
        prices=(PricePoint(kickoff - timedelta(minutes=30), 0.25),),
        min_tick_size=0.001,
    )
    match = MatchBacktestData(
        match_id="match-1",
        competition_id="10188",
        competition_title="Premier League",
        title="Home vs. Away",
        kickoff=kickoff,
        finished_time=kickoff + timedelta(hours=2),
        final_score="2-1",
        ended=True,
        markets=(market,),
    )

    report = run_backtest([match], selected)

    result = report.matches[0]
    assert result.invested == 10.0
    assert result.legs[0].market_label == "O/U 2.5"
    assert result.legs[0].outcome_label == "Over"
    assert report.market_summaries[0].market_key == "2.5"
    assert report.market_summaries[0].matches == 1
    assert report.market_summaries[1].market_key == "3.5"
    assert report.market_summaries[1].matches == 0


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"selected_legs": ()}, "至少选择一个盘口"),
        (
            {
                "selected_legs": (
                    StrategyLegConfig("1-0", "1-0", "Yes", 300.0),
                    StrategyLegConfig("1-0", "1-0", "No", 300.0),
                )
            },
            "盘口不能重复",
        ),
        (
            {
                "strategy_kind": "exact_score",
                "selected_legs": (
                    StrategyLegConfig("1-0", "1-0", "Over", 300.0),
                ),
            },
            "Yes 或 No",
        ),
        (
            {
                "strategy_kind": "totals",
                "selected_legs": (
                    StrategyLegConfig("2.5", "O/U 2.5", "Yes", 300.0),
                ),
            },
            "Over 或 Under",
        ),
        (
            {
                "strategy_kind": "totals",
                "selected_legs": (
                    StrategyLegConfig("not-a-line", "坏盘口", "Over", 300.0),
                ),
            },
            "总球数盘口键",
        ),
        (
            {
                "selected_legs": (
                    StrategyLegConfig("1-0", "1-0", "Yes", 99.0),
                )
            },
            "止盈必须至少为 100%",
        ),
    ],
)
def test_generic_strategy_config_rejects_invalid_legs(overrides, message):
    with pytest.raises(ValueError, match=message):
        config(**overrides)
