import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

import polymarket_dashboard.archive.service as service_module
from polymarket_dashboard.archive.service import (
    DEFAULT_ARCHIVE_ROOT,
    ArchiveCollectionError,
    MatchArchiveService,
)
from polymarket_dashboard.archive.storage import (
    read_audit_rejections,
    read_verified_catalog,
    verify_match_partition,
)
from polymarket_dashboard.models import EventGroup, MarketInfo, ResolvedMatch

KICKOFF = datetime(2026, 7, 21, 13, tzinfo=UTC)
FINISHED = KICKOFF
WINDOW_START = KICKOFF - timedelta(minutes=30)


def match_data(*, ended: bool = True):
    payload = {
        "id": "event-123",
        "title": "Arsenal vs Chelsea",
        "slug": "arsenal-chelsea",
        "gameId": "game-123",
        "seriesSlug": "premier-league",
        "series": [{"id": "epl"}],
        "startTime": KICKOFF.isoformat(),
        "finishedTimestamp": FINISHED.isoformat() if ended else None,
        "closed": ended,
        "ended": ended,
        "score": "1-0" if ended else None,
        "volume": 1000,
        "markets": [
            {
                "id": "market-1",
                "conditionId": "condition-1",
                "question": "Who will win?",
                "groupItemTitle": "Match winner",
                "sportsMarketType": "moneyline",
                "outcomes": '["Arsenal", "Chelsea"]',
                "clobTokenIds": '["token-home", "token-away"]',
                "outcomePrices": '["1", "0"]',
                "volumeNum": 1000,
                "closed": ended,
                "closedTime": FINISHED.isoformat() if ended else None,
                "enableOrderBook": True,
                "orderPriceMinTickSize": 0.001,
            }
        ],
    }
    group = EventGroup.from_api(payload)
    return ResolvedMatch(root_event=group, game_id="game-123"), (group,)


def complete_points():
    return [
        {"t": int((WINDOW_START + timedelta(minutes=minute)).timestamp()), "p": "0.42"}
        for minute in range(31)
    ]


class RecordingClob:
    def __init__(self, *, fail: bool = False, all_empty: bool = False):
        self.calls = []
        self.fail = fail
        self.all_empty = all_empty

    def get_batch_price_history(self, token_ids, *, start_ts, end_ts, fidelity):
        self.calls.append((tuple(token_ids), start_ts, end_ts, fidelity))
        if self.fail:
            raise RuntimeError("clob unavailable")
        return {
            token_id: (
                complete_points()
                if token_id == "token-home" and not self.all_empty
                else []
            )
            for token_id in token_ids
        }


class RecordingData:
    def __init__(self):
        self.calls = []

    def get_market_trades(self, condition_id, *, start_ts, end_ts):
        self.calls.append((condition_id, start_ts, end_ts))
        return [
            {
                "asset": "token-home",
                "conditionId": condition_id,
                "timestamp": int(KICKOFF.timestamp()),
                "price": "0.80",
                "size": "10",
                "side": "BUY",
                "outcome": "Arsenal",
                "transactionHash": "0xhome",
            },
            {
                "asset": "token-away",
                "conditionId": condition_id,
                "timestamp": int(KICKOFF.timestamp()),
                "price": "0.20",
                "size": "10",
                "side": "BUY",
                "outcome": "Chelsea",
                "transactionHash": "0xaway",
            },
        ]


def test_default_archive_root_is_the_requested_windows_directory():
    assert DEFAULT_ARCHIVE_ROOT.as_posix() == "D:/poly_data"


def test_terminal_match_is_collected_once_and_then_read_without_api_calls(tmp_path):
    clob = RecordingClob()
    data = RecordingData()
    service = MatchArchiveService(clob, data, root=tmp_path)
    match, groups = match_data()

    first = service.load_or_collect("epl", match, groups, now=KICKOFF + timedelta(hours=1))
    second = service.load_or_collect("epl", match, groups, now=KICKOFF + timedelta(hours=2))

    assert first is not None and first.source == "official_api"
    assert second is not None and second.source == "archive"
    assert len(clob.calls) == 1
    assert clob.calls[0][1:] == (
        int(WINDOW_START.timestamp()),
        int(FINISHED.timestamp()),
        1,
    )
    assert len(data.calls) == 1
    assert second.bundle.groups[0].markets[0].token_ids == ("token-home",)
    assert set(second.bundle.history.histories) == {"token-home"}
    assert set(second.bundle.trades.trades) == {"token-home"}
    assert [item.token_id for item in second.exclusions] == ["token-away"]
    assert "coverage_below_minimum" in second.exclusions[0].reason_codes
    assert (second.path / "events.parquet").is_file()
    assert (second.path / "price_quality.parquet").is_file()

    direct = service.load_complete("epl", 2026, "event-123")
    assert direct is not None and direct.source == "archive"
    assert service.find_complete("numeric", "event-123") is not None
    assert service.find_complete("numeric", "game-123") is not None
    assert service.find_complete("slug", "arsenal-chelsea") is not None
    assert len(clob.calls) == 1
    assert len(data.calls) == 1


