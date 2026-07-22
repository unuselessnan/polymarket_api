import tomllib
from datetime import UTC, datetime
from pathlib import Path

from streamlit.testing.v1 import AppTest

import polymarket_dashboard.app as app_module
from polymarket_dashboard.app import _format_time, _market_rows
from polymarket_dashboard.archive.service import ArchivedMatchBundle, ArchiveLoadResult
from polymarket_dashboard.history import HistoryFetchResult, HistoryQuality
from polymarket_dashboard.models import EventGroup, MarketSeries, PricePoint, ResolvedMatch
from polymarket_dashboard.strategy_sync import CompetitionInfo
from polymarket_dashboard.trades import TradeFetchResult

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
        outcome_label="Brazil",
        market_type="moneyline",
    )

    assert [row["Market ID"] for row in rows] == ["moneyline"]


def test_market_rows_show_official_quality_without_gamma_price_fallback():
    group = EventGroup.from_api(
        {
            "id": "event",
            "title": "A vs. B",
            "markets": [
                {
                    "id": "market",
                    "sportsMarketType": "soccer_exact_score",
                    "groupItemTitle": "1-1",
                    "outcomes": '["Yes", "No"]',
                    "clobTokenIds": '["yes-token", "no-token"]',
                    "outcomePrices": '["0.9", "0.1"]',
                    "enableOrderBook": True,
                }
            ],
        }
    )
    quality = HistoryQuality(
        source="Polymarket CLOB /batch-prices-history",
        fetched_at_utc=datetime(2026, 7, 18, tzinfo=UTC),
        raw_points=3,
        accepted_points=0,
        rejected_neutral_points=2,
        expected_minutes=3,
        missing_minutes=3,
    )

    rows = _market_rows(
        group,
        HistoryFetchResult(
            histories={"yes-token": ()},
            failures={},
            quality={"yes-token": quality},
        ),
        outcome_label="Yes",
        market_type="soccer_exact_score",
    )

    assert rows[0]["官方历史最新概率"] is None
    assert rows[0]["Token"] == "yes-token"
    assert rows[0]["来源"] == "Polymarket CLOB /batch-prices-history"
    assert rows[0]["过滤 50% 点"] == 2
    assert rows[0]["缺失分钟"] == 3
    assert rows[0]["分钟完整率"] == 0


def test_totals_market_rows_show_full_direction_and_numeric_line_order():
    group = EventGroup.from_api(
        {
            "id": "event",
            "title": "A vs. B - More Markets",
            "markets": [
                {
                    "id": "3.5",
                    "groupItemTitle": "O/U 3.5",
                    "sportsMarketType": "totals",
                    "line": 3.5,
                    "outcomes": '["Under", "Over"]',
                    "clobTokenIds": '["under-3.5", "over-3.5"]',
                    "enableOrderBook": True,
                },
                {
                    "id": "2.5",
                    "groupItemTitle": "O/U 2.5",
                    "sportsMarketType": "totals",
                    "line": 2.5,
                    "outcomes": '["Over", "Under"]',
                    "clobTokenIds": '["over-2.5", "under-2.5"]',
                    "enableOrderBook": True,
                },
            ],
        }
    )

    rows = _market_rows(
        group,
        HistoryFetchResult(histories={}, failures={}),
        outcome_label="Under",
        market_type="totals",
    )

    assert [row["盘口"] for row in rows] == ["O/U 2.5 · Under", "O/U 3.5 · Under"]
    assert [row["方向"] for row in rows] == ["Under", "Under"]
    assert [row["Token"] for row in rows] == ["under-2.5", "under-3.5"]


def test_history_loaders_call_the_official_fetcher_without_streamlit_data_cache(
    monkeypatch,
):
    expected = HistoryFetchResult(histories={}, failures={})
    calls = []

    def fake_fetch(series, *, start_ts, end_ts, fidelity, client):
        calls.append((series, start_ts, end_ts, fidelity, client))
        return expected

    clob = object()
    monkeypatch.setattr(app_module, "fetch_price_histories", fake_fetch)
    monkeypatch.setattr(app_module, "_clob_client", lambda: clob)
    strategy_result = app_module._strategy_history_loader([], 1, 2, False)
    dashboard_result = app_module._history_loader([], 1, 2, True)

    assert strategy_result is expected
    assert dashboard_result is expected
    assert calls == [([], 1, 2, 1, clob), ([], 1, 2, 1, clob)]


def test_strategy_service_captures_api_clients_before_workers_run(monkeypatch):
    gamma = object()
    clob = object()
    data = object()
    catalog = object()
    monkeypatch.setattr(app_module, "_gamma_client", lambda: gamma)
    monkeypatch.setattr(app_module, "_clob_client", lambda: clob)
    monkeypatch.setattr(app_module, "_data_api_client", lambda: data)
    monkeypatch.setattr(app_module, "_competition_catalog", lambda: catalog)

    service = app_module._build_strategy_service()

    assert not hasattr(service, "repository")
    assert service.gamma_client is gamma
    assert service.max_workers == 72
    assert service.history_loader.func is app_module._strategy_history_loader
    assert service.history_loader.keywords == {"client": clob}
    assert service.trade_loader.func is app_module._trade_loader
    assert service.trade_loader.keywords == {"client": data}
    assert service.competition_catalog is catalog


