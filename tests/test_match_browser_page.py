from datetime import date

from streamlit.testing.v1 import AppTest

SCRIPT = r"""
from datetime import UTC, datetime
from polymarket_dashboard.match_browser_page import render_match_browser_page
from polymarket_dashboard.models import EventGroup, ResolvedMatch
from polymarket_dashboard.resolver import AmbiguousReference
from polymarket_dashboard.strategy_sync import CompetitionInfo

NOW = datetime(2026, 7, 20, 12, tzinfo=UTC)

def payload(event_id, game_id, *, title=None):
    return {
        "id": event_id, "title": title or f"Team {event_id} vs Away {event_id}",
        "slug": f"match-{event_id}", "gameId": game_id,
        "seriesSlug": "soccer-epl", "series": [{"id": "10188"}],
        "startTime": "2026-07-19T12:00:00Z", "ended": True, "closed": True,
        "score": "2-1", "volume": 123.5,
        "markets": [{"id": f"m-{event_id}", "sportsMarketType": "moneyline",
          "outcomes": '["Home", "Away"]', "clobTokenIds": '["home", "away"]',
          "enableOrderBook": True}],
    }

class Service:
    def load_competitions(self, *, now):
        return [CompetitionInfo("10188", "epl", "Premier League", "epl", None, True, now)]

class Gamma:
    def __init__(self): self.calls = []; self.fail = False
    def list_events_by_series(self, series_ids, *, start_time_min=None, start_time_max=None):
        self.calls.append((series_ids, start_time_min, start_time_max))
        if self.fail: raise RuntimeError("Gamma unavailable")
        return [payload(str(index), f"game-{index}") for index in range(21)]
    def get_event_by_id(self, event_id): return payload(event_id, f"game-{event_id}")
    def list_events_by_game_id(self, game_id):
        return [payload(game_id.removeprefix("game-"), game_id)]
    def list_related_events(self, event_id, *, closed): return []

gamma = Gamma()
details = []
def direct_loader(reference, *, numeric_preference=None):
    if reference == "ambiguous" and numeric_preference is None:
        event = ResolvedMatch(EventGroup.from_api(payload("event", "event-game")), "event-game")
        game = ResolvedMatch(EventGroup.from_api(payload("game", "game-game")), "game-game")
        raise AmbiguousReference(event, game)
    root = EventGroup.from_api(payload("direct", "direct-game"))
    return ResolvedMatch(root, "direct-game"), (root,)
def detail_renderer(match, groups):
    details.append((match, groups))
    __import__("streamlit").caption(f"detail renderer: {match.game_id}")

render_match_browser_page(
    Service(), gamma, detail_renderer, direct_loader, now_provider=lambda: NOW
)
__import__("streamlit").caption(f"gamma calls: {len(gamma.calls)}")
"""


def test_default_browser_waits_for_click_then_queries_epl_and_paginates():
    app = AppTest.from_string(SCRIPT, default_timeout=10).run()

    assert not app.exception
    assert app.selectbox[0].label == "赛事"
    assert app.selectbox[0].value == "10188"
    assert app.date_input[0].label == "日期范围"
    assert app.date_input[0].value == (date(2025, 7, 20), date(2026, 7, 20))
    assert [button.label for button in app.button][:1] == ["查询比赛"]
    assert app.caption[0].value == "gamma calls: 0"

    app.button[0].click()
    app.run()

    assert not app.exception
    assert len([button for button in app.button if button.label.startswith("查看 ·")]) == 20
    assert "共 21 场比赛" in app.caption[0].value
    assert app.caption[-1].value == "gamma calls: 12"
    assert any("第 1 / 2 页" in item.value for item in app.markdown)

    next_button = next(button for button in app.button if button.label == "下一页")
    next_button.click()
    app.run()
    assert any("第 2 / 2 页" in item.value for item in app.markdown)


def test_default_dates_use_the_shanghai_calendar_day_near_utc_midnight():
    script = SCRIPT.replace(
        "NOW = datetime(2026, 7, 20, 12, tzinfo=UTC)",
        "NOW = datetime(2026, 7, 20, 16, 30, tzinfo=UTC)",
    )

    app = AppTest.from_string(script, default_timeout=10).run()

    assert not app.exception
    assert app.date_input[0].value == (date(2025, 7, 21), date(2026, 7, 21))


