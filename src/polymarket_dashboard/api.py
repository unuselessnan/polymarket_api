"""HTTP clients for Polymarket's public Gamma and CLOB APIs."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import BoundedSemaphore
from time import perf_counter
from typing import Any

import httpx

logger = logging.getLogger(__name__)
MAX_REQUEST_ATTEMPTS = 4
HTTP_MAX_CONNECTIONS = 96
HTTP_MAX_KEEPALIVE_CONNECTIONS = 72
DATA_API_MAX_CONCURRENT_REQUESTS = 8


def _http_limits() -> httpx.Limits:
    return httpx.Limits(
        max_connections=HTTP_MAX_CONNECTIONS,
        max_keepalive_connections=HTTP_MAX_KEEPALIVE_CONNECTIONS,
    )


def _safe_endpoint(path: str) -> str:
    """Return a diagnostic endpoint name without API identifiers or parameters."""
    patterns = (
        (r"^/events/slug/[^/]+$", "/events/slug/:slug"),
        (r"^/events/[^/]+$", "/events/:id"),
        (r"^/series/[^/]+$", "/series/:id"),
        (r"^/tags/slug/[^/]+$", "/tags/slug/:slug"),
    )
    for pattern, replacement in patterns:
        if re.fullmatch(pattern, path):
            return replacement
    return path


def _aware_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.utcoffset() is not None else None


def _request_json_with_retry(
    *,
    api: str,
    path: str,
    request: Callable[[], httpx.Response],
    sleep: Callable[[float], None],
) -> Any:
    delays = (0.5, 1.0, 2.0)
    endpoint = _safe_endpoint(path)
    for attempt in range(MAX_REQUEST_ATTEMPTS):
        attempt_number = attempt + 1
        started = perf_counter()
        logger.info(
            "api_request api=%s endpoint=%s phase=start attempt=%s/%s",
            api,
            endpoint,
            attempt_number,
            MAX_REQUEST_ATTEMPTS,
        )
        try:
            response = request()
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPStatusError as error:
            elapsed_ms = round((perf_counter() - started) * 1000)
            status = error.response.status_code
            retryable = status in {408, 429} or status >= 500
            if not retryable or attempt_number == MAX_REQUEST_ATTEMPTS:
                logger.error(
                    "api_request api=%s endpoint=%s phase=failure attempt=%s/%s "
                    "status=%s elapsed_ms=%s",
                    api,
                    endpoint,
                    attempt_number,
                    MAX_REQUEST_ATTEMPTS,
                    status,
                    elapsed_ms,
                )
                raise
            retry_after = error.response.headers.get("Retry-After")
            delay = float(retry_after) if retry_after else delays[attempt]
            logger.warning(
                "api_request api=%s endpoint=%s phase=retry attempt=%s/%s "
                "status=%s elapsed_ms=%s backoff_s=%s",
                api,
                endpoint,
                attempt_number,
                MAX_REQUEST_ATTEMPTS,
                status,
                elapsed_ms,
                delay,
            )
            sleep(delay)
        except httpx.RequestError as error:
            elapsed_ms = round((perf_counter() - started) * 1000)
            if attempt_number == MAX_REQUEST_ATTEMPTS:
                logger.error(
                    "api_request api=%s endpoint=%s phase=failure attempt=%s/%s "
                    "error=%s elapsed_ms=%s",
                    api,
                    endpoint,
                    attempt_number,
                    MAX_REQUEST_ATTEMPTS,
                    error.__class__.__name__,
                    elapsed_ms,
                )
                raise
            delay = delays[attempt]
            logger.warning(
                "api_request api=%s endpoint=%s phase=retry attempt=%s/%s "
                "error=%s elapsed_ms=%s backoff_s=%s",
                api,
                endpoint,
                attempt_number,
                MAX_REQUEST_ATTEMPTS,
                error.__class__.__name__,
                elapsed_ms,
                delay,
            )
            sleep(delay)
        except Exception as error:
            elapsed_ms = round((perf_counter() - started) * 1000)
            logger.error(
                "api_request api=%s endpoint=%s phase=failure attempt=%s/%s "
                "error=%s elapsed_ms=%s",
                api,
                endpoint,
                attempt_number,
                MAX_REQUEST_ATTEMPTS,
                error.__class__.__name__,
                elapsed_ms,
            )
            raise
        else:
            elapsed_ms = round((perf_counter() - started) * 1000)
            logger.info(
                "api_request api=%s endpoint=%s phase=success attempt=%s/%s "
                "status=%s elapsed_ms=%s",
                api,
                endpoint,
                attempt_number,
                MAX_REQUEST_ATTEMPTS,
                response.status_code,
                elapsed_ms,
            )
            return payload
    raise RuntimeError("unreachable")


class GammaClient:
    base_url = "https://gamma-api.polymarket.com"

    def __init__(
        self,
        *,
        http_client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.http_client = http_client or httpx.Client(
            timeout=httpx.Timeout(60, connect=5),
            headers={"User-Agent": "polymarket-football-dashboard/0.1"},
            limits=_http_limits(),
        )
        self.sleep = sleep

    def _get(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        return _request_json_with_retry(
            api="gamma",
            path=path,
            request=lambda: self.http_client.get(
                f"{self.base_url}{path}", params=params
            ),
            sleep=self.sleep,
        )

    def get_event_by_id(self, event_id: str) -> dict[str, Any] | None:
        try:
            return self._get(f"/events/{event_id}")
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 404:
                return None
            raise

    def get_event_by_slug(self, slug: str) -> dict[str, Any] | None:
        try:
            return self._get(f"/events/slug/{slug}")
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 404:
                return None
            raise

    def _list_keyset(self, **params: Any) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        while True:
            request_params = {"limit": 500, "include_children": "true", **params}
            if cursor is not None:
                request_params["after_cursor"] = cursor
            payload = self._get("/events/keyset", params=request_params)
            events.extend(payload.get("events") or [])
            next_cursor = payload.get("next_cursor")
            if not next_cursor:
                break
            normalized_cursor = str(next_cursor)
            if normalized_cursor in seen_cursors:
                raise RuntimeError("Gamma returned a repeated pagination cursor")
            seen_cursors.add(normalized_cursor)
            cursor = normalized_cursor
        return events

    def get_sports_metadata(self) -> list[dict[str, Any]]:
        return list(self._get("/sports") or [])

    def list_series_metadata(self) -> list[dict[str, Any]]:
        page_size = 50
        offset = 0
        series: list[dict[str, Any]] = []
        while True:
            page = list(
                self._get(
                "/series",
                    params={
                        "limit": page_size,
                        "offset": offset,
                        "exclude_events": "true",
                    },
                )
                or []
            )
            series.extend(page)
            if len(page) < page_size:
                break
            offset += page_size
        return series

    def list_tags_metadata(self) -> list[dict[str, Any]]:
        return list(self._get("/tags", params={"limit": 10000}) or [])

    def get_tag_by_slug(self, slug: str) -> dict[str, Any]:
        return dict(self._get(f"/tags/slug/{slug}") or {})

    def get_series_by_ids(self, series_ids: list[str]) -> list[dict[str, Any]]:
        if not series_ids:
            return []
        with ThreadPoolExecutor(max_workers=min(16, len(series_ids))) as executor:
            return list(
                executor.map(
                    lambda series_id: self._get(f"/series/{series_id}"),
                    series_ids,
                )
            )

    def list_events_by_series(
        self,
        series_ids: list[str],
        *,
        start_time_min: datetime | None = None,
        start_time_max: datetime | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"series_id": series_ids}
        if start_time_min is not None:
            params["start_time_min"] = start_time_min.isoformat()
        if start_time_max is not None:
            params["start_time_max"] = start_time_max.isoformat()
        events: dict[str, dict[str, Any]] = {}
        for event in self._list_keyset(**params):
            events.setdefault(str(event["id"]), event)
        return list(events.values())

    def list_events_by_tag(
        self,
        tag_slug: str,
        *,
        start_time_min: datetime,
        start_time_max: datetime,
    ) -> list[dict[str, Any]]:
        return self._list_keyset(
            tag_slug=tag_slug,
            closed="false",
            start_time_min=start_time_min.isoformat(),
            start_time_max=start_time_max.isoformat(),
        )

    def list_markets_opened_since(
        self,
        tag_id: str,
        *,
        cutoff: datetime,
    ) -> list[dict[str, Any]]:
        """List official markets ordered by accepting-orders time down to cutoff."""
        if cutoff.utcoffset() is None:
            raise ValueError("cutoff must be timezone-aware")

        page_size = 100
        offset = 0
        markets: list[dict[str, Any]] = []
        seen_pages: set[tuple[str, ...]] = set()
        previous_timestamp: datetime | None = None
        while True:
            page = self._get(
                "/markets",
                params={
                    "limit": page_size,
                    "offset": offset,
                    "order": "acceptingOrdersTimestamp",
                    "ascending": "false",
                    "closed": "false",
                    "tag_id": tag_id,
                    "related_tags": "true",
                },
            )
            if not isinstance(page, list):
                raise ValueError("Gamma markets response must be a list")

            signature = tuple(
                str(item.get("id") or "") if isinstance(item, dict) else repr(item)
                for item in page
            )
            if signature in seen_pages:
                raise RuntimeError("Gamma markets pagination returned a repeated page")
            seen_pages.add(signature)

            timestamps = [
                _aware_datetime(item.get("acceptingOrdersTimestamp"))
                if isinstance(item, dict)
                else None
                for item in page
            ]
            for timestamp in timestamps:
                if timestamp is None:
                    continue
                if previous_timestamp is not None and timestamp > previous_timestamp:
                    raise ValueError(
                        "Gamma markets are not ordered by acceptingOrdersTimestamp descending"
                    )
                previous_timestamp = timestamp

            for item, timestamp in zip(page, timestamps, strict=True):
                if not isinstance(item, dict):
                    markets.append({"_invalid_payload": item})
                    continue
                if timestamp is None:
                    markets.append(item)
                    continue
                if timestamp < cutoff:
                    return markets
                markets.append(item)

            if len(page) < page_size:
                return markets
            offset += page_size

    def list_events_by_game_id(self, game_id: str) -> list[dict[str, Any]]:
        events: dict[str, dict[str, Any]] = {}
        for closed in ("false", "true"):
            for event in self._list_keyset(game_id=game_id, closed=closed):
                events.setdefault(str(event["id"]), event)
        return list(events.values())

    def search_events(self, title: str, *, closed: bool) -> list[dict[str, Any]]:
        return self._list_keyset(title_search=title, closed=str(closed).lower())

    def list_related_events(self, event_id: str, *, closed: bool) -> list[dict[str, Any]]:
        return self._list_keyset(parent_event_id=event_id, closed=str(closed).lower())


class ClobClient:
    base_url = "https://clob.polymarket.com"

    def __init__(
        self,
        *,
        http_client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.http_client = http_client or httpx.Client(
            timeout=httpx.Timeout(60, connect=5),
            headers={"User-Agent": "polymarket-football-dashboard/0.1"},
            limits=_http_limits(),
        )
        self.sleep = sleep

    def _get(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        return _request_json_with_retry(
            api="clob",
            path=path,
            request=lambda: self.http_client.get(f"{self.base_url}{path}", params=params),
            sleep=self.sleep,
        )

    def _post(self, path: str, *, json: Any) -> Any:
        return _request_json_with_retry(
            api="clob",
            path=path,
            request=lambda: self.http_client.post(
                f"{self.base_url}{path}", json=json
            ),
            sleep=self.sleep,
        )

    def get_batch_price_history(
        self,
        token_ids: list[str],
        *,
        start_ts: int,
        end_ts: int,
        fidelity: int,
    ) -> dict[str, list[dict[str, Any]]]:
        payload = self._post(
            "/batch-prices-history",
            json={
                "markets": token_ids,
                "start_ts": start_ts,
                "end_ts": end_ts,
                "fidelity": fidelity,
            },
        )
        return dict(payload.get("history") or {})

    def get_order_books(self, token_ids: list[str]) -> dict[str, dict[str, Any]]:
        books: dict[str, dict[str, Any]] = {}
        for start in range(0, len(token_ids), 500):
            batch = token_ids[start : start + 500]
            payload = self._post(
                "/books",
                json=[{"token_id": token_id} for token_id in batch],
            )
            for item in payload or []:
                books[str(item["asset_id"])] = dict(item)
        return books

    def get_clob_market_info(self, condition_id: str) -> dict[str, Any]:
        return dict(self._get(f"/clob-markets/{condition_id}") or {})


class DataApiClient:
    """Public executed-trade client used to validate backtest exits."""

    base_url = "https://data-api.polymarket.com"

    def __init__(
        self,
        *,
        http_client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_concurrent_requests: int = DATA_API_MAX_CONCURRENT_REQUESTS,
    ) -> None:
        if max_concurrent_requests <= 0:
            raise ValueError("max_concurrent_requests must be greater than zero")
        self.http_client = http_client or httpx.Client(
            timeout=httpx.Timeout(60, connect=5),
            headers={"User-Agent": "polymarket-football-dashboard/0.1"},
            limits=_http_limits(),
        )
        self.sleep = sleep
        self._request_slots = BoundedSemaphore(max_concurrent_requests)

    def _get(self, path: str, *, params: dict[str, Any]) -> Any:
        with self._request_slots:
            return _request_json_with_retry(
                api="data",
                path=path,
                request=lambda: self.http_client.get(
                    f"{self.base_url}{path}", params=params
                ),
                sleep=self.sleep,
            )

    def get_event_trades(
        self,
        event_id: str,
        *,
        start_ts: int,
        end_ts: int,
    ) -> list[dict[str, Any]]:
        return self._get_trades(
            {"eventId": event_id},
            start_ts=start_ts,
            end_ts=end_ts,
        )

    def get_market_trades(
        self,
        condition_id: str,
        *,
        start_ts: int,
        end_ts: int,
    ) -> list[dict[str, Any]]:
        return self._get_trades(
            {"market": condition_id},
            start_ts=start_ts,
            end_ts=end_ts,
        )

    def _get_trades(
        self,
        filters: dict[str, Any],
        *,
        start_ts: int,
        end_ts: int,
    ) -> list[dict[str, Any]]:
        def window(window_start: int, window_end: int) -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            for offset in (0, 10000):
                page = list(
                    self._get(
                        "/trades",
                        params={
                            **filters,
                            "start": window_start,
                            "end": window_end,
                            "limit": 10000,
                            "offset": offset,
                            "takerOnly": "true",
                        },
                    )
                    or []
                )
                rows.extend(page)
                if len(page) < 10000:
                    return rows

            if window_start >= window_end:
                raise RuntimeError("单秒成交记录超过 Data API 分页上限")
            midpoint = (window_start + window_end) // 2
            return window(window_start, midpoint) + window(midpoint + 1, window_end)

        return window(start_ts, end_ts)
