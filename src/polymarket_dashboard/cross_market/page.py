"""Streamlit table-first interface for current cross-platform opportunities."""

from __future__ import annotations

import os
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import httpx
import pandas as pd
import streamlit as st

SHANGHAI = ZoneInfo("Asia/Shanghai")

CROSS_MARKET_STYLES = """
<style>
.arb-kicker { color: #0f766e; font-size: .76rem; font-weight: 720; letter-spacing: .12em;
    text-transform: uppercase; margin-top: .5rem; }
.arb-title { color: #172033; font-size: clamp(2rem, 4vw, 3.4rem); line-height: 1.02;
    letter-spacing: -.045em; font-weight: 690; margin: .65rem 0 .8rem; max-width: 900px; }
.arb-copy { color: #64748b; max-width: 780px; line-height: 1.7; margin-bottom: 1.8rem; }
.arb-rule { border-top: 1px solid #dbe4ea; margin: 1.5rem 0; }
.arb-evidence { color: #475569; border-left: 3px solid #87bdb5; padding: .25rem 0 .25rem 1rem;
    line-height: 1.7; }
[data-testid="stMetric"] { border-top: 1px solid #dbe4ea; padding-top: .85rem; }
[data-testid="stMetricValue"] { font-family: "JetBrains Mono", "Cascadia Mono", monospace; }
</style>
"""


class OpportunityApi(Protocol):
    def health(self) -> dict[str, Any]: ...

    def opportunities(self, capital_usdc: Decimal) -> dict[str, Any]: ...

    def detail(
        self,
        opportunity_id: str,
        capital_usdc: Decimal,
        *,
        yes_stake_usdc: Decimal | None = None,
    ) -> dict[str, Any]: ...