def test_explicit_refresh_atomically_rebuilds_a_verified_partition(tmp_path):
    clob = RecordingClob()
    data = RecordingData()
    service = MatchArchiveService(clob, data, root=tmp_path)
    match, groups = match_data()
    first = service.load_or_collect(
        "epl", match, groups, now=KICKOFF + timedelta(hours=1)
    )
    refreshed_root = replace(groups[0], title="Arsenal vs Chelsea (refreshed)")
    refreshed_match = ResolvedMatch(refreshed_root, match.game_id)

    refreshed = service.load_or_collect(
        "epl",
        refreshed_match,
        (refreshed_root,),
        now=KICKOFF + timedelta(hours=2),
        refresh=True,
    )
    cached = service.load_or_collect(
        "epl",
        refreshed_match,
        (refreshed_root,),
        now=KICKOFF + timedelta(hours=3),
    )

    assert first is not None and refreshed is not None and cached is not None
    assert refreshed.source == "official_api"
    assert cached.source == "archive"
    assert cached.bundle.match.root_event.title == "Arsenal vs Chelsea (refreshed)"
    assert len(clob.calls) == 2
    assert len(data.calls) == 2
    assert verify_match_partition(refreshed.path).valid


def test_quality_rejected_refresh_retires_the_previous_formal_partition(tmp_path):
    service = MatchArchiveService(RecordingClob(), RecordingData(), root=tmp_path)
    match, groups = match_data()
    initial = service.load_or_collect(
        "epl", match, groups, now=KICKOFF + timedelta(hours=1)
    )
    service.price_client = RecordingClob(all_empty=True)

    rejected = service.load_or_collect(
        "epl",
        match,
        groups,
        now=KICKOFF + timedelta(hours=2),
        refresh=True,
    )

    assert initial is not None and rejected is not None
    assert rejected.source == "official_api"
    assert "no quality-approved outcome tokens" in rejected.warnings
    assert service.load_complete("epl", 2026, "event-123") is None
    assert read_verified_catalog(tmp_path).num_rows == 0
    assert read_audit_rejections(tmp_path).num_rows > 0


def test_failed_quality_rejected_retirement_restores_the_verified_partition(
    tmp_path, monkeypatch
):
    service = MatchArchiveService(RecordingClob(), RecordingData(), root=tmp_path)
    match, groups = match_data()
    initial = service.load_or_collect(
        "epl", match, groups, now=KICKOFF + timedelta(hours=1)
    )
    service.price_client = RecordingClob(all_empty=True)

    def failing_rebuild(_root):
        raise OSError("injected catalog rebuild failure")

    monkeypatch.setattr(service_module, "rebuild_catalog", failing_rebuild)

    with pytest.raises(
        ArchiveCollectionError,
        match="local archive retirement failed: injected catalog rebuild failure",
    ):
        service.load_or_collect(
            "epl",
            match,
            groups,
            now=KICKOFF + timedelta(hours=2),
            refresh=True,
        )

    restored = service.load_complete("epl", 2026, "event-123")
    assert initial is not None and restored is not None
    assert verify_match_partition(restored.path).valid
    assert read_verified_catalog(tmp_path).num_rows == 1


