from datetime import UTC, datetime, timedelta

from polymarket_dashboard.backtest import LegResult, MarketBacktestData
from polymarket_dashboard.chart import SHANGHAI
from polymarket_dashboard.models import PricePoint, TradePoint
from polymarket_dashboard.strategy_detail_chart import (
    build_market_chart,
    build_market_overview_chart,
    minute_execution_ranges,
)

KICKOFF = datetime(2026, 7, 1, 12, tzinfo=UTC)
ENTRY = KICKOFF - timedelta(hours=1)
FINISHED = KICKOFF + timedelta(hours=2)
CLOSED_TIME = FINISHED + timedelta(hours=1)


def test_combined_overview_groups_each_leg_reference_and_minute_range():
    markets = (
        MarketBacktestData(
            market_id="totals-2.5",
            market_key="2.5",
            market_label="O/U 2.5",
            outcome_label="Over",
            token_id="over-2.5",
            settlement_value=1.0,
            prices=(PricePoint(ENTRY, 0.40), PricePoint(KICKOFF, 0.55)),
            trades=(
                TradePoint(KICKOFF, 0.51, "BUY", 4.0, "a"),
                TradePoint(KICKOFF + timedelta(seconds=20), 0.58, "BUY", 6.0, "b"),
            ),
        ),
        MarketBacktestData(
            market_id="totals-3.5",
            market_key="3.5",
            market_label="O/U 3.5",
            outcome_label="Under",
            token_id="under-3.5",
            settlement_value=0.0,
            prices=(PricePoint(ENTRY, 0.70), PricePoint(KICKOFF, 0.60)),
            trades=(TradePoint(KICKOFF, 0.62, "BUY", 5.0, "c"),),
        ),
    )
    legs = tuple(
        LegResult(
            market_key=market.market_key,
            market_label=market.market_label,
            outcome_label=market.outcome_label,
            stake=10.0,
            entry_time=ENTRY,
            entry_price=market.prices[0].probability,
            shares=25.0,
            target_price=0.8,
            exit_type="settlement",
            exit_time=FINISHED,
            exit_price=market.settlement_value or 0.0,
            proceeds=0.0,
            pnl=-10.0,
        )
        for market in markets
    )

    figure = build_market_overview_chart(
        markets,
        legs,
        kickoff=KICKOFF,
        finished=FINISHED,
    )

    groups = {trace.legendgroup for trace in figure.data}
    assert groups == {"O/U 2.5 · Over", "O/U 3.5 · Under"}
    assert {trace.name for trace in figure.data if "CLOB" in trace.name} == {
        "O/U 2.5 · Over CLOB 参考价",
        "O/U 3.5 · Under CLOB 参考价",
    }
    high = next(
        trace
        for trace in figure.data
        if trace.name == "O/U 2.5 · Over BUY 分钟成交区间"
    )
    assert tuple(high.y) == (0.58,)
    assert high.fill == "tonexty"
    assert high.legendgroup == "O/U 2.5 · Over"
    assert high.customdata[0] == [0.51, 0.58, 2, 10.0]


def test_score_chart_keeps_post_final_prices_through_market_close():
    market = MarketBacktestData(
        market_id="market-1-1",
        market_key="1-1",

        market_label="1-1",

        outcome_label="Yes",
        token_id="token-1-1",
        settlement_value=1.0,
        prices=(
            PricePoint(ENTRY, 0.10),
            PricePoint(FINISHED, 0.50),
            PricePoint(FINISHED + timedelta(minutes=2), 0.995),
            PricePoint(CLOSED_TIME, 0.9995),
            PricePoint(CLOSED_TIME + timedelta(minutes=1), 1.0),
        ),
        closed_time=CLOSED_TIME,
        trades=(
            TradePoint(
                FINISHED + timedelta(minutes=2),
                0.90,
                "BUY",
                10.0,
                "post-final",
            ),
        ),
    )
    leg = LegResult(
        market_key="1-1",

        market_label="1-1",

        outcome_label="Yes",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.10,
        shares=100.0,
        target_price=0.80,
        exit_type="settlement",
        exit_time=FINISHED,
        exit_price=1.0,
        proceeds=100.0,
        pnl=90.0,
    )

    view = build_market_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    traces = {trace.name: trace for trace in view.figure.data}
    assert tuple(traces["1-1 Yes CLOB 参考价"].y) == (
        0.10,
        None,
        0.995,
        None,
        0.9995,
    )
    assert "BUY taker 每分钟可卖区间" not in traces
    assert view.status_code == "not_hit"
    assert view.figure.layout.xaxis.range[1] == CLOSED_TIME.astimezone(SHANGHAI)
    annotations = {item.text for item in view.figure.layout.annotations}
    assert {"开赛", "终场", "盘口关闭"} <= annotations