def test_empty_successful_search_shows_count_and_clear_info_state():
    script = SCRIPT.replace(
        'return [payload(str(index), f"game-{index}") for index in range(21)]', "return []"
    )
    app = AppTest.from_string(script, default_timeout=10).run()

    assert not app.exception
    assert app.button[0].label == "查询比赛"
    assert not app.info

    app.button[0].click()
    app.run()

    assert "共 0 场比赛；已忽略 0 个" in app.caption[0].value
    assert "没有符合条件的官方比赛" in app.info[0].value


def test_list_view_loads_authoritative_detail_and_return_preserves_page():
    app = AppTest.from_string(SCRIPT, default_timeout=10).run()
    app.button[0].click()
    app.run()
    next(button for button in app.button if button.label == "下一页").click()
    app.run()
    next(button for button in app.button if button.label.startswith("查看 ·")).click()
    app.run()

    assert not app.exception
    assert app.button[0].label == "返回比赛列表"
    assert any("比赛详情" in item.value for item in app.caption)

    app.button[0].click()
    app.run()
    assert any("第 2 / 2 页" in item.value for item in app.markdown)


def test_advanced_direct_lookup_retains_numeric_ambiguity_selection():
    app = AppTest.from_string(SCRIPT, default_timeout=10).run()
    assert app.expander[0].label == "高级：Event ID / gameId / slug / URL"
    app.text_input[0].set_value("ambiguous")
    next(button for button in app.button if button.label == "加载比赛").click()
    app.run()

    assert app.radio[0].label == "选择比赛"
    next(button for button in app.button if button.label == "使用所选比赛").click()
    app.run()
    assert app.button[0].label == "返回比赛列表"


def test_new_direct_load_failure_clears_a_previous_ambiguity_choice():
    script = SCRIPT.replace(
        '    root = EventGroup.from_api(payload("direct", "direct-game"))',
        '    if reference == "bad":\n'
        '        raise ValueError("direct unavailable")\n'
        '    root = EventGroup.from_api(payload("direct", "direct-game"))',
    )
    app = AppTest.from_string(script, default_timeout=10).run()
    app.text_input[0].set_value("ambiguous")
    next(button for button in app.button if button.label == "加载比赛").click()
    app.run()
    assert app.radio[0].label == "选择比赛"

    app.text_input[0].set_value("bad")
    next(button for button in app.button if button.label == "加载比赛").click()
    app.run()

    assert "比赛加载失败：direct unavailable" in app.error[0].value
    assert not app.radio
    assert not any(button.label == "使用所选比赛" for button in app.button)


def test_catalog_failure_and_empty_catalog_clear_browser_state():
    script = r'''
import streamlit as st
from datetime import UTC, datetime
from polymarket_dashboard.match_browser_page import render_match_browser_page

class Service:
    def load_competitions(self, *, now):
        if st.session_state["mode"] == "failure":
            raise RuntimeError("catalog unavailable")
        return []

st.session_state["mode"] = "failure"
st.session_state["match_browser_result"] = "stale"
st.session_state["match_browser_detail"] = "stale"
render_match_browser_page(Service(), object(), lambda *_: None, lambda *_: None,
                          now_provider=lambda: datetime(2026, 7, 20, tzinfo=UTC))
browser_state = "clear" if "match_browser_result" not in st.session_state else "stale"
st.caption("browser state: " + browser_state)
'''
    failure = AppTest.from_string(script, default_timeout=10).run()

    assert "赛事目录加载失败" in failure.error[0].value
    assert failure.caption[0].value == "browser state: clear"

    empty = AppTest.from_string(
        script.replace(
            'st.session_state["mode"] = "failure"', 'st.session_state["mode"] = "empty"'
        ),
        default_timeout=10,
    ).run()
    assert "未找到可用的官方足球赛事目录" in empty.error[0].value
    assert empty.caption[0].value == "browser state: clear"


