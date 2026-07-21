from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

from streamlit.testing.v1 import AppTest

from polymarket_dashboard.backtest import MarketBacktestData
from polymarket_dashboard.models import PricePoint, TradePoint
from polymarket_dashboard.strategy_page import (
    _advance_sync_progress,
    _api_failure_message,
    _history_quality_caption,
    _needs_auto_retry,
    _sync_caption,
)
from polymarket_dashboard.strategy_sync import SyncProgressEvent, SyncReport


def _by_label(elements, label):
    return next(item for item in elements if item.label == label)


def _sync_report(*, price_failures=0, trade_failures=0):
    return SyncReport(
        discovered_matches=1,
        updated_matches=1,
        downloaded_price_points=0,
        failed_tokens=price_failures,
        failed_batches=int(price_failures > 0),
        failed_trade_events=trade_failures,
    )


def test_sync_messages_surface_excluded_match_failures():
    report = SyncReport(
        discovered_matches=2,
        updated_matches=1,
        downloaded_price_points=10,
        failed_tokens=0,
        failed_batches=0,
        failed_matches=1,
        match_failures=("Spain vs. Cabo Verde：timeout",),
    )

    assert "失败比赛 1 场" in _sync_caption(report)
    message = _api_failure_message(report)
    assert message is not None
    assert "1 场比赛同步失败" in message
    assert "Spain vs. Cabo Verde：timeout" in message
    assert "不会回退或参与回测" in message


def test_sync_caption_identifies_local_archive_matches():
    report = SyncReport(
        discovered_matches=45,
        updated_matches=45,
        downloaded_price_points=7413,
        failed_tokens=0,
        failed_batches=0,
        archive_matches=45,
        official_api_matches=0,
    )

    assert _sync_caption(report).startswith(
        "已验证数据 45 场（本地归档 45 场，官方 API 0 场）"
    )


def test_take_profit_grid_figure_has_requested_axes_and_one_trace_per_score():
    from polymarket_dashboard.strategy_page import _take_profit_grid_figure
    from polymarket_dashboard.take_profit_grid import (
        TakeProfitGridPoint,
        TakeProfitGridReport,
        TakeProfitGridSeries,
    )

    report = TakeProfitGridReport(
        series=(
            TakeProfitGridSeries(
                market_key="1-1",
                market_label="1-1",
                outcome_label="Yes",
                valid_matches=2,
                excluded_matches=1,
                cap_percentage=103,
                points=(
                    TakeProfitGridPoint(101, -1.0),
                    TakeProfitGridPoint(102, 0.5),
                    TakeProfitGridPoint(103, 1.25),
                ),
            ),
            TakeProfitGridSeries(
                market_key="0-0",
                market_label="0-0",
                outcome_label="No",
                valid_matches=3,
                excluded_matches=0,
                cap_percentage=102,
                points=(
                    TakeProfitGridPoint(101, 2.0),
                    TakeProfitGridPoint(102, 3.0),
                ),
            ),
            TakeProfitGridSeries(
                market_key="other",
                market_label="其他比分",
                outcome_label="Yes",
                valid_matches=0,
                excluded_matches=3,
                cap_percentage=None,
                points=(),
            ),
        ),
        exclusions=(),
    )

    figure = _take_profit_grid_figure(report)

    assert figure.layout.xaxis.title.text == "止盈系数（%）"
    assert figure.layout.yaxis.title.text == "每场平均盈利（$）"
    assert len(figure.data) == 2
    assert figure.data[0].name == "1-1 · Yes · 2 场"
    assert figure.data[1].name == "0-0 · No · 3 场"
    assert list(figure.data[0].x) == [101, 102, 103]
    assert list(figure.data[0].y) == [-1.0, 0.5, 1.25]
    assert figure.data[0].line.shape == "hv"
    assert "有效比赛 2 场" in figure.data[0].hovertemplate
    assert any(shape.y0 == 0 and shape.y1 == 0 for shape in figure.layout.shapes)


def test_take_profit_grid_figure_marks_a_single_coefficient_curve():
    from polymarket_dashboard.strategy_page import _take_profit_grid_figure
    from polymarket_dashboard.take_profit_grid import (
        TakeProfitGridPoint,
        TakeProfitGridReport,
        TakeProfitGridSeries,
    )

    report = TakeProfitGridReport(
        series=(
            TakeProfitGridSeries(
                market_key="1-1",
                market_label="1-1",
                outcome_label="Yes",
                valid_matches=1,
                excluded_matches=0,
                cap_percentage=101,
                points=(TakeProfitGridPoint(101, 1.0),),
            ),
        ),
        exclusions=(),
    )

    figure = _take_profit_grid_figure(report)

    assert figure.data[0].mode == "markers"


