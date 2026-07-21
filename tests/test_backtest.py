from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from polymarket_dashboard.backtest import (
    EXACT_SCORE_KEYS,
    BacktestConfig,
    MarketBacktestData,
    MatchBacktestData,
    StrategyLegConfig,
    run_backtest,
)
from polymarket_dashboard.models import PricePoint, TradePoint

KICKOFF = datetime(2026, 7, 5, 20, tzinfo=UTC)
DEFAULT_SELECTED_SCORES = ("1-0", "0-1")
DEFAULT_SELECTED_LEGS = tuple(
    StrategyLegConfig(score, score, "Yes", 300.0)
    for score in DEFAULT_SELECTED_SCORES
)


def point(minutes_from_kickoff: int, price: float) -> PricePoint:
    return PricePoint(
        timestamp_utc=KICKOFF + timedelta(minutes=minutes_from_kickoff),
        probability=price,
    )


def trade(
    minutes_from_kickoff: int,
    price: float,
    *,
    side: str = "BUY",
) -> TradePoint:
    return TradePoint(
        timestamp_utc=KICKOFF + timedelta(minutes=minutes_from_kickoff),
        price=price,
        side=side,
        size=100.0,
        transaction_hash=f"trade-{minutes_from_kickoff}-{price}-{side}",
    )


def market(
    score: str,
    prices: tuple[PricePoint, ...],
    *,
    settlement: float | None = 0.0,
    history_complete: bool = True,
    trades: tuple[TradePoint, ...] = (),
    trades_complete: bool = True,
    min_tick_size: float | None = 0.001,
    history_expected_minutes: int = 0,
    history_missing_minutes: int = 0,
) -> MarketBacktestData:
    return MarketBacktestData(
        market_id=f"market-{score}",
        market_key=score,
        market_label=score,
        outcome_label="Yes",
        token_id=f"token-{score}",
        settlement_value=settlement,
        prices=prices,
        min_tick_size=min_tick_size,
        history_complete=history_complete,
        trades=trades,
        trades_complete=trades_complete,
        history_expected_minutes=history_expected_minutes,
        history_missing_minutes=history_missing_minutes,
    )


def match(*markets: MarketBacktestData, ended: bool = True) -> MatchBacktestData:
    return MatchBacktestData(
        match_id="match-1",
        competition_id="11433",
        competition_title="世界杯（FIFA World Cup）",
        title="Brazil vs. Norway",
        kickoff=KICKOFF,
        finished_time=KICKOFF + timedelta(hours=2),
        final_score="2-2",
        ended=ended,
        markets=markets,
    )


def legs(
    *keys: str,
    outcomes: dict[str, str] | None = None,
    take_profits: dict[str, float] | None = None,
) -> tuple[StrategyLegConfig, ...]:
    outcomes = outcomes or {}
    take_profits = take_profits or {}
    return tuple(
        StrategyLegConfig(
            key,
            key,
            outcomes.get(key, "Yes"),  # type: ignore[arg-type]
            take_profits.get(key, 300.0),
        )
        for key in keys
    )


def config(**overrides: object) -> BacktestConfig:
    values = {
        "competition_ids": ("11433",),
        "date_mode": "custom",
        "start_date": date(2026, 7, 1),
        "end_date": date(2026, 7, 31),
        "selected_legs": DEFAULT_SELECTED_LEGS,
        "total_match_stake": 20.0,
        "entry_minutes_before_kickoff": 60,
    }
    values.update(overrides)
    return BacktestConfig(**values)  # type: ignore[arg-type]


def test_exact_score_pool_contains_grid_and_other_score():
    assert len(EXACT_SCORE_KEYS) == 17
    assert EXACT_SCORE_KEYS[:4] == ("0-0", "0-1", "0-2", "0-3")
    assert EXACT_SCORE_KEYS[-2:] == ("3-3", "other")
    assert DEFAULT_SELECTED_SCORES == ("1-0", "0-1")


def test_default_entry_is_thirty_minutes_before_kickoff():
    assert (
        BacktestConfig(
            competition_ids=("11433",), date_mode="full_season"
        ).entry_minutes_before_kickoff
        == 30
    )


def test_exact_score_leg_outcome_defaults_to_yes_and_allows_explicit_no():
    default = config(selected_legs=legs("1-0"), total_match_stake=10)
    selected_no = config(
        selected_legs=legs("1-0", outcomes={"1-0": "No"}),
        total_match_stake=10,
    )

    assert default.leg_for_key("1-0").outcome_label == "Yes"
    assert selected_no.leg_for_key("1-0").outcome_label == "No"