def test_search_failure_and_partial_date_clear_or_block_browser_state():
    script = r'''
import streamlit as st
from datetime import UTC, date, datetime
from polymarket_dashboard.match_browser import MatchSearchResult, MatchSearchScope
from polymarket_dashboard.match_browser_page import render_match_browser_page
from polymarket_dashboard.strategy_sync import CompetitionInfo

class Service:
    def load_competitions(self, *, now):
        return [CompetitionInfo("10188", "epl", "Premier League", "epl", None, True, now)]
class Gamma:
    def list_events_by_series(self, *args, **kwargs):
        raise RuntimeError("search unavailable")

st.session_state.setdefault(
    "match_browser_result", MatchSearchResult("10188:2026-07-01:2026-07-20", (), 0)
)
st.session_state.setdefault(
    "match_browser_scope", MatchSearchScope("10188", date(2026, 7, 1), date(2026, 7, 20))
)
st.session_state.setdefault("match_browser_detail", "stale")
render_match_browser_page(Service(), Gamma(), lambda *_: None, lambda *_: None,
                          now_provider=lambda: datetime(2026, 7, 20, tzinfo=UTC))
browser_state = "clear" if "match_browser_result" not in st.session_state else "stale"
st.caption("browser state: " + browser_state)
'''
    app = AppTest.from_string(script, default_timeout=10).run()
    app.button[0].click()
    app.run()

    assert "比赛查询失败：search unavailable" in app.error[0].value
    assert app.caption[-1].value == "browser state: clear"

    partial = AppTest.from_string(SCRIPT, default_timeout=10).run()
    partial.date_input[0].set_value(date(2026, 7, 20))
    partial.run()
    assert "请选择完整且有效的日期范围" in partial.warning[0].value
    partial.button[0].click()
    partial.run()
    assert "请选择完整且有效的日期范围" in partial.warning[-1].value


def test_filter_change_clears_browser_state_without_touching_strategy_state():
    original_render = (
        "render_match_browser_page(\n"
        "    Service(), gamma, detail_renderer, direct_loader, now_provider=lambda: NOW\n"
        ")"
    )
    observed_render = (
        'st.session_state.setdefault("strategy_keep", "preserved")\n'
        "render_match_browser_page(\n"
        "    Service(), gamma, detail_renderer, direct_loader, now_provider=lambda: NOW\n"
        ")\n"
        'st.caption("strategy=" + st.session_state["strategy_keep"] + "; browser=" + '\
        '("clear" if "match_browser_result" not in st.session_state else "stale"))'
    )
    script = ("import streamlit as st\n" + SCRIPT).replace(
        'return [CompetitionInfo("10188", "epl", "Premier League", "epl", None, True, now)]',
        'return [CompetitionInfo("10188", "epl", "Premier League", "epl", None, True, now), '
        'CompetitionInfo("200", "lal", "La Liga", "lal", None, True, now)]',
    ).replace(original_render, observed_render)
    app = AppTest.from_string(script, default_timeout=10).run()
    app.button[0].click()
    app.run()
    app.selectbox[0].set_value("200")
    app.run()

    assert any(
        item.value == "strategy=preserved; browser=clear" for item in app.caption
    )


def test_authoritative_detail_failure_clears_previously_loaded_detail():
    script = r'''
import streamlit as st
from datetime import UTC, date, datetime
from polymarket_dashboard.match_browser import MatchSearchResult, MatchSearchScope
from polymarket_dashboard.match_browser_page import _render_results
from polymarket_dashboard.models import EventGroup, ResolvedMatch

payload = {
    "id": "100", "title": "Home vs Away", "gameId": "game-100",
    "seriesSlug": "soccer-epl", "series": [{"id": "10188"}],
    "startTime": "2026-07-19T12:00:00Z",
    "markets": [{"id": "market", "sportsMarketType": "moneyline",
                 "outcomes": '["Home", "Away"]', "clobTokenIds": '["home", "away"]',
                 "enableOrderBook": True}],
}
event = EventGroup.from_api(payload)
st.session_state["match_browser_detail"] = ResolvedMatch(event, "game-100")
st.session_state["match_browser_groups"] = (event,)

class Gamma:
    def get_event_by_id(self, event_id): return None
    def list_events_by_game_id(self, game_id): return []
    def list_related_events(self, event_id, *, closed): return []

_render_results(
    MatchSearchResult("10188:2026-07-01:2026-07-20", (event,), 0),
    MatchSearchScope("10188", date(2026, 7, 1), date(2026, 7, 20)),
    Gamma(), datetime(2026, 7, 20, tzinfo=UTC),
)
detail_state = "clear" if "match_browser_detail" not in st.session_state else "stale"
st.caption("detail state: " + detail_state)
'''
    app = AppTest.from_string(script, default_timeout=10).run()
    next(button for button in app.button if button.label.startswith("查看 ·")).click()
    app.run()

    assert "比赛详情加载失败" in app.error[0].value
    assert app.caption[-1].value == "detail state: clear"


