"""Streamlit page for newly opened official football and esports matches."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from .recent_openings import (
    RecentOpening,
    RecentOpeningGammaClient,
    RecentOpeningResult,
    discover_recent_openings,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
SPORT_OPTIONS = ("足球", "电竞")
_CACHE_SCOPE_KEY = "recent_openings_cache_scope"
_REFRESH_NONCE_KEY = "recent_openings_refresh_nonce"

RECENT_OPENINGS_STYLES = """
<style>
.recent-hero { display: grid; grid-template-columns: minmax(0, 1.7fr) minmax(250px, .7fr);
    gap: clamp(2rem, 7vw, 7rem); align-items: end; padding: 1.25rem 0 1.85rem; }
.recent-kicker { color: #0f766e; font-size: .76rem; font-weight: 720; letter-spacing: .13em;
    text-transform: uppercase; }
.recent-title { color: #172033; font-size: clamp(2.25rem, 5vw, 4.4rem); line-height: .98;
    letter-spacing: -.052em; font-weight: 690; max-width: 760px; margin: .7rem 0 1rem; }
.recent-copy { color: #64748b; max-width: 720px; font-size: 1rem; line-height: 1.75;
    margin: 0; }
.recent-window { border-top: 1px solid #9fcac4; border-bottom: 1px solid #dbe4ea;
    padding: 1rem 0; color: #475569; }
.recent-window-label { color: #0f766e; font-size: .7rem; font-weight: 750;
    letter-spacing: .12em; text-transform: uppercase; }
.recent-window-value { color: #172033; font-family: "JetBrains Mono", "Cascadia Mono", monospace;
    font-size: 1.1rem; font-weight: 680; margin-top: .4rem; }
.recent-window-copy { font-size: .8rem; line-height: 1.55; margin-top: .45rem; }
.recent-rule { border-top: 1px solid #dbe4ea; margin: .5rem 0 1.35rem; }
.recent-skeleton { height: 132px; border-top: 1px solid #dbe4ea; border-bottom: 1px solid #dbe4ea;
    background: linear-gradient(90deg, #edf2f6 20%, #f8fafc 45%, #edf2f6 70%);
    background-size: 220% 100%; animation: recent-shimmer 1.2s ease-in-out infinite; }
@keyframes recent-shimmer {
    from { background-position: 100% 0; } to { background-position: -100% 0; }
}
[data-testid="stMetric"] { border-top: 1px solid #dbe4ea; padding-top: .85rem; }
[data-testid="stMetricValue"] { font-family: "JetBrains Mono", "Cascadia Mono", monospace; }
@media (max-width: 760px) {
    .recent-hero { grid-template-columns: 1fr; gap: 1.5rem; padding-top: .5rem; }
    .recent-title { font-size: 2.55rem; }
}
@media (prefers-reduced-motion: reduce) { .recent-skeleton { animation: none; } }
</style>
"""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _format_time(value: datetime | None) -> str:
    if value is None:
        return "—"
    return value.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M")


def _format_timestamp(value: datetime) -> str:
    return value.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")


def _elapsed(opened_at: datetime, observed_at: datetime) -> str:
    minutes = max(0, int((observed_at - opened_at).total_seconds() // 60))
    hours, remainder = divmod(minutes, 60)
    if hours and remainder:
        return f"{hours} 小时 {remainder} 分钟"
    if hours:
        return f"{hours} 小时"
    return f"{minutes} 分钟"


def opening_rows(
    matches: Sequence[RecentOpening], *, observed_at: datetime
) -> list[dict[str, object]]:
    return [
        {
            "类别": " / ".join(match.sports),
            "比赛": match.title,
            "赛事 / 游戏": match.competition,
            "开盘时间": _format_time(match.opened_at),
            "已开": _elapsed(match.opened_at, observed_at),
            "开赛时间": _format_time(match.kickoff),
            "新开盘口": match.recent_market_count,
            "盘口类型": " / ".join(match.market_types) or "—",
            "流动性": f"${match.liquidity:,.2f}",
            "官方市场": match.url,
        }
        for match in matches
    ]


@st.cache_data(ttl=60, show_spinner=False)
def _load_recent_openings(
    _client: RecentOpeningGammaClient,
    cache_scope: str,
    refresh_nonce: int,
    _now: datetime,
) -> RecentOpeningResult:
    # The named values form the per-session cache identity; TTL controls freshness.
    _cache_identity = (cache_scope, refresh_nonce)
    return discover_recent_openings(_client, now=_now)


def _render_metrics(result: RecentOpeningResult) -> None:
    metrics = st.columns((1.25, 1, 1, 1))
    metrics[0].metric("最新比赛", len(result.matches))
    metrics[1].metric(
        "足球", sum("足球" in match.sports for match in result.matches)
    )
    metrics[2].metric(
        "电竞", sum("电竞" in match.sports for match in result.matches)
    )
    metrics[3].metric("忽略记录", result.ignored_records)


@st.fragment(run_every="60s")
def _render_live_openings(
    client: RecentOpeningGammaClient,
    *,
    now_provider: Callable[[], datetime],
    cache_scope: str,
    refresh_nonce: int,
) -> None:
    now = now_provider()
    loading = st.empty()
    loading.markdown('<div class="recent-skeleton"></div>', unsafe_allow_html=True)
    try:
        result = _load_recent_openings(
            client,
            cache_scope,
            refresh_nonce,
            now,
        )
    except Exception as error:  # noqa: BLE001 - API failures must be visible in the page
        loading.empty()
        st.error(f"官方 Gamma API 读取失败：{error}")
        return
    loading.empty()

    st.caption(
        f"官方数据时间：{_format_timestamp(result.observed_at)} · "
        f"窗口起点：{_format_timestamp(result.cutoff)} · 每 60 秒自动刷新"
    )
    _render_metrics(result)
    selected_sports = st.multiselect(
        "比赛类型",
        options=SPORT_OPTIONS,
        default=list(SPORT_OPTIONS),
        help="默认同时展示足球与电竞；筛选不会重新请求官方 API。",
        key="recent_openings_sports",
    )
    if not selected_sports:
        st.info("请选择至少一种比赛类型。")
        return

    selected = set(selected_sports)
    matches = tuple(
        match for match in result.matches if selected.intersection(match.sports)
    )
    if not matches:
        st.info("最近 12 小时内没有符合条件且仍可交易的新开比赛。")
        return

    st.dataframe(
        pd.DataFrame(opening_rows(matches, observed_at=result.observed_at)),
        hide_index=True,
        width="stretch",
        column_config={
            "官方市场": st.column_config.LinkColumn(
                "官方市场", display_text="打开 Polymarket"
            ),
            "新开盘口": st.column_config.NumberColumn("新开盘口", format="%d"),
        },
    )
    st.caption("列表仅使用官方 Gamma 元数据；历史价格、交易与归档数据不会在此页面落盘。")


def render_recent_openings_page(
    client: RecentOpeningGammaClient,
    *,
    now_provider: Callable[[], datetime] = _utc_now,
) -> None:
    st.markdown(RECENT_OPENINGS_STYLES, unsafe_allow_html=True)
    st.markdown(
        """
        <section class="recent-hero">
          <div>
            <div class="recent-kicker">Official market discovery</div>
            <h1 class="recent-title">刚刚开盘的比赛，集中在一张表里。</h1>
            <p class="recent-copy">扫描 Polymarket 官方足球与电竞盘口，以实际开始
            接受订单的时间为准，合并同场附加盘，并只保留最近十二小时内首次开盘且
            当前仍可交易的比赛。</p>
          </div>
          <aside class="recent-window">
            <div class="recent-window-label">Rolling window</div>
            <div class="recent-window-value">12:00:00</div>
            <div class="recent-window-copy">一场比赛一行 · 上海时间 · 流动性优先</div>
          </aside>
        </section>
        <div class="recent-rule"></div>
        """,
        unsafe_allow_html=True,
    )

    if _CACHE_SCOPE_KEY not in st.session_state:
        st.session_state[_CACHE_SCOPE_KEY] = uuid4().hex
    if _REFRESH_NONCE_KEY not in st.session_state:
        st.session_state[_REFRESH_NONCE_KEY] = 0
    if st.button("立即刷新", key="recent_openings_refresh", type="primary"):
        st.session_state[_REFRESH_NONCE_KEY] += 1

    _render_live_openings(
        client,
        now_provider=now_provider,
        cache_scope=str(st.session_state[_CACHE_SCOPE_KEY]),
        refresh_nonce=int(st.session_state[_REFRESH_NONCE_KEY]),
    )