def test_no_outcome_flows_through_settlement_leg_and_score_summary():
    selected_market = MarketBacktestData(
        market_id="market-1-0",
        market_key="1-0",
        market_label="1-0",
        outcome_label="No",
        token_id="no-token-1-0",
        settlement_value=1.0,
        prices=(point(-60, 0.20),),
        min_tick_size=0.001,
    )

    report = run_backtest(
        [match(selected_market)],
        config(
            selected_legs=legs("1-0", outcomes={"1-0": "No"}),
            total_match_stake=10,
        ),
    )

    leg = report.matches[0].legs[0]
    assert leg.outcome_label == "No"
    assert leg.exit_type == "settlement"
    assert leg.pnl == 40.0
    assert report.market_summaries[0].outcome_label == "No"


def test_incomplete_selected_history_excludes_match_even_when_prices_exist():
    selected = match(
        market(
            "1-0",
            (point(-59, 0.10), point(-30, 0.31)),
            history_complete=False,
        ),
        market("0-1", (point(-59, 0.20),)),
    )

    report = run_backtest([selected], config())

    assert report.summary.valid_matches == 0
    assert report.summary.excluded_matches == 1
    assert "1-0" in report.exclusions[0].reason


def test_late_market_is_skipped_when_another_selected_score_is_buyable():
    selected = match(
        market(
            "1-0",
            (point(20, 0.10), point(30, 0.20)),
            settlement=0.0,
        ),
        market("0-1", (point(-60, 0.20),), settlement=1.0),
    )

    report = run_backtest([selected], config())

    assert report.summary.valid_matches == 1
    assert report.summary.excluded_matches == 0
    assert [leg.market_key for leg in report.matches[0].legs] == ["0-1"]
    assert report.matches[0].invested == pytest.approx(10)


def test_match_is_excluded_when_no_selected_score_has_a_pregame_price():
    selected = match(
        market("1-0", (point(20, 0.10),), settlement=0.0),
        market("0-1", (point(30, 0.20),), settlement=1.0),
    )

    report = run_backtest([selected], config())

    assert report.summary.valid_matches == 0
    assert report.exclusions[0].reason == (
        "1-0, 0-1 官方盘口开盘晚于开赛，无法按赛前策略买入"
    )


@pytest.mark.parametrize("neutral_price", [0.4995, 0.5, 0.5005])
def test_neutral_or_missing_entry_minute_is_not_backfilled(neutral_price):
    selected = match(
        market(
            "1-0",
            (point(-60, neutral_price), point(-59, 0.20)),
            settlement=1.0,
        )
    )

    report = run_backtest(
        [selected],
        config(selected_legs=legs("1-0"), total_match_stake=10),
    )

    assert report.summary.valid_matches == 0
    assert report.summary.excluded_matches == 1
    assert report.exclusions[0].reason == "1-0 进场分钟缺少有效价格"


def test_entry_uses_utc_minute_bucket_when_kickoff_has_seconds():
    kickoff_with_seconds = KICKOFF + timedelta(seconds=30)
    selected = replace(
        match(
            market(
                "1-0",
                (
                    PricePoint(KICKOFF - timedelta(minutes=60) + timedelta(seconds=10), 0.1),
                    PricePoint(KICKOFF - timedelta(minutes=59) + timedelta(seconds=10), 0.2),
                ),
                settlement=1.0,
            )
        ),
        kickoff=kickoff_with_seconds,
    )

    report = run_backtest(
        [selected],
        config(selected_legs=legs("1-0"), total_match_stake=10),
    )

    assert report.summary.valid_matches == 1
    assert report.matches[0].legs[0].entry_price == pytest.approx(0.1)


def test_equal_stake_sells_each_leg_on_its_own_verified_buy_trade():
    selected = match(
        market(
            "1-0",
            (point(-60, 0.10), point(-30, 0.31)),
            trades=(trade(-30, 0.31),),
        ),
        market(
            "0-1",
            (point(-60, 0.20), point(-10, 0.60)),
            trades=(trade(-10, 0.60),),
        ),
    )

    report = run_backtest([selected], config(strategy_mode="equal_stake"))

    result = report.matches[0]
    assert result.strategy_mode == "equal_stake"
    assert result.equal_payout_amount is None
    assert [leg.stake for leg in result.legs] == pytest.approx([10, 10])
    assert [leg.entry_price for leg in result.legs] == pytest.approx([0.10, 0.20])
    assert [leg.exit_type for leg in result.legs] == ["take_profit", "take_profit"]
    assert [leg.exit_price for leg in result.legs] == pytest.approx([0.30, 0.60])
    assert result.invested == pytest.approx(20)
    assert result.pnl == pytest.approx(40)


