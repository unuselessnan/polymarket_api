from __future__ import annotations

from datetime import UTC, datetime

from streamlit.testing.v1 import AppTest

SUCCESS_SCRIPT = r'''
import streamlit as st
from datetime import UTC, datetime, timedelta
import polymarket_dashboard.recent_openings_page as page
from polymarket_dashboard.recent_openings import RecentOpening, RecentOpeningResult

NOW = datetime(2026, 7, 22, 10, 0, 59, tzinfo=UTC)
RESULT = RecentOpeningResult(
    observed_at=NOW,
    cutoff=NOW - timedelta(hours=12),
    matches=(
        RecentOpening(
            event_id="esports-root", title="Twisted Minds vs ALTERNATE aTTaX",
            slug="val-tmo-aar-2026-07-22", sports=("电竞",),
            competition="VCT Game Changers", opened_at=NOW - timedelta(minutes=5),
            kickoff=NOW + timedelta(hours=8), recent_market_count=11,
            market_types=("moneyline", "totals"), liquidity=1637.8513,
        ),
        RecentOpening(
            event_id="football-root", title="Cartaginés vs Inter San Carlos",
            slug="fpd-car-int-2026-07-25", sports=("足球",),
            competition="Liga Promerica", opened_at=NOW - timedelta(hours=2, minutes=3),
            kickoff=NOW + timedelta(days=3), recent_market_count=33,
            market_types=("soccer_exact_score", "totals"), liquidity=1118.397,
        ),
    ),
    ignored_records=4,
)

def discover(_client, *, now):
    st.session_state["discover_calls"] = st.session_state.get("discover_calls", 0) + 1
    if st.session_state.get("force_failure"):
        raise RuntimeError("Gamma unavailable")
    return RESULT

page.discover_recent_openings = discover
page.render_recent_openings_page(
    object(), now_provider=lambda: st.session_state.get("current_now", NOW)
)
'''


def test_recent_openings_page_defaults_to_both_sports_and_renders_official_rows():
    app = AppTest.from_string(SUCCESS_SCRIPT, default_timeout=10).run()

    assert not app.exception
    assert app.multiselect[0].label == "比赛类型"
    assert app.multiselect[0].value == ["足球", "电竞"]
    assert [(metric.label, metric.value) for metric in app.metric] == [
        ("最新比赛", "2"),
        ("足球", "1"),
        ("电竞", "1"),
        ("忽略记录", "4"),
    ]
    assert app.button[0].label == "立即刷新"
    assert len(app.dataframe) == 1
    rows = app.dataframe[0].value
    assert list(rows["比赛"]) == [
        "Twisted Minds vs ALTERNATE aTTaX",
        "Cartaginés vs Inter San Carlos",
    ]
    assert list(rows["开盘时间"]) == ["2026-07-22 17:55", "2026-07-22 15:57"]
    assert list(rows["已开"]) == ["5 分钟", "2 小时 3 分钟"]
    assert rows.iloc[0]["官方市场"] == (
        "https://polymarket.com/event/val-tmo-aar-2026-07-22"
    )
    assert rows.iloc[1]["流动性"] == "$1,118.40"


def test_recent_openings_page_filters_the_loaded_snapshot_locally():
    app = AppTest.from_string(SUCCESS_SCRIPT, default_timeout=10).run()

    app.session_state["current_now"] = datetime(
        2026, 7, 22, 10, 1, 1, tzinfo=UTC
    )
    app.multiselect[0].set_value(["足球"])
    app.run()

    assert not app.exception
    assert app.session_state["discover_calls"] == 1
    rows = app.dataframe[0].value
    assert list(rows["比赛"]) == ["Cartaginés vs Inter San Carlos"]


def test_recent_openings_page_caption_preserves_exact_seconds():
    app = AppTest.from_string(SUCCESS_SCRIPT, default_timeout=10).run()

    assert not app.exception
    assert "2026-07-22 18:00:59" in app.caption[0].value
    assert "2026-07-22 06:00:59" in app.caption[0].value


def test_recent_openings_page_describes_twelve_hour_liquidity_view():
    app = AppTest.from_string(SUCCESS_SCRIPT, default_timeout=10).run()

    assert not app.exception
    rendered_copy = "\n".join(item.value for item in app.markdown)
    assert "12:00:00" in rendered_copy
    assert "流动性优先" in rendered_copy


def test_recent_openings_page_has_clear_empty_state():
    script = SUCCESS_SCRIPT.replace("matches=(", "matches=() if True else (", 1)
    app = AppTest.from_string(script, default_timeout=10).run()

    assert not app.exception
    assert any("最近 12 小时" in item.value for item in app.info)
    assert not app.dataframe


def test_manual_refresh_failure_removes_the_previous_snapshot():
    app = AppTest.from_string(SUCCESS_SCRIPT, default_timeout=10).run()
    assert app.dataframe

    app.session_state["force_failure"] = True
    app.button[0].click()
    app.run()

    assert not app.exception
    assert any("Gamma unavailable" in item.value for item in app.error)
    assert not app.dataframe
