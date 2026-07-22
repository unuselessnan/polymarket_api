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
        "analysis_id": "analysis-one",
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
        if request.method == "POST":
            return httpx.Response(
                200,
                json={"result": "started", "status": "running", "analysis_id": "one"},
            )
        if request.url.path == "/health":
            return httpx.Response(
                200,
                json={"status": "ok", "analysis_status": "succeeded", "errors": []},
            )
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

    api.start_analysis(Decimal("100"))
    assert api.health()["status"] == "ok"
    api.opportunities(Decimal("100"))
    api.detail("one", Decimal("100"), yes_stake_usdc=Decimal("60"))

    assert requests[0].method == "POST"
    assert requests[0].url.path == "/api/v1/analysis"
    assert requests[0].url.params["capital_usdc"] == "100"
    assert requests[2].url.params["capital_usdc"] == "100"
    assert requests[3].url.params["yes_stake_usdc"] == "60"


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
    assert content.decode("utf-8-sig").splitlines()[0].split(",")[:2] == ["分类", "ID"]
    frame = pd.read_csv(io.BytesIO(content), encoding="utf-8-sig")
    assert frame["分类"].tolist() == ["盈利", "非盈利"]
    assert frame["ID"].tolist() == ["profit", "loss"]
    assert len(frame) == 2


def test_analysis_csv_filename_contains_time_and_capital():
    assert analysis_csv_filename(NOW, Decimal("100")) == (
        "polymarket_sxbet_20260722T100000Z_100.00USDC.csv"
    )


NO_AUTO_SCRIPT = r"""
from polymarket_dashboard.cross_market.page import render_cross_market_page

class Api:
    def start_analysis(self, capital):
        raise AssertionError("page entry must not start analysis")
    def health(self):
        raise AssertionError("page entry must not poll health")
    def opportunities(self, capital):
        raise AssertionError("page entry must not load results")

render_cross_market_page(Api())
"""


def success_script(*, profitable=None, non_profitable=None, errors=None, exclusions=None):
    profitable = [] if profitable is None else profitable
    non_profitable = [] if non_profitable is None else non_profitable
    errors = [] if errors is None else errors
    exclusions = [] if exclusions is None else exclusions
    return f'''
from polymarket_dashboard.cross_market.page import render_cross_market_page

class Api:
    def start_analysis(self, capital):
        return {{"result": "started", "status": "running", "analysis_id": "analysis-one"}}
    def health(self):
        return {{"status": "ok", "analysis_status": "succeeded", "errors": {errors!r}}}
    def opportunities(self, capital):
        return {{
            "capital_usdc": "100.00",
            "analysis_id": "analysis-one",
            "status": "succeeded",
            "completed_at": "2026-07-22T10:00:00+00:00",
            "profitable": {profitable!r},
            "non_profitable": {non_profitable!r},
            "excluded_summary": {exclusions!r},
            "errors": {errors!r},
            "capital_mismatch": False,
        }}
    def detail(self, opportunity_id, capital, yes_stake_usdc=None):
        raise AssertionError("detail is only loaded after row selection")

render_cross_market_page(Api())
'''


def test_page_entry_has_100_usdc_default_without_calling_any_analysis_api():
    app = AppTest.from_string(NO_AUTO_SCRIPT).run()

    assert not app.exception
    assert app.number_input[0].label == "总资金（USDC）"
    assert app.number_input[0].value == 100.0
    assert app.button[0].label == "开始分析"
    assert not app.dataframe


def test_clicking_start_renders_profitable_and_non_profitable_tables_and_csv():
    profitable = opportunity("profit")
    non_profitable = opportunity("loss")
    non_profitable["classification"] = "non_profitable"
    non_profitable["worst_profit"] = "-2.10"
    non_profitable["roi_percent"] = "-2.10"
    app = AppTest.from_string(
        success_script(profitable=[profitable], non_profitable=[non_profitable])
    ).run()

    assert not app.dataframe
    app.button[0].click().run()

    assert not app.exception
    assert len(app.dataframe) == 2
    assert len(app.download_button) == 1
    assert app.download_button[0].label == "下载全部 CSV"
    assert any("盈利盘口" in heading.value for heading in app.subheader)
    assert any("非盈利盘口" in heading.value for heading in app.subheader)


def test_page_disables_start_while_analysis_is_running():
    script = r"""
from polymarket_dashboard.cross_market.page import render_cross_market_page

class Api:
    def start_analysis(self, capital):
        return {"result": "started", "status": "running", "analysis_id": "one"}
    def health(self):
        return {"status": "running", "analysis_status": "running", "errors": []}
    def opportunities(self, capital):
        raise AssertionError("running analysis has no results")

render_cross_market_page(Api())
"""
    app = AppTest.from_string(script).run()
    app.button[0].click().run()

    assert not app.exception
    assert app.button[0].disabled is True
    assert any("正在分析" in item.value for item in app.info)


