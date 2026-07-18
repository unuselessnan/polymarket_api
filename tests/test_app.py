import pickle
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from streamlit.testing.v1 import AppTest

import polymarket_dashboard.app as app_module
from polymarket_dashboard.app import _format_time, _market_rows
from polymarket_dashboard.history import HistoryFetchResult
from polymarket_dashboard.models import EventGroup, PricePoint

APP_PATH = Path(__file__).parents[1] / "src" / "polymarket_dashboard" / "app.py"
PROJECT_PATH = Path(__file__).parents[1] / "pyproject.toml"


def test_streamlit_minimum_supports_configurable_dialog_dismissal():
    project = tomllib.loads(PROJECT_PATH.read_text(encoding="utf-8"))
    streamlit_requirement = next(
        item for item in project["project"]["dependencies"] if item.startswith("streamlit")
    )

    assert streamlit_requirement == "streamlit>=1.48,<2.0"


def test_format_time_explicitly_uses_asia_shanghai():
    class RequiresExplicitTimezone(datetime):
        def astimezone(self, tz=None):
            assert getattr(tz, "key", None) == "Asia/Shanghai"
            return super().astimezone(tz)

    value = RequiresExplicitTimezone(2026, 7, 5, 20, 0, tzinfo=UTC)

    assert _format_time(value) == "2026-07-06 04:00"


def test_market_rows_only_include_the_selected_market_type():
    group = EventGroup.from_api(
        {
            "id": "654615",
            "title": "Brazil vs. Norway",
            "markets": [
                {
                    "id": "moneyline",
                    "sportsMarketType": "moneyline",
                    "outcomes": '["Brazil", "Norway"]',
                    "clobTokenIds": '["brazil", "norway"]',
                    "enableOrderBook": True,
                },
                {
                    "id": "total",
                    "sportsMarketType": "totals",
                    "outcomes": '["Over", "Under"]',
                    "clobTokenIds": '["over", "under"]',
                    "enableOrderBook": True,
                },
            ],
        }
    )

    rows = _market_rows(
        group,
        HistoryFetchResult(histories={}, failures={}),
        outcome_index=0,
        market_type="moneyline",
    )

    assert [row["Market ID"] for row in rows] == ["moneyline"]


def test_strategy_history_loader_bypasses_streamlit_data_cache(monkeypatch):
    expected = HistoryFetchResult(histories={}, failures={})
    calls = []

    def fake_fetch(series, *, start_ts, end_ts, fidelity, client):
        calls.append((series, start_ts, end_ts, fidelity, client))
        return expected

    clob = object()
    monkeypatch.setattr(app_module, "fetch_price_histories", fake_fetch)
    monkeypatch.setattr(app_module, "_clob_client", lambda: clob)
    monkeypatch.setattr(
        app_module,
        "_live_histories",
        lambda *_args: (_ for _ in ()).throw(AssertionError("cache used")),
    )
    monkeypatch.setattr(
        app_module,
        "_closed_histories",
        lambda *_args: (_ for _ in ()).throw(AssertionError("cache used")),
    )

    result = app_module._strategy_history_loader([], 1, 2, False)

    assert result is expected
    assert calls == [([], 1, 2, 1, clob)]


def test_strategy_service_uses_uncached_history_loader(monkeypatch):
    repository = object()
    gamma = object()
    monkeypatch.setattr(app_module, "_strategy_repository", lambda: repository)
    monkeypatch.setattr(app_module, "_gamma_client", lambda: gamma)

    service = app_module._strategy_service.__wrapped__()

    assert service.repository is repository
    assert service.gamma_client is gamma
    assert service.history_loader is app_module._strategy_history_loader


def test_streamlit_history_cache_payload_contains_only_builtin_values():
    source = HistoryFetchResult(
        histories={
            "token": (
                PricePoint(datetime(2026, 7, 18, 1, 2, tzinfo=UTC), 0.25),
            )
        },
        failures={"failed": "temporary"},
        failed_batches=1,
    )

    payload = app_module._history_cache_payload(source)

    assert payload == (
        (("token", ((1784336520, 0.25),)),),
        (("failed", "temporary"),),
        1,
    )
    assert pickle.loads(pickle.dumps(payload)) == payload
    assert app_module._history_result_from_payload(payload) == source