def test_score_chart_filters_to_backtest_window_and_marks_verified_buy_hit():
    market = MarketBacktestData(
        market_id="market-1-0",
        market_key="1-0",
        market_label="1-0",
        outcome_label="Yes",
        token_id="token-1-0",
        settlement_value=1.0,
        prices=(
            PricePoint(ENTRY - timedelta(minutes=1), 0.05),
            PricePoint(ENTRY, 0.10),
            PricePoint(KICKOFF + timedelta(minutes=30), 0.35),
            PricePoint(FINISHED + timedelta(minutes=1), 0.90),
        ),
        trades=(
            TradePoint(ENTRY - timedelta(minutes=1), 0.40, "BUY", 10.0, "before"),
            TradePoint(KICKOFF + timedelta(minutes=40), 0.32, "BUY", 25.0, "hit"),
            TradePoint(FINISHED + timedelta(minutes=1), 0.80, "BUY", 15.0, "after"),
        ),
    )
    leg = LegResult(
        market_key="1-0",
        market_label="1-0",
        outcome_label="Yes",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.10,
        shares=100.0,
        target_price=0.30,
        exit_type="take_profit",
        exit_time=KICKOFF + timedelta(minutes=40),
        exit_price=0.30,
        proceeds=30.0,
        pnl=20.0,
        requested_target_price=0.2995,
    )

    view = build_market_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    traces = {trace.name: trace for trace in view.figure.data}
    assert tuple(traces["1-0 Yes CLOB 参考价"].y) == (0.10, None, 0.35)
    assert tuple(traces["BUY taker 分钟最低价"].y) == (0.32,)
    assert tuple(traces["BUY taker 每分钟可卖区间"].y) == (0.32,)
    assert tuple(traces["首个达标 BUY taker"].y) == (0.32,)
    assert tuple(traces["回测退出"].y) == (0.30,)
    target_line = traces["maker SELL 止盈限价"]
    assert target_line.x[0] == ENTRY.astimezone(SHANGHAI)
    assert target_line.x[-1] == FINISHED.astimezone(SHANGHAI)
    assert len(target_line.x) > 2
    assert set(target_line.y) == {0.30}
    assert "理论 $0.2995" in target_line.hovertemplate
    assert view.status_code == "limit_filled"
    assert view.status_label == "BUY taker 已触发 maker SELL 限价"
    assert view.figure.layout.height == 620
    assert view.figure.layout.yaxis.tickprefix == "$"
    assert view.figure.layout.hovermode == "x unified"
    assert view.figure.layout.xaxis.showspikes
    assert any(annotation.text == "开赛" for annotation in view.figure.layout.annotations)
    assert any(
        "理论 $0.2995" in annotation.text
        for annotation in view.figure.layout.annotations
    )


def test_minute_execution_ranges_compute_low_high_counts_size_and_gaps():
    trades = (
        TradePoint(KICKOFF + timedelta(seconds=4), 0.11, "BUY", 5.0, "a"),
        TradePoint(KICKOFF + timedelta(seconds=45), 0.105, "BUY", 7.0, "b"),
        TradePoint(KICKOFF + timedelta(minutes=1), 0.12, "BUY", 3.0, "c"),
        TradePoint(KICKOFF + timedelta(minutes=2), 0.50, "SELL", 99.0, "sell"),
        TradePoint(KICKOFF + timedelta(minutes=3), 0.09, "BUY", 2.0, "d"),
        TradePoint(KICKOFF + timedelta(minutes=4), 0.4995, "BUY", 4.0, "neutral"),
    )

    ranges = minute_execution_ranges(trades, start=ENTRY, end=FINISHED)

    assert [item.timestamp_utc for item in ranges] == [
        KICKOFF,
        KICKOFF + timedelta(minutes=1),
        KICKOFF + timedelta(minutes=3),
    ]
    assert [(item.low_price, item.high_price) for item in ranges] == [
        (0.105, 0.11),
        (0.12, 0.12),
        (0.09, 0.09),
    ]
    assert [item.trade_count for item in ranges] == [2, 1, 1]
    assert [item.total_size for item in ranges] == [12.0, 3.0, 2.0]


