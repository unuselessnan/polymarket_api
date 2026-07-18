"""Per-score price charts for strategy backtest match details."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import plotly.graph_objects as go

from .backtest import LegResult, MarketBacktestData
from .chart import SHANGHAI, is_neutral_price, minute_trace_values
from .models import TradePoint
from .trades import aggregate_executed_minutes

ChartStatusCode = Literal[
    "immediate",
    "sell_hit",
    "curve_only",
    "not_hit",
    "unreachable",
]


@dataclass(frozen=True, slots=True)
class ScoreChartView:
    figure: go.Figure
    status_code: ChartStatusCode
    status_label: str


def _execution_trace_values(
    points: tuple[TradePoint, ...],
    *,
    token_id: str,
) -> tuple[list[datetime | None], list[float | None], list[list[object] | None]]:
    """Build aligned minute gaps and execution hover rows."""
    x_values, y_values = minute_trace_values(points, scale=1)
    customdata: list[list[object] | None] = []
    previous_minute: int | None = None
    for point in points:
        minute = int(point.timestamp_utc.timestamp()) // 60
        if previous_minute is not None and minute > previous_minute + 1:
            customdata.append(None)
        customdata.append(
            [
                point.price * 100,
                point.side,
                point.size,
                point.transaction_hash,
                token_id,
            ]
        )
        previous_minute = minute
    return x_values, y_values, customdata


def _status(
    market: MarketBacktestData,
    leg: LegResult,
    *,
    finished: datetime,
) -> tuple[ChartStatusCode, str]:
    if leg.target_price > 1 + 1e-12:
        return "unreachable", "目标高于 $1，无法成交"
    if leg.target_price <= leg.entry_price + 1e-12:
        return "immediate", "买入即达到目标"
    if leg.exit_type == "take_profit":
        return "sell_hit", "真实 SELL 已触发"
    crossed = any(
        leg.entry_time <= point.timestamp_utc <= finished
        and point.price + 1e-12 >= leg.target_price
        for point in aggregate_executed_minutes(market.trades)
    )
    if crossed:
        return "curve_only", "价格曲线曾越线，但无真实 SELL 触发"
    return "not_hit", "未越过止盈线"


def build_score_chart(
    market: MarketBacktestData,
    leg: LegResult,
    *,
    kickoff: datetime,
    finished: datetime,
    compact: bool,
) -> ScoreChartView:
    """Build one score's official price, target, and verified SELL chart."""
    chart_end = finished
    prices = tuple(
        point
        for point in aggregate_executed_minutes(market.trades)
        if leg.entry_time <= point.timestamp_utc <= chart_end
    )
    sells = tuple(
        trade
        for trade in market.trades
        if trade.side == "SELL"
        and not is_neutral_price(trade.price)
        and leg.entry_time <= trade.timestamp_utc <= finished
    )
    status_code, status_label = _status(market, leg, finished=finished)
    qualifying_sell = next(
        (
            trade
            for trade in sorted(sells, key=lambda item: item.timestamp_utc)
            if trade.price + 1e-12 >= leg.target_price
        ),
        None,
    )

    figure = go.Figure()
    if prices:
        price_x, price_y, price_customdata = _execution_trace_values(
            prices, token_id=market.token_id
        )
        figure.add_trace(
            go.Scattergl(
                x=price_x,
                y=price_y,
                customdata=price_customdata,
                mode="lines+markers",
                name=f"{leg.score} 价格",
                line={"color": "#0f766e", "width": 2},
                marker={"color": "#0f766e", "size": 4},
                connectgaps=False,
                hovertemplate=(
                    "%{x|%Y-%m-%d %H:%M}<br>execution $%{y:.4f}"
                    "<br>side %{customdata[1]}<br>size %{customdata[2]:,.2f}"
                    "<br>transaction hash %{customdata[3]}"
                    "<br>token %{customdata[4]}<br>source Polymarket Data API"
                    "<extra></extra>"
                ),
            )
        )
    if sells:
        figure.add_trace(
            go.Scatter(
                x=[trade.timestamp_utc.astimezone(SHANGHAI) for trade in sells],
                y=[trade.price for trade in sells],
                customdata=[
                    [
                        trade.price * 100,
                        trade.side,
                        trade.size,
                        trade.transaction_hash,
                        market.token_id,
                    ]
                    for trade in sells
                ],
                mode="markers",
                name="真实 SELL",
                marker={"color": "#2563eb", "size": 7, "opacity": 0.72},
                hovertemplate=(
                    "%{x|%Y-%m-%d %H:%M}<br>execution $%{y:.4f}<br>"
                    "side %{customdata[1]}<br>size %{customdata[2]:,.2f}"
                    "<br>transaction hash %{customdata[3]}"
                    "<br>token %{customdata[4]}<br>source Polymarket Data API"
                    "<extra></extra>"
                ),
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
    if status_code == "sell_hit" and qualifying_sell is not None:
        figure.add_trace(
            go.Scatter(
                x=[qualifying_sell.timestamp_utc.astimezone(SHANGHAI)],
                y=[qualifying_sell.price],
                mode="markers",
                name="首个达标 SELL",
                marker={"color": "#dc2626", "symbol": "star", "size": 14},
                hovertemplate=(
                    "首个达标 SELL<br>%{x|%Y-%m-%d %H:%M}<br>$%{y:.4f}"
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

    figure.add_hline(
        y=leg.target_price,
        line_color="#0f766e",
        line_dash="dash",
        line_width=1.5,
        annotation_text=(
            f"止盈 ${leg.target_price:.4f}（超出盘口可成交上限）"
            if leg.target_price > 1 + 1e-12
            else f"止盈 ${leg.target_price:.4f}"
        ),
        annotation_position="top left",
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
    values = [leg.entry_price, leg.target_price, leg.exit_price]
    values.extend(point.price for point in prices)
    values.extend(trade.price for trade in sells)
    y_max = max(max(values, default=0.0) * 1.12, 0.05)
    figure.update_layout(
        title_text=None if compact else f"{leg.score} 盘口单价走势",
        height=280 if compact else 620,
        margin=(
            {"l": 48, "r": 16, "t": 22, "b": 36}
            if compact
            else {"l": 58, "r": 24, "t": 58, "b": 48}
        ),
        paper_bgcolor="#ffffff",
        plot_bgcolor="#ffffff",
        hovermode="closest",
        dragmode="pan" if compact else "zoom",
        showlegend=not compact,
        xaxis={
            "title": None if compact else "时间（Asia/Shanghai）",
            "range": [
                leg.entry_time.astimezone(SHANGHAI),
                chart_end.astimezone(SHANGHAI),
            ],
            "gridcolor": "#f1f5f9",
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
    return ScoreChartView(
        figure=figure,
        status_code=status_code,
        status_label=status_label,
    )
