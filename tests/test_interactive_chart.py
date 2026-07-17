from datetime import UTC, datetime

import plotly.graph_objects as go
import pytest

from polymarket_dashboard.interactive_chart import build_interactive_chart_html


def bounded_figure() -> go.Figure:
    start = datetime(2026, 7, 5, 19, tzinfo=UTC)
    end = datetime(2026, 7, 5, 22, 4, 23, tzinfo=UTC)
    figure = go.Figure(go.Scatter(x=[start, end], y=[12, 99]))
    figure.update_layout(
        dragmode="pan",
        xaxis={
            "range": [start, end],
            "minallowed": start,
            "maxallowed": end,
        },
    )
    return figure


def test_interactive_chart_html_adds_focus_and_bounded_arrow_navigation():
    html = build_interactive_chart_html(bounded_figure(), "probability-chart")

    assert 'id="probability-chart"' in html
    assert "tabindex" in html
    assert "pointerdown" in html
    assert "ArrowLeft" in html
    assert "ArrowRight" in html
    assert "0.1" in html
    assert "Plotly.relayout" in html
    assert "event.preventDefault()" in html
    assert "minallowed" in html
    assert "maxallowed" in html


def test_interactive_chart_html_rejects_unsafe_chart_id():
    with pytest.raises(ValueError, match="chart_id"):
        build_interactive_chart_html(bounded_figure(), "chart id with spaces")
