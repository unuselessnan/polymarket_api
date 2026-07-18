from datetime import UTC, datetime, timedelta

from polymarket_dashboard.backtest import LegResult, MarketBacktestData
from polymarket_dashboard.chart import SHANGHAI
from polymarket_dashboard.models import PricePoint, TradePoint
from polymarket_dashboard.strategy_detail_chart import build_score_chart

KICKOFF = datetime(2026, 7, 1, 12, tzinfo=UTC)
ENTRY = KICKOFF - timedelta(hours=1)
FINISHED = KICKOFF + timedelta(hours=2)
CLOSED_TIME = FINISHED + timedelta(hours=1)


def test_score_chart_draws_aggregated_executions_until_match_finish_with_trade_hover():
    market = MarketBacktestData(
        market_id="market-1-0",
        score="1-0",
        token_id="token-1-0",
        settlement_value=1.0,
        prices=(PricePoint(ENTRY, 0.10), PricePoint(CLOSED_TIME, 0.99)),
        closed_time=CLOSED_TIME,
        trades=(
            TradePoint(ENTRY, 0.11, "BUY", 5.0, "entry"),
            TradePoint(ENTRY + timedelta(seconds=45), 0.12, "SELL", 6.0, "last"),
            TradePoint(FINISHED + timedelta(minutes=1), 0.90, "SELL", 7.0, "post-final"),
        ),
    )
    leg = LegResult(
        score="1-0", stake=10.0, entry_time=ENTRY, entry_price=0.12,
        shares=100 / 1.2, target_price=0.36, exit_type="settlement",
        exit_time=FINISHED, exit_price=1.0, proceeds=100 / 1.2, pnl=100 / 1.2 - 10,
    )

    view = build_score_chart(
        market, leg, kickoff=KICKOFF, finished=FINISHED, compact=False
    )

    execution_trace = view.figure.data[0]
    assert execution_trace.mode == "lines+markers"
    assert tuple(execution_trace.y) == (0.12,)
    assert view.figure.layout.xaxis.range[1] == FINISHED.astimezone(SHANGHAI)
    assert "Data API" in execution_trace.hovertemplate
    assert "transaction hash" in execution_trace.hovertemplate


