"""Per-market and combined charts for strategy backtest match details."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import plotly.graph_objects as go

from .backtest import (
    LegResult,
    MarketBacktestData,
    limit_price_is_unreachable,
    maximum_legal_limit_price,
    price_reaches_limit,
)
from .chart import SHANGHAI, is_neutral_price, minute_trace_values
from .models import TradePoint

ChartStatusCode = Literal[
    "limit_filled",
    "curve_only",
    "not_hit",
    "unreachable",
]


@dataclass(frozen=True, slots=True)
class MarketChartView:
    figure: go.Figure
    status_code: ChartStatusCode
    status_label: str


@dataclass(frozen=True, slots=True)
class MinuteExecutionRange:
    timestamp_utc: datetime
    low_price: float
    high_price: float
    trade_count: int
    total_size: float


def minute_execution_ranges(
    trades: tuple[TradePoint, ...],
    *,
    start: datetime,
    end: datetime,
) -> tuple[MinuteExecutionRange, ...]:
    """Aggregate accepted BUY taker executions into UTC-minute ranges."""
    buckets: dict[datetime, list[TradePoint]] = {}
    for trade in trades:
        if (
            trade.side != "BUY"
            or is_neutral_price(trade.price)
            or not start <= trade.timestamp_utc <= end
        ):
            continue
        minute = datetime.fromtimestamp(
            (int(trade.timestamp_utc.timestamp()) // 60) * 60,
            tz=UTC,
        )
        buckets.setdefault(minute, []).append(trade)
    return tuple(
        MinuteExecutionRange(
            timestamp_utc=minute,
            low_price=min(trade.price for trade in bucket),
            high_price=max(trade.price for trade in bucket),
            trade_count=len(bucket),
            total_size=sum(trade.size for trade in bucket),
        )
        for minute, bucket in sorted(buckets.items())
    )


def _contiguous_range_runs(
    ranges: tuple[MinuteExecutionRange, ...],
) -> tuple[tuple[MinuteExecutionRange, ...], ...]:
    runs: list[list[MinuteExecutionRange]] = []
    for item in ranges:
        if (
            not runs
            or item.timestamp_utc - runs[-1][-1].timestamp_utc
            != timedelta(minutes=1)
        ):
            runs.append([item])
        else:
            runs[-1].append(item)
    return tuple(tuple(run) for run in runs)


def _status(
    market: MarketBacktestData,
    leg: LegResult,
    *,
    finished: datetime,
) -> tuple[ChartStatusCode, str]:
    maximum_price = maximum_legal_limit_price(market.min_tick_size)
    if limit_price_is_unreachable(leg.target_price, market.min_tick_size):
        if maximum_price is not None:
            return (
                "unreachable",
                f"目标高于合法上限 ${float(maximum_price):.4f}，无法挂单",
            )
        return "unreachable", "目标高于 $1，无法成交"
    if leg.exit_type == "take_profit":
        return "limit_filled", "BUY taker 已触发 maker SELL 限价"
    crossed = any(
        leg.entry_time <= point.timestamp_utc <= finished
        and not is_neutral_price(point.probability)
        and price_reaches_limit(point.probability, leg.target_price)
        for point in market.prices
    )
    if crossed:
        return "curve_only", "CLOB 参考价曾越线，但无达标 BUY taker"
    return "not_hit", "未出现达标 BUY taker"
def _target_annotation(market: MarketBacktestData, leg: LegResult) -> str:
    maximum_price = maximum_legal_limit_price(market.min_tick_size)
    if limit_price_is_unreachable(leg.target_price, market.min_tick_size):
        if maximum_price is not None:
            return (
                f"maker SELL 限价 ${leg.target_price:.4f}"
                f"（超出合法上限 ${float(maximum_price):.4f}）"
            )
        return f"maker SELL 限价 ${leg.target_price:.4f}（超出盘口可成交上限）"

    requested_target = leg.requested_target_price
    if (
        requested_target is not None
        and abs(requested_target - leg.target_price) > 1e-12
    ):
        return (
            f"maker SELL 限价 ${leg.target_price:.4f}"
            f"（理论 ${requested_target:.4f}，按 tick 向上取整）"
        )
    return f"maker SELL 限价 ${leg.target_price:.4f}"


def _minute_line_x(start: datetime, end: datetime) -> tuple[datetime, ...]:
    if end < start:
        return (start.astimezone(SHANGHAI),)
    points: list[datetime] = []
    current = start
    while current <= end:
        points.append(current.astimezone(SHANGHAI))
        current += timedelta(minutes=1)
    localized_end = end.astimezone(SHANGHAI)
    if points[-1] != localized_end:
        points.append(localized_end)
    return tuple(points)


OVERVIEW_COLORS = (
    "#2563eb",
    "#dc2626",
    "#059669",
    "#d97706",
    "#7c3aed",
    "#0891b2",
    "#db2777",
    "#4f46e5",
)


def _rgba(hex_color: str, alpha: float) -> str:
    value = hex_color.removeprefix("#")
    red, green, blue = (int(value[index : index + 2], 16) for index in (0, 2, 4))
    return f"rgba({red}, {green}, {blue}, {alpha})"


def build_market_overview_chart(
    markets: tuple[MarketBacktestData, ...],
    legs: tuple[LegResult, ...],
    *,
    kickoff: datetime,
    finished: datetime,
) -> go.Figure:
    """Overlay every bought leg's reference line and executable minute range."""
    markets_by_key = {market.market_key: market for market in markets}
    figure = go.Figure()
    for index, leg in enumerate(legs):
        market = markets_by_key.get(leg.market_key)
        if market is None:
            continue
        color = OVERVIEW_COLORS[index % len(OVERVIEW_COLORS)]
        group = f"{leg.market_label} · {leg.outcome_label}"
        chart_end = max(finished, market.closed_time or finished)
        prices = tuple(
            point
            for point in market.prices
            if leg.entry_time <= point.timestamp_utc <= chart_end
            and not is_neutral_price(point.probability)
        )
        if prices:
            price_x, price_y = minute_trace_values(prices, scale=1)
            figure.add_trace(
                go.Scattergl(
                    x=price_x,
                    y=price_y,
                    mode="lines",
                    name=f"{group} CLOB 参考价",
                    legendgroup=group,
                    line={"color": color, "width": 2},
                    connectgaps=False,
                    hovertemplate=(
                        f"{group}<br>%{{x|%Y-%m-%d %H:%M}}<br>"
                        f"CLOB $%{{y:.4f}}<br>token {market.token_id}"
                        "<extra></extra>"
                    ),
                )
            )
        ranges = minute_execution_ranges(
            market.trades,
            start=leg.entry_time,
            end=finished,
        )
        for run_index, run in enumerate(_contiguous_range_runs(ranges)):
            range_x = [item.timestamp_utc.astimezone(SHANGHAI) for item in run]
            customdata = [
                [item.low_price, item.high_price, item.trade_count, item.total_size]
                for item in run
            ]
            hover = (
                f"{group}<br>%{{x|%Y-%m-%d %H:%M}}<br>"
                "最低 $%{customdata[0]:.4f}<br>最高 $%{customdata[1]:.4f}<br>"
                "成交数 %{customdata[2]}<br>总份额 %{customdata[3]:,.2f}"
                "<extra></extra>"
            )
            figure.add_trace(
                go.Scatter(
                    x=range_x,
                    y=[item.low_price for item in run],
                    customdata=customdata,
                    mode="lines",
                    name=f"{group} BUY 分钟最低价",
                    legendgroup=group,
                    showlegend=False,
                    line={"color": color, "width": 0.8},
                    connectgaps=False,
                    hovertemplate=hover,
                )
            )
            figure.add_trace(
                go.Scatter(
                    x=range_x,
                    y=[item.high_price for item in run],
                    customdata=customdata,
                    mode="lines",
                    name=f"{group} BUY 分钟成交区间",
                    legendgroup=group,
                    showlegend=run_index == 0,
                    line={"color": color, "width": 1.4},
                    fill="tonexty",
                    fillcolor=_rgba(color, 0.16),
                    connectgaps=False,
                    hovertemplate=hover,
                )
            )

    for timestamp, label, color, dash in (
        (kickoff, "开赛", "#334155", "dash"),
        (finished, "终场", "#94a3b8", "dot"),
    ):
        localized = timestamp.astimezone(SHANGHAI)
        figure.add_vline(x=localized, line_color=color, line_dash=dash, line_width=1)
        figure.add_annotation(
            x=localized,
            y=1,
            yref="paper",
            text=label,
            showarrow=False,
            yshift=8,
            font={"color": color, "size": 11},
        )
    start = min((leg.entry_time for leg in legs), default=kickoff)
    end = max(
        (markets_by_key[leg.market_key].closed_time or finished)
        for leg in legs
        if leg.market_key in markets_by_key
    ) if any(leg.market_key in markets_by_key for leg in legs) else finished
    figure.update_layout(
        title="组合总览：CLOB 参考价与真实 BUY 分钟成交区间",
        height=480,
        margin={"l": 58, "r": 24, "t": 72, "b": 48},
        paper_bgcolor="#ffffff",
        plot_bgcolor="#ffffff",
        hovermode="closest",
        dragmode="zoom",
        xaxis={
            "title": "时间（Asia/Shanghai）",
            "range": [start.astimezone(SHANGHAI), end.astimezone(SHANGHAI)],
            "gridcolor": "#f1f5f9",
        },
        yaxis={
            "title": "单价（$）",
            "tickprefix": "$",
            "tickformat": ".2f",
            "gridcolor": "#e2e8f0",
            "rangemode": "tozero",
            "zeroline": False,
        },
        legend={"orientation": "h", "y": 1.13, "x": 0, "groupclick": "togglegroup"},
    )
    return figure


