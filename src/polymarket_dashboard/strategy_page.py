"""Streamlit page for persistent multi-competition strategy backtesting."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from .backtest import BacktestConfig, BacktestReport, MatchBacktestData, run_backtest
from .cache import CachedCompetition, CacheStats
from .chart import SHANGHAI
from .strategy_sync import StrategyDataService, SyncReport, sync_scope_key


class StrategyRepository(Protocol):
    def cache_stats(self) -> CacheStats: ...

    def load_backtest_matches(
        self,
        competition_ids: tuple[str, ...],
        *,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> list[MatchBacktestData]: ...

    def count_open_matches(
        self,
        competition_ids: tuple[str, ...],
        *,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> int: ...


def _time_bounds(config: BacktestConfig) -> tuple[datetime | None, datetime | None]:
    if config.date_mode == "season":
        return None, None
    assert config.start_date is not None
    assert config.end_date is not None
    start = datetime.combine(config.start_date, datetime.min.time(), tzinfo=SHANGHAI)
    end = datetime.combine(
        config.end_date + timedelta(days=1), datetime.min.time(), tzinfo=SHANGHAI
    ) - timedelta(microseconds=1)
    return start.astimezone(UTC), end.astimezone(UTC)


def _sync_caption(report: SyncReport) -> str:
    return (
        f"发现 {report.discovered_matches} 场 · 缓存命中 {report.cached_matches} 场 · "
        f"更新 {report.updated_matches} 场 · 下载 {report.downloaded_price_points:,} 个价格点 · "
        f"API 新增量 {report.new_price_points:,} 个 · 冻结 {report.frozen_matches} 场 · "
        f"失败批次 {report.failed_batches} 个（{report.failed_tokens} 个 token）"
    )


def _cumulative_figure(report: BacktestReport) -> go.Figure:
    cumulative = 0.0
    x: list[datetime] = []
    y: list[float] = []
    for result in report.matches:
        cumulative += result.pnl
        x.append(result.kickoff.astimezone(SHANGHAI))
        y.append(cumulative)
    figure = go.Figure(
        go.Scatter(x=x, y=y, mode="lines+markers", line={"color": "#0f766e"})
    )
    figure.update_layout(
        title="累计盈亏（理论毛收益）",
        xaxis_title="开赛时间",
        yaxis_title="累计盈亏（$）",
        hovermode="x unified",
        height=360,
        margin={"l": 20, "r": 20, "t": 55, "b": 20},
    )
    return figure


def _competition_frame(report: BacktestReport) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "赛事": item.competition_title,
                "有效比赛": item.matches,
                "1-0 止盈触发率": item.take_profit_hits_1_0 / item.matches * 100,
                "0-1 止盈触发率": item.take_profit_hits_0_1 / item.matches * 100,
                "总盈亏": item.total_pnl,
                "每场平均盈亏": item.average_pnl,
                "平均 ROI": item.average_roi * 100,
            }
            for item in report.competition_summaries
        ]
    )


def _format_time(value: datetime) -> str:
    return value.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M")


def _match_frame(report: BacktestReport) -> pd.DataFrame:
    rows = []
    for result in report.matches:
        legs = {leg.score: leg for leg in result.legs}
        row: dict[str, object] = {
            "开赛时间": _format_time(result.kickoff),
            "赛事": result.competition_title,
            "比赛": result.title,
            "最终比分": result.final_score or "—",
        }
        for score in ("1-0", "0-1"):
            leg = legs[score]
            row.update(
                {
                    f"{score} 买入价": leg.entry_price,
                    f"{score} 目标价": leg.target_price,
                    f"{score} 退出方式": (
                        "止盈" if leg.exit_type == "take_profit" else "结算"
                    ),
                    f"{score} 退出时间": _format_time(leg.exit_time),
                    f"{score} 退出价": leg.exit_price,
                    f"{score} 盈亏": leg.pnl,
                }
            )
        row.update(
            {
                "整场投入": result.invested,
                "整场盈亏": result.pnl,
                "ROI": result.roi * 100,
            }
        )
        rows.append(row)
    return pd.DataFrame(rows)


def _exclusion_frame(report: BacktestReport) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "开赛时间": _format_time(item.kickoff),
                "赛事": item.competition_title,
                "比赛": item.title,
                "排除原因": item.reason,
            }
            for item in report.exclusions
        ]
    )


def _render_summary(report: BacktestReport) -> None:
    summary = report.summary
    first_row = st.columns(4)
    first_row[0].metric("有效比赛", f"{summary.valid_matches:,}")
    first_row[1].metric("排除比赛", f"{summary.excluded_matches:,}")
    first_row[2].metric("总投入", f"${summary.total_invested:,.2f}")
    first_row[3].metric("总盈亏", f"${summary.total_pnl:,.2f}")
    second_row = st.columns(3)
    second_row[0].metric("每场平均盈亏", f"${summary.average_pnl:,.2f}")
    second_row[1].metric("平均 ROI", f"{summary.average_roi:.1%}")
    second_row[2].metric("盈利场次比例", f"{summary.win_rate:.1%}")


def render_strategy_page(
    service: StrategyDataService,
    repository: StrategyRepository,
    *,
    now_provider: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """Render controls, cache status, and locally recomputed backtest results."""
    st.subheader("多赛事精确比分策略回测")
    st.caption(
        "固定买入 1-0 与 0-1 Yes 盘口；结果为不含手续费、点差和滑点的理论毛收益。"
    )
    now = now_provider()
    try:
        competitions = service.load_competitions(now=now)
    except Exception as error:  # noqa: BLE001 - surface catalog failure in the page
        st.error(f"赛事目录加载失败：{error}")
        return
    competition_by_id: dict[str, CachedCompetition] = {
        item.series_id: item for item in competitions
    }
    selected_ids = tuple(
        st.multiselect(
            "赛事",
            options=list(competition_by_id),
            format_func=lambda series_id: competition_by_id[series_id].title,
            help="可选择一个或多个足球赛事。",
        )
    )
    date_choice = st.radio(
        "日期范围", options=("整赛季", "自定义日期"), index=1, horizontal=True
    )
    start_date: date | None = None
    end_date: date | None = None
    if date_choice == "自定义日期":
        chosen = st.date_input(
            "自定义日期区间",
            value=((now - timedelta(days=30)).date(), now.date()),
        )
        if isinstance(chosen, tuple) and len(chosen) == 2:
            start_date, end_date = chosen

    amount_column, one_zero_column, zero_one_column = st.columns(3)
    per_leg_stake = amount_column.number_input(
        "每个比分投入（$）", min_value=0.01, value=10.0, step=1.0
    )
    take_profit_1_0 = one_zero_column.number_input(
        "1-0 止盈（%）", min_value=100.0, value=300.0, step=10.0
    )
    take_profit_0_1 = zero_one_column.number_input(
        "0-1 止盈（%）", min_value=100.0, value=300.0, step=10.0
    )
    config = None
    if selected_ids and (date_choice == "整赛季" or start_date and end_date):
        config = BacktestConfig(
            competition_ids=selected_ids,
            date_mode="season" if date_choice == "整赛季" else "custom",
            start_date=start_date,
            end_date=end_date,
            per_leg_stake=float(per_leg_stake),
            take_profit_percent_1_0=float(take_profit_1_0),
            take_profit_percent_0_1=float(take_profit_0_1),
        )

    sync_clicked = st.button("同步并回测", type="primary")
    if sync_clicked:
        if config is None:
            st.warning("请至少选择一个赛事，并提供完整日期范围。")
        else:
            try:
                with st.spinner("正在补齐本地缓存…"):
                    sync_report = service.sync(config, now=now)
                st.session_state["strategy_sync_report"] = sync_report
                sync_start, sync_end = _time_bounds(config)
                if repository.count_open_matches(
                    config.competition_ids,
                    start_time=sync_start,
                    end_time=sync_end,
                ):
                    st.session_state["strategy_auto_scope"] = sync_scope_key(config)
                    st.session_state["strategy_last_auto_sync"] = now
                else:
                    st.session_state.pop("strategy_auto_scope", None)
                    st.session_state.pop("strategy_last_auto_sync", None)
            except Exception as error:  # noqa: BLE001 - keep cached analysis available
                st.error(f"同步失败：{error}")

    sync_report = st.session_state.get("strategy_sync_report")
    if isinstance(sync_report, SyncReport):
        st.caption(_sync_caption(sync_report))
    stats = repository.cache_stats()
    st.caption(
        f"本地缓存：{stats.competitions:,} 个赛事 · {stats.matches:,} 场比赛 · "
        f"{stats.frozen_matches:,} 场已冻结 · {stats.price_points:,} 个价格点"
    )

    @st.fragment(run_every="60s")
    def refresh_open_matches() -> None:
        if config is None:
            return
        if st.session_state.get("strategy_auto_scope") != sync_scope_key(config):
            return
        refresh_start, refresh_end = _time_bounds(config)
        if not repository.count_open_matches(
            config.competition_ids,
            start_time=refresh_start,
            end_time=refresh_end,
        ):
            st.session_state.pop("strategy_auto_scope", None)
            st.session_state.pop("strategy_last_auto_sync", None)
            return
        last_sync = st.session_state.get("strategy_last_auto_sync")
        refresh_now = now_provider()
        if isinstance(last_sync, datetime) and refresh_now - last_sync < timedelta(seconds=55):
            return
        try:
            report = service.sync(config, now=refresh_now)
            st.session_state["strategy_sync_report"] = report
            st.session_state["strategy_last_auto_sync"] = refresh_now
            st.caption(f"自动更新：{_sync_caption(report)}")
        except Exception as error:  # noqa: BLE001 - retain prior cache on refresh failures
            st.warning(f"自动更新失败，继续使用已有缓存：{error}")

    refresh_open_matches()

    if config is None:
        st.info("选择赛事后即可读取本地缓存；点击“同步并回测”补齐缺失数据。")
        return
    start_time, end_time = _time_bounds(config)
    matches = repository.load_backtest_matches(
        config.competition_ids,
        start_time=start_time,
        end_time=end_time,
    )
    report = run_backtest(matches, config)
    if not report.matches and not report.exclusions:
        st.info("当前范围还没有可回测的已结束比赛，请先同步数据。")
        return

    _render_summary(report)
    st.markdown("#### 按赛事统计")
    st.dataframe(
        _competition_frame(report),
        hide_index=True,
        width="stretch",
        column_config={
            "1-0 止盈触发率": st.column_config.NumberColumn(format="%.1f%%"),
            "0-1 止盈触发率": st.column_config.NumberColumn(format="%.1f%%"),
            "总盈亏": st.column_config.NumberColumn(format="$%.2f"),
            "每场平均盈亏": st.column_config.NumberColumn(format="$%.2f"),
            "平均 ROI": st.column_config.NumberColumn(format="%.1f%%"),
        },
    )
    st.plotly_chart(_cumulative_figure(report), width="stretch")
    st.markdown("#### 逐场明细")
    st.dataframe(_match_frame(report), hide_index=True, width="stretch")
    if report.exclusions:
        st.markdown("#### 数据不足与排除场次")
        st.dataframe(_exclusion_frame(report), hide_index=True, width="stretch")