def _detail_content_script() -> str:
    return r'''
from datetime import UTC, datetime, timedelta

from polymarket_dashboard.backtest import (
    LegResult, MarketBacktestData, MatchBacktestData, MatchResult,
)
from polymarket_dashboard.models import PricePoint, TradePoint
from polymarket_dashboard.strategy_page import _render_match_detail_content

kickoff = datetime(2026, 7, 5, 20, tzinfo=UTC)
entry = kickoff - timedelta(hours=1)
finished = kickoff + timedelta(hours=2)
scores = ("0-0", "0-1", "1-0", "1-1", "2-0")
markets = tuple(
    MarketBacktestData(
        market_id=f"market-{score}", market_key=score, market_label=score,
        outcome_label="Yes", token_id=f"token-{score}",
        settlement_value=float(index == 2),
        prices=(PricePoint(entry, 0.1 + index * 0.01),
                PricePoint(kickoff + timedelta(minutes=20), 0.2 + index * 0.01)),
        trades=(TradePoint(kickoff + timedelta(minutes=30), 0.31,
                           "SELL", 10.0, f"trade-{score}"),),
    )
    for index, score in enumerate(scores)
)
legs = tuple(
    LegResult(
        market_key=score, market_label=score, outcome_label="Yes",
        stake=10.0, entry_time=entry,
        entry_price=0.1 + index * 0.01, shares=100.0,
        target_price=0.3 + index * 0.01, exit_type="settlement",
        exit_time=finished, exit_price=float(index == 2),
        proceeds=100.0 if index == 2 else 0.0,
        pnl=90.0 if index == 2 else -10.0,
    )
    for index, score in enumerate(scores)
)
source = MatchBacktestData(
    match_id="match-1", competition_id="11433", competition_title="FIFA World Cup",
    title="Brazil vs. Norway", kickoff=kickoff, finished_time=finished,
    final_score="1-0", ended=True, markets=markets,
)
result = MatchResult(
    match_id="match-1", competition_id="11433", competition_title="世界杯（FIFA World Cup）",
    title="Brazil vs. Norway", kickoff=kickoff, final_score="1-0",
    strategy_mode="equal_stake", equal_payout_amount=None, legs=legs,
    invested=50.0, pnl=50.0, roi=1.0,
)

_render_match_detail_content(result, source)
'''


def _strategy_defaults_script() -> str:
    return r'''
from datetime import UTC, datetime

from polymarket_dashboard.strategy_sync import CompetitionInfo
from polymarket_dashboard.strategy_page import render_strategy_page

now = datetime(2026, 7, 17, 8, tzinfo=UTC)

class FakeService:
    def load_competitions(self, *, now, force=False):
        return [
            CompetitionInfo(
                series_id="10188", sport_code="epl", title="Premier League",
                slug="premier-league", season_start=None, active=True, updated_at=now,
            ),
            CompetitionInfo(
                series_id="11433", sport_code="fifwc", title="FIFA World Cup",
                slug="soccer-fifwc", season_start=None, active=True, updated_at=now,
            ),
        ]

render_strategy_page(FakeService(), now_provider=lambda: now)
'''


def _totals_strategy_script() -> str:
    return r'''
from datetime import UTC, datetime

import streamlit as st

from polymarket_dashboard.strategy_page import render_strategy_page
from polymarket_dashboard.strategy_sync import (
    CompetitionInfo, StrategyDataset, SyncReport, sync_scope_key,
)

now = datetime(2026, 7, 17, 8, tzinfo=UTC)
st.session_state.setdefault("totals_fetch_calls", 0)

class FakeService:
    def load_competitions(self, *, now, force=False):
        return [CompetitionInfo(
            series_id="11433", sport_code="fifwc", title="FIFA World Cup",
            slug="soccer-fifwc", season_start=None, active=True, updated_at=now,
        )]

    def fetch_dataset(self, config, *, now):
        st.session_state["totals_fetch_calls"] += 1
        st.session_state["last_totals_kind"] = config.strategy_kind
        st.session_state["last_totals_legs"] = tuple(
            (leg.key, leg.label, leg.outcome_label, leg.take_profit_percentage)
            for leg in config.selected_legs
        )
        return StrategyDataset(
            scope_key=sync_scope_key(config), matches=(),
            report=SyncReport(
                discovered_matches=0, updated_matches=0,
                downloaded_price_points=0, failed_tokens=0, failed_batches=0,
            ),
            open_matches=0,
        )

render_strategy_page(FakeService(), now_provider=lambda: now)
'''


def test_auto_retry_is_reserved_for_open_matches():
    assert not _needs_auto_retry(_sync_report(price_failures=1), open_matches=0)
    assert not _needs_auto_retry(_sync_report(trade_failures=1), open_matches=0)
    assert _needs_auto_retry(_sync_report(), open_matches=1)
    assert not _needs_auto_retry(_sync_report(), open_matches=0)


def test_strategy_page_uses_requested_defaults_and_preserves_user_changes():
    app = AppTest.from_string(_strategy_defaults_script(), default_timeout=10).run()

    assert not app.exception
    assert app.multiselect[0].value == ["英格兰超级联赛（Premier League）"]
    assert {item.label for item in app.checkbox if item.value} == {"1-1"}
    assert _by_label(app.number_input, "本场总投入（$）").value == 10.0
    assert app.date_input[0].value == (
        date(2025, 7, 17),
        date(2026, 7, 17),
    )

    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    _by_label(app.checkbox, "1-1").set_value(False)
    _by_label(app.checkbox, "0-0").set_value(True)
    app.date_input[0].set_value((date(2026, 1, 1), date(2026, 2, 1)))
    app.run()

    assert not app.exception
    assert app.multiselect[0].value == ["世界杯（FIFA World Cup）"]
    assert {item.label for item in app.checkbox if item.value} == {"0-0"}
    assert app.date_input[0].value == (date(2026, 1, 1), date(2026, 2, 1))