def test_retirement_failure_after_catalog_publish_restores_catalog_row(
    tmp_path, monkeypatch
):
    service = MatchArchiveService(RecordingClob(), RecordingData(), root=tmp_path)
    match, groups = match_data()
    initial = service.load_or_collect(
        "epl", match, groups, now=KICKOFF + timedelta(hours=1)
    )
    service.price_client = RecordingClob(all_empty=True)
    original_rebuild = service_module.rebuild_catalog

    def failing_after_publish(root):
        original_rebuild(root)
        raise OSError("injected failure after catalog publish")

    monkeypatch.setattr(service_module, "rebuild_catalog", failing_after_publish)

    with pytest.raises(
        ArchiveCollectionError,
        match="local archive retirement failed: injected failure after catalog publish",
    ):
        service.load_or_collect(
            "epl",
            match,
            groups,
            now=KICKOFF + timedelta(hours=2),
            refresh=True,
        )

    restored = service.load_complete("epl", 2026, "event-123")
    assert initial is not None and restored is not None
    assert read_verified_catalog(tmp_path).num_rows == 1


def test_compensating_catalog_failure_invalidates_catalog_for_find_self_heal(
    tmp_path, monkeypatch
):
    service = MatchArchiveService(RecordingClob(), RecordingData(), root=tmp_path)
    match, groups = match_data()
    initial = service.load_or_collect(
        "epl", match, groups, now=KICKOFF + timedelta(hours=1)
    )
    service.price_client = RecordingClob(all_empty=True)
    original_rebuild = service_module.rebuild_catalog
    rebuild_calls = 0

    def split_failure_rebuild(root):
        nonlocal rebuild_calls
        rebuild_calls += 1
        if rebuild_calls == 1:
            original_rebuild(root)
            raise OSError("injected failure after removal publish")
        raise OSError("injected compensating rebuild failure")

    monkeypatch.setattr(service_module, "rebuild_catalog", split_failure_rebuild)

    with pytest.raises(
        ArchiveCollectionError,
        match="local archive retirement failed: injected compensating rebuild failure",
    ):
        service.load_or_collect(
            "epl",
            match,
            groups,
            now=KICKOFF + timedelta(hours=2),
            refresh=True,
        )

    restored = service.load_complete("epl", 2026, "event-123")
    assert initial is not None and restored is not None
    assert verify_match_partition(restored.path).valid
    assert not (tmp_path / "catalog" / "matches.parquet").exists()

    monkeypatch.setattr(service_module, "rebuild_catalog", original_rebuild)
    found = service.find_complete("numeric", "event-123")

    assert found is not None
    assert read_verified_catalog(tmp_path).num_rows == 1


def test_reader_from_another_service_waits_during_partition_refresh(
    tmp_path, monkeypatch
):
    writer = MatchArchiveService(RecordingClob(), RecordingData(), root=tmp_path)
    reader = MatchArchiveService(RecordingClob(), RecordingData(), root=tmp_path)
    match, groups = match_data()
    initial = writer.load_or_collect(
        "epl", match, groups, now=KICKOFF + timedelta(hours=1)
    )
    refreshed_root = replace(groups[0], title="Arsenal vs Chelsea (refreshed)")
    refreshed_match = ResolvedMatch(refreshed_root, match.game_id)
    old_partition_moved = threading.Event()
    allow_new_partition_install = threading.Event()
    reader_started = threading.Event()
    reader_finished = threading.Event()
    original_write = service_module.write_match_partition

    def blocking_write(root, data, *, refresh=False):
        replace_calls = 0

        def blocking_replace(source, destination):
            nonlocal replace_calls
            replace_calls += 1
            os.replace(source, destination)
            if refresh and replace_calls == 1:
                old_partition_moved.set()
                assert allow_new_partition_install.wait(timeout=5)

        return original_write(
            root,
            data,
            refresh=refresh,
            replace=blocking_replace,
        )

    def read_complete():
        reader_started.set()
        result = reader.load_complete("epl", 2026, "event-123")
        reader_finished.set()
        return result

    monkeypatch.setattr(service_module, "write_match_partition", blocking_write)
    assert initial is not None
    with ThreadPoolExecutor(max_workers=2) as executor:
        refresh_future = executor.submit(
            writer.load_or_collect,
            "epl",
            refreshed_match,
            (refreshed_root,),
            now=KICKOFF + timedelta(hours=2),
            refresh=True,
        )
        assert old_partition_moved.wait(timeout=5)
        read_future = executor.submit(read_complete)
        assert reader_started.wait(timeout=5)
        try:
            assert not reader_finished.wait(timeout=0.1)
        finally:
            allow_new_partition_install.set()

        refreshed = refresh_future.result(timeout=5)
        concurrent_read = read_future.result(timeout=5)

    assert refreshed is not None and concurrent_read is not None
    assert concurrent_read.bundle.match.root_event.title in {
        "Arsenal vs Chelsea",
        "Arsenal vs Chelsea (refreshed)",
    }
    assert verify_match_partition(concurrent_read.path).valid


