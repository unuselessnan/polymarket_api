"""Official-API implementation of the cross-market data source."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from ..api import ClobClient, GammaClient
from .clients import SxBetClient, sx_orders_to_books
from .discovery import parse_polymarket_catalog, parse_sx_catalog
from .matching import (
    match_events,
    match_markets,
    match_markets_for_normal_settlement,
)
from .models import BookSide, CanonicalMarket, MatchRejection, OrderBookLevel
from .monitor import (
    BookSnapshot,
    DiscoveredMarket,
    DiscoverySnapshot,
    FetchSnapshot,
)


def _polymarket_book(
    *,
    market: CanonicalMarket,
    outcome: str,
    token_id: str,
    payload: dict[str, Any],
    info: dict[str, Any],
    observed_at: datetime,
) -> BookSide:
    official_tokens = {
        str(item.get("t") or ""): str(item.get("o") or "") for item in info.get("t") or []
    }
    if official_tokens.get(token_id, "").casefold() != outcome.casefold():
        raise ValueError(f"invalid official outcome-token mapping for market {market.market_id}")
    fee_rate = Decimal(str((info.get("fd") or {}).get("r") or 0))
    levels = tuple(
        OrderBookLevel(price=Decimal(str(item["price"])), size=Decimal(str(item["size"])))
        for item in payload.get("asks") or []
    )
    return BookSide(
        platform="polymarket",
        outcome=outcome,
        levels=levels,
        fee_rate=fee_rate,
        market_id=market.market_id,
        market_url=market.market_url,
        observed_at=observed_at,
    )


class OfficialCrossMarketSource:
    def __init__(
        self,
        gamma_client: GammaClient | None = None,
        clob_client: ClobClient | None = None,
        sx_client: SxBetClient | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.gamma_client = gamma_client or GammaClient()
        self.clob_client = clob_client or ClobClient()
        self.sx_client = sx_client or SxBetClient()
        self.clock = clock or (lambda: datetime.now(UTC))
        self._usdc_address: str | None = None

    def _fetch_observed(
        self,
        call: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> tuple[Any, datetime]:
        payload = call(*args, **kwargs)
        return payload, self.clock().astimezone(UTC)

    def discover(self, *, now: datetime, end_time: datetime) -> DiscoverySnapshot:
        with ThreadPoolExecutor(max_workers=2) as executor:
            poly_future = executor.submit(
                self.gamma_client.list_events_by_tag,
                "soccer",
                start_time_min=now,
                start_time_max=end_time,
            )
            sx_future = executor.submit(
                self.sx_client.list_active_football_markets,
                start_time=now,
                end_time=end_time,
            )
            poly_catalog = parse_polymarket_catalog(
                poly_future.result(),
                start_time=now,
                end_time=end_time,
            )
            sx_catalog = parse_sx_catalog(
                sx_future.result(),
                start_time=now,
                end_time=end_time,
            )

        event_result = match_events(list(poly_catalog.events), list(sx_catalog.events))
        poly_by_event: dict[str, list[CanonicalMarket]] = {}
        sx_by_event: dict[str, list[CanonicalMarket]] = {}
        for market in poly_catalog.markets:
            poly_by_event.setdefault(market.event_id, []).append(market)
        for market in sx_catalog.markets:
            sx_by_event.setdefault(market.event_id, []).append(market)

        items: list[DiscoveredMarket] = []
        rejections = [
            *poly_catalog.rejections,
            *sx_catalog.rejections,
            *event_result.rejections,
        ]
        for event_match in event_result.matches:
            polymarket_markets = poly_by_event.get(event_match.polymarket.event_id, [])
            sx_markets = sx_by_event.get(event_match.sx.event_id, [])
            market_result = match_markets(
                polymarket_markets,
                sx_markets,
            )
            rejections.extend(market_result.rejections)
            items.extend(
                DiscoveredMarket(event_match=event_match, market_match=market_match)
                for market_match in market_result.matches
            )
            matched_poly_ids = {
                match.polymarket.market_id for match in market_result.matches
            }
            matched_sx_ids = {match.sx.market_id for match in market_result.matches}
            normal_result = match_markets_for_normal_settlement(
                [
                    market
                    for market in polymarket_markets
                    if market.market_id not in matched_poly_ids
                ],
                [market for market in sx_markets if market.market_id not in matched_sx_ids],
            )
            rejections.extend(normal_result.rejections)
            items.extend(
                DiscoveredMarket(event_match=event_match, market_match=market_match)
                for market_match in normal_result.matches
            )
        return DiscoverySnapshot(
            items=tuple(items),
            rejection_count=len(rejections),
            rejections=tuple(rejections),
        )

    def _market_infos(
        self,
        markets: list[CanonicalMarket],
    ) -> tuple[dict[str, dict[str, Any]], list[str], list[MatchRejection]]:
        infos: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        rejections: list[MatchRejection] = []
        with ThreadPoolExecutor(max_workers=min(16, max(1, len(markets)))) as executor:
            futures = {
                executor.submit(
                    self.clob_client.get_clob_market_info,
                    market.condition_id,
                ): market
                for market in markets
            }
            for future in as_completed(futures):
                market = futures[future]
                try:
                    infos[market.market_id] = future.result()
                except Exception as error:
                    details = f"{error.__class__.__name__}: {error}"
                    errors.append(f"Polymarket market info {market.market_id}: {details}")
                    rejections.append(
                        MatchRejection(
                            source_id=market.market_id,
                            reason="market_response_error",
                            details=details,
                        )
                    )
        return infos, errors, rejections

    def fetch(self, discovery: DiscoverySnapshot, *, now: datetime) -> FetchSnapshot:
        if not discovery.items:
            return FetchSnapshot(items=())
        poly_markets = list(
            {
                item.market_match.polymarket.market_id: item.market_match.polymarket
                for item in discovery.items
            }.values()
        )
        sx_markets = list(
            {
                item.market_match.sx.market_id: item.market_match.sx for item in discovery.items
            }.values()
        )
        token_ids = list(
            dict.fromkeys(
                ref
                for market in poly_markets
                for ref in (market.outcome_one_ref, market.outcome_two_ref)
            )
        )
        if self._usdc_address is None:
            self._usdc_address = self.sx_client.get_usdc_address()

        with ThreadPoolExecutor(max_workers=3) as executor:
            poly_books_future = executor.submit(
                self._fetch_observed,
                self.clob_client.get_order_books,
                token_ids,
            )
            sx_orders_future = executor.submit(
                self._fetch_observed,
                self.sx_client.get_orders,
                [market.market_id for market in sx_markets],
                usdc_address=self._usdc_address,
            )
            infos_future = executor.submit(self._market_infos, poly_markets)
            poly_books, poly_observed = poly_books_future.result()
            sx_orders, sx_observed = sx_orders_future.result()
            infos, errors, rejections = infos_future.result()

        sx_books = sx_orders_to_books(
            markets=sx_markets,
            orders=sx_orders,
            usdc_address=self._usdc_address,
            observed_at=sx_observed,
        )

        items: list[BookSnapshot] = []
        for discovered in discovery.items:
            poly = discovered.market_match.polymarket
            sx = discovered.market_match.sx
            info = infos.get(poly.market_id)
            if info is None:
                continue
            try:
                item = BookSnapshot(
                    event_match=discovered.event_match,
                    market_match=discovered.market_match,
                    polymarket_one=_polymarket_book(
                        market=poly,
                        outcome=poly.outcome_one,
                        token_id=poly.outcome_one_ref,
                        payload=poly_books.get(poly.outcome_one_ref, {}),
                        info=info,
                        observed_at=poly_observed,
                    ),
                    polymarket_two=_polymarket_book(
                        market=poly,
                        outcome=poly.outcome_two,
                        token_id=poly.outcome_two_ref,
                        payload=poly_books.get(poly.outcome_two_ref, {}),
                        info=info,
                        observed_at=poly_observed,
                    ),
                    sx_one=sx_books[sx.outcome_one_ref],
                    sx_two=sx_books[sx.outcome_two_ref],
                )
            except (KeyError, ValueError) as error:
                errors.append(f"market {poly.market_id}/{sx.market_id}: {error}")
                rejections.append(
                    MatchRejection(
                        source_id=f"{poly.market_id}/{sx.market_id}",
                        reason="invalid_market_response",
                        details=f"{error.__class__.__name__}: {error}",
                    )
                )
                continue
            items.append(item)
        return FetchSnapshot(
            items=tuple(items),
            errors=tuple(errors),
            rejections=tuple(rejections),
        )