def test_app_initial_state_and_blank_reference_error():
    app = AppTest.from_file(str(APP_PATH), default_timeout=10).run()

    assert not app.exception
    assert app.radio[0].label == "功能页"
    assert app.radio[0].options == ["单场盘口", "策略回测"]
    assert app.text_input[0].label == "比赛标识"
    assert app.text_input[0].value == "90086997"
    assert app.button[0].label == "加载比赛"

    app.text_input[0].set_value("")
    app.button[0].click()
    app.run()

    assert not app.exception
    assert "请输入" in app.error[0].value


def test_render_dashboard_exposes_group_market_and_selection_controls():
    script = r'''
from polymarket_dashboard.app import render_dashboard
from polymarket_dashboard.history import HistoryFetchResult
from polymarket_dashboard.models import EventGroup, ResolvedMatch

markets = []
for market_id, label in (
    ("score-0-0", "Brazil 0 - 0 Norway"),
    ("score-0-1", "Brazil 0 - 1 Norway"),
    ("score-1-0", "Brazil 1 - 0 Norway"),
    ("score-1-1", "Brazil 1 - 1 Norway"),
    ("score-2-0", "Brazil 2 - 0 Norway"),
    ("score-0-2", "Brazil 0 - 2 Norway"),
    ("score-1-2", "Brazil 1 - 2 Norway"),
):
    markets.append({
        "id": market_id,
        "question": label,
        "groupItemTitle": label,
        "sportsMarketType": "soccer_exact_score",
        "outcomes": '["Yes", "No"]',
        "clobTokenIds": f'["yes-{market_id}", "no-{market_id}"]',
        "outcomePrices": '["0", "1"]',
        "volumeNum": 100,
        "closed": True,
        "enableOrderBook": True,
        "startDate": "2026-07-01T10:00:00Z",
        "closedTime": "2026-07-05T22:15:43Z",
    })
group = EventGroup.from_api({
    "id": "654635",
    "title": "Brazil vs. Norway - Exact Score",
    "slug": "fifwc-bra-nor-2026-07-05-exact-score",
    "gameId": "90086997",
    "seriesSlug": "soccer-fifwc",
    "startTime": "2026-07-05T20:00:00Z",
    "finishedTimestamp": "2026-07-05T22:04:23Z",
    "closed": True,
    "ended": True,
    "score": "1-2",
    "volume": 200,
    "markets": markets,
})
match = ResolvedMatch(root_event=group, game_id="90086997")

def history_loader(series, start_ts, end_ts, closed):
    return HistoryFetchResult(histories={}, failures={})

render_dashboard(match, [group], history_loader=history_loader)
'''
    app = AppTest.from_string(script, default_timeout=10).run()

    assert not app.exception
    assert [item.label for item in app.selectbox] == ["盘口组", "盘口类型"]
    assert [item.label for item in app.multiselect] == ["显示盘口", "批量操作对象"]
    assert app.multiselect[0].value == [
        "score-0-0",
        "score-0-1",
        "score-1-0",
        "score-1-1",
        "score-2-0",
        "score-0-2",
    ]
    assert app.radio[0].label == "结果方向"
    assert any("← / →" in caption.value for caption in app.caption)
    button_labels = {button.label for button in app.button}
    assert {"全选", "清空", "反选", "仅显示操作对象", "屏蔽操作对象"} <= button_labels

    clear_button = next(button for button in app.button if button.label == "清空")
    clear_button.click()
    app.run()
    assert app.multiselect[0].value == []

    select_all_button = next(button for button in app.button if button.label == "全选")
    select_all_button.click()
    app.run()
    assert app.multiselect[0].value == [
        "score-0-0",
        "score-0-1",
        "score-1-0",
        "score-1-1",
        "score-2-0",
        "score-0-2",
        "score-1-2",
    ]
