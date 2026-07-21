import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Event, Lock

import httpx
import pytest

import polymarket_dashboard.api as api_module
from polymarket_dashboard.api import ClobClient, DataApiClient, GammaClient


def test_default_http_clients_size_connection_pools_for_match_concurrency(monkeypatch):
    captured = []
    sentinel = object()

    def record_client(**kwargs):
        captured.append(kwargs)
        return sentinel

    monkeypatch.setattr(api_module.httpx, "Client", record_client)

    clients = (GammaClient(), ClobClient(), DataApiClient())

    assert all(client.http_client is sentinel for client in clients)
    assert len(captured) == 3
    assert all(options["limits"].max_connections == 96 for options in captured)
    assert all(
        options["limits"].max_keepalive_connections == 72 for options in captured
    )


def test_gamma_client_logs_safe_request_attempts_retries_and_success(caplog):
    statuses = iter([500, 200])

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(statuses), json={"id": "654615"})

    client = GammaClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _seconds: None,
    )

    with caplog.at_level(logging.INFO, logger="polymarket_dashboard.api"):
        assert client.get_event_by_id("654615") == {"id": "654615"}

    messages = [record.getMessage() for record in caplog.records]
    assert any("phase=start" in message and "attempt=1/4" in message for message in messages)
    assert any("phase=retry" in message and "status=500" in message for message in messages)
    assert any("phase=success" in message and "attempt=2/4" in message for message in messages)
    assert all("654615" not in message for message in messages)


def test_gamma_client_lists_open_and_closed_game_events_without_duplicates():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        closed = request.url.params["closed"]
        event_ids = ["active", "shared"] if closed == "false" else ["closed", "shared"]
        payload = {"events": [{"id": event_id} for event_id in event_ids]}
        return httpx.Response(200, content=json.dumps(payload).encode())

    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(transport=transport)
    client = GammaClient(http_client=http_client, sleep=lambda _seconds: None)

    events = client.list_events_by_game_id("90086997")

    assert [event["id"] for event in events] == ["active", "shared", "closed"]
    assert [request.url.params["closed"] for request in requests] == ["false", "true"]


def test_gamma_client_retries_three_times_after_server_errors():
    statuses = iter([500, 500, 500, 200])
    sleeps = []

    def handler(_request: httpx.Request) -> httpx.Response:
        status = next(statuses)
        return httpx.Response(status, json={"id": "654615"})

    client = GammaClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=sleeps.append,
    )

    event = client.get_event_by_id("654615")

    assert event == {"id": "654615"}
    assert sleeps == [0.5, 1.0, 2.0]


def test_gamma_client_retries_http_request_timeout_status():
    statuses = iter([408, 200])
    sleeps = []

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(statuses), json={"id": "654615"})

    client = GammaClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=sleeps.append,
    )

    assert client.get_event_by_id("654615") == {"id": "654615"}
    assert sleeps == [0.5]


def test_clob_client_posts_batch_history_without_interval():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={"history": {"token-1": [{"t": 1782900000, "p": 0.42}]}},
        )

    client = ClobClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _seconds: None,
    )

    histories = client.get_batch_price_history(
        ["token-1"],
        start_ts=1782900000,
        end_ts=1783290600,
        fidelity=1,
    )

    assert captured == {
        "markets": ["token-1"],
        "start_ts": 1782900000,
        "end_ts": 1783290600,
        "fidelity": 1,
    }
    assert histories["token-1"][0]["p"] == 0.42


def test_clob_client_respects_retry_after_on_rate_limit():
    statuses = iter([429, 200])
    sleeps = []

    def handler(_request: httpx.Request) -> httpx.Response:
        status = next(statuses)
        return httpx.Response(
            status,
            headers={"Retry-After": "3.5"} if status == 429 else {},
            json={"history": {}},
        )

    client = ClobClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=sleeps.append,
    )

    client.get_batch_price_history(
        ["token-1"],
        start_ts=1782900000,
        end_ts=1783290600,
        fidelity=1,
    )

    assert sleeps == [3.5]


def test_gamma_client_retries_request_timeouts_with_backoff():
    attempts = 0
    sleeps = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 4:
            raise httpx.ReadTimeout("timeout", request=request)
        return httpx.Response(200, json={"id": "654615"})

    client = GammaClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=sleeps.append,
    )

    assert client.get_event_by_id("654615") == {"id": "654615"}
    assert sleeps == [0.5, 1.0, 2.0]


def test_gamma_client_paginates_series_events_with_date_filters():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        cursor = request.url.params.get("after_cursor")
        if cursor is None:
            return httpx.Response(
                200,
                json={"events": [{"id": "root"}], "next_cursor": "next-page"},
            )
        return httpx.Response(
            200,
            json={"events": [{"id": "exact-score"}], "next_cursor": ""},
        )

    client = GammaClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _seconds: None,
    )

    events = client.list_events_by_series(
        ["11433", "10204"],
        start_time_min=datetime(2026, 7, 1, tzinfo=UTC),
        start_time_max=datetime(2026, 7, 31, 23, 59, tzinfo=UTC),
    )

    assert [event["id"] for event in events] == ["root", "exact-score"]
    assert requests[0].url.params.get_list("series_id") == ["11433", "10204"]
    assert requests[0].url.params["include_children"] == "true"
    assert requests[0].url.params["start_time_min"] == "2026-07-01T00:00:00+00:00"
    assert requests[1].url.params["after_cursor"] == "next-page"