def test_strategy_service_replaces_six_worker_session_instance(monkeypatch):
    legacy_service = app_module.StrategyDataService(
        object(), lambda *_args: None, lambda *_args: None, max_workers=6
    )
    replacement = object()
    session_state = {"strategy_direct_api_service": legacy_service}
    monkeypatch.setattr(app_module.st, "session_state", session_state)
    monkeypatch.setattr(app_module, "_build_strategy_service", lambda: replacement)

    service = app_module._strategy_service()

    assert service is replacement
    assert session_state["strategy_direct_api_service"] is replacement


def test_strategy_service_reuses_current_default_worker_session_instance(monkeypatch):
    current_service = app_module.StrategyDataService(
        object(), lambda *_args: None, lambda *_args: None
    )
    session_state = {"strategy_direct_api_service": current_service}
    monkeypatch.setattr(app_module.st, "session_state", session_state)
    monkeypatch.setattr(
        app_module,
        "_build_strategy_service",
        lambda: (_ for _ in ()).throw(AssertionError("should not rebuild")),
    )

    service = app_module._strategy_service()

    assert service is current_service


def test_direct_loader_passes_official_catalog_series_to_the_resolver(monkeypatch):
    root = EventGroup.from_api(
        {
            "id": "101",
            "title": "Premier League match",
            "gameId": "game-101",
            "seriesSlug": "premier-league-2026",
            "series": [{"id": "10188"}],
            "markets": [],
        }
    )
    captured = {}

    class Service:
        def load_competitions(self, *, now):
            return [
                CompetitionInfo(
                    "10188", "epl", "Premier League", "epl", None, True, now
                )
            ]

    def fake_resolve(reference, client, *, numeric_preference, allowed_series_ids):
        captured["allowed_series_ids"] = allowed_series_ids
        return ResolvedMatch(root, "game-101")

    monkeypatch.setattr(app_module, "_strategy_service", lambda: Service())
    monkeypatch.setattr(app_module, "_gamma_client", lambda: object())
    monkeypatch.setattr(app_module, "resolve_match_reference", fake_resolve)
    monkeypatch.setattr(app_module, "discover_related_events", lambda match, client: [])

    match, groups = app_module._load_dashboard("premier-league-2026")

    assert match.root_event.id == "101"
    assert groups == []
    assert captured["allowed_series_ids"] == frozenset({"10188"})


def test_direct_history_loader_preserves_quality_metadata(monkeypatch):
    source = HistoryFetchResult(
        histories={
            "token": (
                PricePoint(datetime(2026, 7, 18, 1, 2, tzinfo=UTC), 0.25),
            )
        },
        failures={"failed": "temporary"},
        failed_batches=1,
        quality={
            "token": HistoryQuality(
                source="Polymarket CLOB /batch-prices-history",
                fetched_at_utc=datetime(2026, 7, 18, 1, 3, tzinfo=UTC),
                raw_points=4,
                accepted_points=1,
                rejected_neutral_points=3,
                expected_minutes=5,
                missing_minutes=4,
            )
        },
    )
    monkeypatch.setattr(app_module, "fetch_price_histories", lambda *args, **kwargs: source)

    result = app_module._history_loader([], 1, 2, True)

    assert result is source
    assert result.quality["token"].rejected_neutral_points == 3


def test_dashboard_history_loader_uses_active_archive_without_api_fallback(monkeypatch):
    timestamp = datetime(2026, 7, 18, 1, 2, tzinfo=UTC)
    root = EventGroup.from_api(
        {
            "id": "event",
            "title": "Home vs Away",
            "gameId": "game",
            "markets": [],
        }
    )
    archived = ArchiveLoadResult(
        ArchivedMatchBundle(
            ResolvedMatch(root, "game"),
            (root,),
            HistoryFetchResult(
                histories={
                    "token": (PricePoint(timestamp, 0.25),),
                    "other": (PricePoint(timestamp, 0.75),),
                },
                failures={},
            ),
            TradeFetchResult(trades={}, failures={}),
        ),
        "archive",
        Path("D:/poly_data/archive"),
        (),
    )
    monkeypatch.setattr(
        app_module.st,
        "session_state",
        {"match_browser_archive_result": archived},
    )
    monkeypatch.setattr(
        app_module,
        "_history_loader",
        lambda *_args: (_ for _ in ()).throw(AssertionError("API fallback")),
    )
    series = [
        MarketSeries(
            "market", "event", "Home vs Away", "moneyline", "Home",
            0, "Home", "token",
        )
    ]

    result = app_module._dashboard_history_loader(
        series,
        int((timestamp.replace(minute=1)).timestamp()),
        int((timestamp.replace(minute=3)).timestamp()),
        True,
    )

    assert result.histories == {"token": (PricePoint(timestamp, 0.25),)}


def test_app_initial_state_uses_the_competition_date_browser_without_a_search():
    script = r'''
from datetime import UTC, datetime
import polymarket_dashboard.app as app_module
from polymarket_dashboard.strategy_sync import CompetitionInfo

class Service:
    def load_competitions(self, *, now):
        return [CompetitionInfo("10188", "epl", "Premier League", "epl", None, True, now)]

app_module._strategy_service = lambda: Service()
app_module._gamma_client = lambda: object()
app_module.main()
'''
    app = AppTest.from_string(script, default_timeout=10).run()

    assert not app.exception
    assert app.radio[0].label == "功能页"
    assert app.radio[0].options == ["单场盘口", "策略回测", "跨平台套利"]
    assert app.selectbox[0].label == "赛事"
    assert app.date_input[0].label == "日期范围"
    assert app.button[0].label == "查询比赛"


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
