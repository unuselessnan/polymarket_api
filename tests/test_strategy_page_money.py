from datetime import UTC, datetime

from polymarket_dashboard import strategy_page
from polymarket_dashboard.backtest import (
    BacktestReport,
    BacktestSummary,
    CompetitionSummary,
    LegResult,
    MatchResult,
    ScoreSummary,
)

TINY_PNL = 0.000000000000003552713678800501
KICKOFF = datetime(2026, 7, 1, 1, tzinfo=UTC)


def tiny_pnl_report() -> BacktestReport:
    leg = LegResult(
        score="1-1",
        stake=10.004,
        entry_time=KICKOFF,
        entry_price=0.1,
        shares=100.04,
        target_price=0.3,
        exit_type="settlement",
        exit_time=KICKOFF,
        exit_price=0.1,
        proceeds=10.004000000000003,
        pnl=TINY_PNL,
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
        score_summaries=(
            ScoreSummary(
                competition_id="11433",
                competition_title="世界杯（FIFA World Cup）",
                score="1-1",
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
    score = strategy_page._score_frame(report)
    match = strategy_page._match_frame(report)
    leg = strategy_page._leg_frame(report)
    figure = strategy_page._cumulative_figure(report)

    assert competition.iloc[0, 5] == 0.0
    assert competition.iloc[0, 6] == 0.0
    assert score.iloc[0, 5] == 0.0
    assert score.iloc[0, 6] == 0.0
    assert match.iloc[0, 6] == 10.0
    assert match.iloc[0, 7] == 0.0
    assert leg.iloc[0, 4] == 10.0
    assert leg.iloc[0, 11] == 0.0
    assert tuple(figure.data[0].y) == (0.0,)
