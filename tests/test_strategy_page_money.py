from dataclasses import replace
from datetime import UTC, datetime

from polymarket_dashboard import strategy_page
from polymarket_dashboard.backtest import (
    BacktestReport,
    BacktestSummary,
    CompetitionSummary,
    ExcludedMatch,
    LegResult,
    MarketSummary,
    MatchResult,
)

TINY_PNL = 0.000000000000003552713678800501
KICKOFF = datetime(2026, 7, 1, 1, tzinfo=UTC)


def tiny_pnl_report() -> BacktestReport:
    leg = LegResult(
        market_key="1-1",
        market_label="1-1",
        outcome_label="Yes",
        stake=10.004,
        entry_time=KICKOFF,
        entry_price=0.1,
        shares=100.04,
        target_price=0.30000000000000004,
        exit_type="settlement",
        exit_time=KICKOFF,
        exit_price=0.1,
        proceeds=10.004000000000003,
        pnl=TINY_PNL,
        requested_target_price=0.2995,
    )
    match = MatchResult(
        match_id="match-1",
        competition_id="11433",
        competition_title="世界杯（FIFA World Cup）",
        title="Côte d'Ivoire vs. Norway",
        kickoff=KICKOFF,
        final_score="1-2",
        strategy_mode="equal_stake",
        equal_payout_amount=None,
        legs=(leg,),
        invested=10.004,
        pnl=TINY_PNL,
        roi=TINY_PNL / 10.004,
    )
    return BacktestReport(
        summary=BacktestSummary(
            valid_matches=1,
            excluded_matches=0,
            total_invested=10.004,
            total_pnl=TINY_PNL,
            average_pnl=TINY_PNL,
            average_roi=TINY_PNL / 10.004,
            winning_matches=0,
            win_rate=0.0,
        ),
        competition_summaries=(
            CompetitionSummary(
                competition_id="11433",
                competition_title="世界杯（FIFA World Cup）",
                matches=1,
                take_profit_hits=0,
                take_profit_legs=1,
                take_profit_rate=0.0,
                total_pnl=TINY_PNL,
                average_pnl=TINY_PNL,
                average_roi=TINY_PNL / 10.004,
            ),
        ),
        market_summaries=(
            MarketSummary(
                competition_id="11433",
                competition_title="世界杯（FIFA World Cup）",
                market_key="1-1",
                market_label="1-1",
                outcome_label="Yes",
                matches=1,
                take_profit_hits=0,
                take_profit_rate=0.0,
                total_pnl=TINY_PNL,
                average_pnl=TINY_PNL,
            ),
        ),
        matches=(match,),
        exclusions=(),
    )


def test_money_for_display_uses_cent_rounding_without_negative_zero():
    assert strategy_page._money_for_display(TINY_PNL) == 0.0
    assert strategy_page._money_for_display(-TINY_PNL) == 0.0
    assert strategy_page._money_for_display(0.0049) == 0.0
    assert strategy_page._money_for_display(0.005) == 0.01
    assert strategy_page._money_for_display(-0.005) == -0.01


def test_user_facing_frames_and_curve_hide_floating_point_tail():
    report = tiny_pnl_report()

    competition = strategy_page._competition_frame(report)
    market = strategy_page._market_frame(report)
    detail = strategy_page._match_detail_frame(report)
    figure = strategy_page._cumulative_figure(report)

    assert competition.iloc[0, 5] == 0.0
    assert competition.iloc[0, 6] == 0.0
    assert market.iloc[0]["分腿总盈亏"] == 0.0
    assert market.iloc[0]["分腿平均盈亏"] == 0.0
    assert detail.iloc[0]["实际投入"] == 10.0
    assert detail.iloc[0]["分腿盈亏"] == 0.0
    assert detail.iloc[0]["整场投入"] == 10.0
    assert detail.iloc[0]["整场盈亏"] == 0.0
    assert detail.iloc[0]["购买单价"] == 0.1
    assert detail.iloc[0]["理论止盈单价"] == 0.2995
    assert detail.iloc[0]["实际挂单限价"] == 0.3
    assert tuple(figure.data[0].y) == (0.0,)


def test_user_facing_frames_identify_the_selected_outcome():
    report = tiny_pnl_report()
    leg = replace(report.matches[0].legs[0], outcome_label="No")
    result = replace(report.matches[0], legs=(leg,))
    market_summary = replace(report.market_summaries[0], outcome_label="No")
    report = replace(report, matches=(result,), market_summaries=(market_summary,))

    market = strategy_page._market_frame(report)
    detail = strategy_page._match_detail_frame(report)
    summary = strategy_page._match_summary_frame(report)
    legs = strategy_page._match_leg_frame(result)

    assert market.iloc[0]["方向"] == "No"
    assert detail.iloc[0]["方向"] == "No"
    assert summary.iloc[0]["已买入盘口"] == "1-1 · No"
    assert legs.iloc[0]["方向"] == "No"


