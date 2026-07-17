"""Focusable Plotly rendering with bounded keyboard time navigation."""

from __future__ import annotations

import re

import plotly.graph_objects as go
import streamlit.components.v1 as components

SAFE_CHART_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")

KEYBOARD_PAN_SCRIPT = r"""
const plot = document.getElementById('{plot_id}');
plot.setAttribute('tabindex', '0');
plot.setAttribute('aria-label', '概率折线图；使用左右方向键平移时间轴');
plot.addEventListener('pointerdown', () => plot.focus());
plot.addEventListener('keydown', (event) => {
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
  event.preventDefault();

  const axis = plot._fullLayout.xaxis;
  const start = new Date(axis.range[0]).getTime();
  const end = new Date(axis.range[1]).getTime();
  const minimum = new Date(plot.layout.xaxis.minallowed).getTime();
  const maximum = new Date(plot.layout.xaxis.maxallowed).getTime();
  const direction = event.key === 'ArrowLeft' ? -1 : 1;
  const delta = (end - start) * 0.1 * direction;
  let nextStart = start + delta;
  let nextEnd = end + delta;

  if (nextStart < minimum) {
    nextEnd += minimum - nextStart;
    nextStart = minimum;
  }
  if (nextEnd > maximum) {
    nextStart -= nextEnd - maximum;
    nextEnd = maximum;
  }

  Plotly.relayout(plot, {
    'xaxis.range': [new Date(nextStart), new Date(nextEnd)],
  });
});
"""


def build_interactive_chart_html(figure: go.Figure, chart_id: str) -> str:
    """Return self-contained chart markup with safe keyboard navigation."""
    if not SAFE_CHART_ID.fullmatch(chart_id):
        raise ValueError("chart_id 必须是安全的 HTML 标识符")
    return figure.to_html(
        full_html=False,
        include_plotlyjs="cdn",
        div_id=chart_id,
        post_script=KEYBOARD_PAN_SCRIPT,
        config={"displaylogo": False, "scrollZoom": True, "responsive": True},
    )


def render_interactive_chart(figure: go.Figure, chart_id: str) -> None:
    """Render the chart in a focused iframe so arrow keys stay chart-scoped."""
    components.html(
        build_interactive_chart_html(figure, chart_id),
        height=660,
        scrolling=False,
    )
