"""Plotly figures for market probability histories."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import plotly.graph_objects as go

from .history import NEUTRAL_PRICES, HistoryFetchResult
from .models import MarketSeries, PricePoint, TradePoint

SHANGHAI = ZoneInfo("Asia/Shanghai")
SCORE_LABEL_PATTERN = re.compile(r"\b(\d+)\s*-\s*(\d+)\b")
VERSUS_PATTERN = re.compile(r"\s+vs\.?\s+", re.IGNORECASE)
LINE_COLORS = (
    "#0f766e",
    "#b45309",
    "#2563eb",
    "#be123c",
    "#6d28d9",
    "#047857",
    "#c2410c",
    "#0369a1",
    "#9f1239",
    "#4f46e5",
    "#15803d",
    "#a16207",
    "#0e7490",
    "#a21caf",
    "#4338ca",
    "#3f6212",
    "#9a3412",
)


def is_neutral_price(price: float) -> bool:
    return Decimal(str(price)) in NEUTRAL_PRICES


def minute_trace_values(
    points: tuple[PricePoint | TradePoint, ...], *, scale: float
) -> tuple[list[datetime | None], list[float | None]]:
    x_values: list[datetime | None] = []
    y_values: list[float | None] = []
    previous_minute: int | None = None
    for point in points:
        price = point.probability if isinstance(point, PricePoint) else point.price
        if is_neutral_price(price):
            continue
        minute = int(point.timestamp_utc.timestamp()) // 60
        if previous_minute is not None and minute > previous_minute + 1:
            x_values.append(None)
            y_values.append(None)
        x_values.append(point.timestamp_utc.astimezone(SHANGHAI))
        y_values.append(price * scale)
        previous_minute = minute
    return x_values, y_values


def _hover_label(item: MarketSeries) -> str:
    if item.market_type == "soccer_exact_score":
        match = SCORE_LABEL_PATTERN.search(item.label)
        if match is not None:
            return f"{match.group(1)}-{match.group(2)}"
    return item.label


def _match_teams(title: str | None) -> tuple[str, str] | None:
    if not title:
        return None
    parts = VERSUS_PATTERN.split(title, maxsplit=1)
    if len(parts) != 2:
        return None
    home = parts[0].strip()
    away = re.split(r"\s+-\s+", parts[1], maxsplit=1)[0].strip()
    if not home or not away:
        return None
    return home, away


def build_probability_figure(
    series: list[MarketSeries],
    result: HistoryFetchResult,
    *,
    kickoff: datetime | None,
    finished: datetime | None,
    lifecycle_start: datetime | None = None,
    lifecycle_end: datetime | None = None,
    match_title: str | None = None,
) -> go.Figure:
    """Build an interactive probability chart without altering source points."""
    figure = go.Figure()
    for index, item in enumerate(series):
        points = result.histories.get(item.token_id, ())
        if not points:
            continue
        x_values, y_values = minute_trace_values(points, scale=100)
        if not y_values:
            continue
        figure.add_trace(
            go.Scattergl(
                x=x_values,
                y=y_values,
                mode="lines+markers",
                name=item.label,
                line={"width": 1.8, "color": LINE_COLORS[index % len(LINE_COLORS)]},
                marker={"size": 4, "color": LINE_COLORS[index % len(LINE_COLORS)]},
                connectgaps=False,
                hovertemplate=(
                    f"{_hover_label(item)}&nbsp;&nbsp;%{{y:.1f}}%<extra></extra>"
                ),
            )
        )

    for timestamp, color, dash in (
        (kickoff, "#334155", "dash"),
        (finished, "#94a3b8", "dot"),
    ):
        if timestamp is not None:
            figure.add_vline(
                x=timestamp.astimezone(SHANGHAI).timestamp() * 1000,
                line_width=1,
                line_dash=dash,
                line_color=color,
            )

    if not figure.data:
        figure.add_annotation(
            text="所选盘口暂无历史价格",
            x=0.5,
            y=0.5,
            xref="paper",
            yref="paper",
            showarrow=False,
            font={"size": 16, "color": "#64748b"},
        )

    xaxis: dict[str, object] = {
        "title": "时间（Asia/Shanghai）",
        "gridcolor": "#f1f5f9",
        "showspikes": True,
        "spikemode": "across",
        "spikesnap": "cursor",
        "spikedash": "dash",
        "spikecolor": "#334155",
        "spikethickness": 1,
        # Plotly treats an empty string as "use the default X value".
        "unifiedhovertitle": {"text": "\N{ZERO WIDTH SPACE}"},
        "rangeslider": {"visible": True, "thickness": 0.08},
        "rangeselector": {
            "buttons": [
                {"count": 6, "label": "6小时", "step": "hour", "stepmode": "backward"},
                {"count": 1, "label": "1天", "step": "day", "stepmode": "backward"},
                {"step": "all", "label": "全部"},
            ]
        },
    }
    if lifecycle_start is not None and lifecycle_end is not None:
        minimum = lifecycle_start.astimezone(SHANGHAI)
        maximum = lifecycle_end.astimezone(SHANGHAI)
        xaxis.update(
            {
                "range": [minimum, maximum],
                "minallowed": minimum,
                "maxallowed": maximum,
                "fixedrange": False,
            }
        )

    teams = _match_teams(match_title)
    if teams is not None:
        home_team, away_team = teams
        for text, x, xanchor in (
            (home_team, 0, "left"),
            (away_team, 1, "right"),
        ):
            figure.add_annotation(
                text=text,
                x=x,
                y=1.08,
                xref="paper",
                yref="paper",
                xanchor=xanchor,
                yanchor="bottom",
                showarrow=False,
                font={"size": 15, "color": "#0f172a"},
            )

    figure.update_layout(
        dragmode="pan",
        height=620,
        margin={"l": 48, "r": 24, "t": 70, "b": 48},
        paper_bgcolor="#ffffff",
        plot_bgcolor="#ffffff",
        font={"family": "Geist, Satoshi, Arial, sans-serif", "color": "#1e293b"},
        hovermode="x unified",
        hoverdistance=50,
        legend={
            "title": {"text": "盘口曲线"},
            "orientation": "v",
            "x": 1.01,
            "y": 1,
            "bgcolor": "rgba(255,255,255,0.82)",
        },
        yaxis={
            "title": "隐含概率",
            "range": [0, 100],
            "ticksuffix": "%",
            "gridcolor": "#e2e8f0",
            "zeroline": False,
        },
        xaxis=xaxis,
    )
    return figure
