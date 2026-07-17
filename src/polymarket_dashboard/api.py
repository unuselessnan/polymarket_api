"""HTTP clients for Polymarket's public Gamma and CLOB APIs."""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import httpx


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
        )
        self.sleep = sleep

    def _get(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        delays = (0.5, 1.0, 2.0)
        for attempt in range(4):
            try:
                response = self.http_client.get(f"{self.base_url}{path}", params=params)
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as error:
                retryable = error.response.status_code == 429 or error.response.status_code >= 500
                if not retryable or attempt == 3:
                    raise
                retry_after = error.response.headers.get("Retry-After")
                delay = float(retry_after) if retry_after else delays[attempt]
                self.sleep(delay)
            except httpx.RequestError:
                if attempt == 3:
                    raise
                self.sleep(delays[attempt])
        raise RuntimeError("unreachable")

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
            if not next_cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            cursor = str(next_cursor)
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
        )
        self.sleep = sleep

    def _post(self, path: str, *, json: dict[str, Any]) -> Any:
        delays = (0.5, 1.0, 2.0)
        for attempt in range(4):
            try:
                response = self.http_client.post(f"{self.base_url}{path}", json=json)
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as error:
                retryable = error.response.status_code == 429 or error.response.status_code >= 500
                if not retryable or attempt == 3:
                    raise
                retry_after = error.response.headers.get("Retry-After")
                delay = float(retry_after) if retry_after else delays[attempt]
                self.sleep(delay)
            except httpx.RequestError:
                if attempt == 3:
                    raise
                self.sleep(delays[attempt])
        raise RuntimeError("unreachable")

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


class DataApiClient:
    """Public executed-trade client used to validate backtest exits."""

    base_url = "https://data-api.polymarket.com"

    def __init__(
        self,
        *,
        http_client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.http_client = http_client or httpx.Client(
            timeout=httpx.Timeout(60, connect=5),
            headers={"User-Agent": "polymarket-football-dashboard/0.1"},
        )
        self.sleep = sleep

    def _get(self, path: str, *, params: dict[str, Any]) -> Any:
        delays = (0.5, 1.0, 2.0)
        for attempt in range(4):
            try:
                response = self.http_client.get(f"{self.base_url}{path}", params=params)
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as error:
                retryable = error.response.status_code == 429 or error.response.status_code >= 500
                if not retryable or attempt == 3:
                    raise
                retry_after = error.response.headers.get("Retry-After")
                delay = float(retry_after) if retry_after else delays[attempt]
                self.sleep(delay)
            except httpx.RequestError:
                if attempt == 3:
                    raise
                self.sleep(delays[attempt])
        raise RuntimeError("unreachable")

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
            {"market": condition_id, "side": "SELL"},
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