def test_page_rejects_results_from_a_replacement_analysis_id():
    script = r"""
from polymarket_dashboard.cross_market.page import render_cross_market_page

class Api:
    def start_analysis(self, capital):
        return {"result": "started", "status": "running", "analysis_id": "analysis-one"}
    def health(self):
        return {
            "status": "ok",
            "analysis_status": "succeeded",
            "analysis_id": "analysis-one",
            "errors": [],
        }
    def opportunities(self, capital):
        return {
            "capital_usdc": "100.00",
            "analysis_id": "analysis-two",
            "status": "running",
            "completed_at": None,
            "profitable": [],
            "non_profitable": [],
            "excluded_summary": [],
            "errors": [],
            "capital_mismatch": False,
        }

render_cross_market_page(Api())
"""
    app = AppTest.from_string(script).run()
    app.button[0].click().run()

    assert not app.exception
    assert any("已被另一轮替换" in item.value for item in app.error)
    assert not app.dataframe


def test_page_surfaces_analysis_failure_without_showing_old_rows():
    script = r"""
from polymarket_dashboard.cross_market.page import render_cross_market_page

class Api:
    def start_analysis(self, capital):
        return {"result": "started", "status": "running", "analysis_id": "one"}
    def health(self):
        return {
            "status": "error",
            "analysis_status": "failed",
            "errors": ["SX unavailable"],
            "rejection_reasons": ["market_response_error: 2"],
        }
    def opportunities(self, capital):
        raise AssertionError("failed analysis has no results")

render_cross_market_page(Api())
"""
    app = AppTest.from_string(script).run()
    app.button[0].click().run()

    assert not app.exception
    assert "SX unavailable" in app.error[0].value
    assert not app.dataframe


def test_successful_empty_analysis_has_clear_empty_state():
    app = AppTest.from_string(success_script()).run()
    app.button[0].click().run()

    assert not app.exception
    assert any("本轮没有可展示方向" in item.value for item in app.info)
    assert not app.dataframe


def test_changing_capital_invalidates_old_tables_and_download():
    app = AppTest.from_string(success_script(profitable=[opportunity("profit")])).run()
    app.button[0].click().run()
    assert app.dataframe
    assert app.download_button

    app.number_input[0].set_value(200.0).run()

    assert not app.dataframe
    assert not app.download_button


def test_starting_a_new_analysis_clears_the_previous_tables_immediately():
    item = opportunity("profit")
    script = f'''
import streamlit as st
from polymarket_dashboard.cross_market.page import render_cross_market_page

class Api:
    def __init__(self):
        self.starts = 0
    def start_analysis(self, capital):
        self.starts += 1
        return {{"result": "started", "status": "running", "analysis_id": str(self.starts)}}
    def health(self):
        status = "succeeded" if self.starts == 1 else "running"
        return {{"status": status, "analysis_status": status, "errors": []}}
    def opportunities(self, capital):
        return {{
            "capital_usdc": "100.00",
            "analysis_id": "1",
            "status": "succeeded",
            "completed_at": "2026-07-22T10:00:00+00:00",
            "profitable": [{item!r}],
            "non_profitable": [],
            "excluded_summary": [],
            "errors": [],
            "capital_mismatch": False,
        }}

if "cross_market_test_api" not in st.session_state:
    st.session_state.cross_market_test_api = Api()
render_cross_market_page(st.session_state.cross_market_test_api)
'''
    app = AppTest.from_string(script).run()
    app.button[0].click().run()
    assert app.dataframe

    app.button[0].click().run()

    assert not app.dataframe
    assert not app.download_button
    assert app.button[0].disabled is True


def test_page_surfaces_analysis_start_api_failures():
    script = r"""
import httpx
from polymarket_dashboard.cross_market.page import render_cross_market_page

class Api:
    def start_analysis(self, capital):
        raise httpx.ConnectError(
            "backend unavailable",
            request=httpx.Request("POST", "http://127.0.0.1:8765/api/v1/analysis"),
        )
    def health(self):
        raise AssertionError("failed start must not poll")
    def opportunities(self, capital):
        raise AssertionError("failed start must not load results")

render_cross_market_page(Api())
"""
    app = AppTest.from_string(script).run()
    app.button[0].click().run()

    assert not app.exception
    assert "启动分析失败" in app.error[0].value
    assert not app.dataframe


def test_partial_market_errors_remain_visible_with_successful_rows():
    app = AppTest.from_string(
        success_script(
            profitable=[opportunity("profit")],
            errors=["one market failed"],
            exclusions=[{"reason": "market_response_error", "count": 1}],
        )
    ).run()
    app.button[0].click().run()

    assert not app.exception
    assert app.dataframe
    assert any("one market failed" in item.value for item in app.warning)
    assert any("market_response_error: 1" in item.value for item in app.caption)


def test_app_navigation_includes_cross_platform_monitor():
    assert PAGE_OPTIONS == ("最新开盘", "单场盘口", "策略回测", "跨平台套利")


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