def test_find_from_another_service_waits_before_rebuilding_catalog_during_refresh(
    tmp_path, monkeypatch
):
    writer = MatchArchiveService(RecordingClob(), RecordingData(), root=tmp_path)
    finder = MatchArchiveService(RecordingClob(), RecordingData(), root=tmp_path)
    match, groups = match_data()
    initial = writer.load_or_collect(
        "epl", match, groups, now=KICKOFF + timedelta(hours=1)
    )
    refreshed_root = replace(groups[0], title="Arsenal vs Chelsea (refreshed)")
    refreshed_match = ResolvedMatch(refreshed_root, match.game_id)
    old_partition_moved = threading.Event()
    allow_new_partition_install = threading.Event()
    finder_started = threading.Event()
    finder_finished = threading.Event()
    original_write = service_module.write_match_partition

    def blocking_write(root, data, *, refresh=False):
        replace_calls = 0

        def blocking_replace(source, destination):
            nonlocal replace_calls
            replace_calls += 1
            os.replace(source, destination)
            if refresh and replace_calls == 1:
                old_partition_moved.set()
                assert allow_new_partition_install.wait(timeout=5)

        return original_write(
            root,
            data,
            refresh=refresh,
            replace=blocking_replace,
        )

    def find_complete():
        finder_started.set()
        result = finder.find_complete("numeric", "event-123")
        finder_finished.set()
        return result

    assert initial is not None
    (tmp_path / "catalog" / "matches.parquet").unlink()
    monkeypatch.setattr(service_module, "write_match_partition", blocking_write)
    with ThreadPoolExecutor(max_workers=2) as executor:
        refresh_future = executor.submit(
            writer.load_or_collect,
            "epl",
            refreshed_match,
            (refreshed_root,),
            now=KICKOFF + timedelta(hours=2),
            refresh=True,
        )
        assert old_partition_moved.wait(timeout=5)
        find_future = executor.submit(find_complete)
        assert finder_started.wait(timeout=5)
        try:
            assert not finder_finished.wait(timeout=0.1)
        finally:
            allow_new_partition_install.set()

        refreshed = refresh_future.result(timeout=5)
        found = find_future.result(timeout=5)

    assert refreshed is not None and found is not None
    assert found.bundle.match.root_event.title in {
        "Arsenal vs Chelsea",
        "Arsenal vs Chelsea (refreshed)",
    }
    assert read_verified_catalog(tmp_path).num_rows == 1


