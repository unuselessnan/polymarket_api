"""Typed values shared by cross-market discovery and pricing."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum


@dataclass(frozen=True, slots=True)
class OrderBookLevel:
    price: Decimal
    size: Decimal

    def __post_init__(self) -> None:
        if not Decimal("0") < self.price < Decimal("1"):
            raise ValueError("order-book price must be between zero and one")
        if self.size <= 0:
            raise ValueError("order-book size must be positive")


@dataclass(frozen=True, slots=True)
class BookSide:
    platform: str
    outcome: str
    levels: tuple[OrderBookLevel, ...]
    fee_rate: Decimal = Decimal("0")
    market_id: str = ""
    market_url: str = ""
    observed_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.fee_rate < 0:
            raise ValueError("fee rate cannot be negative")
        ordered = tuple(sorted(self.levels, key=lambda level: level.price))
        if ordered != self.levels:
            object.__setattr__(self, "levels", ordered)


@dataclass(frozen=True, slots=True)
class LevelFill:
    price: Decimal
    shares: Decimal
    cost: Decimal
    fee: Decimal


@dataclass(frozen=True, slots=True)
class FillResult:
    requested_budget: Decimal
    cost: Decimal
    shares: Decimal
    fee: Decimal
    average_price: Decimal | None
    unfilled_budget: Decimal
    fully_filled: bool
    fills: tuple[LevelFill, ...]

    @property
    def payout(self) -> Decimal:
        return self.shares


@dataclass(frozen=True, slots=True)
class HedgeAllocation:
    total_capital: Decimal
    yes_stake: Decimal
    no_stake: Decimal
    yes_fill: FillResult
    no_fill: FillResult
    yes_profit: Decimal
    no_profit: Decimal
    worst_profit: Decimal
    roi_percent: Decimal

    @property
    def total_fees(self) -> Decimal:
        return self.yes_fill.fee + self.no_fill.fee

    @property
    def is_profitable(self) -> bool:
        return self.worst_profit > 0


class MarketKind(StrEnum):
    MONEYLINE = "moneyline"
    TOTALS = "totals"
    SPREADS = "spreads"


@dataclass(frozen=True, slots=True)
class CanonicalEvent:
    platform: str
    event_id: str
    title: str
    home_team: str
    away_team: str
    home_aliases: tuple[str, ...]
    away_aliases: tuple[str, ...]
    league: str
    kickoff: datetime
    market_url: str


@dataclass(frozen=True, slots=True)
class CanonicalMarket:
    platform: str
    market_id: str
    event_id: str
    kind: MarketKind
    proposition: str
    line: Decimal | None
    outcome_one: str
    outcome_two: str
    outcome_one_ref: str
    outcome_two_ref: str
    market_url: str
    settlement_scope: str
    void_policy: str
    condition_id: str = ""


@dataclass(frozen=True, slots=True)
class EventMatch:
    polymarket: CanonicalEvent
    sx: CanonicalEvent
    kickoff_delta_seconds: int
    home_similarity: Decimal
    away_similarity: Decimal


@dataclass(frozen=True, slots=True)
class MarketMatch:
    polymarket: CanonicalMarket
    sx: CanonicalMarket
    settlement_compatible: bool = True
    settlement_warning: str = ""


@dataclass(frozen=True, slots=True)
class MatchRejection:
    source_id: str
    reason: str
    details: str = ""


@dataclass(frozen=True, slots=True)
class EventMatchResult:
    matches: tuple[EventMatch, ...]
    rejections: tuple[MatchRejection, ...]


@dataclass(frozen=True, slots=True)
class MarketMatchResult:
    matches: tuple[MarketMatch, ...]
    rejections: tuple[MatchRejection, ...]


@dataclass(frozen=True, slots=True)
class PlatformCatalog:
    events: tuple[CanonicalEvent, ...]
    markets: tuple[CanonicalMarket, ...]
    rejections: tuple[MatchRejection, ...]