def test_market_chart_uses_exact_limit_comparison_for_first_qualifying_buy():
    actual_hit = KICKOFF + timedelta(minutes=2)
    market = MarketBacktestData(
        market_id="market-1-0",
        market_key="1-0",
        market_label="1-0",
        outcome_label="Yes",
        token_id="token-1-0",
        settlement_value=0.0,
        prices=(PricePoint(ENTRY, 0.10),),
        min_tick_size=0.001,
        trades=(
            TradePoint(KICKOFF, 0.2999999999995, "BUY", 5.0, "below"),
            TradePoint(actual_hit, 0.30, "BUY", 3.0, "hit"),
        ),
    )
    leg = LegResult(
        market_key="1-0",
        market_label="1-0",
        outcome_label="Yes",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.10,
        shares=100.0,
        target_price=0.30,
        exit_type="take_profit",
        exit_time=actual_hit,
        exit_price=0.30,
        proceeds=30.0,
        pnl=20.0,
    )

    view = build_market_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    marker = next(trace for trace in view.figure.data if trace.name == "首个达标 BUY taker")
    assert tuple(marker.x) == (actual_hit.astimezone(SHANGHAI),)


def test_market_chart_splits_execution_band_at_missing_minutes():
    market = MarketBacktestData(
        market_id="market-1-1",
        market_key="1-1",
        market_label="1-1",
        outcome_label="Yes",
        token_id="token-1-1",
        settlement_value=0.0,
        prices=(PricePoint(ENTRY, 0.10),),
        trades=(
            TradePoint(KICKOFF, 0.11, "BUY", 5.0, "a"),
            TradePoint(KICKOFF + timedelta(minutes=1), 0.12, "BUY", 3.0, "b"),
            TradePoint(KICKOFF + timedelta(minutes=3), 0.09, "BUY", 2.0, "c"),
        ),
    )
    leg = LegResult(
        market_key="1-1",
        market_label="1-1",
        outcome_label="Yes",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.10,
        shares=100.0,
        target_price=0.30,
        exit_type="settlement",
        exit_time=FINISHED,
        exit_price=0.0,
        proceeds=0.0,
        pnl=-10.0,
    )

    view = build_market_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    bands = [
        trace
        for trace in view.figure.data
        if trace.legendgroup == "buy-taker-minute-range"
    ]
    assert len(bands) == 4
    assert tuple(bands[0].x) == (
        KICKOFF.astimezone(SHANGHAI),
        (KICKOFF + timedelta(minutes=1)).astimezone(SHANGHAI),
    )
    assert tuple(bands[2].x) == (
        (KICKOFF + timedelta(minutes=3)).astimezone(SHANGHAI),
    )
    assert bands[1].fill == "tonexty"
    assert bands[3].fill == "tonexty"
    assert [trace.showlegend for trace in bands] == [False, True, False, False]


def test_score_chart_marks_minutes_and_breaks_at_neutral_or_missing_minutes():
    market = MarketBacktestData(
        market_id="market-1-1",
        market_key="1-1",

        market_label="1-1",

        outcome_label="Yes",
        token_id="token-1-1",
        settlement_value=0.0,
        prices=(
            PricePoint(ENTRY, 0.20),
            PricePoint(ENTRY + timedelta(minutes=1), 0.4995),
            PricePoint(ENTRY + timedelta(minutes=2), 0.30),
            PricePoint(ENTRY + timedelta(minutes=4), 0.40),
        ),
        history_source="Polymarket CLOB /batch-prices-history",
    )
    leg = LegResult(
        market_key="1-1",

        market_label="1-1",

        outcome_label="Yes",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.20,
        shares=50.0,
        target_price=0.60,
        exit_type="settlement",
        exit_time=FINISHED,
        exit_price=0.0,
        proceeds=0.0,
        pnl=-10.0,
    )

    view = build_market_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    price_trace = next(
        trace for trace in view.figure.data if trace.name == "1-1 Yes CLOB 参考价"
    )
    assert price_trace.mode == "lines+markers"
    assert tuple(price_trace.y) == (0.20, None, 0.30, None, 0.40)
    assert all(value not in (0.4995, 0.5, 0.5005) for value in price_trace.y)
    assert "token-1-1" in price_trace.hovertemplate
    assert "Polymarket CLOB /batch-prices-history" in price_trace.hovertemplate