def test_score_chart_keeps_post_final_prices_through_market_close():
    market = MarketBacktestData(
        market_id="market-1-1",
        score="1-1",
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
            TradePoint(ENTRY, 0.10, "BUY", 10.0, "entry"),
            TradePoint(
                FINISHED + timedelta(minutes=2),
                0.90,
                "SELL",
                10.0,
                "post-final",
            ),
        ),
    )
    leg = LegResult(
        score="1-1",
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

    view = build_score_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    traces = {trace.name: trace for trace in view.figure.data}
    assert tuple(traces["1-1 价格"].y) == (0.10,)
    assert "真实 SELL" not in traces
    assert view.status_code == "not_hit"
    assert view.figure.layout.xaxis.range[1] == FINISHED.astimezone(SHANGHAI)
    annotations = {item.text for item in view.figure.layout.annotations}
    assert {"开赛", "终场"} <= annotations
    assert "盘口关闭" not in annotations


def test_score_chart_filters_to_backtest_window_and_marks_verified_sell_hit():
    market = MarketBacktestData(
        market_id="market-1-0",
        score="1-0",
        token_id="token-1-0",
        settlement_value=1.0,
        prices=(
            PricePoint(ENTRY - timedelta(minutes=1), 0.05),
            PricePoint(ENTRY, 0.10),
            PricePoint(KICKOFF + timedelta(minutes=30), 0.35),
            PricePoint(FINISHED + timedelta(minutes=1), 0.90),
        ),
        trades=(
            TradePoint(ENTRY - timedelta(minutes=1), 0.40, "SELL", 10.0, "before"),
            TradePoint(KICKOFF + timedelta(minutes=40), 0.32, "SELL", 25.0, "hit"),
            TradePoint(FINISHED + timedelta(minutes=1), 0.80, "SELL", 15.0, "after"),
        ),
    )
    leg = LegResult(
        score="1-0",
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
    )

    view = build_score_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    traces = {trace.name: trace for trace in view.figure.data}
    assert tuple(traces["1-0 价格"].y) == (0.32,)
    assert tuple(traces["真实 SELL"].y) == (0.32,)
    assert tuple(traces["首个达标 SELL"].y) == (0.32,)
    assert tuple(traces["回测退出"].y) == (0.30,)
    assert view.status_code == "sell_hit"
    assert view.status_label == "真实 SELL 已触发"
    assert view.figure.layout.height == 620
    assert view.figure.layout.yaxis.tickprefix == "$"
    assert any(shape.type == "line" and shape.y0 == 0.30 for shape in view.figure.layout.shapes)
    assert any(annotation.text == "开赛" for annotation in view.figure.layout.annotations)


def test_score_chart_marks_minutes_and_breaks_at_neutral_or_missing_minutes():
    market = MarketBacktestData(
        market_id="market-1-1",
        score="1-1",
        token_id="token-1-1",
        settlement_value=0.0,
        prices=(
            PricePoint(ENTRY, 0.20),
            PricePoint(ENTRY + timedelta(minutes=1), 0.4995),
            PricePoint(ENTRY + timedelta(minutes=2), 0.30),
            PricePoint(ENTRY + timedelta(minutes=4), 0.40),
        ),
        trades=(
            TradePoint(ENTRY, 0.20, "BUY", 2.0, "entry"),
            TradePoint(ENTRY + timedelta(minutes=1), 0.4995, "SELL", 2.0, "neutral"),
            TradePoint(ENTRY + timedelta(minutes=2), 0.30, "BUY", 3.0, "minute-2"),
            TradePoint(ENTRY + timedelta(minutes=4), 0.40, "SELL", 4.0, "minute-4"),
        ),
        history_source="Polymarket CLOB /batch-prices-history",
    )
    leg = LegResult(
        score="1-1",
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

    view = build_score_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    price_trace = next(trace for trace in view.figure.data if trace.name == "1-1 价格")
    assert price_trace.mode == "lines+markers"
    assert tuple(price_trace.y) == (0.20, None, 0.30, None, 0.40)
    assert all(value not in (0.4995, 0.5, 0.5005) for value in price_trace.y)
    assert len(price_trace.customdata) == len(price_trace.y)
    assert price_trace.customdata[2][3] == "minute-2"
    assert all(
        row is None or row[4] == "token-1-1" for row in price_trace.customdata
    )
    assert "Data API" in price_trace.hovertemplate
    assert "transaction hash" in price_trace.hovertemplate


def test_score_chart_does_not_render_neutral_sell_markers():
    market = MarketBacktestData(
        market_id="market-1-1",
        score="1-1",
        token_id="token-1-1",
        settlement_value=0.0,
        prices=(PricePoint(ENTRY, 0.20),),
        trades=(
            TradePoint(KICKOFF, 0.4995, "SELL", 1.0, "neutral-a"),
            TradePoint(KICKOFF, 0.5, "SELL", 1.0, "neutral-b"),
            TradePoint(KICKOFF, 0.5005, "SELL", 1.0, "neutral-c"),
            TradePoint(KICKOFF, 0.60, "SELL", 1.0, "valid"),
        ),
    )
    leg = LegResult(
        score="1-1",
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

    view = build_score_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    trades = next(trace for trace in view.figure.data if trace.name == "真实 SELL")
    assert tuple(trades.y) == (0.60,)


def test_score_chart_distinguishes_curve_crossing_without_verified_sell():
    market = MarketBacktestData(
        market_id="market-0-1",
        score="0-1",
        token_id="token-0-1",
        settlement_value=0.0,
        prices=(
            PricePoint(ENTRY, 0.10),
            PricePoint(KICKOFF + timedelta(minutes=20), 0.35),
        ),
        trades=(
            TradePoint(ENTRY, 0.10, "BUY", 10.0, "entry"),
            TradePoint(KICKOFF + timedelta(minutes=20), 0.35, "BUY", 10.0, "cross"),
        ),
    )
    leg = LegResult(
        score="0-1",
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

    view = build_score_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    assert view.status_code == "curve_only"
    assert view.status_label == "价格曲线曾越线，但无真实 SELL 触发"
    assert "真实 SELL" not in {trace.name for trace in view.figure.data}


def test_score_chart_labels_price_that_never_crosses_target_as_not_hit():
    market = MarketBacktestData(
        market_id="market-2-1",
        score="2-1",
        token_id="token-2-1",
        settlement_value=0.0,
        prices=(
            PricePoint(ENTRY, 0.10),
            PricePoint(KICKOFF + timedelta(minutes=20), 0.29),
        ),
        trades=(
            TradePoint(KICKOFF + timedelta(minutes=30), 0.28, "SELL", 10.0, "low"),
        ),
    )
    leg = LegResult(
        score="2-1",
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

    view = build_score_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    assert view.status_code == "not_hit"
    assert "首个达标 SELL" not in {trace.name for trace in view.figure.data}


def test_score_chart_labels_one_hundred_percent_target_as_immediate():
    market = MarketBacktestData(
        market_id="market-1-1",
        score="1-1",
        token_id="token-1-1",
        settlement_value=0.0,
        prices=(PricePoint(ENTRY, 0.20),),
    )
    leg = LegResult(
        score="1-1",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.20,
        shares=50.0,
        target_price=0.20,
        exit_type="take_profit",
        exit_time=ENTRY,
        exit_price=0.20,
        proceeds=10.0,
        pnl=0.0,
    )

    view = build_score_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    assert view.status_code == "immediate"
    assert view.status_label == "买入即达到目标"
    assert "首个达标 SELL" not in {trace.name for trace in view.figure.data}


def test_score_chart_keeps_unreachable_target_visible_above_one_dollar():
    market = MarketBacktestData(
        market_id="market-other",
        score="other",
        token_id="token-other",
        settlement_value=0.0,
        prices=(PricePoint(ENTRY, 0.40), PricePoint(KICKOFF, 0.60)),
    )
    leg = LegResult(
        score="other",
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

    view = build_score_chart(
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


def test_compact_score_chart_reduces_chrome_for_paginated_overview():
    market = MarketBacktestData(
        market_id="market-0-0",
        score="0-0",
        token_id="token-0-0",
        settlement_value=1.0,
        prices=(PricePoint(ENTRY, 0.15),),
    )
    leg = LegResult(
        score="0-0",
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

    view = build_score_chart(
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
