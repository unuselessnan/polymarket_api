"""Order-book execution and binary-hedge allocation calculations."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal

from .models import BookSide, FillResult, HedgeAllocation, LevelFill

CENT = Decimal("0.01")
FEE_QUANTUM = Decimal("0.00001")
ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class FeeSchedule:
    rate: Decimal

    def fee_for(self, *, shares: Decimal, price: Decimal) -> Decimal:
        if shares <= 0 or self.rate <= 0:
            return ZERO
        raw = shares * self.rate * price * (Decimal("1") - price)
        rounded = raw.quantize(FEE_QUANTUM, rounding=ROUND_HALF_UP)
        return rounded if rounded >= FEE_QUANTUM else ZERO


def _level_cost(
    shares: Decimal,
    price: Decimal,
    schedule: FeeSchedule,
) -> tuple[Decimal, Decimal]:
    fee = schedule.fee_for(shares=shares, price=price)
    return shares * price + fee, fee


def _partial_shares(
    *,
    available: Decimal,
    price: Decimal,
    budget: Decimal,
    schedule: FeeSchedule,
) -> Decimal:
    if schedule.rate == 0:
        return min(available, budget / price)
    low = ZERO
    high = available
    for _ in range(80):
        midpoint = (low + high) / 2
        cost, _ = _level_cost(midpoint, price, schedule)
        if cost <= budget:
            low = midpoint
        else:
            high = midpoint
    return low


def simulate_market_buy(book: BookSide, budget: Decimal) -> FillResult:
    if budget < 0:
        raise ValueError("budget cannot be negative")
    schedule = FeeSchedule(book.fee_rate)
    remaining = budget
    fills: list[LevelFill] = []
    for level in book.levels:
        if remaining <= 0:
            break
        full_cost, full_fee = _level_cost(level.size, level.price, schedule)
        if full_cost <= remaining:
            shares = level.size
            cost = full_cost
            fee = full_fee
        else:
            shares = _partial_shares(
                available=level.size,
                price=level.price,
                budget=remaining,
                schedule=schedule,
            )
            cost, fee = _level_cost(shares, level.price, schedule)
        if shares <= 0:
            continue
        fills.append(LevelFill(price=level.price, shares=shares, cost=cost, fee=fee))
        remaining -= cost
        if shares < level.size:
            break

    total_cost = sum((fill.cost for fill in fills), ZERO)
    total_shares = sum((fill.shares for fill in fills), ZERO)
    total_fee = sum((fill.fee for fill in fills), ZERO)
    total_notional = sum((fill.shares * fill.price for fill in fills), ZERO)
    unfilled = max(ZERO, budget - total_cost)
    fully_filled = unfilled <= FEE_QUANTUM
    return FillResult(
        requested_budget=budget,
        cost=total_cost,
        shares=total_shares,
        fee=total_fee,
        average_price=(total_notional / total_shares if total_shares else None),
        unfilled_budget=unfilled,
        fully_filled=fully_filled,
        fills=tuple(fills),
    )


def _capacity_cost(book: BookSide) -> Decimal:
    schedule = FeeSchedule(book.fee_rate)
    return sum(
        (_level_cost(level.size, level.price, schedule)[0] for level in book.levels),
        ZERO,
    )


def _floor_cents(value: Decimal) -> int:
    return int((value / CENT).to_integral_value(rounding=ROUND_FLOOR))


def _ceil_cents(value: Decimal) -> int:
    return int((value / CENT).to_integral_value(rounding=ROUND_CEILING))


def evaluate_binary_allocation(
    *,
    yes_book: BookSide,
    no_book: BookSide,
    total_capital: Decimal,
    yes_stake: Decimal,
) -> HedgeAllocation | None:
    capital = total_capital.quantize(CENT, rounding=ROUND_HALF_UP)
    selected_yes_stake = yes_stake.quantize(CENT, rounding=ROUND_HALF_UP)
    if capital < CENT * 2:
        raise ValueError("total capital must fund both legs")
    if not CENT <= selected_yes_stake <= capital - CENT:
        raise ValueError("yes stake must leave at least one cent for each leg")
    no_stake = capital - selected_yes_stake
    yes_fill = simulate_market_buy(yes_book, selected_yes_stake)
    no_fill = simulate_market_buy(no_book, no_stake)
    if not yes_fill.fully_filled or not no_fill.fully_filled:
        return None
    yes_profit = (yes_fill.payout - capital).quantize(CENT, rounding=ROUND_FLOOR)
    no_profit = (no_fill.payout - capital).quantize(CENT, rounding=ROUND_FLOOR)
    worst = min(yes_profit, no_profit)
    roi = (worst / capital * 100).quantize(CENT, rounding=ROUND_FLOOR)
    return HedgeAllocation(
        total_capital=capital,
        yes_stake=selected_yes_stake,
        no_stake=no_stake,
        yes_fill=yes_fill,
        no_fill=no_fill,
        yes_profit=yes_profit,
        no_profit=no_profit,
        worst_profit=worst,
        roi_percent=roi,
    )


def optimize_binary_hedge(
    *,
    yes_book: BookSide,
    no_book: BookSide,
    total_capital: Decimal,
) -> HedgeAllocation | None:
    capital = total_capital.quantize(CENT, rounding=ROUND_HALF_UP)
    if capital < CENT * 2:
        raise ValueError("total capital must fund both legs")

    total_cents = _floor_cents(capital)
    low = max(1, _ceil_cents(capital - _capacity_cost(no_book)))
    high = min(total_cents - 1, _floor_cents(_capacity_cost(yes_book)))
    if low > high:
        return None

    left = low
    right = high
    while left <= right:
        midpoint = (left + right) // 2
        yes_fill = simulate_market_buy(yes_book, CENT * midpoint)
        no_fill = simulate_market_buy(no_book, capital - CENT * midpoint)
        if not yes_fill.fully_filled:
            right = midpoint - 1
        elif not no_fill.fully_filled or yes_fill.payout < no_fill.payout:
            left = midpoint + 1
        else:
            right = midpoint - 1

    candidate_cents = {low, high}
    for value in range(left - 3, left + 4):
        if low <= value <= high:
            candidate_cents.add(value)

    allocations: list[HedgeAllocation] = []
    for yes_cents in candidate_cents:
        yes_stake = CENT * yes_cents
        allocation = evaluate_binary_allocation(
            yes_book=yes_book,
            no_book=no_book,
            total_capital=capital,
            yes_stake=yes_stake,
        )
        if allocation is not None:
            allocations.append(allocation)

    if not allocations:
        return None
    return max(
        allocations,
        key=lambda item: (
            item.worst_profit,
            -abs(item.yes_fill.payout - item.no_fill.payout),
            -item.yes_stake,
        ),
    )