def test_match_summary_frame_keeps_one_row_per_match_with_all_bought_scores():
    report = tiny_pnl_report()
    first_leg = report.matches[0].legs[0]
    second_leg = replace(
        first_leg, market_key="0-0", market_label="0-0", stake=5.0, pnl=-1.0
    )
    result = replace(
        report.matches[0],
        legs=(first_leg, second_leg),
        invested=15.004,
        pnl=-1.0,
        roi=-1.0 / 15.004,
    )
    report = replace(report, matches=(result,))

    frame = strategy_page._match_summary_frame(report)

    assert len(frame) == 1
    assert frame.iloc[0]["比赛"] == "Côte d'Ivoire vs. Norway"
    assert frame.iloc[0]["已买入盘口"] == "1-1 · Yes、0-0 · Yes"
    assert frame.iloc[0]["整场投入"] == 15.0
    assert frame.iloc[0]["整场盈亏"] == -1.0
    assert tuple(frame.columns) == (
        "开赛时间",
        "赛事",
        "比赛",
        "最终比分",
        "资金策略",
        "已买入盘口",
        "整场投入",
        "整场盈亏",
        "整场 ROI",
    )


def test_match_leg_frame_preserves_per_score_purchase_exit_and_pnl_fields():
    result = tiny_pnl_report().matches[0]

    frame = strategy_page._match_leg_frame(result)

    assert len(frame) == 1
    assert frame.iloc[0]["盘口"] == "1-1"
    assert frame.iloc[0]["实际投入"] == 10.0
    assert frame.iloc[0]["购买单价"] == 0.1
    assert frame.iloc[0]["理论止盈单价"] == 0.2995
    assert frame.iloc[0]["实际挂单限价"] == 0.3
    assert frame.iloc[0]["实际退出单价"] == 0.1
    assert frame.iloc[0]["分腿盈亏"] == 0.0
    assert tuple(frame.columns) == (
        "盘口",
        "方向",
        "实际投入",
        "购买时间",
        "购买单价",
        "理论止盈单价",
        "实际挂单限价",
        "退出方式",
        "退出时间",
        "实际退出单价",
        "分腿盈亏",
        "等预期结算金额",
    )


def test_paginated_legs_returns_four_score_charts_per_overview_page():
    template = tiny_pnl_report().matches[0].legs[0]
    legs = tuple(
        replace(template, market_key=f"{index}-0", market_label=f"{index}-0")
        for index in range(5)
    )

    visible, current_page, page_count = strategy_page._paginated_legs(legs, 0)

    assert [leg.market_key for leg in visible] == ["0-0", "1-0", "2-0", "3-0"]
    assert current_page == 0
    assert page_count == 2


def test_paginated_legs_clamps_stale_page_to_last_available_page():
    template = tiny_pnl_report().matches[0].legs[0]
    legs = tuple(
        replace(template, market_key=f"{index}-0", market_label=f"{index}-0")
        for index in range(5)
    )

    visible, current_page, page_count = strategy_page._paginated_legs(legs, 99)

    assert [leg.market_key for leg in visible] == ["4-0"]
    assert current_page == 1
    assert page_count == 2


def test_exclusions_separate_official_market_limits_from_data_failures():
    official = ExcludedMatch(
        match_id="official",
        competition_id="10188",
        competition_title="英超",
        title="Home vs. Away",
        kickoff=KICKOFF,
        reason="官方未提供独立比分盘口：0-1（不能用“其他比分”替代）",
    )
    late = ExcludedMatch(
        match_id="late",
        competition_id="10188",
        competition_title="英超",
        title="Late vs. Market",
        kickoff=KICKOFF,
        reason="0-1 官方盘口开盘晚于开赛，无法按赛前策略买入",
    )
    failure = ExcludedMatch(
        match_id="failure",
        competition_id="10188",
        competition_title="英超",
        title="Retry vs. Later",
        kickoff=KICKOFF,
        reason="成交历史尚未完整：0-1",
    )

    unavailable, data_failures = strategy_page._partition_exclusions(
        (official, failure, late)
    )

    assert unavailable == (official, late)
    assert data_failures == (failure,)