def build_market_chart(
    market: MarketBacktestData,
    leg: LegResult,
    *,
    kickoff: datetime,
    finished: datetime,
    compact: bool,
) -> MarketChartView:
    """Build one outcome's CLOB reference and executable BUY taker ranges."""
    series_label = f"{leg.market_label} {leg.outcome_label}"
    chart_end = (
        max(finished, market.closed_time)
        if market.closed_time is not None
        else finished
    )
    prices = tuple(
        point
        for point in market.prices
        if leg.entry_time <= point.timestamp_utc <= chart_end
        and not is_neutral_price(point.probability)
    )
    buys = tuple(
        trade
        for trade in market.trades
        if trade.side == "BUY"
        and not is_neutral_price(trade.price)
        and leg.entry_time <= trade.timestamp_utc <= finished
    )
    execution_ranges = minute_execution_ranges(
        market.trades,
        start=leg.entry_time,
        end=finished,
    )
    status_code, status_label = _status(market, leg, finished=finished)
    qualifying_buy = next(
        (
            trade
            for trade in sorted(buys, key=lambda item: item.timestamp_utc)
            if price_reaches_limit(trade.price, leg.target_price)
        ),
        None,
    )

    figure = go.Figure()
    if prices:
        price_x, price_y = minute_trace_values(prices, scale=1)
        figure.add_trace(
            go.Scattergl(
                x=price_x,
                y=price_y,
                customdata=[value * 100 if value is not None else None for value in price_y],
                mode="lines+markers",
                name=f"{series_label} CLOB 参考价",
                line={"color": "#64748b", "width": 2},
                marker={"color": "#64748b", "size": 4},
                connectgaps=False,
                hovertemplate=(
                    "%{x|%Y-%m-%d %H:%M}<br>单价 $%{y:.4f}<br>概率 %{customdata:.1f}%"
                    f"<br>token {market.token_id}<br>来源 {market.history_source}"
                    "<extra></extra>"
                ),
            )
        )
    range_hover = (
        "%{x|%Y-%m-%d %H:%M}<br>最低可卖 $%{customdata[0]:.4f}<br>"
        "最高可卖 $%{customdata[1]:.4f}<br>成交数 %{customdata[2]}<br>"
        "总成交量 %{customdata[3]:,.2f}<extra></extra>"
    )
    for run_index, run in enumerate(_contiguous_range_runs(execution_ranges)):
        range_x = [item.timestamp_utc.astimezone(SHANGHAI) for item in run]
        range_customdata = [
            [item.low_price, item.high_price, item.trade_count, item.total_size]
            for item in run
        ]
        figure.add_trace(
            go.Scatter(
                x=range_x,
                y=[item.low_price for item in run],
                customdata=range_customdata,
                mode="lines+markers",
                name="BUY taker 分钟最低价",
                legendgroup="buy-taker-minute-range",
                showlegend=False,
                line={"color": "#60a5fa", "width": 1},
                marker={"color": "#60a5fa", "size": 5},
                connectgaps=False,
                hovertemplate=range_hover,
            )
        )
        figure.add_trace(
            go.Scatter(
                x=range_x,
                y=[item.high_price for item in run],
                customdata=range_customdata,
                mode="lines+markers",
                name="BUY taker 每分钟可卖区间",
                legendgroup="buy-taker-minute-range",
                showlegend=run_index == 0,
                line={"color": "#2563eb", "width": 1.5},
                marker={"color": "#2563eb", "size": 5},
                fill="tonexty",
                fillcolor="rgba(37, 99, 235, 0.20)",
                connectgaps=False,
                hovertemplate=range_hover,
            )
        )

    figure.add_trace(
        go.Scatter(
            x=[leg.entry_time.astimezone(SHANGHAI)],
            y=[leg.entry_price],
            mode="markers",
            name="买入",
            marker={"color": "#0f172a", "symbol": "diamond", "size": 10},
            hovertemplate="买入<br>%{x|%Y-%m-%d %H:%M}<br>$%{y:.4f}<extra></extra>",
        )
    )
    if status_code == "limit_filled" and qualifying_buy is not None:
        figure.add_trace(
            go.Scatter(
                x=[qualifying_buy.timestamp_utc.astimezone(SHANGHAI)],
                y=[qualifying_buy.price],
                mode="markers",
                name="首个达标 BUY taker",
                marker={"color": "#dc2626", "symbol": "star", "size": 14},
                hovertemplate=(
                    "首个达标 BUY taker<br>%{x|%Y-%m-%d %H:%M:%S}<br>$%{y:.4f}"
                    "<extra></extra>"
                ),
            )
        )
    figure.add_trace(
        go.Scatter(
            x=[leg.exit_time.astimezone(SHANGHAI)],
            y=[leg.exit_price],
            mode="markers",
            name="回测退出",
            marker={"color": "#b45309", "symbol": "x", "size": 11},
            hovertemplate="回测退出<br>%{x|%Y-%m-%d %H:%M}<br>$%{y:.4f}<extra></extra>",
        )
    )

    target_x = _minute_line_x(leg.entry_time, chart_end)
    target_annotation = _target_annotation(market, leg)
    figure.add_trace(
        go.Scatter(
            x=target_x,
            y=[leg.target_price] * len(target_x),
            mode="lines",
            name="maker SELL 止盈限价",
            line={"color": "#0f766e", "dash": "dash", "width": 2},
            hovertemplate=(
                "maker SELL 止盈限价<br>%{x|%Y-%m-%d %H:%M}<br>"
                "$%{y:.4f}<br>"
                f"{target_annotation}<extra></extra>"
            ),
            showlegend=not compact,
        )
    )
    if not compact:
        figure.add_annotation(
            x=target_x[0],
            y=leg.target_price,
            text=target_annotation,
            showarrow=False,
            xanchor="left",
            yanchor="bottom",
            font={"color": "#0f766e", "size": 11},
        )
    if leg.entry_time <= kickoff <= chart_end:
        figure.add_vline(
            x=kickoff.astimezone(SHANGHAI).timestamp() * 1000,
            line_color="#64748b",
            line_dash="dot",
            line_width=1,
            annotation_text="开赛",
            annotation_position="top",
        )
    if leg.entry_time <= finished <= chart_end:
        figure.add_vline(
            x=finished.astimezone(SHANGHAI).timestamp() * 1000,
            line_color="#b45309",
            line_dash="dot",
            line_width=1,
            annotation_text="终场",
            annotation_position="top",
        )
    if (
        market.closed_time is not None
        and leg.entry_time <= market.closed_time <= chart_end
    ):
        figure.add_vline(
            x=market.closed_time.astimezone(SHANGHAI).timestamp() * 1000,
            line_color="#7c3aed",
            line_dash="dash",
            line_width=1,
            annotation_text="盘口关闭",
            annotation_position="top right",
        )

    values = [leg.entry_price, leg.target_price, leg.exit_price]
    values.extend(point.probability for point in prices)
    values.extend(item.low_price for item in execution_ranges)
    values.extend(item.high_price for item in execution_ranges)
    y_max = max(max(values, default=0.0) * 1.12, 0.05)
    figure.update_layout(
        title_text=None if compact else f"{series_label} 盘口单价走势",
        height=280 if compact else 620,
        margin=(
            {"l": 48, "r": 16, "t": 22, "b": 36}
            if compact
            else {"l": 58, "r": 24, "t": 58, "b": 48}
        ),
        paper_bgcolor="#ffffff",
        plot_bgcolor="#ffffff",
        hovermode="x unified",
        hoverdistance=100,
        spikedistance=-1,
        dragmode="pan" if compact else "zoom",
        showlegend=not compact,
        xaxis={
            "title": None if compact else "时间（Asia/Shanghai）",
            "range": [
                leg.entry_time.astimezone(SHANGHAI),
                chart_end.astimezone(SHANGHAI),
            ],
            "gridcolor": "#f1f5f9",
            "showspikes": True,
            "spikemode": "across",
            "spikesnap": "cursor",
            "spikethickness": 1,
            "spikecolor": "#94a3b8",
        },
        yaxis={
            "title": "单价（$）",
            "range": [0, y_max],
            "tickprefix": "$",
            "tickformat": ".2f",
            "gridcolor": "#e2e8f0",
            "zeroline": False,
        },
        legend={"orientation": "h", "y": 1.08, "x": 0},
    )
    return MarketChartView(
        figure=figure,
        status_code=status_code,
        status_label=status_label,
    )