def test_strategy_page_preserves_custom_dates_while_the_control_is_hidden():
    app = AppTest.from_string(_strategy_defaults_script(), default_timeout=10).run()
    chosen_range = (date(2026, 1, 1), date(2026, 2, 1))
    app.date_input[0].set_value(chosen_range)
    app.run()

    _by_label(app.radio, "日期范围").set_value("整赛季")
    app.run()
    assert not app.date_input

    _by_label(app.radio, "日期范围").set_value("自定义日期")
    app.run()

    assert not app.exception
    assert app.date_input[0].value == chosen_range


def test_totals_page_uses_fixed_lines_without_discovery_and_syncs_legs():
    app = AppTest.from_string(_totals_strategy_script(), default_timeout=10).run()
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    _by_label(app.radio, "策略类型").set_value("总球数")
    app.run()

    assert not app.exception
    assert [item.label for item in app.checkbox] == [
        "O/U 0.5",
        "O/U 1.5",
        "O/U 2.5",
        "O/U 3.5",
        "O/U 4.5",
        "O/U 5.5",
    ]
    assert not any(item.label == "扫描官方总球数盘口" for item in app.button)
    assert {item.label for item in app.checkbox if item.value} == {"O/U 2.5"}
    assert all(
        _by_label(app.radio, f"O/U {line} 方向").value == "Over"
        for line in ("0.5", "1.5", "2.5", "3.5", "4.5", "5.5")
    )

    _by_label(app.checkbox, "O/U 3.5").set_value(True)
    _by_label(app.radio, "O/U 3.5 方向").set_value("Under")
    app.run()
    assert _by_label(app.number_input, "本场总投入（$）").value == 20.0

    _by_label(app.button, "同步并回测").click()
    app.run()

    assert not app.exception
    assert app.session_state["totals_fetch_calls"] == 1
    assert app.session_state["last_totals_kind"] == "totals"
    assert app.session_state["last_totals_legs"] == (
        ("2.5", "O/U 2.5", "Over", 300.0),
        ("3.5", "O/U 3.5", "Under", 300.0),
    )



def test_totals_scope_change_preserves_fixed_settings_and_clears_dataset():
    app = AppTest.from_string(_totals_strategy_script(), default_timeout=10).run()
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    _by_label(app.radio, "策略类型").set_value("总球数")
    app.run()
    _by_label(app.checkbox, "O/U 3.5").set_value(True)
    _by_label(app.radio, "O/U 3.5 方向").set_value("Under")
    app.run()
    _by_label(app.button, "同步并回测").click()
    app.run()
    assert "strategy_dataset::totals" in app.session_state

    app.date_input[0].set_value((date(2026, 6, 1), date(2026, 6, 30)))
    app.run()

    assert [item.label for item in app.checkbox] == [
        "O/U 0.5",
        "O/U 1.5",
        "O/U 2.5",
        "O/U 3.5",
        "O/U 4.5",
        "O/U 5.5",
    ]
    assert {item.label for item in app.checkbox if item.value} == {
        "O/U 2.5",
        "O/U 3.5",
    }
    assert _by_label(app.radio, "O/U 3.5 方向").value == "Under"
    assert "strategy_dataset::totals" not in app.session_state


def test_match_detail_content_renders_combined_and_four_leg_charts_with_full_table():
    app = AppTest.from_string(_detail_content_script(), default_timeout=10).run()

    assert not app.exception
    assert len(app.get("plotly_chart")) == 5
    assert len([button for button in app.button if button.label.startswith("放大 ")]) == 4
    assert _by_label(app.button, "上一页").disabled
    assert not _by_label(app.button, "下一页").disabled
    assert len(app.dataframe) == 1
    assert len(app.dataframe[0].value) == 5
    assert "理论止盈单价" in app.dataframe[0].value.columns
    assert "实际挂单限价" in app.dataframe[0].value.columns
    assert any(
        "token-0-0" in caption.value
        and "Polymarket CLOB /batch-prices-history" in caption.value
        and "有效点" in caption.value
        for caption in app.caption
    )


def test_api_failures_are_formatted_as_a_visible_failure_notice():
    message = _api_failure_message(_sync_report(price_failures=2, trade_failures=1))

    assert message is not None
    assert "官方 API 请求失败" in message
    assert "2 个价格 token" in message
    assert "1 场成交历史" in message


def test_successful_api_report_has_no_failure_notice():
    assert _api_failure_message(_sync_report()) is None


def test_sync_caption_exposes_buy_execution_audit_counts():
    report = SyncReport(
        discovered_matches=2,
        updated_matches=2,
        downloaded_price_points=219,
        failed_tokens=0,
        failed_batches=0,
        downloaded_trade_points=40,
        raw_trade_rows=100,
        selected_token_trade_rows=60,
        ignored_sell_trade_rows=10,
        ignored_other_token_trade_rows=40,
        rejected_neutral_trade_points=10,
    )

    caption = _sync_caption(report)

    assert "市场原始成交 100" in caption
    assert "所选 token 60" in caption
    assert "有效 BUY 40" in caption
    assert "忽略 SELL 10" in caption
    assert "其他 token 40" in caption
    assert "成交中性点 10" in caption


