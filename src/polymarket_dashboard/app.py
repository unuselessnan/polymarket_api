"""Streamlit entry point for the football market dashboard."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial

import pandas as pd
import streamlit as st

from polymarket_dashboard.api import ClobClient, DataApiClient, GammaClient
from polymarket_dashboard.archive.service import ArchiveLoadResult, MatchArchiveService
from polymarket_dashboard.chart import SHANGHAI, build_probability_figure
from polymarket_dashboard.cross_market.page import CrossMarketApiClient, render_cross_market_page
from polymarket_dashboard.dashboard import (
    build_market_series,
    choose_default_group,
    choose_default_market_type,
    default_selected_market_ids,
    history_window,
    markets_for_type,
)
from polymarket_dashboard.diagnostics import configure_runtime_logging
from polymarket_dashboard.history import HistoryFetchResult, fetch_price_histories
from polymarket_dashboard.interactive_chart import render_interactive_chart
from polymarket_dashboard.match_browser_page import render_match_browser_page
from polymarket_dashboard.models import EventGroup, MarketSeries, ResolvedMatch
from polymarket_dashboard.recent_openings_page import render_recent_openings_page
from polymarket_dashboard.resolver import discover_related_events, resolve_match_reference
from polymarket_dashboard.strategy_page import render_strategy_page
from polymarket_dashboard.strategy_sync import CompetitionCatalogCache, StrategyDataService
from polymarket_dashboard.trades import TradeFetchResult, fetch_trade_histories
from polymarket_dashboard.ui_state import SelectionAction, update_selection

HistoryLoader = Callable[[list[MarketSeries], int, int, bool], HistoryFetchResult]
PAGE_OPTIONS = ("最新开盘", "单场盘口", "策略回测", "跨平台套利")


PAGE_STYLES = """
<style>
:root { --accent: #0f766e; --accent-dark: #115e59; --ink: #172033; --muted: #64748b;
    --line: #dbe4ea; --surface: #ffffff; }
html, body, [class*="css"] { font-family: Geist, Satoshi, "Segoe UI", sans-serif; }
.stApp { background: #f8fafc; color: var(--ink); }
.block-container { max-width: 1480px; padding-top: 2.25rem; padding-bottom: 4rem; }
.dashboard-kicker { color: var(--accent); font-size: .78rem; font-weight: 700;
    letter-spacing: .12em; text-transform: uppercase; }
.dashboard-title { color: var(--ink); font-size: clamp(2rem, 4vw, 3.75rem); line-height: 1.02;
    letter-spacing: -.045em; font-weight: 680; max-width: 850px; margin: .75rem 0 1rem; }
.dashboard-copy { color: var(--muted); max-width: 720px; font-size: 1rem; line-height: 1.75;
    margin-bottom: 2rem; }
.stButton > button { border-radius: .6rem; min-height: 2.65rem; font-weight: 650;
    transition: transform .18s ease, background .18s ease, border-color .18s ease; }
.stButton > button[kind="primary"] { border: 1px solid var(--accent); background: var(--accent);
    color: white; }
.stButton > button:hover { border-color: var(--accent-dark); color: var(--accent-dark); }
.stButton > button[kind="primary"]:hover { background: var(--accent-dark); color: white; }
.stButton > button:active { transform: translateY(1px) scale(.99); }
[data-testid="stTextInput"] input, [data-testid="stSelectbox"] > div > div,
[data-testid="stMultiSelect"] > div > div { border-radius: .6rem; border-color: #cbd5e1; }
[data-testid="stAlert"] { border-radius: .7rem; }
.empty-rule { border-top: 1px solid var(--line); margin-top: 2.5rem; padding-top: 1.5rem;
    color: var(--muted); }
.match-heading { display: flex; align-items: end; justify-content: space-between; gap: 2rem;
    border-top: 1px solid var(--line); padding-top: 2rem; margin-top: 2rem; }
.match-heading h2 { color: var(--ink); letter-spacing: -.035em; font-size: 2rem; margin: 0; }
.match-heading p { color: var(--muted); margin: .45rem 0 0; }
.status-pill { color: var(--accent-dark); background: #e6f3f1; border: 1px solid #b8dcd7;
    border-radius: 999px; padding: .45rem .8rem; font-size: .82rem; font-weight: 700; }
.match-summary { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr));
    border-top: 1px solid var(--line); border-bottom: 1px solid var(--line);
    margin: 1.5rem 0 2rem; }
.summary-item { padding: 1.15rem 1rem; border-right: 1px solid var(--line); }
.summary-item:last-child { border-right: 0; }
.summary-label { color: var(--muted); font-size: .75rem; letter-spacing: .08em;
    text-transform: uppercase; }
.summary-value { color: var(--ink); font-family: "JetBrains Mono", "Cascadia Mono", monospace;
    font-size: 1.05rem; font-weight: 650; margin-top: .35rem; overflow-wrap: anywhere; }
.section-title { color: var(--ink); font-size: 1.15rem; font-weight: 700; margin: 1.8rem 0 .3rem; }
.section-help { color: var(--muted); font-size: .88rem; margin-bottom: 1rem; }
.skeleton { min-height: 150px; border-radius: 1rem; border: 1px solid #e2e8f0;
    background: #edf2f6; animation: skeleton-pulse 1.1s ease-in-out infinite alternate; }
@keyframes skeleton-pulse { from { opacity: .48; } to { opacity: 1; } }
@media (max-width: 900px) {
    .match-summary { grid-template-columns: 1fr 1fr; }
    .summary-item { border-bottom: 1px solid var(--line); }
    .match-heading { align-items: start; flex-direction: column; }
}
</style>
"""


def _format_time(value: datetime | None) -> str:
    if value is None:
        return "—"
    return value.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M")


def _status_text(match: ResolvedMatch) -> str:
    if match.root_event.ended or match.root_event.closed:
        return "已结束"
    if match.root_event.start_time and match.root_event.start_time <= datetime.now(UTC):
        return "进行中"
    return "未开始"


def _apply_selection(
    selection_key: str,
    available: tuple[str, ...],
    action: SelectionAction,
    target_key: str,
) -> None:
    current = tuple(st.session_state.get(selection_key, ()))
    picked = tuple(st.session_state.get(target_key, ()))
    st.session_state[selection_key] = list(
        update_selection(
            current=current,
            available=available,
            action=action,
            picked=picked,
        )
    )


def _market_rows(
    group: EventGroup,
    result: HistoryFetchResult,
    *,
    outcome_label: str,
    market_type: str,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for market in markets_for_type(group, market_type):
        outcome_indexes = [
            index
            for index, label in enumerate(market.outcomes)
            if label.strip().casefold() == outcome_label.strip().casefold()
            and index in market.available_outcome_indexes
        ]
        outcome_index = outcome_indexes[0] if len(outcome_indexes) == 1 else None
        token_id = (
            market.token_ids[outcome_index]
            if outcome_index is not None and outcome_index < len(market.token_ids)
            else None
        )
        display_label = (
            market.to_series(
                outcome_index,
                event_id=group.id,
                event_title=group.title,
            ).label
            if outcome_index is not None
            else f"{market.label} · {outcome_label}"
        )
        points = result.histories.get(token_id, ()) if token_id else ()
        quality = result.quality.get(token_id or "")
        probability = points[-1].probability * 100 if points else None
        completeness = (
            quality.accepted_points / quality.expected_minutes
            if quality is not None and quality.expected_minutes
            else None
        )
        rows.append(
            {
                "Market ID": market.id,
                "Token": token_id,
                "盘口": display_label,
                "方向": outcome_label,
                "类型": market.market_type,
                "Outcomes": " / ".join(market.outcomes),
                "成交量": market.volume,
                "官方历史最新概率": probability,
                "状态": "已结束" if market.closed else "交易中",
                "来源": quality.source if quality is not None else None,
                "有效分钟": quality.accepted_points if quality is not None else 0,
                "过滤 50% 点": (
                    quality.rejected_neutral_points if quality is not None else 0
                ),
                "缺失分钟": quality.missing_minutes if quality is not None else None,
                "分钟完整率": completeness,
                "历史数据": (
                    f"{len(points):,} 点"
                    if points
                    else market.unavailable_reason
                    or result.failures.get(token_id or "")
                    or "暂无历史"
                ),
            }
        )
    return rows


def render_dashboard(
    match: ResolvedMatch,
    groups: list[EventGroup],
    *,
    history_loader: HistoryLoader,
) -> None:
    """Render the loaded-match dashboard independently from network resolution."""
    market_count = sum(len(group.markets) for group in groups)
    status = _status_text(match)
    st.markdown(
        f"""
        <div class="match-heading">
          <div><h2>{match.root_event.title}</h2><p>同场盘口已按事件组与市场类型整理</p></div>
          <div class="status-pill">{status}</div>
        </div>
        <div class="match-summary">
          <div class="summary-item"><div class="summary-label">gameId</div>
            <div class="summary-value">{match.game_id}</div></div>
          <div class="summary-item"><div class="summary-label">开赛时间</div>
            <div class="summary-value">{_format_time(match.root_event.start_time)}</div></div>
          <div class="summary-item"><div class="summary-label">最终比分</div>
            <div class="summary-value">{match.score or '—'}</div></div>
          <div class="summary-item"><div class="summary-label">盘口规模</div>
            <div class="summary-value">{len(groups)} 组 / {market_count} 个</div></div>
          <div class="summary-item"><div class="summary-label">总成交量</div>
            <div class="summary-value">${match.root_event.volume:,.0f}</div></div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if not groups:
        st.info("该场比赛没有通过质量规则的 outcome token，不显示盘口或参与计算。")
        return

    default_group = choose_default_group(groups)
    group_key = f"group::{match.root_event.id}"
    if group_key not in st.session_state:
        st.session_state[group_key] = default_group.id
    group_by_id = {group.id: group for group in groups}
    selected_group_id = st.selectbox(
        "盘口组",
        options=list(group_by_id),
        format_func=lambda event_id: group_by_id[event_id].title,
        key=group_key,
    )
    group = group_by_id[selected_group_id]

    market_types = sorted({market.market_type for market in group.markets})
    type_key = f"type::{group.id}"
    if type_key not in st.session_state:
        st.session_state[type_key] = choose_default_market_type(group)
    selected_type = st.selectbox(
        "盘口类型",
        options=market_types,
        key=type_key,
        help="含多类盘口的事件组默认选择总成交量最高的类型。",
    )

    markets = markets_for_type(group, selected_type)
    official_outcomes = {
        label.strip().casefold(): label.strip()
        for market in markets
        for label in market.outcomes
        if label.strip()
    }
    preferred = (
        ("Over", "Under")
        if selected_type == "totals"
        else (("Yes", "No") if selected_type == "soccer_exact_score" else ())
    )
    outcome_options = tuple(
        official_outcomes[label.casefold()]
        for label in preferred
        if label.casefold() in official_outcomes
    ) or tuple(official_outcomes.values())
    if not outcome_options:
        st.error("所选盘口类型没有可用的官方 outcome。")
        return
    outcome_label = st.radio(
        "结果方向",
        options=outcome_options,
        horizontal=True,
        key=f"outcome::{group.id}::{selected_type}",
        help="按 Gamma 官方 outcome 名称选择；每个盘口会独立解析对应 token。",
    )

    available = tuple(market.id for market in markets)
    market_labels = {
        market.id: f"{market.label} · {outcome_label}" for market in markets
    }
    selection_key = f"selection::{group.id}::{selected_type}"
    target_key = f"targets::{group.id}::{selected_type}"
    if selection_key not in st.session_state:
        st.session_state[selection_key] = list(
            default_selected_market_ids(markets, selected_type)
        )
    if target_key not in st.session_state:
        st.session_state[target_key] = []

    st.markdown('<div class="section-title">曲线选择</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="section-help">多选框可直接搜索；图例单击隐藏，双击仅显示一条曲线。</div>',
        unsafe_allow_html=True,
    )
    st.multiselect(
        "显示盘口",
        options=list(available),
        format_func=lambda market_id: market_labels[market_id],
        key=selection_key,
    )
    st.multiselect(
        "批量操作对象",
        options=list(available),
        format_func=lambda market_id: market_labels[market_id],
        key=target_key,
        help="选择若干盘口后，可只显示这些盘口或把它们屏蔽。",
    )

    action_columns = st.columns(5)
    actions: tuple[tuple[str, SelectionAction], ...] = (
        ("全选", "select_all"),
        ("清空", "clear"),
        ("反选", "invert"),
        ("仅显示操作对象", "only"),
        ("屏蔽操作对象", "hide"),
    )
    for column, (label, action) in zip(action_columns, actions, strict=True):
        with column:
            st.button(
                label,
                key=f"action::{action}::{group.id}::{selected_type}",
                use_container_width=True,
                on_click=_apply_selection,
                args=(selection_key, available, action, target_key),
            )

    selected_market_ids = tuple(st.session_state.get(selection_key, ()))
    selected_series = build_market_series(
        group,
        market_type=selected_type,
        selected_market_ids=selected_market_ids,
        outcome_label=outcome_label,
    )

    match_terminal = match.root_event.closed or match.root_event.ended
    run_every = None if match_terminal else "60s"

    @st.fragment(run_every=run_every)
    def render_history_panel() -> None:
        lifecycle_start = None
        lifecycle_end = None
        if not selected_market_ids:
            st.info("当前没有显示中的盘口。使用全选或在多选框中添加盘口。")
            result = HistoryFetchResult(histories={}, failures={})
        else:
            window = history_window(
                group,
                selected_market_ids=selected_market_ids,
                now=datetime.now(UTC),
                kickoff=match.root_event.start_time,
                finished=match.root_event.finished_time,
                match_closed=match_terminal,
            )
            if window is None:
                st.info("比赛尚未进入开赛前 30 分钟的数据窗口。")
                result = HistoryFetchResult(histories={}, failures={})
            else:
                start_ts, end_ts = window
                lifecycle_start = datetime.fromtimestamp(start_ts, tz=UTC)
                lifecycle_end = datetime.fromtimestamp(end_ts, tz=UTC)
                result = history_loader(
                    selected_series,
                    start_ts,
                    end_ts,
                    match_terminal,
                )
                if result.failures:
                    st.warning(
                        f"{len(result.failures)} 条曲线加载失败；其余历史仍正常显示。"
                    )

        figure = build_probability_figure(
            selected_series,
            result,
            kickoff=match.root_event.start_time,
            finished=match.root_event.finished_time,
            lifecycle_start=lifecycle_start,
            lifecycle_end=lifecycle_end,
            match_title=match.root_event.title,
        )
        st.caption(
            "点击图表后可使用 ← / → 平移；滚轮缩放，鼠标左键拖动。"
        )
        render_interactive_chart(
            figure,
            chart_id=f"probability-{group.id}-{outcome_label}",
        )

        st.markdown('<div class="section-title">盘口明细</div>', unsafe_allow_html=True)
        rows = _market_rows(
            group,
            result,
            outcome_label=outcome_label,
            market_type=selected_type,
        )
        frame = pd.DataFrame(rows)
        st.dataframe(
            frame,
            hide_index=True,
            use_container_width=True,
            column_config={
                "成交量": st.column_config.NumberColumn(format="$%.2f"),
                "官方历史最新概率": st.column_config.NumberColumn(format="%.1f%%"),
                "分钟完整率": st.column_config.NumberColumn(format="%.1f%%"),
            },
        )

    render_history_panel()


@st.cache_resource
def _gamma_client() -> GammaClient:
    return GammaClient()


@st.cache_resource
def _clob_client() -> ClobClient:
    return ClobClient()


@st.cache_resource
def _data_api_client() -> DataApiClient:
    return DataApiClient()


@st.cache_resource
def _archive_service() -> MatchArchiveService:
    return MatchArchiveService(_clob_client(), _data_api_client())


@st.cache_resource
def _competition_catalog() -> CompetitionCatalogCache:
    return CompetitionCatalogCache(_gamma_client())


@st.cache_resource
def _cross_market_api() -> CrossMarketApiClient:
    return CrossMarketApiClient()


def _build_strategy_service() -> StrategyDataService:
    return StrategyDataService(
        _gamma_client(),
        partial(_strategy_history_loader, client=_clob_client()),
        partial(_trade_loader, client=_data_api_client()),
        archive_service=_archive_service(),
        competition_catalog=_competition_catalog(),
    )


def _strategy_service() -> StrategyDataService:
    key = "strategy_direct_api_service"
    cached = st.session_state.get(key)
    if (
        not isinstance(cached, StrategyDataService)
        or getattr(cached, "max_workers", None)
        != StrategyDataService.default_max_workers
    ):
        st.session_state[key] = _build_strategy_service()
    return st.session_state[key]


def _history_loader(
    series: list[MarketSeries], start_ts: int, end_ts: int, _closed: bool
) -> HistoryFetchResult:
    return fetch_price_histories(
        series,
        start_ts=start_ts,
        end_ts=end_ts,
        fidelity=1,
        client=_clob_client(),
    )


def _dashboard_history_loader(
    series: list[MarketSeries], start_ts: int, end_ts: int, closed: bool
) -> HistoryFetchResult:
    archived = st.session_state.get("match_browser_archive_result")
    if not isinstance(archived, ArchiveLoadResult):
        return _history_loader(series, start_ts, end_ts, closed)
    token_ids = {item.token_id for item in series}
    start = datetime.fromtimestamp(start_ts, tz=UTC)
    end = datetime.fromtimestamp(end_ts, tz=UTC)
    stored = archived.bundle.history
    return HistoryFetchResult(
        histories={
            token_id: tuple(
                point
                for point in stored.histories.get(token_id, ())
                if start <= point.timestamp_utc <= end
            )
            for token_id in token_ids
            if token_id in stored.histories
        },
        failures={
            token_id: message
            for token_id, message in stored.failures.items()
            if token_id in token_ids
        },
        failed_batches=stored.failed_batches,
        quality={
            token_id: quality
            for token_id, quality in stored.quality.items()
            if token_id in token_ids
        },
    )


def _strategy_history_loader(
    series: list[MarketSeries],
    start_ts: int,
    end_ts: int,
    _closed: bool,
    *,
    client: ClobClient | None = None,
) -> HistoryFetchResult:
    return fetch_price_histories(
        series,
        start_ts=start_ts,
        end_ts=end_ts,
        fidelity=1,
        client=client or _clob_client(),
    )


def _trade_loader(
    series: tuple[MarketSeries, ...],
    start_ts: int,
    end_ts: int,
    _closed: bool,
    *,
    client: DataApiClient | None = None,
) -> TradeFetchResult:
    return fetch_trade_histories(
        series,
        start_ts=start_ts,
        end_ts=end_ts,
        client=client or _data_api_client(),
    )


def _load_dashboard(
    reference: str, *, numeric_preference: str | None = None
) -> tuple[ResolvedMatch, list[EventGroup]]:
    now = datetime.now(UTC)
    allowed_series_ids = frozenset(
        competition.series_id
        for competition in _strategy_service().load_competitions(now=now)
    )
    match = resolve_match_reference(
        reference,
        _gamma_client(),
        numeric_preference=numeric_preference,  # type: ignore[arg-type]
        allowed_series_ids=allowed_series_ids,
    )
    return match, discover_related_events(match, _gamma_client())


def _render_header() -> None:
    st.markdown(
        '<div class="dashboard-kicker">Market history workspace</div>',
        unsafe_allow_html=True,
    )
    st.markdown(
        '<h1 class="dashboard-title">把一场足球比赛的全部 Polymarket 盘口放在同一条时间轴上</h1>',
        unsafe_allow_html=True,
    )
    st.markdown(
        '<p class="dashboard-copy">选择官方足球赛事与日期范围后查询比赛；'
        "选择一场比赛即可查看同场关联盘口和官方一分钟历史。"
        "Event ID、gameId、slug 和 Polymarket 链接保留在高级查询中。</p>",
        unsafe_allow_html=True,
    )


def main() -> None:
    configure_runtime_logging()
    st.set_page_config(
        page_title="Polymarket 比赛盘口分析",
        page_icon=None,
        layout="wide",
        initial_sidebar_state="collapsed",
    )
    st.markdown(PAGE_STYLES, unsafe_allow_html=True)
    page = st.radio(
        "功能页",
        options=PAGE_OPTIONS,
        horizontal=True,
        label_visibility="collapsed",
    )
    if page == "最新开盘":
        render_recent_openings_page(_gamma_client())
        return
    if page == "跨平台套利":
        render_cross_market_page(_cross_market_api())
        return

    _render_header()
    if page == "策略回测":
        render_strategy_page(_strategy_service())
        return

    render_match_browser_page(
        _strategy_service(),
        _gamma_client(),
        lambda match, groups: render_dashboard(
            match,
            groups,
            history_loader=_dashboard_history_loader,
        ),
        _load_dashboard,
        archive_service=_archive_service(),
    )


if __name__ == "__main__":
    main()
