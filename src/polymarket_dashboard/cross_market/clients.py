"""Official SX Bet API client and order-book conversion."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx

from ..api import _http_limits, _request_json_with_retry
from .models import BookSide, CanonicalMarket, OrderBookLevel

SX_ODDS_SCALE = Decimal(10) ** 20
SX_USDC_SCALE = Decimal(10) ** 6


class SxBetClient:
    base_url = "https://api.sx.bet"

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
        payload = _request_json_with_retry(
            api="sx",
            path=path,
            request=lambda: self.http_client.get(f"{self.base_url}{path}", params=params),
            sleep=self.sleep,
        )
        if not isinstance(payload, dict) or payload.get("status") != "success":
            raise ValueError(f"SX Bet returned an unsuccessful response for {path}")
        return payload.get("data")

    def get_metadata(self) -> dict[str, Any]:
        return dict(self._get("/metadata") or {})

    def get_usdc_address(self) -> str:
        addresses = self.get_metadata().get("addresses") or {}
        for chain in addresses.values():
            if isinstance(chain, dict) and chain.get("USDC"):
                return str(chain["USDC"])
        raise ValueError("SX Bet metadata does not declare a USDC address")

    def list_active_football_markets(
        self,
        *,
        start_time: datetime,
        end_time: datetime,
    ) -> list[dict[str, Any]]:
        markets: list[dict[str, Any]] = []
        pagination_key: str | None = None
        seen: set[str] = set()
        while True:
            params: dict[str, Any] = {
                "sportIds": "5",
                "pageSize": 100,
                "gameTime": int(start_time.timestamp()),
            }
            if pagination_key:
                params["paginationKey"] = pagination_key
            data = dict(self._get("/markets/active", params=params) or {})
            for market in data.get("markets") or []:
                game_time = int(market.get("gameTime") or 0)
                if int(start_time.timestamp()) < game_time <= int(end_time.timestamp()):
                    markets.append(dict(market))
            next_key = str(data.get("nextKey") or "")
            if not next_key:
                break
            if next_key in seen:
                raise RuntimeError("SX Bet returned a repeated pagination cursor")
            seen.add(next_key)
            pagination_key = next_key
        return markets

    def get_orders(self, market_hashes: list[str], *, usdc_address: str) -> list[dict[str, Any]]:
        orders: list[dict[str, Any]] = []
        for start in range(0, len(market_hashes), 50):
            hashes = market_hashes[start : start + 50]
            page = 0
            while hashes:
                data = list(
                    self._get(
                        "/orders",
                        params={
                            "marketHashes": ",".join(hashes),
                            "baseToken": usdc_address,
                            "page": page,
                            "perPage": 1000,
                        },
                    )
                    or []
                )
                orders.extend(dict(item) for item in data)
                if len(data) < 1000:
                    break
                page += 1
        return orders


def sx_orders_to_books(
    *,
    markets: list[CanonicalMarket],
    orders: list[dict[str, Any]],
    usdc_address: str,
    observed_at: datetime,
) -> dict[str, BookSide]:
    by_market = {market.market_id: market for market in markets}
    aggregated: dict[str, dict[Decimal, Decimal]] = {
        ref: {} for market in markets for ref in (market.outcome_one_ref, market.outcome_two_ref)
    }
    for order in orders:
        market = by_market.get(str(order.get("marketHash") or ""))
        if market is None:
            continue
        if str(order.get("baseToken") or "").casefold() != usdc_address.casefold():
            continue
        if str(order.get("orderStatus") or "").upper() != "ACTIVE":
            continue
        maker_odds = Decimal(str(order.get("percentageOdds") or 0)) / SX_ODDS_SCALE
        if not Decimal("0") < maker_odds < Decimal("1"):
            continue
        maker_remaining = (
            Decimal(str(order.get("totalBetSize") or 0))
            - Decimal(str(order.get("fillAmount") or 0))
            - Decimal(str(order.get("pendingFillAmount") or 0))
        ) / SX_USDC_SCALE
        if maker_remaining <= 0:
            continue
        taker_price = Decimal("1") - maker_odds
        shares = maker_remaining / maker_odds
        maker_on_one = bool(order.get("isMakerBettingOutcomeOne"))
        official_taker_side = "two" if maker_on_one else "one"
        target_ref = f"{market.market_id}:{official_taker_side}"
        if target_ref not in aggregated:
            continue
        aggregated[target_ref][taker_price] = (
            aggregated[target_ref].get(taker_price, Decimal("0")) + shares
        )

    books: dict[str, BookSide] = {}
    for market in markets:
        for outcome, ref in (
            (market.outcome_one, market.outcome_one_ref),
            (market.outcome_two, market.outcome_two_ref),
        ):
            levels = tuple(
                OrderBookLevel(price=price, size=size)
                for price, size in sorted(aggregated[ref].items())
            )
            books[ref] = BookSide(
                platform="sx",
                outcome=outcome,
                levels=levels,
                fee_rate=Decimal("0"),
                market_id=market.market_id,
                market_url=market.market_url,
                observed_at=observed_at,
            )
    return books