def test_market_quality_caption_exposes_execution_minutes_and_filters():
    start = datetime(2026, 7, 1, 12, tzinfo=UTC)
    market = MarketBacktestData(
        market_id="market-1-1",
        market_key="1-1",
        market_label="1-1",
        outcome_label="No",
        token_id="no-token-1-1",
        settlement_value=0.0,
        prices=(PricePoint(start, 0.20),),
        trades=(
            TradePoint(start, 0.20, "BUY", 2.0, "a"),
            TradePoint(start + timedelta(seconds=20), 0.21, "BUY", 3.0, "b"),
            TradePoint(start + timedelta(minutes=2), 0.22, "BUY", 4.0, "c"),
        ),
        trade_raw_market_rows=20,
        trade_selected_token_rows=12,
        trade_accepted_buy_rows=3,
        trade_ignored_sell_rows=4,
        trade_ignored_other_token_rows=8,
        trade_rejected_neutral_rows=5,
    )

    caption = _history_quality_caption(market)

    assert "no-token-1-1" in caption
    assert "市场原始成交 20" in caption
    assert "所选 token 12" in caption
    assert "有效 BUY 3（2 个分钟）" in caption
    assert "忽略 SELL 4" in caption
    assert "其他 token 8" in caption
    assert "成交中性点 5" in caption


def test_match_detail_content_pages_to_remaining_score_and_updates_controls():
    app = AppTest.from_string(_detail_content_script(), default_timeout=10).run()

    _by_label(app.button, "下一页").click()
    app.run()

    assert not app.exception
    assert len(app.get("plotly_chart")) == 2
    assert not _by_label(app.button, "上一页").disabled
    assert _by_label(app.button, "下一页").disabled
    assert any("第 2 / 2 页" in item.value for item in app.markdown)


def test_match_detail_content_opens_one_enlarged_score_and_returns_to_overview():
    app = AppTest.from_string(_detail_content_script(), default_timeout=10).run()

    _by_label(app.button, "放大 0-0 · Yes").click()
    app.run()

    assert not app.exception
    assert len(app.get("plotly_chart")) == 1
    assert _by_label(app.button, "返回总览")
    assert not any(button.label == "下一页" for button in app.button)
    assert len(app.dataframe[0].value) == 5

    _by_label(app.button, "返回总览").click()
    app.run()
    assert len(app.get("plotly_chart")) == 5
    assert _by_label(app.button, "下一页")


def test_match_detail_content_returns_to_the_same_page_after_zooming_page_two():
    app = AppTest.from_string(_detail_content_script(), default_timeout=10).run()

    _by_label(app.button, "下一页").click()
    app.run()
    _by_label(app.button, "放大 2-0 · Yes").click()
    app.run()

    assert not app.exception
    assert len(app.get("plotly_chart")) == 1
    assert _by_label(app.button, "返回总览")

    _by_label(app.button, "返回总览").click()
    app.run()

    assert not app.exception
    assert len(app.get("plotly_chart")) == 2
    assert any("第 2 / 2 页" in item.value for item in app.markdown)
    assert not _by_label(app.button, "上一页").disabled
    assert _by_label(app.button, "下一页").disabled


def test_match_detail_content_keeps_leg_table_when_finished_time_is_missing():
    script = _detail_content_script().replace(
        "title=\"Brazil vs. Norway\", kickoff=kickoff, finished_time=finished,",
        "title=\"Brazil vs. Norway\", kickoff=kickoff, finished_time=None,",
    )

    app = AppTest.from_string(script, default_timeout=10).run()

    assert not app.exception
    assert not app.get("plotly_chart")
    assert any("缺少可靠的完场时间" in warning.value for warning in app.warning)
    assert len(app.dataframe[0].value) == 5


def test_strategy_page_arms_auto_retry_when_sync_raises():
    script = r'''
from datetime import UTC, datetime

import streamlit as st

from polymarket_dashboard.strategy_sync import CompetitionInfo
from polymarket_dashboard.strategy_page import render_strategy_page
from polymarket_dashboard.strategy_sync import SyncReport

now = datetime(2026, 7, 18, 1, tzinfo=UTC)
st.session_state["strategy_dataset::exact_score"] = "stale"
st.session_state["strategy_sync_report::exact_score"] = SyncReport(
    discovered_matches=99, updated_matches=0,
    downloaded_price_points=99,
    failed_tokens=0, failed_batches=0,
)

class FailingService:
    def load_competitions(self, *, now, force=False):
        return [CompetitionInfo(
            series_id="10439", sport_code="chi", title="Chinese Super League",
            slug="chinese-super-league", season_start=None, active=True, updated_at=now,
        )]

    def fetch_dataset(self, config, *, now):
        raise RuntimeError("temporary API failure")

render_strategy_page(FailingService(), now_provider=lambda: now)
'''
    app = AppTest.from_string(script, default_timeout=10).run()
    app.multiselect[0].set_value([app.multiselect[0].options[0]])
    app.run()

    app.button[0].click()
    app.run()

    assert not app.exception
    assert app.error
    statuses = app.get("status")
    assert statuses
    assert statuses[0].state == "error"
    assert statuses[0].label == "同步失败，请展开查看最后阶段"
    assert statuses[0].proto.expanded is False
    assert any(
        "同步失败：RuntimeError: temporary API failure" in child.value
        for child in statuses[0].children.values()
    )
    diagnostics = _by_label(app.expander, "最近一次同步诊断（仅当前会话）")
    assert diagnostics.proto.expanded is False
    assert "strategy_auto_scope::exact_score" in app.session_state
    assert app.session_state["strategy_last_auto_sync::exact_score"] is not None
    assert "strategy_dataset::exact_score" not in app.session_state
    assert "strategy_sync_report::exact_score" not in app.session_state