def test_concurrent_distinct_partition_refreshes_publish_a_complete_catalog(
    tmp_path, monkeypatch
):
    first_service = MatchArchiveService(RecordingClob(), RecordingData(), root=tmp_path)
    second_service = MatchArchiveService(RecordingClob(), RecordingData(), root=tmp_path)
    first_match, first_groups = match_data()
    second_root = replace(
        first_groups[0],
        id="event-456",
        slug="liverpool-everton",
        title="Liverpool vs Everton",
        game_id="game-456",
    )
    second_match = ResolvedMatch(second_root, "game-456")
    assert (
        first_service.load_or_collect(
            "epl",
            first_match,
            first_groups,
            now=KICKOFF + timedelta(hours=1),
        )
        is not None
    )
    assert (
        second_service.load_or_collect(
            "epl",
            second_match,
            (second_root,),
            now=KICKOFF + timedelta(hours=1),
        )
        is not None
    )
    refreshed_first_root = replace(first_groups[0], title="Arsenal vs Chelsea v2")
    refreshed_second_root = replace(second_root, title="Liverpool vs Everton v2")
    refreshed_first = ResolvedMatch(refreshed_first_root, first_match.game_id)
    refreshed_second = ResolvedMatch(refreshed_second_root, second_match.game_id)
    second_old_partition_moved = threading.Event()
    allow_second_partition_install = threading.Event()
    first_write_entered = threading.Event()
    first_catalog_ready = threading.Event()
    allow_first_catalog_publish = threading.Event()
    write_context = threading.local()
    original_write = service_module.write_match_partition
    original_rebuild = service_module.rebuild_catalog

    def coordinated_write(root, data, *, refresh=False):
        write_context.match_id = data.match_id
        if data.match_id == "event-123":
            first_write_entered.set()

        replace_calls = 0

        def coordinated_replace(source, destination):
            nonlocal replace_calls
            replace_calls += 1
            os.replace(source, destination)
            if (
                data.match_id == "event-456"
                and refresh
                and replace_calls == 1
            ):
                second_old_partition_moved.set()
                assert allow_second_partition_install.wait(timeout=10)

        return original_write(
            root,
            data,
            refresh=refresh,
            replace=coordinated_replace,
        )

    def coordinated_rebuild(root):
        if getattr(write_context, "match_id", None) != "event-123":
            return original_rebuild(root)

        def delayed_catalog_publish(source, destination):
            first_catalog_ready.set()
            assert allow_first_catalog_publish.wait(timeout=10)
            os.replace(source, destination)

        return original_rebuild(root, replace=delayed_catalog_publish)

    monkeypatch.setattr(service_module, "write_match_partition", coordinated_write)
    monkeypatch.setattr(service_module, "rebuild_catalog", coordinated_rebuild)
    with ThreadPoolExecutor(max_workers=2) as executor:
        second_future = executor.submit(
            second_service.load_or_collect,
            "epl",
            refreshed_second,
            (refreshed_second_root,),
            now=KICKOFF + timedelta(hours=2),
            refresh=True,
        )
        assert second_old_partition_moved.wait(timeout=5)
        first_future = executor.submit(
            first_service.load_or_collect,
            "epl",
            refreshed_first,
            (refreshed_first_root,),
            now=KICKOFF + timedelta(hours=2),
            refresh=True,
        )
        first_entered_during_gap = first_write_entered.wait(timeout=2)
        try:
            if first_entered_during_gap:
                assert first_catalog_ready.wait(timeout=5)
                allow_second_partition_install.set()
                second_future.result(timeout=5)
                allow_first_catalog_publish.set()
            else:
                allow_second_partition_install.set()
                allow_first_catalog_publish.set()

            first_result = first_future.result(timeout=10)
            second_result = second_future.result(timeout=10)
        finally:
            allow_second_partition_install.set()
            allow_first_catalog_publish.set()

    assert first_result is not None and second_result is not None
    rows = read_verified_catalog(tmp_path).to_pylist()
    assert {row["match_id"] for row in rows} == {"event-123", "event-456"}


def test_live_match_never_reads_or_writes_a_disk_partition(tmp_path):
    clob = RecordingClob()
    data = RecordingData()
    service = MatchArchiveService(clob, data, root=tmp_path)
    match, groups = match_data(ended=False)

    result = service.load_or_collect("epl", match, groups, now=KICKOFF)

    assert result is None
    assert clob.calls == []
    assert data.calls == []
    assert not (tmp_path / "dataset").exists()


def test_api_failure_does_not_publish_a_complete_partition(tmp_path):
    service = MatchArchiveService(RecordingClob(fail=True), RecordingData(), root=tmp_path)
    match, groups = match_data()

    with pytest.raises(ArchiveCollectionError, match="clob unavailable"):
        service.load_or_collect("epl", match, groups, now=KICKOFF + timedelta(hours=1))

    assert not (tmp_path / "dataset").exists()


def test_successful_empty_history_is_audited_without_publishing_a_partition(tmp_path):
    service = MatchArchiveService(
        RecordingClob(all_empty=True), RecordingData(), root=tmp_path
    )
    match, groups = match_data()

    result = service.load_or_collect(
        "epl", match, groups, now=KICKOFF + timedelta(hours=1)
    )

    audit = read_audit_rejections(tmp_path).to_pylist()
    assert result is not None and result.source == "official_api"
    assert result.bundle.groups == ()
    assert result.bundle.history.histories == {}
    assert result.bundle.trades.trades == {}
    assert len(result.exclusions) == 2
    assert "no quality-approved outcome tokens" in result.warnings
    assert {row["token_id"] for row in audit} == {"token-home", "token-away"}
    assert {row["reason_code"] for row in audit} >= {
        "coverage_below_minimum",
        "entry_minute_missing",
    }
    assert not (tmp_path / "dataset").exists()


