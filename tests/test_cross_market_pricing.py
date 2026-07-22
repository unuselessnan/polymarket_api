from decimal import Decimal

import pytest

from polymarket_dashboard.cross_market.models import BookSide, OrderBookLevel
from polymarket_dashboard.cross_market.pricing import (
    FeeSchedule,
    evaluate_binary_allocation,
    optimize_binary_hedge,
    simulate_market_buy,
)

D = Decimal


def book(
    platform: str,
    outcome: str,
    *levels: tuple[str, str],
    fee_rate: str = "0",
) -> BookSide:
    return BookSide(
        platform=platform,
        outcome=outcome,
        levels=tuple(OrderBookLevel(price=D(price), size=D(size)) for price, size in levels),
        fee_rate=D(fee_rate),
    )


def test_polymarket_fee_uses_official_formula_and_five_decimal_precision():
    schedule = FeeSchedule(rate=D("0.05"))

    assert schedule.fee_for(shares=D("100"), price=D("0.5")) == D("1.25000")
    assert schedule.fee_for(shares=D("0.0001"), price=D("0.01")) == D("0")


def test_market_buy_walks_levels_and_partially_consumes_the_last_level():
    result = simulate_market_buy(
        book("polymarket", "Yes", ("0.40", "10"), ("0.50", "20")),
        D("12"),
    )

    assert result.fully_filled is True
    assert result.cost == D("12")
    assert result.shares == D("26")
    assert result.payout == D("26")
    assert result.average_price == pytest.approx(D("12") / D("26"))
    assert [fill.shares for fill in result.fills] == [D("10"), D("16")]


def test_market_buy_reports_raw_execution_average_separately_from_fee():
    result = simulate_market_buy(
        book("polymarket", "Yes", ("0.50", "100"), fee_rate="0.05"),
        D("51.25"),
    )

    assert result.fully_filled is True
    assert result.cost == D("51.25000")
    assert result.fee == D("1.25000")
    assert result.average_price == D("0.50")


def test_market_buy_reports_insufficient_depth_without_fabricating_a_fill():
    result = simulate_market_buy(
        book("sx", "No", ("0.40", "10"), ("0.50", "10")),
        D("12"),
    )

    assert result.fully_filled is False
    assert result.cost == D("9")
    assert result.unfilled_budget == D("3")
    assert result.shares == D("20")


def test_optimizer_balances_binary_payouts_and_preserves_total_capital():
    result = optimize_binary_hedge(
        yes_book=book("polymarket", "Yes", ("0.40", "1000")),
        no_book=book("sx", "No", ("0.50", "1000")),
        total_capital=D("100"),
    )

    assert result is not None
    assert result.yes_stake + result.no_stake == D("100.00")
    assert abs(result.yes_fill.payout - result.no_fill.payout) < D("0.03")
    assert result.yes_stake == D("44.44")
    assert result.no_stake == D("55.56")
    assert result.worst_profit == D("11.10")
    assert result.roi_percent == D("11.10")


def test_optimizer_includes_polymarket_fee_in_the_optimal_split():
    result = optimize_binary_hedge(
        yes_book=book("polymarket", "Yes", ("0.40", "1000"), fee_rate="0.05"),
        no_book=book("sx", "No", ("0.50", "1000")),
        total_capital=D("100"),
    )

    assert result is not None
    assert result.yes_stake > D("44.44")
    assert result.total_fees > D("0")
    assert result.worst_profit < D("11.10")


def test_optimizer_rejects_when_both_legs_cannot_consume_the_total_capital():
    result = optimize_binary_hedge(
        yes_book=book("polymarket", "Yes", ("0.40", "10")),
        no_book=book("sx", "No", ("0.50", "100")),
        total_capital=D("100"),
    )

    assert result is None


def test_optimizer_keeps_exactly_zero_profit_for_the_caller_to_filter():
    result = optimize_binary_hedge(
        yes_book=book("polymarket", "Yes", ("0.50", "1000")),
        no_book=book("sx", "No", ("0.50", "1000")),
        total_capital=D("100"),
    )

    assert result is not None
    assert result.worst_profit == D("0.00")
    assert result.is_profitable is False


def test_manual_allocation_reports_both_outcomes_without_reoptimizing():
    result = evaluate_binary_allocation(
        yes_book=book("polymarket", "Yes", ("0.40", "1000")),
        no_book=book("sx", "No", ("0.50", "1000")),
        total_capital=D("100"),
        yes_stake=D("60"),
    )

    assert result is not None
    assert result.yes_stake == D("60.00")
    assert result.no_stake == D("40.00")
    assert result.yes_profit == D("50.00")
    assert result.no_profit == D("-20.00")
    assert result.is_profitable is False
