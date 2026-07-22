import io
import os
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pandas as pd
from streamlit.testing.v1 import AppTest

from polymarket_dashboard.app import PAGE_OPTIONS
from polymarket_dashboard.cross_market.launcher import build_commands
from polymarket_dashboard.cross_market.page import (
    CrossMarketApiClient,
    analysis_csv_bytes,
    analysis_csv_filename,
    analysis_rows,
)

NOW = datetime(2026, 7, 22, 10, 0, tzinfo=UTC)


def opportunity(opportunity_id="one", kickoff="2026-07-22T12:00:00+00:00"):
    return {
        "opportunity_id": opportunity_id,
        "kickoff": kickoff,
        "match_title": "Team A vs. Team B",
        "league": "UEFA Champions League",
        "market_label": "总进球 2.5",
        "direction": "polymarket Over + sx Under",
        "direction_key": "polymarket-one_sx-two",
        "classification": "profitable",
        "total_capital": "100.00",
        "yes_leg": {
            "platform": "polymarket",
            "outcome": "Over",
            "stake": "44.44",
            "average_price": "0.41234",
            "shares": "107.77",
            "fee": "0.42",
            "levels_used": 2,
            "fills": [],
            "market_url": "https://polymarket.com/event/test",
        },
        "no_leg": {
            "platform": "sx",
            "outcome": "Under",
            "stake": "55.56",
            "average_price": "0.52100",
            "shares": "106.64",
            "fee": "0",
            "levels_used": 1,
            "fills": [],
            "market_url": "https://sx.bet/market/test",
        },
        "yes_profit": "7.77",
        "no_profit": "6.64",
        "worst_profit": "2.84",
        "roi_percent": "2.84",
        "total_fees": "0.42",
        "raw_price_gap_percent": "4.00",
        "observed_at": "2026-07-22T10:00:00+00:00",
        "analysis_completed_at": "2026-07-22T10:00:00+00:00",
        "evidence": {
            "settlement_compatible": True,
            "settlement_warning": "",
        },
    }