def test_invalid_official_outcome_token_mapping_is_audited_and_never_requested(
    tmp_path,
):
    clob = RecordingClob()
    data = RecordingData()
    service = MatchArchiveService(clob, data, root=tmp_path)
    match, groups = match_data()
    invalid_market = MarketInfo.from_api(
        {
            "id": "market-invalid",
            "conditionId": "condition-invalid",
            "sportsMarketType": "totals",
            "outcomes": '["Over", "Under"]',
            "clobTokenIds": '["token-invalid"]',
            "enableOrderBook": True,
        }
    )
    invalid_group = EventGroup(
        id="event-invalid",
        title="Arsenal vs Chelsea - More Markets",
        slug="arsenal-chelsea-more",
        game_id="game-123",
        series_slug="premier-league",
        series_ids=("epl",),
        start_time=KICKOFF,
        finished_time=FINISHED,
        closed=True,
        ended=True,
        score="1-0",
        volume=10,
        markets=(invalid_market,),
    )

    result = service.load_or_collect(
        "epl", match, (*groups, invalid_group), now=KICKOFF + timedelta(hours=1)
    )

    assert result is not None
    requested = {token for call in clob.calls for token in call[0]}
    assert "token-invalid" not in requested
    invalid = next(item for item in result.exclusions if item.market_id == "market-invalid")
    assert invalid.token_id == "token-invalid"
    assert invalid.reason_codes == ("invalid_outcome_token_mapping",)
    assert {group.id for group in result.bundle.groups} == {"event-123"}


def test_concurrent_terminal_calls_publish_only_once(tmp_path):
    clob = RecordingClob()
    data = RecordingData()
    service = MatchArchiveService(clob, data, root=tmp_path)
    match, groups = match_data()

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(
            executor.map(
                lambda _: service.load_or_collect(
                    "epl", match, groups, now=KICKOFF + timedelta(hours=1)
                ),
                range(4),
            )
        )

    assert [result.source for result in results if result is not None].count(
        "official_api"
    ) == 1
    assert len(clob.calls) == 1
    assert len(data.calls) == 1


def test_corrupt_partition_is_rebuilt_from_official_apis(tmp_path):
    clob = RecordingClob()
    data = RecordingData()
    service = MatchArchiveService(clob, data, root=tmp_path)
    match, groups = match_data()
    first = service.load_or_collect(
        "epl", match, groups, now=KICKOFF + timedelta(hours=1)
    )
    assert first is not None
    with (first.path / "prices.parquet").open("ab") as stream:
        stream.write(b"corrupt")

    rebuilt = service.load_or_collect(
        "epl", match, groups, now=KICKOFF + timedelta(hours=2)
    )

    assert rebuilt is not None and rebuilt.source == "official_api"
    assert rebuilt.warnings and "invalid local archive" in rebuilt.warnings[0]
    assert len(clob.calls) == 2
    assert len(data.calls) == 2
    assert verify_match_partition(rebuilt.path).valid


def test_closed_time_fallback_and_nullable_tick_round_trip(tmp_path):
    service = MatchArchiveService(RecordingClob(), RecordingData(), root=tmp_path)
    match, groups = match_data()
    market = replace(groups[0].markets[0], min_tick_size=None)
    root = replace(groups[0], finished_time=None, markets=(market,))
    match = ResolvedMatch(root, match.game_id)

    result = service.load_or_collect(
        "epl", match, (root,), now=KICKOFF + timedelta(hours=1)
    )

    assert result is not None
    archived_market = result.bundle.groups[0].markets[0]
    assert archived_market.min_tick_size is None
    assert result.bundle.match.root_event.finished_time == FINISHED
    manifest = json.loads((result.path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["finished_utc"] == FINISHED.isoformat().replace("+00:00", "Z")
    assert manifest["finished_source"] == "market_closedTime"


def test_write_failure_returns_quality_filtered_official_data_without_cache_hit(
    tmp_path, monkeypatch
):
    clob = RecordingClob()
    data = RecordingData()
    service = MatchArchiveService(clob, data, root=tmp_path)
    match, groups = match_data()
    monkeypatch.setattr(
        service_module,
        "write_match_partition",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk full")),
    )

    result = service.load_or_collect(
        "epl", match, groups, now=KICKOFF + timedelta(hours=1)
    )

    assert result is not None and result.source == "official_api"
    assert set(result.bundle.history.histories) == {"token-home"}
    assert result.bundle.groups[0].markets[0].token_ids == ("token-home",)
    assert any("disk full" in warning for warning in result.warnings)
    assert not (tmp_path / "dataset").exists()