def test_score_chart_aggregates_buy_ranges_and_rejects_neutral_trades():
    market = MarketBacktestData(
        market_id="market-1-1",
        market_key="1-1",
        market_label="1-1",
        outcome_label="Yes",
        token_id="token-1-1",
        settlement_value=0.0,
        prices=(PricePoint(ENTRY, 0.20),),
        trades=(
            TradePoint(KICKOFF, 0.4995, "BUY", 1.0, "neutral-a"),
            TradePoint(KICKOFF, 0.5, "BUY", 1.0, "neutral-b"),
            TradePoint(KICKOFF, 0.5005, "BUY", 1.0, "neutral-c"),
            TradePoint(KICKOFF, 0.60, "BUY", 1.0, "valid"),
        ),
    )
    leg = LegResult(
        market_key="1-1",
        market_label="1-1",
        outcome_label="Yes",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.20,
        shares=50.0,
        target_price=0.60,
        exit_type="take_profit",
        exit_time=KICKOFF,
        exit_price=0.60,
        proceeds=30.0,
        pnl=20.0,
    )

    view = build_market_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    ranges = next(
        trace
        for trace in view.figure.data
        if trace.name == "BUY taker 每分钟可卖区间"
    )
    assert tuple(ranges.y) == (0.60,)


def test_score_chart_distinguishes_curve_crossing_without_verified_buy():
    market = MarketBacktestData(
        market_id="market-0-1",
        market_key="0-1",
        market_label="0-1",
        outcome_label="Yes",
        token_id="token-0-1",
        settlement_value=0.0,
        prices=(
            PricePoint(ENTRY, 0.10),
            PricePoint(KICKOFF + timedelta(minutes=20), 0.35),
        ),
        trades=(),
    )
    leg = LegResult(
        market_key="0-1",

        market_label="0-1",

        outcome_label="Yes",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.10,
        shares=100.0,
        target_price=0.30,
        exit_type="settlement",
        exit_time=FINISHED,
        exit_price=0.0,
        proceeds=0.0,
        pnl=-10.0,
    )

    view = build_market_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    assert view.status_code == "curve_only"
    assert view.status_label == "CLOB 参考价曾越线，但无达标 BUY taker"
    assert "首个达标 BUY taker" not in {trace.name for trace in view.figure.data}


def test_score_chart_labels_price_that_never_crosses_target_as_not_hit():
    market = MarketBacktestData(
        market_id="market-2-1",
        market_key="2-1",

        market_label="2-1",

        outcome_label="Yes",
        token_id="token-2-1",
        settlement_value=0.0,
        prices=(
            PricePoint(ENTRY, 0.10),
            PricePoint(KICKOFF + timedelta(minutes=20), 0.29),
        ),
        trades=(
            TradePoint(KICKOFF + timedelta(minutes=30), 0.28, "BUY", 10.0, "low"),
        ),
    )
    leg = LegResult(
        market_key="2-1",
        market_label="2-1",
        outcome_label="Yes",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.10,
        shares=100.0,
        target_price=0.30,
        exit_type="settlement",
        exit_time=FINISHED,
        exit_price=0.0,
        proceeds=0.0,
        pnl=-10.0,
    )

    view = build_market_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    assert view.status_code == "not_hit"
    assert "首个达标 BUY taker" not in {trace.name for trace in view.figure.data}


def test_score_chart_one_hundred_percent_without_buy_is_not_immediate():
    market = MarketBacktestData(
        market_id="market-1-1",
        market_key="1-1",
        market_label="1-1",
        outcome_label="Yes",
        token_id="token-1-1",
        settlement_value=0.0,
        prices=(PricePoint(ENTRY, 0.20),),
    )
    leg = LegResult(
        market_key="1-1",

        market_label="1-1",

        outcome_label="Yes",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.20,
        shares=50.0,
        target_price=0.20,
        exit_type="settlement",
        exit_time=FINISHED,
        exit_price=0.0,
        proceeds=0.0,
        pnl=-10.0,
    )

    view = build_market_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    assert view.status_code == "curve_only"
    assert view.status_label == "CLOB 参考价曾越线，但无达标 BUY taker"
    assert "首个达标 BUY taker" not in {trace.name for trace in view.figure.data}