def test_terminal_list_selection_uses_archive_before_gamma_detail():
    script = r'''
import streamlit as st
from datetime import UTC, date, datetime
from pathlib import Path
from polymarket_dashboard.archive.service import ArchiveLoadResult, ArchivedMatchBundle
from polymarket_dashboard.history import HistoryFetchResult
from polymarket_dashboard.match_browser import MatchSearchResult, MatchSearchScope
from polymarket_dashboard.match_browser_page import _render_results
from polymarket_dashboard.models import EventGroup, ResolvedMatch
from polymarket_dashboard.trades import TradeFetchResult

payload = {
    "id": "100", "title": "Home vs Away", "slug": "home-away",
    "gameId": "game-100", "seriesSlug": "soccer-epl",
    "series": [{"id": "10188"}], "startTime": "2026-07-19T12:00:00Z",
    "finishedTimestamp": "2026-07-19T14:00:00Z", "closed": True, "ended": True,
    "markets": [{"id": "market", "conditionId": "condition",
                 "sportsMarketType": "moneyline", "outcomes": '["Home"]',
                 "clobTokenIds": '["home"]', "enableOrderBook": True}],
}
event = EventGroup.from_api(payload)
archive_result = ArchiveLoadResult(
    ArchivedMatchBundle(
        ResolvedMatch(event, "game-100"), (event,),
        HistoryFetchResult(histories={"home": ()}, failures={}),
        TradeFetchResult(trades={"home": ()}, failures={}),
    ),
    "archive", Path("D:/poly_data/archive"), (),
)

class Archive:
    def load_complete(self, competition_id, kickoff_year, match_id):
        return archive_result
class Gamma:
    def get_event_by_id(self, event_id):
        raise AssertionError("Gamma detail must not be called on archive hit")

_render_results(
    MatchSearchResult("scope", (event,), 0),
    MatchSearchScope("10188", date(2026, 7, 1), date(2026, 7, 20)),
    Gamma(), datetime(2026, 7, 20, tzinfo=UTC), archive_service=Archive(),
)
source = st.session_state.get("match_browser_archive_result")
st.caption("source=" + (source.source if source else "missing"))
'''
    app = AppTest.from_string(script, default_timeout=10).run()
    assert not app.exception

    next(button for button in app.button if button.label.startswith("查看 ·")).click()
    app.run()

    assert not app.exception
    assert app.caption[-1].value == "source=archive"


def test_advanced_slug_uses_catalog_archive_before_direct_gamma_loader():
    script = r'''
import streamlit as st
from datetime import UTC, datetime
from pathlib import Path
from polymarket_dashboard.archive.service import ArchiveLoadResult, ArchivedMatchBundle
from polymarket_dashboard.history import HistoryFetchResult
from polymarket_dashboard.match_browser_page import _render_advanced
from polymarket_dashboard.models import EventGroup, ResolvedMatch
from polymarket_dashboard.trades import TradeFetchResult

event = EventGroup.from_api({
    "id": "100", "title": "Home vs Away", "slug": "home-away",
    "gameId": "game-100", "series": [{"id": "10188"}],
    "startTime": "2026-07-19T12:00:00Z", "closed": True, "ended": True,
    "markets": [],
})
result = ArchiveLoadResult(
    ArchivedMatchBundle(
        ResolvedMatch(event, "game-100"), (event,),
        HistoryFetchResult(histories={}, failures={}),
        TradeFetchResult(trades={}, failures={}),
    ),
    "archive", Path("D:/poly_data/archive"), (),
)

class Archive:
    def find_complete(self, kind, value):
        assert (kind, value) == ("slug", "home-away")
        return result
def direct_loader(*args, **kwargs):
    raise AssertionError("direct Gamma loader must not run on archive hit")

_render_advanced(
    direct_loader, archive_service=Archive(), competition_id="10188",
    now=datetime(2026, 7, 20, tzinfo=UTC),
)
source = st.session_state.get("match_browser_archive_result")
st.caption("source=" + (source.source if source else "missing"))
'''
    app = AppTest.from_string(script, default_timeout=10).run()
    app.text_input[0].set_value("home-away")
    app.button[0].click()
    app.run()

    assert not app.exception
    assert app.caption[-1].value == "source=archive"
