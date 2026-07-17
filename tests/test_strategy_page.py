from streamlit.testing.v1 import AppTest


def test_strategy_page_exposes_controls_and_cached_backtest_results():
    script = r'''
from datetime import UTC, datetime, timedelta

import streamlit as st

from polymarket_dashboard.backtest import MarketBacktestData, MatchBacktestData
from polymarket_dashboard.cache import CacheStats, CachedCompetition
from polymarket_dashboard.models import PricePoint
from polymarket_dashboard.strategy_page import render_strategy_page
from polymarket_dashboard.strategy_sync import SyncReport

now = datetime(2026, 7, 17, 8, tzinfo=UTC)
kickoff = datetime(2026, 7, 5, 20, tzinfo=UTC)
if "fake_sync_calls" not in st.session_state:
    st.session_state["fake_sync_calls"] = 0

class FakeRepository:
    def cache_stats(self):
        return CacheStats(competitions=1, matches=1, frozen_matches=1, price_points=4)

    def load_backtest_matches(self, competition_ids, *, start_time=None, end_time=None):
        return [MatchBacktestData(
            match_id="match-1",
            competition_id="11433",
            competition_title="FIFA World Cup",
            title="Brazil vs. Norway",
            kickoff=kickoff,
            finished_time=kickoff + timedelta(hours=2),
            final_score="1-0",
            ended=True,
            markets=(
                MarketBacktestData(
                    market_id="market-1-0", score="1-0", token_id="token-1-0",
                    settlement_value=1.0,
                    prices=(PricePoint(kickoff - timedelta(minutes=60), 0.1),
                            PricePoint(kickoff - timedelta(minutes=30), 0.3)),
                ),
                MarketBacktestData(
                    market_id="market-0-1", score="0-1", token_id="token-0-1",
                    settlement_value=0.0,
                    prices=(PricePoint(kickoff - timedelta(minutes=60), 0.2),),
                ),
            ),
        )]

    def count_open_matches(self, competition_ids, *, start_time=None, end_time=None):
        return 0

class FakeService:
    def load_competitions(self, *, now, force=False):
        return [CachedCompetition(
            series_id="11433", sport_code="fifwc", title="FIFA World Cup",
            slug="soccer-fifwc", season_start=datetime(2026, 6, 11, tzinfo=UTC),
            active=True, updated_at=now,
        )]

    def sync(self, config, *, now):
        st.session_state["fake_sync_calls"] += 1
        return SyncReport(
            discovered_matches=1, cached_matches=1, updated_matches=0,
            downloaded_price_points=0, new_price_points=0, frozen_matches=0,
            failed_tokens=0, failed_batches=0,
        )

render_strategy_page(FakeService(), FakeRepository(), now_provider=lambda: now)
'''
    app = AppTest.from_string(script, default_timeout=10).run()

    assert not app.exception
    assert [item.label for item in app.multiselect] == ["赛事"]
    assert [item.label for item in app.radio] == ["日期范围"]
    assert [item.label for item in app.number_input] == [
        "每个比分投入（$）",
        "1-0 止盈（%）",
        "0-1 止盈（%）",
    ]
    assert {button.label for button in app.button} >= {"同步并回测"}

    app.multiselect[0].set_value(["11433"])
    app.run()

    assert not app.exception
    metric_labels = {item.label for item in app.metric}
    assert {
        "有效比赛",
        "排除比赛",
        "总投入",
        "总盈亏",
        "每场平均盈亏",
        "平均 ROI",
        "盈利场次比例",
    } <= metric_labels
    assert len(app.dataframe) >= 2

    sync_button = next(button for button in app.button if button.label == "同步并回测")
    sync_button.click()
    app.run()
    assert app.session_state["fake_sync_calls"] == 1
    assert "strategy_auto_scope" not in app.session_state
    assert any("缓存命中 1 场" in caption.value for caption in app.caption)
    assert any("下载 0 个价格点" in caption.value for caption in app.caption)
    assert any("失败批次 0 个" in caption.value for caption in app.caption)

    app.number_input[1].set_value(400.0)
    app.run()
    assert app.session_state["fake_sync_calls"] == 1

    app.radio[0].set_value("整赛季")
    app.run()
    assert not app.date_input
