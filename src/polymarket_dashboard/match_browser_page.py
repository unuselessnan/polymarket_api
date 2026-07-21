"""Session-only Streamlit browser for official soccer matches."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

import streamlit as st

from .archive.service import ArchiveLoadResult, MatchArchiveService
from .competition_names import competition_display_name
from .defaults import DEFAULT_STRATEGY_COMPETITION_ID, DEFAULT_STRATEGY_LOOKBACK_DAYS
from .match_browser import (
    MatchBrowserGammaClient,
    MatchSearchResult,
    MatchSearchScope,
    load_match_detail,
    match_status,
    paginate_matches,
    search_matches,
)
from .models import EventGroup, ResolvedMatch
from .resolver import AmbiguousReference, parse_match_reference
from .strategy_sync import CompetitionInfo


class CompetitionService(Protocol):
    def load_competitions(self, *, now: datetime) -> list[CompetitionInfo]: ...


DetailRenderer = Callable[[ResolvedMatch, list[EventGroup]], None]
DirectLoader = Callable[..., tuple[ResolvedMatch, Sequence[EventGroup]]]
NowProvider = Callable[[], datetime]

_RESULT_KEY = "match_browser_result"
_SCOPE_KEY = "match_browser_scope"
_PAGE_KEY = "match_browser_page"
_DETAIL_KEY = "match_browser_detail"
_GROUPS_KEY = "match_browser_groups"
_ARCHIVE_KEY = "match_browser_archive_result"
_ARCHIVE_ERROR_KEY = "match_browser_archive_error"
_AMBIGUOUS_REFERENCE_KEY = "match_browser_ambiguous_reference"
_AMBIGUOUS_MATCHES_KEY = "match_browser_ambiguous_matches"
_COMPETITION_KEY = "match_browser_competition"
_DATES_KEY = "match_browser_dates"


def _clear_detail() -> None:
    st.session_state.pop(_DETAIL_KEY, None)
    st.session_state.pop(_GROUPS_KEY, None)
    st.session_state.pop(_ARCHIVE_KEY, None)
    st.session_state.pop(_ARCHIVE_ERROR_KEY, None)


def _clear_filters() -> None:
    st.session_state.pop(_RESULT_KEY, None)
    st.session_state.pop(_SCOPE_KEY, None)
    st.session_state.pop(_PAGE_KEY, None)
    _clear_detail()
    st.session_state.pop(_AMBIGUOUS_REFERENCE_KEY, None)
    st.session_state.pop(_AMBIGUOUS_MATCHES_KEY, None)


def _filter_changed() -> None:
    _clear_filters()


def _clear_ambiguity() -> None:
    st.session_state.pop(_AMBIGUOUS_REFERENCE_KEY, None)
    st.session_state.pop(_AMBIGUOUS_MATCHES_KEY, None)


def _format_time(value: datetime | None) -> str:
    if value is None:
        return "—"
    return value.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")


def _date_range(value: object) -> tuple[date, date] | None:
    if not isinstance(value, tuple) or len(value) != 2:
        return None
    start, end = value
    if not isinstance(start, date) or not isinstance(end, date) or start > end:
        return None
    return start, end


def _set_detail(
    match: ResolvedMatch,
    groups: Sequence[EventGroup],
    *,
    archive_result: ArchiveLoadResult | None = None,
    archive_error: str | None = None,
) -> None:
    st.session_state[_DETAIL_KEY] = match
    st.session_state[_GROUPS_KEY] = tuple(groups)
    if archive_result is not None:
        st.session_state[_ARCHIVE_KEY] = archive_result
    else:
        st.session_state.pop(_ARCHIVE_KEY, None)
    if archive_error:
        st.session_state[_ARCHIVE_ERROR_KEY] = archive_error
    else:
        st.session_state.pop(_ARCHIVE_ERROR_KEY, None)
    _clear_ambiguity()


def _render_detail(detail_renderer: DetailRenderer) -> bool:
    match = st.session_state.get(_DETAIL_KEY)
    groups = st.session_state.get(_GROUPS_KEY)
    if not isinstance(match, ResolvedMatch) or not isinstance(groups, tuple):
        return False
    if st.button("返回比赛列表", key="match_browser_back"):
        _clear_detail()
        st.rerun()
        return False
    st.caption(f"比赛详情 · {match.root_event.title} · gameId {match.game_id}")
    archive_result = st.session_state.get(_ARCHIVE_KEY)
    archive_error = st.session_state.get(_ARCHIVE_ERROR_KEY)
    if isinstance(archive_result, ArchiveLoadResult):
        source = "本地归档" if archive_result.source == "archive" else "官方 API"
        st.caption(
            f"数据来源：{source} · 归档：{archive_result.path} · "
            f"排除 token：{len(archive_result.exclusions)}"
        )
        reason_counts: dict[str, int] = {}
        for exclusion in archive_result.exclusions:
            for reason_code in exclusion.reason_codes:
                reason_counts[reason_code] = reason_counts.get(reason_code, 0) + 1
        if reason_counts:
            reasons = "、".join(
                f"{reason_code} × {count}"
                for reason_code, count in sorted(reason_counts.items())
            )
            st.caption(f"排除原因：{reasons}")
        for warning in archive_result.warnings:
            st.warning(warning)
    else:
        st.caption("数据来源：官方 API · 当前比赛未命中完整本地归档")
    if isinstance(archive_error, str) and archive_error:
        st.warning(f"本地归档失败：{archive_error}；本次继续显示官方 API 数据。")
    detail_renderer(match, list(groups))
    return True


def _render_results(
    result: MatchSearchResult,
    scope: MatchSearchScope,
    gamma_client: MatchBrowserGammaClient,
    now: datetime,
    *,
    archive_service: MatchArchiveService | None = None,
) -> None:
    st.caption(
        f"共 {len(result.matches)} 场比赛；"
        f"已忽略 {result.ignored_events} 个非主比赛或无效事件。"
    )
    if not result.matches:
        st.info("该赛事和日期范围内没有符合条件的官方比赛。")
        return
    requested_page = int(st.session_state.get(_PAGE_KEY, 0))
    matches, current_page, page_count = paginate_matches(result.matches, requested_page)
    st.session_state[_PAGE_KEY] = current_page
    st.divider()
    widths = (2.4, 1.4, 1.4, 1.5, 0.9)
    headers = st.columns(widths)
    for column, label in zip(
        headers,
        ("比赛 / 查看", "开赛时间", "状态 / 最终比分", "Event ID / gameId", "成交量"),
        strict=True,
    ):
        column.caption(label)
    for event in matches:
        columns = st.columns(widths)
        with columns[0]:
            selected = st.button(
                f"查看 · {event.title}",
                key=f"match_browser_view::{event.id}",
                use_container_width=True,
            )
        columns[1].write(_format_time(event.start_time))
        columns[2].write(f"{match_status(event, now)} · {event.score or '—'}")
        columns[3].write(f"{event.id} · {event.game_id or '—'}")
        columns[4].write(f"${event.volume:,.0f}")
        if selected:
            _clear_detail()
            try:
                if (
                    archive_service is not None
                    and event.start_time is not None
                    and (event.ended or event.closed)
                ):
                    cached = archive_service.load_complete(
                        scope.competition_id,
                        event.start_time.year,
                        event.id,
                    )
                    if cached is not None:
                        _set_detail(
                            cached.bundle.match,
                            cached.bundle.groups,
                            archive_result=cached,
                        )
                        st.rerun()
                        return
                match, groups = load_match_detail(
                    gamma_client, event.id, event.game_id or "", scope.competition_id
                )
                archive_result = None
                archive_error = None
                if archive_service is not None:
                    try:
                        archive_result = archive_service.load_or_collect(
                            scope.competition_id,
                            match,
                            groups,
                            now=now,
                        )
                    except Exception as error:  # noqa: BLE001 - visible fallback
                        archive_error = str(error) or error.__class__.__name__
                if archive_result is not None:
                    _set_detail(
                        archive_result.bundle.match,
                        archive_result.bundle.groups,
                        archive_result=archive_result,
                    )
                else:
                    _set_detail(
                        match,
                        groups,
                        archive_error=archive_error,
                    )
                st.rerun()
                return
            except Exception as error:
                _clear_detail()
                st.error(f"比赛详情加载失败：{error}")
                return

    previous, indicator, following = st.columns((1, 2, 1))
    with previous:
        if st.button(
            "上一页", key="match_browser_previous", disabled=current_page == 0,
            use_container_width=True,
        ):
            st.session_state[_PAGE_KEY] = current_page - 1
            st.rerun()
    with indicator:
        st.markdown(
            f"<div style='text-align:center'>第 {current_page + 1} / {page_count} 页</div>",
            unsafe_allow_html=True,
        )
    with following:
        if st.button(
            "下一页", key="match_browser_next", disabled=current_page + 1 >= page_count,
            use_container_width=True,
        ):
            st.session_state[_PAGE_KEY] = current_page + 1
            st.rerun()


def _set_direct_detail(
    match: ResolvedMatch,
    groups: Sequence[EventGroup],
    *,
    archive_service: MatchArchiveService | None,
    competition_id: str,
    now: datetime,
) -> None:
    archive_result = None
    archive_error = None
    if archive_service is not None:
        resolved_competition = (
            match.root_event.series_ids[0]
            if match.root_event.series_ids
            else competition_id
        )
        try:
            archive_result = archive_service.load_or_collect(
                resolved_competition, match, groups, now=now
            )
        except Exception as error:  # noqa: BLE001 - visible fallback
            archive_error = str(error) or error.__class__.__name__
    if archive_result is not None:
        _set_detail(
            archive_result.bundle.match,
            archive_result.bundle.groups,
            archive_result=archive_result,
        )
    else:
        _set_detail(match, groups, archive_error=archive_error)


def _render_advanced(
    direct_loader: DirectLoader,
    *,
    archive_service: MatchArchiveService | None = None,
    competition_id: str,
    now: datetime,
) -> None:
    with st.expander("高级：Event ID / gameId / slug / URL", expanded=False):
        reference = st.text_input(
            "比赛标识", key="match_browser_reference",
            help="支持 Event ID、gameId、事件 slug 与 Polymarket /event/{slug} URL。",
        )
        if st.button("加载比赛", key="match_browser_direct_load", type="primary"):
            _clear_ambiguity()
            try:
                parsed_reference = parse_match_reference(reference)
                if archive_service is not None:
                    cached = archive_service.find_complete(
                        parsed_reference.kind,
                        parsed_reference.value,
                    )
                    if cached is not None:
                        _set_detail(
                            cached.bundle.match,
                            cached.bundle.groups,
                            archive_result=cached,
                        )
                        st.rerun()
                        return
                match, groups = direct_loader(reference)
                _set_direct_detail(
                    match,
                    groups,
                    archive_service=archive_service,
                    competition_id=competition_id,
                    now=now,
                )
                st.rerun()
                return
            except AmbiguousReference as error:
                st.session_state[_AMBIGUOUS_REFERENCE_KEY] = reference
                st.session_state[_AMBIGUOUS_MATCHES_KEY] = (error.event_match, error.game_match)
            except Exception as error:
                _clear_detail()
                _clear_ambiguity()
                st.error(f"比赛加载失败：{error}")

        reference = st.session_state.get(_AMBIGUOUS_REFERENCE_KEY)
        matches = st.session_state.get(_AMBIGUOUS_MATCHES_KEY)
        if isinstance(reference, str) and isinstance(matches, tuple) and len(matches) == 2:
            event_match, game_match = matches
            st.warning("该数字同时匹配 Event ID 与另一场比赛的 gameId，请确认。")
            choice = st.radio(
                "选择比赛", options=("event", "game"), horizontal=True,
                format_func=lambda value: (
                    f"Event ID：{event_match.root_event.title}"
                    if value == "event" else f"gameId：{game_match.root_event.title}"
                ),
                key="match_browser_ambiguity_choice",
            )
            if st.button("使用所选比赛", key="match_browser_use_selected", type="primary"):
                try:
                    match, groups = direct_loader(reference, numeric_preference=choice)
                    _set_direct_detail(
                        match,
                        groups,
                        archive_service=archive_service,
                        competition_id=competition_id,
                        now=now,
                    )
                    st.rerun()
                    return
                except Exception as error:
                    _clear_detail()
                    _clear_ambiguity()
                    st.error(f"比赛加载失败：{error}")


def render_match_browser_page(
    competition_service: CompetitionService,
    gamma_client: MatchBrowserGammaClient,
    detail_renderer: DetailRenderer,
    direct_loader: DirectLoader,
    *,
    archive_service: MatchArchiveService | None = None,
    now_provider: NowProvider = lambda: datetime.now(UTC),
) -> None:
    """Render the default official competition/date match-browser flow."""
    now = now_provider()
    today = now.astimezone(ZoneInfo("Asia/Shanghai")).date()
    try:
        catalog_message = "正在加载 Polymarket 官方赛事目录，首次启动可能需要几十秒…"
        with st.spinner(catalog_message, show_time=True):
            competitions = competition_service.load_competitions(now=now)
    except Exception as error:
        _clear_filters()
        st.error(f"赛事目录加载失败：{error}")
        return
    if not competitions:
        _clear_filters()
        st.error("未找到可用的官方足球赛事目录。")
        return
    by_id = {item.series_id: item for item in competitions}
    default_id = (
        DEFAULT_STRATEGY_COMPETITION_ID
        if DEFAULT_STRATEGY_COMPETITION_ID in by_id
        else competitions[0].series_id
    )
    st.session_state.setdefault(_COMPETITION_KEY, default_id)
    st.session_state.setdefault(
        _DATES_KEY, (today - timedelta(days=DEFAULT_STRATEGY_LOOKBACK_DAYS), today)
    )
    selected_id = st.selectbox(
        "赛事", options=list(by_id), key=_COMPETITION_KEY,
        format_func=lambda series_id: competition_display_name(
            by_id[series_id].sport_code, series_id, by_id[series_id].title
        ), on_change=_filter_changed,
    )
    selected_dates = st.date_input("日期范围", key=_DATES_KEY, on_change=_filter_changed)
    dates = _date_range(selected_dates)
    if dates is None:
        st.warning("请选择完整且有效的日期范围后再查询比赛。")

    if _render_detail(detail_renderer):
        return

    if st.button("查询比赛", key="match_browser_search", type="primary"):
        _clear_filters()
        if dates is None:
            st.warning("请选择完整且有效的日期范围后再查询比赛。")
        else:
            scope = MatchSearchScope(selected_id, *dates)
            try:
                result = search_matches(gamma_client, scope)
                st.session_state[_RESULT_KEY] = result
                st.session_state[_SCOPE_KEY] = scope
                st.session_state[_PAGE_KEY] = 0
            except Exception as error:
                _clear_filters()
                st.error(f"比赛查询失败：{error}")

    result = st.session_state.get(_RESULT_KEY)
    scope = st.session_state.get(_SCOPE_KEY)
    if isinstance(result, MatchSearchResult) and isinstance(scope, MatchSearchScope):
        active_dates = (scope.start_date, scope.end_date)
        if dates is None or scope.competition_id != selected_id or active_dates != dates:
            _clear_filters()
        else:
            _render_results(
                result,
                scope,
                gamma_client,
                now,
                archive_service=archive_service,
            )
    _render_advanced(
        direct_loader,
        archive_service=archive_service,
        competition_id=selected_id,
        now=now,
    )