def _strategy_results_script() -> str:
    return r'''
from datetime import UTC, datetime, timedelta

import streamlit as st

from polymarket_dashboard.backtest import MarketBacktestData, MatchBacktestData
from polymarket_dashboard.strategy_sync import CompetitionInfo
from polymarket_dashboard.models import PricePoint, TradePoint
from polymarket_dashboard.strategy_page import render_strategy_page
from polymarket_dashboard.strategy_sync import StrategyDataset, SyncReport, sync_scope_key

now = datetime(2026, 7, 17, 8, tzinfo=UTC)
kickoff = datetime(2026, 7, 5, 20, tzinfo=UTC)
if "fake_sync_calls" not in st.session_state:
    st.session_state["fake_sync_calls"] = 0

def make_match(match_id, title, match_kickoff):
    return MatchBacktestData(
        match_id=match_id,
        competition_id="11433",
        competition_title="FIFA World Cup",
        title=title,
        kickoff=match_kickoff,
        finished_time=match_kickoff + timedelta(hours=2),
        final_score="1-1",
        ended=True,
        markets=(
            MarketBacktestData(
                market_id=f"{match_id}-market-1-1", market_key="1-1",
                market_label="1-1", outcome_label="Yes",
                token_id=f"{match_id}-token-1-1", settlement_value=1.0,
                min_tick_size=0.001,
                prices=(PricePoint(match_kickoff - timedelta(minutes=60), 0.1),
                        PricePoint(match_kickoff - timedelta(minutes=30), 0.3)),
                trades=(TradePoint(match_kickoff - timedelta(minutes=30), 0.3,
                                   "BUY", 100.0, f"{match_id}-trade"),),
            ),
            MarketBacktestData(
                market_id=f"{match_id}-market-0-0", market_key="0-0",
                market_label="0-0", outcome_label="Yes",
                token_id=f"{match_id}-token-0-0", settlement_value=0.0,
                min_tick_size=0.001,
                prices=(PricePoint(match_kickoff - timedelta(minutes=60), 0.2),),
            ),
            MarketBacktestData(
                market_id=f"{match_id}-market-2.5", market_key="2.5",
                market_label="O/U 2.5", outcome_label="Over",
                token_id=f"{match_id}-token-2.5-over", settlement_value=0.0,
                min_tick_size=0.001,
                prices=(PricePoint(match_kickoff - timedelta(minutes=30), 0.3),),
                trades=(TradePoint(match_kickoff - timedelta(minutes=20), 0.6,
                                   "BUY", 100.0, f"{match_id}-total-trade"),),
            ),
        ),
    )

class FakeService:
    def load_competitions(self, *, now, force=False):
        return [CompetitionInfo(
            series_id="11433", sport_code="fifwc", title="FIFA World Cup",
            slug="soccer-fifwc", season_start=datetime(2026, 6, 11, tzinfo=UTC),
            active=True, updated_at=now,
        )]

    def fetch_dataset(self, config, *, now):
        st.session_state["fake_sync_calls"] += 1
        st.session_state["last_strategy_mode"] = config.strategy_mode
        st.session_state["last_selected_legs"] = tuple(
            (leg.key, leg.outcome_label, leg.take_profit_percentage)
            for leg in config.selected_legs
        )
        st.session_state["last_total_stake"] = config.total_match_stake
        report = SyncReport(
            discovered_matches=1, updated_matches=0,
            downloaded_price_points=0,
            failed_tokens=0, failed_batches=0,
        )
        return StrategyDataset(
            scope_key=sync_scope_key(config),
            matches=(
                make_match("match-1", "Brazil vs. Norway", kickoff),
                make_match("match-2", "France vs. Spain", kickoff + timedelta(days=1)),
            ),
            report=report,
            open_matches=0,
        )

render_strategy_page(FakeService(), now_provider=lambda: now)
'''