def test_midpoint_spikes_without_buy_trades_do_not_trigger_take_profit():
    selected = match(
        market("1-0", (point(-60, 0.085), point(-2, 0.495))),
        market("0-1", (point(-60, 0.085), point(0, 0.46))),
    )

    report = run_backtest([selected], config(strategy_mode="equal_stake"))

    result = report.matches[0]
    assert [leg.exit_type for leg in result.legs] == ["settlement", "settlement"]
    assert result.invested == pytest.approx(20)
    assert result.pnl == pytest.approx(-20)


@pytest.mark.parametrize("neutral_price", [0.4995, 0.5, 0.5005])
def test_neutral_buy_trade_does_not_trigger_take_profit(neutral_price):
    selected = match(
        market(
            "1-0",
            (point(-60, 0.20),),
            settlement=0.0,
            trades=(trade(-30, neutral_price),),
        )
    )

    report = run_backtest(
        [selected],
        config(
            selected_legs=legs("1-0", take_profits={"1-0": 200}),
            total_match_stake=10,
        ),
    )

    assert report.matches[0].legs[0].exit_type == "settlement"


def test_limit_sell_uses_first_qualifying_buy_at_tick_rounded_price():
    selected = match(
        market(
            "1-0",
            (point(-60, 0.095),),
            trades=(
                trade(-61, 0.11),
                trade(-30, 0.50, side="SELL"),
                trade(-20, 0.1049),
                trade(-10, 0.105),
                trade(121, 0.20),
            ),
        )
    )

    report = run_backtest(
        [selected],
        config(
            selected_legs=legs("1-0", take_profits={"1-0": 110}),
            total_match_stake=9.5,
        ),
    )

    leg = report.matches[0].legs[0]
    assert leg.requested_target_price == pytest.approx(0.1045)
    assert leg.target_price == pytest.approx(0.105)
    assert leg.exit_time == KICKOFF - timedelta(minutes=10)
    assert leg.exit_price == pytest.approx(0.105)
    assert leg.pnl == pytest.approx(1.0)


def test_limit_sell_can_fill_at_one_minus_tick():
    selected = match(
        market(
            "1-0",
            (point(-60, 0.333),),
            trades=(trade(-10, 0.999),),
            min_tick_size=0.001,
        )
    )

    report = run_backtest(
        [selected],
        config(
            selected_legs=legs("1-0", take_profits={"1-0": 300}),
            total_match_stake=9.99,
        ),
    )

    leg = report.matches[0].legs[0]
    assert leg.target_price == pytest.approx(0.999)
    assert leg.exit_type == "take_profit"


@pytest.mark.parametrize("take_profit", [249.875, 250.0])
def test_limit_sell_above_one_minus_tick_cannot_fill(take_profit):
    selected = match(
        market(
            "1-0",
            (point(-60, 0.40),),
            settlement=0.0,
            trades=(trade(-10, 1.0),),
            min_tick_size=0.001,
        )
    )

    report = run_backtest(
        [selected],
        config(
            selected_legs=legs("1-0", take_profits={"1-0": take_profit}),
            total_match_stake=10.0,
        ),
    )

    leg = report.matches[0].legs[0]
    assert leg.target_price == pytest.approx(1.0)
    assert leg.exit_type == "settlement"


def test_missing_tick_size_excludes_limit_order_leg():
    selected = match(
        market("1-0", (point(-60, 0.10),), min_tick_size=None)
    )

    report = run_backtest(
        [selected],
        config(selected_legs=legs("1-0"), total_match_stake=10),
    )

    assert report.summary.valid_matches == 0
    assert "最小价格步长" in report.exclusions[0].reason


def test_equal_payout_uses_configured_entry_minute_and_equalizes_shares():
    selected = match(
        market(
            "1-0",
            (point(-60, 0.10), point(-45, 0.12), point(-30, 0.20)),
            settlement=1.0,
        ),
        market(
            "0-1",
            (point(-60, 0.30), point(-20, 0.40)),
            settlement=0.0,
        ),
    )

    report = run_backtest(
        [selected],
        config(
            strategy_mode="equal_payout",
            total_match_stake=42.0,
            selected_legs=legs(
                "1-0", "0-1", take_profits={"1-0": 900, "0-1": 400}
            ),
        ),
    )

    result = report.matches[0]
    assert result.strategy_mode == "equal_payout"
    assert [leg.entry_time for leg in result.legs] == [
        KICKOFF - timedelta(minutes=60),
        KICKOFF - timedelta(minutes=60),
    ]
    assert [leg.entry_price for leg in result.legs] == pytest.approx([0.10, 0.30])
    assert [leg.stake for leg in result.legs] == pytest.approx([10.5, 31.5])
    assert [leg.shares for leg in result.legs] == pytest.approx([105, 105])
    assert result.equal_payout_amount == pytest.approx(105)
    assert result.pnl == pytest.approx(63)