def test_api_client_calls_local_read_only_endpoints_with_decimal_parameters():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "errors": []})
        if request.url.path.endswith("/one"):
            return httpx.Response(200, json=opportunity())
        return httpx.Response(
            200,
            json={"capital_usdc": "100.00", "generated_at": NOW.isoformat(), "opportunities": []},
        )

    api = CrossMarketApiClient(
        base_url="http://127.0.0.1:8765",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    assert api.health()["status"] == "ok"
    api.opportunities(Decimal("100"))
    api.detail("one", Decimal("100"), yes_stake_usdc=Decimal("60"))

    assert requests[1].url.params["capital_usdc"] == "100"
    assert requests[2].url.params["yes_stake_usdc"] == "60"


def test_analysis_rows_are_sorted_by_worst_profit_and_include_full_fields():
    lower = opportunity("lower", "2026-07-22T12:00:00+00:00")
    lower["worst_profit"] = "1.24"
    higher = opportunity("higher", "2026-07-22T15:00:00+00:00")
    higher["worst_profit"] = "3.18"

    rows = analysis_rows([lower, higher], classification="盈利")

    assert [row["ID"] for row in rows] == ["higher", "lower"]
    assert rows[1]["开赛时间"] == "2026-07-22 20:00"
    assert rows[0]["分类"] == "盈利"
    assert rows[0]["联赛"] == "UEFA Champions League"
    assert rows[0]["比赛"] == "Team A vs. Team B"
    assert rows[0]["盘口"] == "总进球 2.5"
    assert rows[0]["第一腿平台 / 结果"] == "Polymarket / Over"
    assert rows[0]["第一腿投入"] == "44.44"
    assert rows[0]["第一腿成交均价"] == "0.41234"
    assert rows[0]["第二腿平台 / 结果"] == "SX Bet / Under"
    assert rows[0]["结果一净利润"] == "7.77"
    assert rows[0]["结果二净利润"] == "6.64"
    assert rows[0]["收益率"] == "2.84%"
    assert rows[0]["Polymarket 市场"] == "https://polymarket.com/event/test"
    assert rows[0]["SX Bet 市场"] == "https://sx.bet/market/test"
    assert rows[0]["分析完成时间"] == "2026-07-22 18:00:00"


def test_analysis_rows_show_negative_profit_and_settlement_risk():
    lower = opportunity("lower")
    lower["worst_profit"] = "-8.24"
    lower["roi_percent"] = "-8.24"
    lower["evidence"] = {
        "settlement_compatible": False,
        "settlement_warning": "异常结算风险：两平台作废规则不同",
    }
    higher = opportunity("higher")
    higher["worst_profit"] = "-2.10"
    higher["roi_percent"] = "-2.10"

    rows = analysis_rows([lower, higher], classification="非盈利")

    assert [row["ID"] for row in rows] == ["higher", "lower"]
    assert rows[0]["最差净利润"] == "-2.10"
    assert rows[0]["收益率"] == "-2.10%"
    assert "结算规则不同" in rows[1]["结算风险"]


def test_analysis_csv_combines_categories_with_utf8_bom_and_stable_order():
    profitable = opportunity("profit")
    non_profitable = opportunity("loss")
    non_profitable["classification"] = "non_profitable"
    non_profitable["worst_profit"] = "-2.10"
    non_profitable["roi_percent"] = "-2.10"

    content = analysis_csv_bytes([profitable], [non_profitable])

    assert content.startswith(b"\xef\xbb\xbf")
    frame = pd.read_csv(io.BytesIO(content), encoding="utf-8-sig")
    assert frame["分类"].tolist() == ["盈利", "非盈利"]
    assert frame["ID"].tolist() == ["profit", "loss"]
    assert len(frame) == 2


def test_analysis_csv_filename_contains_time_and_capital():
    assert analysis_csv_filename(NOW, Decimal("100")) == (
        "polymarket_sxbet_20260722T100000Z_100.00USDC.csv"
    )


EMPTY_SCRIPT = r"""
from polymarket_dashboard.cross_market.page import render_cross_market_page

class Api:
    def health(self):
        return {"status": "ok", "last_refresh_at": "2026-07-22T10:00:00+00:00", "errors": []}
    def opportunities(self, capital):
        return {
            "capital_usdc": "100.00",
            "generated_at": "2026-07-22T10:00:00+00:00",
            "opportunities": [],
            "comparisons": [],
        }

render_cross_market_page(Api())
"""


def test_page_has_100_usdc_default_and_clear_empty_state():
    app = AppTest.from_string(EMPTY_SCRIPT).run()

    assert not app.exception
    assert app.number_input[0].label == "总资金（USDC）"
    assert app.number_input[0].value == 100.0
    assert "当前没有满足严格规则的正收益机会" in app.info[0].value


def test_page_keeps_non_profitable_comparisons_in_a_collapsed_section():
    comparison = opportunity("negative")
    comparison["worst_profit"] = "-2.10"
    comparison["roi_percent"] = "-2.10"
    script = EMPTY_SCRIPT.replace(
        '"comparisons": [],',
        f'"comparisons": [{comparison!r}],',
    )

    app = AppTest.from_string(script).run()

    assert not app.exception
    assert app.expander[0].label == "未形成严格套利 / 非盈利比赛（1）"
    assert app.expander[0].proto.expanded is False
    assert "仅比较正常结算" in app.expander[0].caption[0].value


def test_page_surfaces_backend_failure_instead_of_showing_stale_rows():
    script = EMPTY_SCRIPT.replace(
        'return {"status": "ok", "last_refresh_at": "2026-07-22T10:00:00+00:00", "errors": []}',
        'return {"status": "error", "last_refresh_at": None, "errors": ["SX unavailable"]}',
    )
    app = AppTest.from_string(script).run()

    assert not app.exception
    assert "SX unavailable" in app.error[0].value
    assert not app.info


def test_app_navigation_includes_cross_platform_monitor():
    assert PAGE_OPTIONS == ("单场盘口", "策略回测", "跨平台套利")


def test_launcher_builds_backend_and_streamlit_commands_from_same_python():
    project = Path("C:/repo")

    backend, frontend = build_commands(
        python="C:/Python/python.exe",
        project_root=project,
        backend_port=8765,
        frontend_port=8501,
    )

    assert backend == [
        "C:/Python/python.exe",
        "-m",
        "uvicorn",
        "polymarket_dashboard.cross_market.server:app",
        "--host",
        "127.0.0.1",
        "--port",
        "8765",
    ]
    assert frontend[:4] == ["C:/Python/python.exe", "-m", "streamlit", "run"]
    assert frontend[-6:] == [
        "--server.address",
        "127.0.0.1",
        "--server.port",
        "8501",
        "--server.headless",
        "true",
    ]


def test_launcher_script_imports_the_current_checkout_without_editable_install():
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import runpy; "
                "runpy.run_path('scripts/run_cross_market.py', run_name='launcher_import_test')"
            ),
        ],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