def test_strategy_page_renders_live_sync_diagnostics():
    script = _strategy_results_script().replace(
        "StrategyDataset, SyncReport, sync_scope_key",
        "StrategyDataset, SyncProgressEvent, SyncReport, sync_scope_key",
    ).replace(
        "def fetch_dataset(self, config, *, now):",
        '''def fetch_dataset(self, config, *, now, progress=None):
        if progress is None:
            raise RuntimeError("missing progress callback")
        progress(SyncProgressEvent(
            phase="match_detail", message="第 1 / 1 场：正在获取官方盘口详情",
            match_index=1, match_total=1,
        ))
        progress(SyncProgressEvent(
            phase="complete", message="同步完成，共处理 1 场比赛",
            match_index=1, match_total=1,
        ))''',
    )
    app = AppTest.from_string(script, default_timeout=10).run()
    app.multiselect[0].set_value([app.multiselect[0].options[0]])
    app.run()

    _by_label(app.button, "同步并回测").click()
    app.run()

    assert not app.exception
    statuses = app.get("status")
    assert statuses
    assert statuses[0].state == "complete"
    assert statuses[0].label == "同步完成，共处理 1 场比赛"
    assert statuses[0].proto.expanded is False
    assert app.get("progress")
    assert any(
        "第 1 / 1 场：正在获取官方盘口详情" in item.value
        for item in app.markdown
    )
    assert any(
        "第 1 / 1 场：正在获取官方盘口详情" in child.value
        for child in statuses[0].children.values()
    )


def test_sync_progress_uses_completed_count_and_never_regresses_on_stage_events():
    completed, value = _advance_sync_progress(
        SyncProgressEvent(
            phase="match_complete",
            message="third match completed first",
            match_index=3,
            match_total=6,
            completed_matches=1,
        ),
        completed_matches=0,
    )
    completed, stage_value = _advance_sync_progress(
        SyncProgressEvent(
            phase="price_history",
            message="first match is still fetching",
            match_index=1,
            match_total=6,
            completed_matches=0,
        ),
        completed_matches=completed,
    )

    assert completed == 1
    assert value == 1 / 6
    assert stage_value == value


def test_sync_progress_accepts_legacy_session_event_without_completed_count():
    legacy_event = SimpleNamespace(match_total=6)

    completed, value = _advance_sync_progress(
        legacy_event,
        completed_matches=2,
    )

    assert completed == 2
    assert value == 2 / 6


def test_strategy_page_keeps_single_backtest_and_grid_as_separate_actions():
    app = AppTest.from_string(_strategy_results_script(), default_timeout=10).run()
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    app.run()

    assert [button.label for button in app.button[:2]] == [
        "同步并回测",
        "运行网格测试",
    ]
    assert not app.get("plotly_chart")

    _by_label(app.button, "同步并回测").click()
    app.run()

    assert not app.exception
    assert app.session_state["fake_sync_calls"] == 1
    assert len(app.get("plotly_chart")) == 1
    assert not any("止盈系数网格测试" in item.value for item in app.markdown)

    _by_label(app.button, "运行网格测试").click()
    app.run()

    assert app.session_state["fake_sync_calls"] == 1
    assert len(app.get("plotly_chart")) == 1
    assert any("止盈系数网格测试" in item.value for item in app.markdown)
    assert not any("按赛事统计" in item.value for item in app.markdown)


def test_totals_page_grid_action_auto_syncs_and_only_renders_the_grid():
    app = AppTest.from_string(_strategy_results_script(), default_timeout=10).run()
    _by_label(app.radio, "策略类型").set_value("总球数")
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    app.run()

    _by_label(app.button, "运行网格测试").click()
    app.run()

    assert not app.exception
    assert app.session_state["fake_sync_calls"] == 1
    assert len(app.get("plotly_chart")) == 1
    assert any("止盈系数网格测试" in item.value for item in app.markdown)
    assert not any("按赛事统计" in item.value for item in app.markdown)


def test_take_profit_change_invalidates_backtest_but_reuses_synced_data():
    app = AppTest.from_string(_strategy_results_script(), default_timeout=10).run()
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    app.run()

    _by_label(app.button, "同步并回测").click()
    app.run()
    assert app.session_state["fake_sync_calls"] == 1
    assert len(app.get("plotly_chart")) == 1

    _by_label(app.number_input, "1-1 止盈（%）").set_value(400.0)
    app.run()

    assert app.session_state["fake_sync_calls"] == 1
    assert not app.get("plotly_chart")
    assert any("配置已更改" in item.value for item in app.info)

    _by_label(app.button, "同步并回测").click()
    app.run()

    assert app.session_state["fake_sync_calls"] == 1
    assert len(app.get("plotly_chart")) == 1


def test_take_profit_change_does_not_invalidate_the_grid_result():
    app = AppTest.from_string(_strategy_results_script(), default_timeout=10).run()
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    app.run()

    _by_label(app.button, "运行网格测试").click()
    app.run()
    assert app.session_state["fake_sync_calls"] == 1
    assert any("止盈系数网格测试" in item.value for item in app.markdown)

    _by_label(app.number_input, "1-1 止盈（%）").set_value(400.0)
    app.run()

    assert app.session_state["fake_sync_calls"] == 1
    assert len(app.get("plotly_chart")) == 1
    assert any("止盈系数网格测试" in item.value for item in app.markdown)


