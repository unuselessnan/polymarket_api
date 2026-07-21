"""Streamlit page for persistent multi-competition strategy backtesting."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import cast

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from .backtest import (
    EXACT_SCORE_KEYS,
    BacktestConfig,
    BacktestReport,
    ExcludedMatch,
    LegResult,
    MarketBacktestData,
    MatchBacktestData,
    MatchResult,
    OutcomeLabel,
    StrategyKind,
    StrategyLegConfig,
    run_backtest,
)
from .chart import SHANGHAI
from .competition_names import competition_display_name
from .strategy_detail_chart import build_market_chart, build_market_overview_chart
from .strategy_sync import (
    CompetitionInfo,
    StrategyDataService,
    StrategyDataset,
    StrategyScope,
    SyncProgressEvent,
    SyncReport,
    TotalsDiscoveryResult,
    sync_scope_key,
    totals_discovery_scope_key,
)

SCORE_ENABLED_KEY = "strategy_score_enabled::"
SCORE_OUTCOME_KEY = "strategy_score_outcome::"
SCORE_TAKE_PROFIT_KEY = "strategy_score_take_profit::"
TOTAL_ENABLED_KEY = "strategy_total_enabled::"
TOTAL_OUTCOME_KEY = "strategy_total_outcome::"
TOTAL_TAKE_PROFIT_KEY = "strategy_total_take_profit::"
STRATEGY_KIND_KEY = "strategy_kind_choice"
PREVIOUS_STRATEGY_KIND_KEY = "strategy_previous_kind"
FUND_STRATEGY_KEY = "strategy_fund_choice"
EXACT_LEG_STATE_KEY = "strategy_exact_leg_state"
TOTALS_LEG_STATE_KEY = "strategy_totals_leg_state"
TOTALS_DISCOVERY_KEY = "strategy_totals_discovery"
TOTALS_SCOPE_KEY = "strategy_totals_active_scope"
DEFAULT_STRATEGY_COMPETITION_ID = "10188"
DEFAULT_STRATEGY_SCORES = ("1-1",)
DEFAULT_STRATEGY_LOOKBACK_DAYS = 365
COMPETITION_SELECTION_KEY = "strategy_competitions"
CUSTOM_DATE_RANGE_KEY = "strategy_custom_date_range"
CUSTOM_DATE_RANGE_STATE_KEY = "strategy_custom_date_range_value"
CENT = Decimal("0.01")
DETAIL_PAGE_SIZE = 4
DETAIL_MATCH_KEY = "strategy_detail_match_id"
DETAIL_PAGE_KEY = "strategy_detail_page"
DETAIL_MARKET_KEY = "strategy_detail_market"
DETAIL_STATE_KEYS = (DETAIL_MATCH_KEY, DETAIL_PAGE_KEY, DETAIL_MARKET_KEY)
MATCH_SUMMARY_HEADERS = (
    "操作",
    "开赛时间",
    "赛事",
    "比赛",
    "最终比分",
    "资金策略",
    "已买入盘口",
    "整场投入",
    "整场盈亏",
    "整场 ROI",
)
MATCH_SUMMARY_WIDTHS = (1.5, 1.6, 1.7, 2.2, 1.0, 1.2, 1.5, 1.0, 1.0, 1.0)


def _advance_sync_progress(
    event: SyncProgressEvent,
    *,
    completed_matches: int,
) -> tuple[int, float]:
    """Advance progress by finished matches, independent of match index order."""
    completed_matches = max(
        completed_matches,
        getattr(event, "completed_matches", 0),
    )
    if event.match_total <= 0:
        return completed_matches, 0.0
    return (
        completed_matches,
        min(1.0, completed_matches / event.match_total),
    )


def _score_label(score: str) -> str:
    return "其他比分" if score == "other" else score


def _market_outcome_label(label: str, outcome_label: OutcomeLabel) -> str:
    return f"{label} · {outcome_label}"


def _money_for_display(value: float | None) -> float | None:
    if value is None:
        return None
    rounded = float(Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP))
    return 0.0 if rounded == 0 else rounded


def _price_for_display(value: float) -> float:
    return round(value, 6)


def _requested_target_price(leg: LegResult) -> float:
    return (
        leg.requested_target_price
        if leg.requested_target_price is not None
        else leg.target_price
    )


def _selected_exact_legs_from_state() -> tuple[StrategyLegConfig, ...]:
    return tuple(
        StrategyLegConfig(
            key=score,
            label=_score_label(score),
            outcome_label=cast(
                OutcomeLabel,
                st.session_state.get(f"{SCORE_OUTCOME_KEY}{score}", "Yes"),
            ),
            take_profit_percentage=float(
                st.session_state.get(f"{SCORE_TAKE_PROFIT_KEY}{score}", 300.0)
            ),
        )
        for score in EXACT_SCORE_KEYS
        if st.session_state.get(f"{SCORE_ENABLED_KEY}{score}", False)
    )


def _selected_totals_legs_from_state(
    discovery: TotalsDiscoveryResult | None,
) -> tuple[StrategyLegConfig, ...]:
    if discovery is None or not discovery.complete:
        return ()
    return tuple(
        StrategyLegConfig(
            key=line.key,
            label=line.label,
            outcome_label=cast(
                OutcomeLabel,
                st.session_state.get(f"{TOTAL_OUTCOME_KEY}{line.key}", "Over"),
            ),
            take_profit_percentage=float(
                st.session_state.get(f"{TOTAL_TAKE_PROFIT_KEY}{line.key}", 300.0)
            ),
        )
        for line in discovery.lines
        if st.session_state.get(f"{TOTAL_ENABLED_KEY}{line.key}", False)
    )


def _active_strategy_kind() -> StrategyKind:
    return (
        "totals"
        if st.session_state.get(STRATEGY_KIND_KEY) == "总球数"
        else "exact_score"
    )


def _selected_legs_from_state() -> tuple[StrategyLegConfig, ...]:
    if _active_strategy_kind() == "exact_score":
        return _selected_exact_legs_from_state()
    discovery = st.session_state.get(TOTALS_DISCOVERY_KEY)
    return _selected_totals_legs_from_state(
        discovery if isinstance(discovery, TotalsDiscoveryResult) else None
    )


def _sync_total_from_average() -> None:
    count = len(_selected_legs_from_state())
    st.session_state["strategy_total_stake"] = round(
        float(st.session_state["strategy_average_stake"]) * count, 2
    )


def _sync_average_from_total() -> None:
    count = len(_selected_legs_from_state())
    if count:
        st.session_state["strategy_average_stake"] = round(
            float(st.session_state["strategy_total_stake"]) / count, 2
        )


def _leg_selection_changed() -> None:
    _sync_total_from_average()


def _snapshot_exact_leg_state() -> None:
    st.session_state[EXACT_LEG_STATE_KEY] = {
        score: (
            bool(st.session_state.get(f"{SCORE_ENABLED_KEY}{score}", False)),
            st.session_state.get(f"{SCORE_OUTCOME_KEY}{score}", "Yes"),
            float(st.session_state.get(f"{SCORE_TAKE_PROFIT_KEY}{score}", 300.0)),
        )
        for score in EXACT_SCORE_KEYS
    }


def _snapshot_totals_leg_state(discovery: TotalsDiscoveryResult) -> None:
    stored = dict(st.session_state.get(TOTALS_LEG_STATE_KEY, {}))
    for line in discovery.lines:
        stored[line.key] = (
            bool(st.session_state.get(f"{TOTAL_ENABLED_KEY}{line.key}", False)),
            st.session_state.get(f"{TOTAL_OUTCOME_KEY}{line.key}", "Over"),
            float(st.session_state.get(f"{TOTAL_TAKE_PROFIT_KEY}{line.key}", 300.0)),
        )
    st.session_state[TOTALS_LEG_STATE_KEY] = stored


def _strategy_kind_changed() -> None:
    previous = st.session_state.get(PREVIOUS_STRATEGY_KIND_KEY, "exact_score")
    st.session_state[f"strategy_finance_state::{previous}"] = (
        st.session_state.get(FUND_STRATEGY_KEY, "等量投入"),
        float(st.session_state.get("strategy_average_stake", 10.0)),
        float(st.session_state.get("strategy_total_stake", 10.0)),
    )
    current = _active_strategy_kind()
    fund, average, total = st.session_state.get(
        f"strategy_finance_state::{current}",
        ("等量投入", 10.0, 10.0),
    )
    st.session_state[FUND_STRATEGY_KEY] = fund
    st.session_state["strategy_average_stake"] = average
    st.session_state["strategy_total_stake"] = total
    st.session_state[PREVIOUS_STRATEGY_KIND_KEY] = current


def _custom_date_range_changed() -> None:
    chosen = st.session_state.get(CUSTOM_DATE_RANGE_KEY)
    if isinstance(chosen, tuple) and len(chosen) == 2:
        st.session_state[CUSTOM_DATE_RANGE_STATE_KEY] = chosen


def _initialize_strategy_state() -> None:
    exact_state = dict(st.session_state.get(EXACT_LEG_STATE_KEY, {}))
    for score in EXACT_SCORE_KEYS:
        enabled, outcome, take_profit = exact_state.get(
            score,
            (score in DEFAULT_STRATEGY_SCORES, "Yes", 300.0),
        )
        st.session_state.setdefault(
            f"{SCORE_ENABLED_KEY}{score}", enabled
        )
        st.session_state.setdefault(f"{SCORE_OUTCOME_KEY}{score}", outcome)
        st.session_state.setdefault(f"{SCORE_TAKE_PROFIT_KEY}{score}", take_profit)
    st.session_state.setdefault(STRATEGY_KIND_KEY, "精确比分")
    st.session_state.setdefault(PREVIOUS_STRATEGY_KIND_KEY, _active_strategy_kind())
    st.session_state.setdefault(FUND_STRATEGY_KEY, "等量投入")
    st.session_state.setdefault("strategy_average_stake", 10.0)
    st.session_state.setdefault(
        "strategy_total_stake",
        10.0 * len(_selected_legs_from_state()),
    )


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
    coverage = (
        (report.expected_minutes - report.missing_minutes) / report.expected_minutes
        if report.expected_minutes
        else 0.0
    )
    return (
        f"官方 API 直取 {report.discovered_matches} 场 · "
        f"有效价格 {report.downloaded_price_points:,} 点 · "
        f"市场原始成交 {report.raw_trade_rows:,} · "
        f"所选 token {report.selected_token_trade_rows:,} · "
        f"有效 BUY {report.downloaded_trade_points:,} · "
        f"忽略 SELL {report.ignored_sell_trade_rows:,} · "
        f"其他 token {report.ignored_other_token_trade_rows:,} · "
        f"成交中性点 {report.rejected_neutral_trade_points:,} · "
        f"价格中性点 {report.rejected_neutral_points:,} · "
        f"分钟完整率 {coverage:.1%} · 失败批次 {report.failed_batches} 个"
        f"（{report.failed_tokens} 个 token，{report.failed_trade_events} 场成交历史）"
    )


def _api_failure_message(report: SyncReport) -> str | None:
    if not (
        report.failed_batches or report.failed_tokens or report.failed_trade_events
    ):
        return None
    return (
        "官方 API 请求失败："
        f"{report.failed_batches} 个价格批次、{report.failed_tokens} 个价格 token、"
        f"{report.failed_trade_events} 场成交历史不可用；失败数据不会回退或参与回测。"
    )


def _needs_auto_retry(report: SyncReport, *, open_matches: int) -> bool:
    return bool(
        open_matches
        or report.failed_tokens
        or report.failed_trade_events
    )


def _cumulative_figure(report: BacktestReport) -> go.Figure:
    cumulative = 0.0
    x: list[datetime] = []
    y: list[float] = []
    for result in report.matches:
        cumulative += result.pnl
        x.append(result.kickoff.astimezone(SHANGHAI))
        y.append(_money_for_display(cumulative) or 0.0)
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
                "止盈腿数": item.take_profit_hits,
                "总腿数": item.take_profit_legs,
                "整体止盈率": item.take_profit_rate * 100,
                "总盈亏": _money_for_display(item.total_pnl),
                "每场平均盈亏": _money_for_display(item.average_pnl),
                "平均 ROI": item.average_roi * 100,
            }
            for item in report.competition_summaries
        ]
    )


def _market_frame(report: BacktestReport) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "赛事": item.competition_title,
                "盘口": item.market_label,
                "方向": item.outcome_label,
                "有效腿数": item.matches,
                "止盈次数": item.take_profit_hits,
                "止盈触发率": item.take_profit_rate * 100,
                "分腿总盈亏": _money_for_display(item.total_pnl),
                "分腿平均盈亏": _money_for_display(item.average_pnl),
            }
            for item in report.market_summaries
        ]
    )


def _format_time(value: datetime) -> str:
    return value.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M")


def _match_detail_frame(report: BacktestReport) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "开赛时间": _format_time(result.kickoff),
                "赛事": result.competition_title,
                "比赛": result.title,
                "最终比分": result.final_score or "—",
                "资金策略": (
                    "等量投入"
                    if result.strategy_mode == "equal_stake"
                    else "等预期投入"
                ),
                "盘口": leg.market_label,
                "方向": leg.outcome_label,
                "实际投入": _money_for_display(leg.stake),
                "购买时间": _format_time(leg.entry_time),
                "购买单价": _price_for_display(leg.entry_price),
                "理论止盈单价": _price_for_display(_requested_target_price(leg)),
                "实际挂单限价": _price_for_display(leg.target_price),
                "退出方式": "止盈" if leg.exit_type == "take_profit" else "结算",
                "退出时间": _format_time(leg.exit_time),
                "实际退出单价": _price_for_display(leg.exit_price),
                "分腿盈亏": _money_for_display(leg.pnl),
                "等预期结算金额": _money_for_display(result.equal_payout_amount),
                "整场投入": _money_for_display(result.invested),
                "整场盈亏": _money_for_display(result.pnl),
                "整场 ROI": result.roi * 100,
            }
            for result in report.matches
            for leg in result.legs
        ]
    )


def _match_summary_record(result: MatchResult) -> dict[str, str | float]:
    return {
        "开赛时间": _format_time(result.kickoff),
        "赛事": result.competition_title,
        "比赛": result.title,
        "最终比分": result.final_score or "—",
        "资金策略": (
            "等量投入" if result.strategy_mode == "equal_stake" else "等预期投入"
        ),
        "已买入盘口": "、".join(
            _market_outcome_label(leg.market_label, leg.outcome_label)
            for leg in result.legs
        ),
        "整场投入": _money_for_display(result.invested) or 0.0,
        "整场盈亏": _money_for_display(result.pnl) or 0.0,
        "整场 ROI": result.roi * 100,
    }


def _match_summary_frame(report: BacktestReport) -> pd.DataFrame:
    return pd.DataFrame([_match_summary_record(result) for result in report.matches])


def _render_match_summary_rows(report: BacktestReport) -> MatchResult | None:
    header = st.columns(MATCH_SUMMARY_WIDTHS)
    for column, label in zip(header, MATCH_SUMMARY_HEADERS, strict=True):
        column.markdown(f"**{label}**")

    requested: MatchResult | None = None
    for result in report.matches:
        values = _match_summary_record(result)
        row = st.container(border=True).columns(MATCH_SUMMARY_WIDTHS)
        if row[0].button(
            "查看明细",
            key=f"strategy_match_detail::{result.match_id}",
            use_container_width=True,
        ):
            requested = result
        row[1].write(values["开赛时间"])
        row[2].write(values["赛事"])
        row[3].write(values["比赛"])
        row[4].write(values["最终比分"])
        row[5].write(values["资金策略"])
        row[6].write(values["已买入盘口"])
        row[7].write(f"${float(values['整场投入']):,.2f}")
        row[8].write(f"${float(values['整场盈亏']):,.2f}")
        row[9].write(f"{float(values['整场 ROI']):.2f}%")
    return requested


def _match_leg_frame(result: MatchResult) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "盘口": leg.market_label,
                "方向": leg.outcome_label,
                "实际投入": _money_for_display(leg.stake),
                "购买时间": _format_time(leg.entry_time),
                "购买单价": _price_for_display(leg.entry_price),
                "理论止盈单价": _price_for_display(_requested_target_price(leg)),
                "实际挂单限价": _price_for_display(leg.target_price),
                "退出方式": "止盈" if leg.exit_type == "take_profit" else "结算",
                "退出时间": _format_time(leg.exit_time),
                "实际退出单价": _price_for_display(leg.exit_price),
                "分腿盈亏": _money_for_display(leg.pnl),
                "等预期结算金额": _money_for_display(result.equal_payout_amount),
            }
            for leg in result.legs
        ]
    )


def _paginated_legs(
    legs: tuple[LegResult, ...], page: int
) -> tuple[tuple[LegResult, ...], int, int]:
    page_count = max(1, (len(legs) + DETAIL_PAGE_SIZE - 1) // DETAIL_PAGE_SIZE)
    current_page = min(max(page, 0), page_count - 1)
    start = current_page * DETAIL_PAGE_SIZE
    return legs[start : start + DETAIL_PAGE_SIZE], current_page, page_count


def _history_quality_caption(market: MarketBacktestData) -> str:
    expected = (
        f"{market.history_expected_minutes:,}"
        if market.history_expected_minutes
        else "—"
    )
    fetched = (
        _format_time(market.history_fetched_at)
        if market.history_fetched_at is not None
        else "—"
    )
    execution_minutes = len(
        {
            int(trade.timestamp_utc.timestamp()) // 60
            for trade in market.trades
            if trade.side == "BUY"
        }
    )
    return (
        f"token {market.token_id} · 来源 {market.history_source} · "
        f"有效点 {len(market.prices):,}/{expected} · "
        f"过滤 50% 点 {market.history_rejected_neutral_points:,} · "
        f"缺失分钟 {market.history_missing_minutes:,} · "
        f"市场原始成交 {market.trade_raw_market_rows:,} · "
        f"所选 token {market.trade_selected_token_rows:,} · "
        f"有效 BUY {market.trade_accepted_buy_rows:,}"
        f"（{execution_minutes:,} 个分钟） · "
        f"忽略 SELL {market.trade_ignored_sell_rows:,} · "
        f"其他 token {market.trade_ignored_other_token_rows:,} · "
        f"成交中性点 {market.trade_rejected_neutral_rows:,} · 获取时间 {fetched}"
    )


def _render_match_detail_content(
    result: MatchResult,
    source: MatchBacktestData,
) -> None:
    st.markdown(f"### {result.title}")
    st.caption(
        f"{result.competition_title} · {_format_time(result.kickoff)} · "
        f"最终比分 {result.final_score or '—'}"
    )

    if source.finished_time is None:
        st.warning("缺少可靠的完场时间，无法绘制完整的买入至完场走势。")
    else:
        markets_by_key = {market.market_key: market for market in source.markets}
        selected_key = st.session_state.get(DETAIL_MARKET_KEY)
        selected_leg = next(
            (leg for leg in result.legs if leg.market_key == selected_key), None
        )
        selected_market = (
            markets_by_key.get(selected_leg.market_key)
            if selected_leg is not None
            else None
        )
        if selected_leg is not None and selected_market is not None:
            st.button(
                "返回总览",
                key=f"strategy_detail_back::{result.match_id}",
                on_click=st.session_state.pop,
                args=(DETAIL_MARKET_KEY,),
            )
            view = build_market_chart(
                selected_market,
                selected_leg,
                kickoff=source.kickoff,
                finished=source.finished_time,
                compact=False,
            )
            st.caption(_history_quality_caption(selected_market))
            st.plotly_chart(
                view.figure,
                width="stretch",
                config={"displaylogo": False, "scrollZoom": True},
                key=(
                    f"strategy_detail_large::{result.match_id}::"
                    f"{selected_leg.market_key}::{selected_leg.outcome_label}"
                ),
            )
            if view.status_code == "limit_filled":
                st.success(view.status_label)
            elif view.status_code in {"curve_only", "unreachable"}:
                st.warning(view.status_label)
            else:
                st.info(view.status_label)
        else:
            if selected_key is not None:
                st.session_state.pop(DETAIL_MARKET_KEY, None)
            st.markdown("#### 组合总览")
            st.caption(
                "每条腿使用独立颜色；实线为 CLOB 分钟参考价，色带为同一分钟内"
                "真实 BUY taker 成交的最低价到最高价，缺失分钟保持断开。"
            )
            st.plotly_chart(
                build_market_overview_chart(
                    source.markets,
                    result.legs,
                    kickoff=source.kickoff,
                    finished=source.finished_time,
                ),
                width="stretch",
                config={"displaylogo": False, "scrollZoom": True},
                key=f"strategy_detail_overview::{result.match_id}",
            )
            st.markdown("#### 单腿图表")
            requested_page = int(st.session_state.get(DETAIL_PAGE_KEY, 0))
            visible_legs, current_page, page_count = _paginated_legs(
                result.legs, requested_page
            )
            st.session_state[DETAIL_PAGE_KEY] = current_page
            for row_start in range(0, len(visible_legs), 2):
                columns = st.columns(2)
                for column, leg in zip(
                    columns, visible_legs[row_start : row_start + 2], strict=False
                ):
                    with column:
                        leg_label = _market_outcome_label(
                            leg.market_label, leg.outcome_label
                        )
                        st.markdown(f"##### {leg_label}")
                        market = markets_by_key.get(leg.market_key)
                        if market is None:
                            st.warning("本次 API 数据中缺少该盘口，无法绘图。")
                        else:
                            view = build_market_chart(
                                market,
                                leg,
                                kickoff=source.kickoff,
                                finished=source.finished_time,
                                compact=True,
                            )
                            st.caption(_history_quality_caption(market))
                            st.plotly_chart(
                                view.figure,
                                width="stretch",
                                config={"displayModeBar": False},
                                key=(
                                    f"strategy_detail_chart::{result.match_id}::"
                                    f"{leg.market_key}::{leg.outcome_label}"
                                ),
                            )
                            st.caption(view.status_label)
                        st.button(
                            f"放大 {leg_label}",
                            key=(
                                f"strategy_detail_zoom::{result.match_id}::"
                                f"{leg.market_key}::{leg.outcome_label}"
                            ),
                            disabled=market is None,
                            on_click=st.session_state.__setitem__,
                            args=(DETAIL_MARKET_KEY, leg.market_key),
                        )

            previous_column, page_column, next_column = st.columns([1, 2, 1])
            previous_column.button(
                "上一页",
                key=f"strategy_detail_previous::{result.match_id}",
                disabled=current_page == 0,
                width="stretch",
                on_click=st.session_state.__setitem__,
                args=(DETAIL_PAGE_KEY, current_page - 1),
            )
            page_column.markdown(
                f"<div style='text-align:center'>第 {current_page + 1} / "
                f"{page_count} 页</div>",
                unsafe_allow_html=True,
            )
            next_column.button(
                "下一页",
                key=f"strategy_detail_next::{result.match_id}",
                disabled=current_page >= page_count - 1,
                width="stretch",
                on_click=st.session_state.__setitem__,
                args=(DETAIL_PAGE_KEY, current_page + 1),
            )

    st.markdown("#### 分腿回测明细")
    st.dataframe(_match_leg_frame(result), hide_index=True, width="stretch")


@st.dialog("比赛回测明细", width="large", on_dismiss="rerun")
def _render_match_detail_dialog(
    result: MatchResult,
    source: MatchBacktestData,
) -> None:
    _render_match_detail_content(result, source)


def _partition_exclusions(
    exclusions: tuple[ExcludedMatch, ...],
) -> tuple[tuple[ExcludedMatch, ...], tuple[ExcludedMatch, ...]]:
    unavailable: list[ExcludedMatch] = []
    data_failures: list[ExcludedMatch] = []
    for item in exclusions:
        if item.reason.startswith("官方未提供独立比分盘口") or (
            "官方盘口开盘晚于开赛" in item.reason
        ):
            unavailable.append(item)
        else:
            data_failures.append(item)
    return tuple(unavailable), tuple(data_failures)


def _exclusion_frame(exclusions: tuple[ExcludedMatch, ...]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "开赛时间": _format_time(item.kickoff),
                "赛事": item.competition_title,
                "比赛": item.title,
                "排除原因": item.reason,
            }
            for item in exclusions
        ]
    )


def _render_summary(report: BacktestReport) -> None:
    summary = report.summary
    unavailable, data_failures = _partition_exclusions(report.exclusions)
    total_invested = _money_for_display(summary.total_invested) or 0.0
    total_pnl = _money_for_display(summary.total_pnl) or 0.0
    average_pnl = _money_for_display(summary.average_pnl) or 0.0
    first_row = st.columns(5)
    first_row[0].metric("有效比赛", f"{summary.valid_matches:,}")
    first_row[1].metric("官方盘口不适用", f"{len(unavailable):,}")
    first_row[2].metric("数据异常排除", f"{len(data_failures):,}")
    first_row[3].metric("总投入", f"${total_invested:,.2f}")
    first_row[4].metric("总盈亏", f"${total_pnl:,.2f}")
    second_row = st.columns(3)
    second_row[0].metric("每场平均盈亏", f"${average_pnl:,.2f}")
    second_row[1].metric("平均 ROI", f"{summary.average_roi:.1%}")
    second_row[2].metric("盈利场次比例", f"{summary.win_rate:.1%}")


def render_strategy_page(
    service: StrategyDataService,
    *,
    now_provider: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """Render direct-API controls and session-memory portfolio results."""
    st.subheader("多赛事盘口策略回测")
    st.caption(
        "数据在点击同步时从 Polymarket 官方 API 直取，仅保留在当前页面会话；"
        "支持精确比分与全场总球数，各腿独立选择官方 outcome 和止盈。maker SELL "
        "限价按官方 tick 向上取整，并受 1-tick 合法上限约束；止盈只由同一 token "
        "的真实 BUY taker 成交验证，CLOB 历史仅作参考。"
        "结果不含手续费、点差和滑点。"
    )
    _initialize_strategy_state()
    strategy_kind_choice = st.radio(
        "策略类型",
        options=("精确比分", "总球数"),
        horizontal=True,
        key=STRATEGY_KIND_KEY,
        on_change=_strategy_kind_changed,
    )
    strategy_kind: StrategyKind = (
        "exact_score" if strategy_kind_choice == "精确比分" else "totals"
    )
    now = now_provider()
    try:
        competitions = service.load_competitions(now=now)
    except Exception as error:  # noqa: BLE001 - surface catalog failure in the page
        st.error(f"赛事目录加载失败：{error}")
        return

    competition_by_id: dict[str, CompetitionInfo] = {
        item.series_id: item for item in competitions
    }
    label_to_id = {
        competition_display_name(item.sport_code, item.series_id, item.title): item.series_id
        for item in competitions
    }
    default_competition_labels = [
        label
        for label, competition_id in label_to_id.items()
        if competition_id == DEFAULT_STRATEGY_COMPETITION_ID
    ]
    selected_competition_labels = st.multiselect(
        "赛事",
        options=list(label_to_id),
        default=default_competition_labels,
        key=COMPETITION_SELECTION_KEY,
        help="可选择一个或多个足球赛事，并支持搜索中文或官方英文名。",
    )
    selected_ids = tuple(label_to_id[label] for label in selected_competition_labels)

    strategy_choice = st.radio(
        "资金策略",
        options=("等量投入", "等预期投入"),
        horizontal=True,
        key=FUND_STRATEGY_KEY,
    )
    date_choice = st.radio(
        "日期范围", options=("整赛季", "自定义日期"), index=1, horizontal=True
    )
    start_date: date | None = None
    end_date: date | None = None
    if date_choice == "自定义日期":
        default_date_range = (
            (now - timedelta(days=DEFAULT_STRATEGY_LOOKBACK_DAYS)).date(),
            now.date(),
        )
        stored_date_range = st.session_state.setdefault(
            CUSTOM_DATE_RANGE_STATE_KEY,
            default_date_range,
        )
        chosen = st.date_input(
            "自定义日期区间",
            value=stored_date_range,
            key=CUSTOM_DATE_RANGE_KEY,
            on_change=_custom_date_range_changed,
        )
        if isinstance(chosen, tuple) and len(chosen) == 2:
            start_date, end_date = chosen

    date_mode = "season" if date_choice == "整赛季" else "custom"
    has_dates = date_choice == "整赛季" or (
        start_date is not None and end_date is not None
    )
    totals_scope: StrategyScope | None = None
    if selected_ids and has_dates:
        totals_scope = StrategyScope(
            competition_ids=selected_ids,
            date_mode=date_mode,
            start_date=start_date,
            end_date=end_date,
        )

    discovery: TotalsDiscoveryResult | None = None
    if strategy_kind == "exact_score":
        st.markdown("#### 精确比分盘口与独立止盈")
        st.caption(
            "勾选比分并为每行选择官方 Yes 或 No token。官方没有独立创建的比分"
            "不会用“其他比分”替代；未选行保留参数但不参与同步。"
        )
        market_header = st.columns(
            [1.0, 1.4, 3.0], vertical_alignment="bottom", gap="medium"
        )
        for column, title in zip(
            market_header, ("比分", "方向", "止盈（%）"), strict=True
        ):
            column.markdown(f"**{title}**")
        for score in EXACT_SCORE_KEYS:
            label = _score_label(score)
            row = st.columns(
                [1.0, 1.4, 3.0], vertical_alignment="bottom", gap="medium"
            )
            row[0].checkbox(
                label,
                key=f"{SCORE_ENABLED_KEY}{score}",
                on_change=_leg_selection_changed,
            )
            row[1].radio(
                f"{label} 方向",
                options=("Yes", "No"),
                horizontal=True,
                key=f"{SCORE_OUTCOME_KEY}{score}",
                label_visibility="collapsed",
            )
            row[2].number_input(
                f"{label} 止盈（%）",
                min_value=100.0,
                step=10.0,
                key=f"{SCORE_TAKE_PROFIT_KEY}{score}",
                label_visibility="collapsed",
            )
        _snapshot_exact_leg_state()
    else:
        st.markdown("#### 全场总球数盘口与独立止盈")
        st.caption(
            "先扫描当前赛事和日期范围内的官方 totals 元数据，再选择 O/U 阈值、"
            "Over/Under 和止盈。扫描不完整时不会开放回测。"
        )
        expected_scope_key = (
            totals_discovery_scope_key(totals_scope) if totals_scope else None
        )
        previous_scope_key = st.session_state.get(TOTALS_SCOPE_KEY)
        if expected_scope_key != previous_scope_key:
            st.session_state[TOTALS_SCOPE_KEY] = expected_scope_key
            st.session_state.pop(TOTALS_DISCOVERY_KEY, None)
            st.session_state.pop("strategy_dataset::totals", None)
            st.session_state.pop("strategy_sync_report::totals", None)
            st.session_state.pop("strategy_auto_scope::totals", None)
            st.session_state.pop("strategy_last_auto_sync::totals", None)
        if st.button("扫描官方总球数盘口", disabled=totals_scope is None):
            assert totals_scope is not None
            try:
                with st.spinner("正在扫描 Gamma 官方盘口元数据…"):
                    found = service.discover_totals(totals_scope, now=now)
                st.session_state[TOTALS_DISCOVERY_KEY] = found
                discovery = found
                for line in found.lines:
                    st.session_state.setdefault(
                        f"{TOTAL_ENABLED_KEY}{line.key}", line.key == "2.5"
                    )
                    st.session_state.setdefault(f"{TOTAL_OUTCOME_KEY}{line.key}", "Over")
                    st.session_state.setdefault(
                        f"{TOTAL_TAKE_PROFIT_KEY}{line.key}", 300.0
                    )
            except Exception as error:  # noqa: BLE001 - surface official API failure
                st.session_state.pop(TOTALS_DISCOVERY_KEY, None)
                st.error(f"官方总球数盘口扫描失败：{error}")
        stored_discovery = st.session_state.get(TOTALS_DISCOVERY_KEY)
        if (
            discovery is None
            and isinstance(stored_discovery, TotalsDiscoveryResult)
            and stored_discovery.scope_key == expected_scope_key
        ):
            discovery = stored_discovery
        if discovery is not None:
            st.caption(
                f"已扫描 {discovery.discovered_matches:,} 场；覆盖率 N/M 表示该阈值"
                "在扫描比赛中的官方覆盖场次。"
            )
            for failure in discovery.failures:
                st.error(f"扫描不完整：{failure}")
            totals_state = dict(st.session_state.get(TOTALS_LEG_STATE_KEY, {}))
            for line in discovery.lines:
                enabled, outcome, take_profit = totals_state.get(
                    line.key,
                    (line.key == "2.5", "Over", 300.0),
                )
                st.session_state.setdefault(f"{TOTAL_ENABLED_KEY}{line.key}", enabled)
                st.session_state.setdefault(f"{TOTAL_OUTCOME_KEY}{line.key}", outcome)
                st.session_state.setdefault(
                    f"{TOTAL_TAKE_PROFIT_KEY}{line.key}", take_profit
                )
            total_header = st.columns(
                [1.6, 1.0, 1.4, 2.2], vertical_alignment="bottom", gap="medium"
            )
            for column, title in zip(
                total_header, ("盘口", "覆盖", "方向", "止盈（%）"), strict=True
            ):
                column.markdown(f"**{title}**")
            for line in discovery.lines:
                row = st.columns(
                    [1.6, 1.0, 1.4, 2.2],
                    vertical_alignment="bottom",
                    gap="medium",
                )
                row[0].checkbox(
                    line.label,
                    key=f"{TOTAL_ENABLED_KEY}{line.key}",
                    on_change=_leg_selection_changed,
                )
                row[1].write(f"{line.available_matches}/{line.total_matches}")
                row[2].radio(
                    f"{line.label} 方向",
                    options=("Over", "Under"),
                    horizontal=True,
                    key=f"{TOTAL_OUTCOME_KEY}{line.key}",
                    label_visibility="collapsed",
                )
                row[3].number_input(
                    f"{line.label} 止盈（%）",
                    min_value=100.0,
                    step=10.0,
                    key=f"{TOTAL_TAKE_PROFIT_KEY}{line.key}",
                    label_visibility="collapsed",
                )
            _snapshot_totals_leg_state(discovery)

    selected_legs = (
        _selected_exact_legs_from_state()
        if strategy_kind == "exact_score"
        else _selected_totals_legs_from_state(discovery)
    )
    average_column, total_column = st.columns(2)
    average_column.number_input(
        "平均每盘口腿投入（$）",
        min_value=0.01,
        step=1.0,
        key="strategy_average_stake",
        on_change=_sync_total_from_average,
    )
    total_column.number_input(
        "本场总投入（$）",
        min_value=0.0,
        step=1.0,
        key="strategy_total_stake",
        on_change=_sync_average_from_total,
    )
    if strategy_choice == "等预期投入":
        st.caption(
            "实际分腿金额会按共同买入时点的价格比例分配；平均值仅用于联动本场总预算。"
        )

    config = None
    budget_is_valid = float(st.session_state["strategy_total_stake"]) > 0
    discovery_ready = strategy_kind == "exact_score" or (
        discovery is not None and discovery.complete
    )
    if (
        selected_ids
        and selected_legs
        and has_dates
        and budget_is_valid
        and discovery_ready
    ):
        config = BacktestConfig(
            competition_ids=selected_ids,
            date_mode=date_mode,
            start_date=start_date,
            end_date=end_date,
            strategy_kind=strategy_kind,
            strategy_mode=(
                "equal_stake" if strategy_choice == "等量投入" else "equal_payout"
            ),
            selected_legs=selected_legs,
            total_match_stake=float(st.session_state["strategy_total_stake"]),
        )

    dataset_state_key = f"strategy_dataset::{strategy_kind}"
    report_state_key = f"strategy_sync_report::{strategy_kind}"
    auto_scope_state_key = f"strategy_auto_scope::{strategy_kind}"
    last_auto_state_key = f"strategy_last_auto_sync::{strategy_kind}"
    auto_error_state_key = f"strategy_auto_error::{strategy_kind}"
    diagnostics_state_key = f"strategy_sync_diagnostics::{strategy_kind}"
    sync_clicked = st.button("同步并回测", type="primary")
    if sync_clicked:
        if config is None:
            st.warning(
                "请完成赛事、日期、官方盘口扫描和盘口腿选择，并提供有效预算。"
            )
        else:
            sync_status = st.status("准备从 Polymarket 官方 API 同步…", expanded=False)
            progress_bar = st.progress(0.0, text="准备同步")
            diagnostic_lines: list[str] = []
            completed_match_count = 0
            st.session_state[diagnostics_state_key] = diagnostic_lines

            def report_progress(event: SyncProgressEvent) -> None:
                nonlocal completed_match_count
                timestamp = datetime.now(UTC).strftime("%H:%M:%S")
                diagnostic_lines.append(f"[{timestamp}] {event.message}")
                st.session_state[diagnostics_state_key] = list(diagnostic_lines[-50:])
                completed_match_count, progress_value = _advance_sync_progress(
                    event,
                    completed_matches=completed_match_count,
                )
                progress_bar.progress(progress_value, text=event.message)
                sync_status.update(label=event.message, state="running", expanded=False)
                sync_status.write(diagnostic_lines[-1])

            try:
                fetch_parameters = inspect.signature(service.fetch_dataset).parameters
                if "progress" in fetch_parameters:
                    dataset = service.fetch_dataset(
                        config,
                        now=now,
                        progress=report_progress,
                    )
                else:
                    dataset = service.fetch_dataset(config, now=now)
                final_message = (
                    diagnostic_lines[-1].split("] ", 1)[-1]
                    if diagnostic_lines
                    else "同步完成"
                )
                progress_bar.progress(1.0, text=final_message)
                sync_status.update(
                    label=final_message,
                    state="complete",
                    expanded=False,
                )
                st.session_state[dataset_state_key] = dataset
                st.session_state[report_state_key] = dataset.report
                st.session_state.pop(auto_error_state_key, None)
                if _needs_auto_retry(dataset.report, open_matches=dataset.open_matches):
                    st.session_state[auto_scope_state_key] = sync_scope_key(config)
                    st.session_state[last_auto_state_key] = now
                else:
                    st.session_state.pop(auto_scope_state_key, None)
                    st.session_state.pop(last_auto_state_key, None)
            except Exception as error:  # noqa: BLE001 - never fall back to stale data
                timestamp = datetime.now(UTC).strftime("%H:%M:%S")
                diagnostic_lines.append(
                    f"[{timestamp}] 同步失败：{error.__class__.__name__}: {error}"
                )
                st.session_state[diagnostics_state_key] = list(diagnostic_lines[-50:])
                sync_status.update(
                    label="同步失败，请展开查看最后阶段",
                    state="error",
                    expanded=False,
                )
                sync_status.write(diagnostic_lines[-1])
                st.session_state.pop(dataset_state_key, None)
                st.session_state.pop(report_state_key, None)
                st.session_state.pop(auto_error_state_key, None)
                st.session_state[auto_scope_state_key] = sync_scope_key(config)
                st.session_state[last_auto_state_key] = now
                st.error(f"同步失败：{error}")

    diagnostic_lines = st.session_state.get(diagnostics_state_key)
    if diagnostic_lines:
        with st.expander("最近一次同步诊断（仅当前会话）", expanded=False):
            st.code("\n".join(diagnostic_lines), language=None)

    dataset = st.session_state.get(dataset_state_key)
    sync_report = st.session_state.get(report_state_key)
    report_matches_scope = (
        config is not None
        and isinstance(dataset, StrategyDataset)
        and dataset.scope_key == sync_scope_key(config)
    )
    if report_matches_scope and isinstance(sync_report, SyncReport):
        st.caption(_sync_caption(sync_report))
        if failure_message := _api_failure_message(sync_report):
            st.error(failure_message)
    @st.fragment(run_every="60s")
    def refresh_open_matches() -> None:
        if config is None:
            return
        if st.session_state.get(auto_scope_state_key) != sync_scope_key(config):
            return
        last_sync = st.session_state.get(last_auto_state_key)
        refresh_now = now_provider()
        if isinstance(last_sync, datetime) and refresh_now - last_sync < timedelta(seconds=55):
            return
        try:
            dataset = service.fetch_dataset(config, now=refresh_now)
            report = dataset.report
            st.session_state[dataset_state_key] = dataset
            st.session_state[report_state_key] = report
            st.session_state[last_auto_state_key] = refresh_now
            st.session_state.pop(auto_error_state_key, None)
            if not _needs_auto_retry(report, open_matches=dataset.open_matches):
                st.session_state.pop(auto_scope_state_key, None)
                st.session_state.pop(last_auto_state_key, None)
            st.rerun()
        except Exception as error:  # noqa: BLE001 - never retain stale API data
            st.session_state.pop(dataset_state_key, None)
            st.session_state.pop(report_state_key, None)
            st.session_state[last_auto_state_key] = refresh_now
            st.session_state[auto_error_state_key] = str(error)
            st.rerun()

    refresh_open_matches()

    auto_error = st.session_state.pop(auto_error_state_key, None)
    if auto_error:
        st.warning(f"自动更新失败，当前不展示旧数据：{auto_error}")
    dataset = st.session_state.get(dataset_state_key)

    if config is None:
        st.info("完成盘口配置后，点击“同步并回测”从官方 API 获取数据。")
        return
    if not isinstance(dataset, StrategyDataset) or dataset.scope_key != sync_scope_key(config):
        st.info("当前条件尚未获取官方 API 数据，请点击“同步并回测”。")
        return
    matches = list(dataset.matches)
    bilingual_by_id = {
        series_id: competition_display_name(item.sport_code, item.series_id, item.title)
        for series_id, item in competition_by_id.items()
    }
    localized_matches = [
        replace(
            match,
            competition_title=bilingual_by_id.get(
                match.competition_id, match.competition_title
            ),
        )
        for match in matches
    ]
    report = run_backtest(localized_matches, config)
    if not report.matches and not report.exclusions:
        st.info("当前范围还没有可回测的已结束比赛，请先同步数据。")
        return

    _render_summary(report)
    st.markdown("#### 按赛事统计")
    st.dataframe(_competition_frame(report), hide_index=True, width="stretch")
    st.markdown("#### 赛事 × 盘口止盈明细")
    st.dataframe(_market_frame(report), hide_index=True, width="stretch")
    st.plotly_chart(_cumulative_figure(report), width="stretch")
    st.markdown("#### 逐场明细")
    for state_key in DETAIL_STATE_KEYS:
        st.session_state.pop(state_key, None)
    selected_result = _render_match_summary_rows(report)
    if selected_result is not None:
        source_by_id = {match.match_id: match for match in localized_matches}
        selected_source = source_by_id.get(selected_result.match_id)
        if selected_source is None:
            st.warning("当前回测结果对应的 API 比赛已变化，请重新运行回测。")
        else:
            st.session_state[DETAIL_MATCH_KEY] = selected_result.match_id
            st.session_state[DETAIL_PAGE_KEY] = 0
            st.session_state.pop(DETAIL_MARKET_KEY, None)
            _render_match_detail_dialog(selected_result, selected_source)
    unavailable, data_failures = _partition_exclusions(report.exclusions)
    if data_failures:
        st.markdown("#### 数据同步异常与其他排除场次")
        st.dataframe(
            _exclusion_frame(data_failures), hide_index=True, width="stretch"
        )
    if unavailable:
        with st.expander(
            f"官方盘口不适用（{len(unavailable):,} 场，不属于同步失败）"
        ):
            st.caption(
                "这些比赛没有用户所选比分的独立赛前盘口；系统不会伪造价格，"
                "也不会用覆盖多个结果的“其他比分”冒充单一比分。"
            )
            st.dataframe(
                _exclusion_frame(unavailable), hide_index=True, width="stretch"
            )