def test_gamma_client_loads_competition_catalog_metadata():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sports":
            return httpx.Response(200, json=[{"sport": "epl", "series": "10188"}])
        if request.url.path == "/series":
            assert request.url.params["exclude_events"] == "true"
            return httpx.Response(200, json=[{"id": "10188", "title": "Premier League"}])
        if request.url.path == "/tags/slug/soccer":
            return httpx.Response(200, json={"id": "100350", "slug": "soccer"})
        raise AssertionError(request.url)

    client = GammaClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _seconds: None,
    )

    assert client.get_sports_metadata()[0]["sport"] == "epl"
    assert client.list_series_metadata()[0]["id"] == "10188"
    assert client.get_tag_by_slug("soccer")["id"] == "100350"


def test_gamma_client_paginates_all_series_metadata_in_fifty_item_pages():
    offsets = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/series"
        offset = int(request.url.params["offset"])
        offsets.append(offset)
        count = 50 if offset == 0 else 1
        return httpx.Response(
            200,
            json=[{"id": str(offset + index)} for index in range(count)],
        )

    client = GammaClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _seconds: None,
    )

    series = client.list_series_metadata()

    assert len(series) == 51
    assert offsets == [0, 50]


def test_gamma_client_loads_only_requested_series_details_in_input_order():
    paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        series_id = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"id": series_id, "title": f"Series {series_id}"})

    client = GammaClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _seconds: None,
    )

    series = client.get_series_by_ids(["11433", "10188"])

    assert [item["id"] for item in series] == ["11433", "10188"]
    assert sorted(paths) == ["/series/10188", "/series/11433"]


def test_data_api_client_fetches_public_taker_trades_for_event_window():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(request.url.params)
        return httpx.Response(
            200,
            json=[
                {
                    "asset": "yes-1-0",
                    "timestamp": 1783281300,
                    "price": 0.31,
                    "side": "SELL",
                    "size": 100,
                    "transactionHash": "0xtrade",
                }
            ],
        )

    client = DataApiClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _seconds: None,
    )

    rows = client.get_event_trades(
        "636345", start_ts=1783278000, end_ts=1783285200
    )

    assert captured == {
        "eventId": "636345",
        "start": "1783278000",
        "end": "1783285200",
        "limit": "10000",
        "offset": "0",
        "takerOnly": "true",
    }
    assert rows[0]["side"] == "SELL"


def test_data_api_client_bounds_concurrent_requests():
    entered = Event()
    release = Event()
    lock = Lock()
    active = 0
    max_active = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
            if active == 2:
                entered.set()
        try:
            assert release.wait(timeout=2)
            return httpx.Response(200, json=[])
        finally:
            with lock:
                active -= 1

    client = DataApiClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _seconds: None,
        max_concurrent_requests=2,
    )

    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [
            executor.submit(
                client.get_market_trades,
                f"condition-{index}",
                start_ts=1783278000,
                end_ts=1783285200,
            )
            for index in range(4)
        ]
        assert entered.wait(timeout=2)
        release.set()
        assert all(future.result() == [] for future in futures)

    assert max_active == 2


@pytest.mark.parametrize("max_concurrent_requests", [0, -1])
def test_data_api_client_rejects_non_positive_concurrency(max_concurrent_requests):
    with pytest.raises(ValueError, match="max_concurrent_requests"):
        DataApiClient(max_concurrent_requests=max_concurrent_requests)


def test_data_api_client_fetches_all_taker_trades_for_selected_condition():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(request.url.params)
        return httpx.Response(200, json=[])

    client = DataApiClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _seconds: None,
    )

    rows = client.get_market_trades(
        "0xcondition", start_ts=1783278000, end_ts=1783285200
    )

    assert rows == []
    assert captured == {
        "market": "0xcondition",
        "start": "1783278000",
        "end": "1783285200",
        "limit": "10000",
        "offset": "0",
        "takerOnly": "true",
    }


@pytest.mark.parametrize("row_count", [10000, 20000, 20001])
def test_data_api_client_time_slices_trade_windows_past_offset_cap(row_count):
    base_timestamp = 1783278000
    rows = [
        {"asset": "token", "timestamp": base_timestamp + index}
        for index in range(row_count)
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        start = int(request.url.params["start"])
        end = int(request.url.params["end"])
        offset = int(request.url.params["offset"])
        limit = int(request.url.params["limit"])
        window = [row for row in rows if start <= row["timestamp"] <= end]
        return httpx.Response(200, json=window[offset : offset + limit])

    client = DataApiClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _seconds: None,
    )

    result = client.get_event_trades(
        "636345",
        start_ts=base_timestamp,
        end_ts=base_timestamp + row_count - 1,
    )

    assert len(result) == row_count
    assert {row["timestamp"] for row in result} == {
        base_timestamp + index for index in range(row_count)
    }