def test_average_stake_change_invalidates_grid_but_reuses_synced_data():
    app = AppTest.from_string(_strategy_results_script(), default_timeout=10).run()
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    app.run()

    _by_label(app.button, "运行网格测试").click()
    app.run()
    assert app.session_state["fake_sync_calls"] == 1
    assert len(app.get("plotly_chart")) == 1

    _by_label(app.number_input, "平均每盘口腿投入（$）").set_value(20.0)
    app.run()

    assert app.session_state["fake_sync_calls"] == 1
    assert not app.get("plotly_chart")
    assert any("配置已更改" in item.value for item in app.info)

    _by_label(app.button, "运行网格测试").click()
    app.run()

    assert app.session_state["fake_sync_calls"] == 1
    assert len(app.get("plotly_chart")) == 1


def test_exact_score_page_warns_when_the_legal_cap_is_below_grid_start():
    script = _strategy_results_script().replace(
        "min_tick_size=0.001,",
        "min_tick_size=0.01,",
        1,
    ).replace(
        "PricePoint(match_kickoff - timedelta(minutes=30), 0.3)",
        "PricePoint(match_kickoff - timedelta(minutes=30), 0.999)",
        1,
    )
    app = AppTest.from_string(script, default_timeout=10).run()
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    app.run()

    _by_label(app.button, "运行网格测试").click()
    app.run()

    assert not app.exception
    assert any("低于网格起点 101%" in item.value for item in app.warning)
    assert not app.get("plotly_chart")


def test_strategy_page_exposes_seventeen_scores_linked_budgets_and_long_results():
    app = AppTest.from_string(_strategy_results_script(), default_timeout=10).run()

    assert not app.exception
    assert [item.label for item in app.multiselect] == ["赛事"]
    assert app.multiselect[0].value == []
    assert [item.label for item in app.radio[:3]] == [
        "策略类型",
        "资金策略",
        "日期范围",
    ]
    outcome_radios = [item for item in app.radio if item.label.endswith(" 方向")]
    assert len(outcome_radios) == 17
    assert all(item.value == "Yes" for item in outcome_radios)
    assert len(app.checkbox) == 17
    score_rows = []
    for item in app.get("flex_container"):
        columns = list(item.children.values())
        if [child.type for child in columns] != ["column", "column", "column"]:
            continue
        nested_types = [
            [grandchild.type for grandchild in column.children.values()]
            for column in columns
        ]
        if nested_types == [["checkbox"], ["radio"], ["number_input"]]:
            score_rows.append(item)
    assert len(score_rows) == 17
    assert {item.label for item in app.checkbox if item.value} == {"1-1"}
    assert _by_label(app.checkbox, "其他比分")
    assert any(
        "BUY taker" in item.value
        and "1-tick" in item.value
        and "点差" in item.value
        for item in app.caption
    )
    assert _by_label(app.number_input, "平均每盘口腿投入（$）").value == 10.0
    assert _by_label(app.number_input, "本场总投入（$）").value == 10.0
    assert len([item for item in app.number_input if "止盈" in item.label]) == 17

    average = _by_label(app.number_input, "平均每盘口腿投入（$）")
    average.set_value(12.0)
    app.run()
    assert _by_label(app.number_input, "本场总投入（$）").value == 12.0

    total = _by_label(app.number_input, "本场总投入（$）")
    total.set_value(60.0)
    app.run()
    assert _by_label(app.number_input, "平均每盘口腿投入（$）").value == 60.0

    _by_label(app.checkbox, "0-0").set_value(True)
    _by_label(app.radio, "0-0 方向").set_value("No")
    app.run()
    assert _by_label(app.radio, "0-0 方向").value == "No"
    assert _by_label(app.number_input, "平均每盘口腿投入（$）").value == 60.0
    assert _by_label(app.number_input, "本场总投入（$）").value == 120.0

    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    _by_label(app.radio, "资金策略").set_value("等预期投入")
    app.run()
    assert not app.exception
    assert any("世界杯（FIFA World Cup）" in str(item.options) for item in app.multiselect)

    _by_label(app.button, "同步并回测").click()
    app.run()
    assert app.session_state["fake_sync_calls"] == 1
    assert app.session_state["last_strategy_mode"] == "equal_payout"
    assert app.session_state["last_selected_legs"] == (
        ("0-0", "No", 300.0),
        ("1-1", "Yes", 300.0),
    )
    assert app.session_state["last_total_stake"] == 120.0
    assert "strategy_auto_scope::exact_score" not in app.session_state
    assert len(app.metric) == 8
    assert len(app.dataframe) == 2
    assert len(app.get("plotly_chart")) == 1
    detail_buttons = [button for button in app.button if button.label == "查看明细"]
    assert len(detail_buttons) == 2
    assert all(not button.disabled for button in detail_buttons)
    assert {button.key for button in detail_buttons} == {
        "strategy_match_detail::match-1",
        "strategy_match_detail::match-2",
    }

    _by_label(app.number_input, "1-0 止盈（%）").set_value(400.0)
    app.run()
    assert app.session_state["fake_sync_calls"] == 1

    _by_label(app.radio, "日期范围").set_value("整赛季")
    app.run()
    assert not app.date_input

    _by_label(app.number_input, "本场总投入（$）").set_value(0.0)
    app.run()
    assert not app.exception