def test_unselected_markets_are_ignored_but_missing_selected_market_excludes_match():
    available = match(
        market("1-0", (point(-60, 0.10),), settlement=1.0),
        market("0-1", (), settlement=None),
    )

    included = run_backtest(
        [available],
        config(selected_legs=legs("1-0"), total_match_stake=10),
    )
    excluded = run_backtest([available], config())

    assert included.summary.valid_matches == 1
    assert [leg.market_key for leg in included.matches[0].legs] == ["1-0"]
    assert excluded.summary.valid_matches == 1
    assert excluded.summary.excluded_matches == 0
    assert [leg.market_key for leg in excluded.matches[0].legs] == ["1-0"]


def test_missing_selected_market_buys_the_other_available_score_only():
    selected = match(
        market("1-0", (point(-60, 0.10),), settlement=1.0),
    )

    report = run_backtest([selected], config())

    assert report.summary.valid_matches == 1
    assert report.summary.excluded_matches == 0
    assert [leg.market_key for leg in report.matches[0].legs] == ["1-0"]
    assert report.matches[0].invested == pytest.approx(10)


def test_market_with_more_than_twenty_percent_missing_history_is_not_bought():
    selected = match(
        market(
            "1-0",
            (point(-60, 0.10),),
            settlement=1.0,
            history_expected_minutes=10,
            history_missing_minutes=3,
        ),
        market(
            "0-1",
            (point(-60, 0.20),),
            settlement=0.0,
            history_expected_minutes=10,
            history_missing_minutes=0,
        ),
    )

    report = run_backtest([selected], config())

    assert report.summary.valid_matches == 1
    assert report.summary.excluded_matches == 0
    result = report.matches[0]
    assert [leg.market_key for leg in result.legs] == ["0-1"]
    assert result.invested == pytest.approx(10)
    by_market = {item.market_key: item for item in report.market_summaries}
    assert by_market["1-0"].matches == 0
    assert by_market["0-1"].matches == 1


def test_market_with_exactly_twenty_percent_missing_history_is_included():
    selected = match(
        market(
            "1-0",
            (point(-60, 0.10),),
            settlement=1.0,
            history_expected_minutes=10,
            history_missing_minutes=2,
        ),
    )

    report = run_backtest(
        [selected],
        config(selected_legs=legs("1-0"), total_match_stake=10),
    )

    assert report.summary.valid_matches == 1
    assert [leg.market_key for leg in report.matches[0].legs] == ["1-0"]


def test_match_is_excluded_when_all_selected_markets_exceed_missing_threshold():
    selected = match(
        market(
            "1-0",
            (point(-60, 0.10),),
            settlement=1.0,
            history_expected_minutes=10,
            history_missing_minutes=3,
        ),
        market(
            "0-1",
            (point(-60, 0.20),),
            settlement=0.0,
            history_expected_minutes=10,
            history_missing_minutes=4,
        ),
    )

    report = run_backtest([selected], config())

    assert report.summary.valid_matches == 0
    assert report.summary.excluded_matches == 1
    assert "历史分钟缺失超过 20%" in report.exclusions[0].reason
    assert "1-0" in report.exclusions[0].reason
    assert "0-1" in report.exclusions[0].reason


def test_match_is_excluded_when_none_of_the_selected_markets_exist():
    selected = match(
        market("2-2", (point(-60, 0.10),), settlement=1.0),
    )

    report = run_backtest([selected], config())

    assert report.summary.valid_matches == 0
    assert report.exclusions[0].reason == "官方未提供已选盘口：1-0, 0-1"


def test_equal_payout_keeps_full_match_budget_when_only_one_score_is_available():
    selected = match(
        market("1-0", (point(-60, 0.10),), settlement=1.0),
    )

    report = run_backtest(
        [selected], config(strategy_mode="equal_payout", total_match_stake=20)
    )

    result = report.matches[0]
    assert [leg.market_key for leg in result.legs] == ["1-0"]
    assert result.invested == pytest.approx(20)
    assert result.legs[0].stake == pytest.approx(20)
    assert result.equal_payout_amount == pytest.approx(200)