def test_score_chart_keeps_unreachable_target_visible_above_one_dollar():
    market = MarketBacktestData(
        market_id="market-other",
        market_key="other",

        market_label="other",

        outcome_label="Yes",
        token_id="token-other",
        settlement_value=0.0,
        prices=(PricePoint(ENTRY, 0.40), PricePoint(KICKOFF, 0.60)),
    )
    leg = LegResult(
        market_key="other",

        market_label="other",

        outcome_label="Yes",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.40,
        shares=25.0,
        target_price=1.20,
        exit_type="settlement",
        exit_time=FINISHED,
        exit_price=0.0,
        proceeds=0.0,
        pnl=-10.0,
    )

    view = build_market_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    assert view.status_code == "unreachable"
    assert view.status_label == "目标高于 $1，无法成交"
    assert view.figure.layout.yaxis.range[1] > 1.20
    assert any(
        "超出盘口可成交上限" in annotation.text
        for annotation in view.figure.layout.annotations
    )


def test_market_chart_marks_one_dollar_unreachable_for_market_tick():
    market = MarketBacktestData(
        market_id="market-1-0",
        market_key="1-0",
        market_label="1-0",
        outcome_label="Yes",
        token_id="token-1-0",
        settlement_value=0.0,
        prices=(PricePoint(ENTRY, 0.40),),
        min_tick_size=0.001,
    )
    leg = LegResult(
        market_key="1-0",
        market_label="1-0",
        outcome_label="Yes",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.40,
        shares=25.0,
        target_price=1.0,
        exit_type="settlement",
        exit_time=FINISHED,
        exit_price=0.0,
        proceeds=0.0,
        pnl=-10.0,
    )

    view = build_market_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    assert view.status_code == "unreachable"
    assert view.status_label == "目标高于合法上限 $0.9990，无法挂单"


def test_compact_score_chart_reduces_chrome_for_paginated_overview():
    market = MarketBacktestData(
        market_id="market-0-0",
        market_key="0-0",

        market_label="0-0",

        outcome_label="Yes",
        token_id="token-0-0",
        settlement_value=1.0,
        prices=(PricePoint(ENTRY, 0.15),),
    )
    leg = LegResult(
        market_key="0-0",

        market_label="0-0",

        outcome_label="Yes",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.15,
        shares=10.0 / 0.15,
        target_price=0.45,
        exit_type="settlement",
        exit_time=FINISHED,
        exit_price=1.0,
        proceeds=10.0 / 0.15,
        pnl=10.0 / 0.15 - 10.0,
    )

    view = build_market_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=True,
    )

    assert view.figure.layout.height == 280
    assert view.figure.layout.title.text is None
    assert not view.figure.layout.showlegend
    assert view.figure.layout.dragmode == "pan"
    assert view.figure.layout.xaxis.title.text is None
    assert "title" not in view.figure.to_plotly_json()["layout"]
    target_line = next(
        trace for trace in view.figure.data if trace.name == "maker SELL 止盈限价"
    )
    assert set(target_line.y) == {0.45}
    assert target_line.showlegend is False


def test_score_chart_names_the_selected_no_outcome():
    market = MarketBacktestData(
        market_id="market-1-1",
        market_key="1-1",

        market_label="1-1",

        outcome_label="No",
        token_id="no-token-1-1",
        settlement_value=1.0,
        prices=(PricePoint(ENTRY, 0.80),),
    )
    leg = LegResult(
        market_key="1-1",

        market_label="1-1",

        outcome_label="No",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.80,
        shares=12.5,
        target_price=0.80,
        exit_type="settlement",
        exit_time=FINISHED,
        exit_price=1.0,
        proceeds=12.5,
        pnl=2.5,
    )

    view = build_market_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    assert view.figure.data[0].name == "1-1 No CLOB 参考价"
    assert view.figure.layout.title.text == "1-1 No 盘口单价走势"