def test_strategy_page_opens_the_match_owned_by_the_inline_detail_button():
    app = AppTest.from_string(_strategy_results_script(), default_timeout=10).run()
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    app.run()
    _by_label(app.button, "同步并回测").click()
    app.run()

    second_detail = next(
        button
        for button in app.button
        if button.key == "strategy_match_detail::match-2"
    )
    second_detail.click()
    app.run()

    assert not app.exception
    assert app.session_state["strategy_detail_match_id"] == "match-2"
    assert any("France vs. Spain" in item.value for item in app.markdown)


def test_strategy_page_hides_old_sync_audit_after_outcome_changes():
    app = AppTest.from_string(_strategy_results_script(), default_timeout=10).run()
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    app.run()
    _by_label(app.button, "同步并回测").click()
    app.run()

    assert any(item.value.startswith("官方 API 直取 ") for item in app.caption)
    assert app.metric

    _by_label(app.radio, "1-1 方向").set_value("No")
    app.run()

    assert not any(item.value.startswith("官方 API 直取 ") for item in app.caption)
    assert not app.metric
    assert any("尚未获取官方数据" in item.value for item in app.info)


def test_strategy_page_keeps_partial_results_without_full_auto_refresh():
    script = _strategy_results_script().replace(
        'st.session_state["fake_sync_calls"] += 1\n'
        '        st.session_state["last_strategy_mode"] = config.strategy_mode',
        'st.session_state["fake_sync_calls"] += 1\n'
        '        if st.session_state["fake_sync_calls"] > 1:\n'
        '            raise RuntimeError("refresh failed")\n'
        '        st.session_state["last_strategy_mode"] = config.strategy_mode',
    ).replace(
        "failed_tokens=0, failed_batches=0,",
        "failed_tokens=1, failed_batches=1,",
    )
    app = AppTest.from_string(script, default_timeout=10).run()
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    app.run()
    _by_label(app.button, "同步并回测").click()
    app.run()

    assert app.session_state["fake_sync_calls"] == 1
    assert app.metric
    assert any("官方 API 请求失败" in item.value for item in app.error)

    app.session_state["strategy_last_auto_sync::exact_score"] = datetime(
        2026, 7, 17, 7, 58, tzinfo=UTC
    )
    app.run()

    assert app.session_state["fake_sync_calls"] == 1
    assert "strategy_dataset::exact_score" in app.session_state
    assert "strategy_sync_report::exact_score" in app.session_state
    assert app.metric
    assert any("官方 API 请求失败" in item.value for item in app.error)


def test_strategy_page_clears_results_when_open_match_auto_refresh_fails():
    script = _strategy_results_script().replace(
        'st.session_state["fake_sync_calls"] += 1\n'
        '        st.session_state["last_strategy_mode"] = config.strategy_mode',
        'st.session_state["fake_sync_calls"] += 1\n'
        '        if st.session_state["fake_sync_calls"] > 1:\n'
        '            raise RuntimeError("refresh failed")\n'
        '        st.session_state["last_strategy_mode"] = config.strategy_mode',
    ).replace("open_matches=0,", "open_matches=1,")
    app = AppTest.from_string(script, default_timeout=10).run()
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    app.run()
    _by_label(app.button, "同步并回测").click()
    app.run()

    assert app.session_state["fake_sync_calls"] == 1
    assert app.metric
    assert "strategy_auto_scope::exact_score" in app.session_state

    app.session_state["strategy_last_auto_sync::exact_score"] = datetime(
        2026, 7, 17, 7, 58, tzinfo=UTC
    )
    app.run()

    assert app.session_state["fake_sync_calls"] == 2
    assert "strategy_dataset::exact_score" not in app.session_state
    assert "strategy_sync_report::exact_score" not in app.session_state
    assert not app.metric
    assert any("自动更新失败" in item.value for item in app.warning)


def test_strategy_page_invalidates_results_when_open_match_refresh_succeeds():
    script = _strategy_results_script().replace(
        "open_matches=0,",
        'open_matches=1 if st.session_state["fake_sync_calls"] == 1 else 0,',
    ).replace(
        'matches=(\n'
        '                make_match("match-1", "Brazil vs. Norway", kickoff),\n'
        '                make_match("match-2", "France vs. Spain", kickoff + timedelta(days=1)),\n'
        '            ),',
        'matches=(make_match(\n'
        '                f"match-{st.session_state[\'fake_sync_calls\']}",\n'
        '                f"Call {st.session_state[\'fake_sync_calls\']}",\n'
        '                kickoff,\n'
        '            ),),',
    )
    app = AppTest.from_string(script, default_timeout=10).run()
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    app.run()
    _by_label(app.button, "同步并回测").click()
    app.run()

    assert app.session_state["fake_sync_calls"] == 1
    assert any(
        button.key == "strategy_match_detail::match-1"
        for button in app.button
    )

    app.session_state["strategy_last_auto_sync::exact_score"] = datetime(
        2026, 7, 17, 7, 58, tzinfo=UTC
    )
    app.run()

    assert app.session_state["fake_sync_calls"] == 2
    assert "strategy_auto_scope::exact_score" not in app.session_state
    assert not app.metric
    assert any("数据已准备" in item.value for item in app.info)
    assert not any(
        button.key == "strategy_match_detail::match-1"
        for button in app.button
    )