def test_other_score_is_a_regular_selectable_settlement_leg():
    selected = match(
        market("other", (point(-60, 0.25),), settlement=1.0),
    )

    report = run_backtest(
        [selected],
        config(selected_legs=legs("other"), total_match_stake=10),
    )

    assert report.matches[0].legs[0].market_key == "other"
    assert report.matches[0].pnl == pytest.approx(30)


def test_competition_and_market_summaries_are_generic():
    selected = match(
        market(
            "1-0",
            (point(-60, 0.10), point(-30, 0.30)),
            trades=(trade(-30, 0.30),),
        ),
        market("0-1", (point(-60, 0.20),), settlement=0.0),
    )

    report = run_backtest([selected], config())

    competition = report.competition_summaries[0]
    assert competition.take_profit_hits == 1
    assert competition.take_profit_legs == 2
    assert competition.take_profit_rate == pytest.approx(0.5)
    by_score = {item.market_key: item for item in report.market_summaries}
    assert by_score["1-0"].take_profit_hits == 1
    assert by_score["0-1"].take_profit_hits == 0
    assert by_score["1-0"].matches == 1


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"total_match_stake": 0}, "本场总投入"),
        ({"selected_legs": ()}, "至少选择一个盘口"),
        ({"selected_legs": legs("4-4")}, "不支持的比分"),
        ({"selected_legs": legs("1-0", "1-0")}, "不能重复"),
        (
            {
                "selected_legs": legs("1-0", outcomes={"1-0": "Maybe"}),
            },
            "方向必须是 Yes 或 No",
        ),
        ({"strategy_mode": "unknown"}, "资金策略"),
        (
            {"selected_legs": legs("1-0", take_profits={"1-0": 99})},
            "1-0 止盈",
        ),
        ({"start_date": None}, "自定义日期"),
        ({"start_date": date(2026, 8, 1)}, "开始日期"),
    ],
)
def test_backtest_config_rejects_invalid_inputs(overrides, message):
    with pytest.raises(ValueError, match=message):
        config(**overrides)


def test_target_above_one_is_held_to_official_settlement():
    selected = match(
        market("1-0", (point(-60, 0.40), point(-10, 0.99)), settlement=1.0),
        market("0-1", (point(-60, 0.30), point(-10, 0.90)), settlement=0.0),
    )

    report = run_backtest(
        [selected],
        config(
            selected_legs=legs(
                "1-0", "0-1", take_profits={"1-0": 300, "0-1": 400}
            )
        ),
    )

    assert [leg.target_price for leg in report.matches[0].legs] == pytest.approx(
        [1.20, 1.20]
    )
    assert [leg.exit_type for leg in report.matches[0].legs] == [
        "settlement",
        "settlement",
    ]


def test_one_hundred_percent_target_waits_for_verified_buy():
    selected = match(
        market(
            "1-0",
            (point(-60, 0.10),),
            settlement=0.0,
            trades=(trade(-30, 0.10),),
        ),
        market(
            "0-1",
            (point(-60, 0.20),),
            settlement=0.0,
        ),
    )

    report = run_backtest(
        [selected],
        config(
            selected_legs=legs(
                "1-0", "0-1", take_profits={"1-0": 100, "0-1": 100}
            )
        ),
    )

    result = report.matches[0]
    assert [leg.exit_type for leg in result.legs] == ["take_profit", "settlement"]
    assert result.legs[0].exit_time == KICKOFF - timedelta(minutes=30)
    assert result.pnl == pytest.approx(-10)


def test_one_hundred_percent_target_requires_complete_trade_history():
    selected = match(
        market(
            "1-0",
            (point(-60, 0.10),),
            settlement=0.0,
            trades_complete=False,
        )
    )

    report = run_backtest(
        [selected],
        config(
            selected_legs=legs("1-0", take_profits={"1-0": 100}),
            total_match_stake=10,
        ),
    )

    assert report.summary.valid_matches == 0
    assert "成交历史尚未完整" in report.exclusions[0].reason


def test_entry_price_must_be_strictly_before_kickoff():
    selected = match(market("1-0", (point(0, 0.10),), settlement=1.0))

    report = run_backtest(
        [selected],
        config(selected_legs=legs("1-0"), total_match_stake=10),
    )

    assert report.summary.valid_matches == 0
    assert report.summary.excluded_matches == 1


def test_open_matches_are_completely_ignored():
    selected = replace(
        match(market("1-0", (point(-60, 0.10),), settlement=None)),
        ended=False,
    )

    report = run_backtest(
        [selected],
        config(selected_legs=legs("1-0"), total_match_stake=10),
    )

    assert report.summary.valid_matches == 0
    assert report.summary.excluded_matches == 0
    assert report.matches == ()
    assert report.exclusions == ()
