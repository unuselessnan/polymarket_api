from datetime import UTC, datetime, timedelta

from polymarket_dashboard.chart import build_probability_figure
from polymarket_dashboard.history import HistoryFetchResult
from polymarket_dashboard.models import MarketSeries, PricePoint


def test_build_probability_figure_uses_percent_shanghai_time_and_match_markers():
    series = MarketSeries(
        market_id="2754714",
        event_id="654635",
        event_title="Brazil vs. Norway - Exact Score",
        market_type="soccer_exact_score",
        label="Brazil 1 - 2 Norway",
        outcome_index=0,
        outcome_label="Yes",
        token_id="winner-token",
    )
    histories = HistoryFetchResult(
        histories={
            "winner-token": (
                PricePoint(datetime(2026, 7, 5, 19, 59, tzinfo=UTC), 0.08),
                PricePoint(datetime(2026, 7, 5, 22, 4, tzinfo=UTC), 0.999),
            )
        },
        failures={},
    )

    figure = build_probability_figure(
        [series],
        histories,
        kickoff=datetime(2026, 7, 5, 20, 0, tzinfo=UTC),
        finished=datetime(2026, 7, 5, 22, 4, tzinfo=UTC),
        lifecycle_start=datetime(2026, 7, 1, 10, 0, tzinfo=UTC),
        lifecycle_end=datetime(2026, 7, 5, 22, 15, 43, tzinfo=UTC),
        match_title="Brazil vs. Norway",
    )

    assert len(figure.data) == 1
    assert figure.data[0].type == "scattergl"
    assert list(figure.data[0].y) == [8.0, None, 99.9]
    assert figure.data[0].x[0].utcoffset().total_seconds() == 8 * 3600
    assert (
        figure.data[0].hovertemplate
        == "1-2&nbsp;&nbsp;%{y:.1f}%<extra></extra>"
    )
    assert "%{x}" not in figure.data[0].hovertemplate
    assert "概率" not in figure.data[0].hovertemplate
    assert figure.layout.hovermode == "x unified"
    assert figure.layout.hoverdistance == 50
    assert figure.layout.xaxis.showspikes is True
    assert figure.layout.xaxis.spikemode == "across"
    assert figure.layout.xaxis.spikesnap == "cursor"
    assert figure.layout.xaxis.unifiedhovertitle.text == "\N{ZERO WIDTH SPACE}"
    assert [annotation.text for annotation in figure.layout.annotations] == [
        "Brazil",
        "Norway",
    ]
    assert tuple(figure.layout.yaxis.range) == (0, 100)
    assert figure.layout.yaxis.title.text == "隐含概率"
    assert figure.layout.dragmode == "pan"
    assert figure.layout.xaxis.range[0].isoformat() == "2026-07-01T18:00:00+08:00"
    assert figure.layout.xaxis.range[1].isoformat() == "2026-07-06T06:15:43+08:00"
    assert figure.layout.xaxis.minallowed.isoformat() == "2026-07-01T18:00:00+08:00"
    assert figure.layout.xaxis.maxallowed.isoformat() == "2026-07-06T06:15:43+08:00"
    assert figure.layout.xaxis.fixedrange is False
    assert len(figure.layout.shapes) == 2


def test_build_probability_figure_omits_team_headings_for_unparseable_title():
    figure = build_probability_figure(
        [],
        HistoryFetchResult(histories={}, failures={}),
        kickoff=None,
        finished=None,
        match_title="Unparseable title",
    )

    assert "Unparseable title" not in [
        annotation.text for annotation in figure.layout.annotations
    ]


def test_probability_figure_marks_minutes_and_breaks_neutral_or_missing_gaps():
    start = datetime(2026, 7, 5, 19, 0, tzinfo=UTC)
    series = MarketSeries(
        market_id="market-1-1",
        event_id="event-1",
        event_title="Brazil vs. Norway - Exact Score",
        market_type="soccer_exact_score",
        label="1-1",
        outcome_index=0,
        outcome_label="Yes",
        token_id="token-1-1",
    )
    histories = HistoryFetchResult(
        histories={
            "token-1-1": (
                PricePoint(start, 0.20),
                PricePoint(start + timedelta(minutes=1), 0.4995),
                PricePoint(start + timedelta(minutes=2), 0.30),
                PricePoint(start + timedelta(minutes=4), 0.40),
            )
        },
        failures={},
    )

    figure = build_probability_figure(
        [series],
        histories,
        kickoff=None,
        finished=None,
    )

    assert figure.data[0].mode == "lines+markers"
    assert tuple(figure.data[0].y) == (20.0, None, 30.0, None, 40.0)
