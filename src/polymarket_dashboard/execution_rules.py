"""Shared official-price and execution-proof rules for strategy simulations."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal

from .history import NEUTRAL_PRICES
from .models import PricePoint, TradePoint


def maximum_legal_limit_price(min_tick_size: float | None) -> Decimal | None:
    """Return the highest valid CLOB order price for a known positive tick."""
    if min_tick_size is None:
        return None
    tick = Decimal(str(min_tick_size))
    if not tick.is_finite() or tick <= 0:
        return None
    return Decimal("1") - tick


def limit_price_is_unreachable(
    target_price: float,
    min_tick_size: float | None,
) -> bool:
    """Return whether a target cannot be posted on the market's price grid."""
    maximum = maximum_legal_limit_price(min_tick_size)
    target = Decimal(str(target_price))
    if maximum is None:
        return target > Decimal("1")
    return target > maximum


def price_reaches_limit(price: float, target_price: float) -> bool:
    """Compare execution and limit prices without binary-float tolerance."""
    return Decimal(str(price)) >= Decimal(str(target_price))


def maker_sell_prices(
    entry_price: float,
    take_profit_percentage: float | int,
    min_tick_size: float | None,
) -> tuple[Decimal, Decimal]:
    """Return requested and upward tick-rounded maker SELL prices."""
    maximum = maximum_legal_limit_price(min_tick_size)
    if maximum is None:
        raise ValueError("缺少有效最小价格步长")
    tick = Decimal(str(min_tick_size))
    requested = (
        Decimal(str(entry_price))
        * Decimal(str(take_profit_percentage))
        / Decimal("100")
    )
    limit_price = (
        (requested / tick).to_integral_value(rounding=ROUND_CEILING) * tick
    )
    return requested, limit_price


def latest_accepted_entry_point(
    prices: Iterable[PricePoint],
    kickoff: datetime,
    entry_minutes_before_kickoff: int,
) -> PricePoint | None:
    """Return the latest accepted official point in the exact entry UTC minute."""
    entry_at = kickoff - timedelta(minutes=entry_minutes_before_kickoff)
    entry_minute = int(entry_at.timestamp()) // 60
    points = sorted(
        (
            point
            for point in prices
            if int(point.timestamp_utc.timestamp()) // 60 == entry_minute
            and point.probability > 0
            and Decimal(str(point.probability)) not in NEUTRAL_PRICES
        ),
        key=lambda point: point.timestamp_utc,
    )
    return points[-1] if points else None


def accepted_buy_trades(
    trades: Iterable[TradePoint],
    *,
    entry_time: datetime,
    finished_time: datetime,
) -> tuple[TradePoint, ...]:
    """Return chronological non-neutral BUY takers inside the execution window."""
    return tuple(
        sorted(
            (
                trade
                for trade in trades
                if trade.side == "BUY"
                and Decimal(str(trade.price)) not in NEUTRAL_PRICES
                and entry_time <= trade.timestamp_utc <= finished_time
            ),
            key=lambda trade: trade.timestamp_utc,
        )
    )
