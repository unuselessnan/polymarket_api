import json
from datetime import UTC, datetime

import httpx

from polymarket_dashboard.api import ClobClient, GammaClient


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