class CrossMarketApiClient:
    def __init__(
        self,
        base_url: str | None = None,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        configured = base_url or os.environ.get("CROSS_MARKET_API_URL")
        self.base_url = (configured or "http://127.0.0.1:8765").rstrip("/")
        self.http_client = http_client or httpx.Client(timeout=httpx.Timeout(15, connect=3))

    def _get(self, path: str, *, params: dict[str, str] | None = None) -> dict[str, Any]:
        response = self.http_client.get(f"{self.base_url}{path}", params=params)
        response.raise_for_status()
        return dict(response.json())

    def health(self) -> dict[str, Any]:
        return self._get("/health")

    def opportunities(self, capital_usdc: Decimal) -> dict[str, Any]:
        return self._get(
            "/api/v1/opportunities",
            params={"capital_usdc": str(capital_usdc)},
        )

    def detail(
        self,
        opportunity_id: str,
        capital_usdc: Decimal,
        *,
        yes_stake_usdc: Decimal | None = None,
    ) -> dict[str, Any]:
        params = {"capital_usdc": str(capital_usdc)}
        if yes_stake_usdc is not None:
            params["yes_stake_usdc"] = str(yes_stake_usdc)
        return self._get(f"/api/v1/opportunities/{opportunity_id}", params=params)


def _datetime(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def opportunity_rows(opportunities: list[dict[str, Any]]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for item in sorted(opportunities, key=lambda value: value["kickoff"]):
        kickoff = _datetime(str(item["kickoff"])).astimezone(SHANGHAI)
        yes_stake = Decimal(str(item["yes_leg"]["stake"]))
        no_stake = Decimal(str(item["no_leg"]["stake"]))
        rows.append(
            {
                "ID": str(item["opportunity_id"]),
                "开赛时间": kickoff.strftime("%Y-%m-%d %H:%M"),
                "比赛 / 盘口": f"{item['match_title']} · {item['market_label']}",
                "购买方向": str(item["direction"]),
                "最优投入": f"{yes_stake:.2f} / {no_stake:.2f}",
                "费用": f"{Decimal(str(item['total_fees'])):.5f}",
                "最差净利润": f"{Decimal(str(item['worst_profit'])):.2f} USDC",
                "最差净收益率": f"{Decimal(str(item['roi_percent'])):.2f}%",
            }
        )
    return rows


def comparison_rows(comparisons: list[dict[str, Any]]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    ordered = sorted(
        comparisons,
        key=lambda value: (
            -Decimal(str(value["worst_profit"])),
            str(value["kickoff"]),
            str(value["opportunity_id"]),
        ),
    )
    for item in ordered:
        kickoff = _datetime(str(item["kickoff"])).astimezone(SHANGHAI)
        yes_stake = Decimal(str(item["yes_leg"]["stake"]))
        no_stake = Decimal(str(item["no_leg"]["stake"]))
        evidence = dict(item.get("evidence") or {})
        risk = "一致"
        if not evidence.get("settlement_compatible", True):
            risk = "作废规则不同"
        rows.append(
            {
                "ID": str(item["opportunity_id"]),
                "开赛时间": kickoff.strftime("%Y-%m-%d %H:%M"),
                "比赛 / 盘口": f"{item['match_title']} · {item['market_label']}",
                "最佳购买方向": str(item["direction"]),
                "最优投入": f"{yes_stake:.2f} / {no_stake:.2f}",
                "费用": f"{Decimal(str(item['total_fees'])):.5f}",
                "正常结算最优收益": f"{Decimal(str(item['worst_profit'])):.2f} USDC",
                "正常结算收益率": f"{Decimal(str(item['roi_percent'])):.2f}%",
                "结算风险": risk,
            }
        )
    return rows


def _fill_rows(fills: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [
        {
            "成交价": f"{Decimal(str(fill['price'])):.5f}",
            "成交份额": f"{Decimal(str(fill['shares'])):.5f}",
            "含费支出": f"{Decimal(str(fill['cost'])):.5f}",
            "费用": f"{Decimal(str(fill['fee'])):.5f}",
        }
        for fill in fills
    ]


def _render_detail(api: OpportunityApi, item: dict[str, Any], capital: Decimal) -> None:
    st.markdown('<div class="arb-rule"></div>', unsafe_allow_html=True)
    st.subheader(f"{item['match_title']} · {item['market_label']}")
    optimal_yes = Decimal(str(item["yes_leg"]["stake"]))
    manual_yes = Decimal(
        str(
            st.number_input(
                "手动分配到第一腿（USDC）",
                min_value=0.01,
                max_value=float(capital - Decimal("0.01")),
                value=float(optimal_yes),
                step=0.01,
                key=f"manual_yes::{item['opportunity_id']}",
                help="剩余资金自动分配到第二腿；主页筛选始终使用最佳配比。",
            )
        )
    )
    try:
        detail = api.detail(
            str(item["opportunity_id"]),
            capital,
            yes_stake_usdc=manual_yes,
        )
    except (httpx.HTTPError, ValueError) as error:
        st.error(f"手动配比无法完成两腿成交：{error}")
        return

    yes_leg = detail["yes_leg"]
    no_leg = detail["no_leg"]
    columns = st.columns(4)
    columns[0].metric("第一腿投入", f"{Decimal(str(yes_leg['stake'])):.2f} USDC")
    columns[1].metric("第二腿投入", f"{Decimal(str(no_leg['stake'])):.2f} USDC")
    columns[2].metric("结果一净利润", f"{Decimal(str(detail['yes_profit'])):.2f} USDC")
    columns[3].metric("结果二净利润", f"{Decimal(str(detail['no_profit'])):.2f} USDC")

    yes_average = Decimal(str(yes_leg["average_price"]))
    no_average = Decimal(str(no_leg["average_price"]))
    yes_fee = Decimal(str(yes_leg["fee"]))
    no_fee = Decimal(str(no_leg["fee"]))
    evidence = detail["evidence"]
    settlement_compatible = bool(evidence.get("settlement_compatible", True))
    if not settlement_compatible:
        st.warning(
            evidence.get("settlement_warning")
            or "异常结算风险：Polymarket 与 SX Bet 的取消/作废现金流不同。"
        )
    match_level = "严格匹配" if settlement_compatible else "正常结算匹配"
    polymarket_void_policy = evidence.get("polymarket_void_policy", evidence["void_policy"])
    sx_void_policy = evidence.get("sx_void_policy", evidence["void_policy"])
    st.markdown(
        f"""
        <div class="arb-evidence">
        第一腿：{yes_leg["platform"]} · {yes_leg["outcome"]} · 均价 {yes_average:.5f}
        · {yes_leg["levels_used"]} 档 · 费用 {yes_fee:.5f} USDC<br>
        第二腿：{no_leg["platform"]} · {no_leg["outcome"]} · 均价 {no_average:.5f}
        · {no_leg["levels_used"]} 档 · 费用 {no_fee:.5f} USDC<br>
        {match_level}：开赛差 {evidence["kickoff_delta_seconds"]} 秒，
        主队/客队相似度 {evidence["home_similarity"]} / {evidence["away_similarity"]}，
        结算范围 {evidence["settlement_scope"]}，Polymarket 取消规则
        {polymarket_void_policy}，SX Bet 取消规则 {sx_void_policy}。<br>
        表面最优价差 {Decimal(str(detail["raw_price_gap_percent"])):.2f}%（仅供诊断，不作筛选）。
        </div>
        """,
        unsafe_allow_html=True,
    )
    depth_columns = st.columns(2)
    depth_columns[0].caption("第一腿逐档成交")
    depth_columns[0].dataframe(
        pd.DataFrame(_fill_rows(list(yes_leg["fills"]))),
        hide_index=True,
        use_container_width=True,
    )
    depth_columns[1].caption("第二腿逐档成交")
    depth_columns[1].dataframe(
        pd.DataFrame(_fill_rows(list(no_leg["fills"]))),
        hide_index=True,
        use_container_width=True,
    )
    links = st.columns(2)
    links[0].link_button("打开第一腿官方市场", str(yes_leg["market_url"]), use_container_width=True)
    links[1].link_button("打开第二腿官方市场", str(no_leg["market_url"]), use_container_width=True)
    st.caption("费用假设：" + "；".join(str(item) for item in detail["fee_assumptions"]))
    st.caption("只读分析，不会连接钱包或提交订单。实际成交前请重新核对盘口、深度和结算规则。")


@st.fragment(run_every="60s")
def _render_live_snapshot(api: OpportunityApi, capital: Decimal) -> None:
    try:
        health = api.health()
    except httpx.HTTPError as error:
        st.error(f"无法连接本机采集服务：{error}")
        return
    errors = [str(item) for item in health.get("errors") or []]
    if health.get("status") == "error":
        st.error("；".join(errors) or "采集服务当前不可用")
        return
    if errors:
        st.warning("部分市场已排除：" + "；".join(errors))

    try:
        payload = api.opportunities(capital)
    except httpx.HTTPError as error:
        st.error(f"读取当前机会失败：{error}")
        return
    opportunities = list(payload.get("opportunities") or [])
    comparisons = list(payload.get("comparisons") or [])
    highest_roi = max(
        (Decimal(str(item["roi_percent"])) for item in opportunities),
        default=Decimal("0"),
    )
    metrics = st.columns((1, 1.2, 1, 1.4))
    metrics[0].metric("当前机会", str(len(opportunities)))
    metrics[1].metric("最高最差净收益率", f"{highest_roi:.2f}%")
    metrics[2].metric("总资金", f"{capital:.2f} USDC")
    refreshed = health.get("last_refresh_at") or payload.get("generated_at")
    refreshed_text = (
        _datetime(str(refreshed)).astimezone(SHANGHAI).strftime("%H:%M:%S")
        if refreshed
        else "尚未完成"
    )
    metrics[3].metric("采集服务", f"{health.get('status', 'unknown')} · {refreshed_text}")
    rejection_count = int(health.get("rejection_count") or 0)
    if rejection_count:
        reasons = "；".join(str(item) for item in health.get("rejection_reasons") or [])
        st.caption(f"匹配流程已排除 {rejection_count} 个候选。{reasons}")

    if not opportunities:
        st.info("当前没有满足严格规则的正收益机会。系统会继续每 60 秒刷新订单簿。")

    if opportunities:
        rows = opportunity_rows(opportunities)
        table = pd.DataFrame(rows).drop(columns=["ID"])
        selection = st.dataframe(
            table,
            hide_index=True,
            use_container_width=True,
            on_select="rerun",
            selection_mode="single-row",
            key="cross_market_opportunities",
        )
        selected_rows = list(selection.selection.rows)
        st.caption("按开赛时间升序排列；点击一行查看逐档成交、费用和手动配比。")
        if selected_rows:
            selected_id = rows[selected_rows[0]]["ID"]
            selected = next(
                item for item in opportunities if str(item["opportunity_id"]) == selected_id
            )
            _render_detail(api, selected, capital)

    with st.expander(
        f"未形成严格套利 / 非盈利比赛（{len(comparisons)}）",
        expanded=False,
    ):
        st.caption(
            "仅比较正常结算，并要求两腿可完整投入当前总资金；取消、延期或作废时，"
            "两平台现金流可能不同，因此这里的结果不属于严格可执行套利。"
        )
        if not comparisons:
            st.info("当前没有满足完整深度与新鲜度要求的可比盘口。")
        else:
            rows = comparison_rows(comparisons)
            table = pd.DataFrame(rows).drop(columns=["ID"])
            selection = st.dataframe(
                table,
                hide_index=True,
                use_container_width=True,
                on_select="rerun",
                selection_mode="single-row",
                key="cross_market_comparisons",
            )
            selected_rows = list(selection.selection.rows)
            st.caption("按正常结算最优收益从高到低排列；负数表示按当前深度完成对冲仍亏损。")
            if selected_rows:
                selected_id = rows[selected_rows[0]]["ID"]
                selected = next(
                    item for item in comparisons if str(item["opportunity_id"]) == selected_id
                )
                _render_detail(api, selected, capital)


def render_cross_market_page(api: OpportunityApi) -> None:
    st.markdown(CROSS_MARKET_STYLES, unsafe_allow_html=True)
    st.markdown(
        '<div class="arb-kicker">Read-only cross-market monitor</div>', unsafe_allow_html=True
    )
    st.markdown('<h1 class="arb-title">未来 24 小时足球对冲机会</h1>', unsafe_allow_html=True)
    st.markdown(
        '<p class="arb-copy">比较 Polymarket 与 SX Bet 的官方订单簿，按完整深度和动态费用计算 '
        "Yes / No 最佳资金配比。严格机会单独展示；其他可比盘口收在下方诊断列表中。</p>",
        unsafe_allow_html=True,
    )
    capital = Decimal(
        str(
            st.number_input(
                "总资金（USDC）",
                min_value=1.0,
                value=100.0,
                step=10.0,
                help="总资金会在两个平台之间自动分配；不包含充值、提现和资金调拨成本。",
            )
        )
    )
    _render_live_snapshot(api, capital)
