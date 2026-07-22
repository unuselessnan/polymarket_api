"""In-memory monitoring loop and opportunity projections."""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Event, RLock
from typing import Protocol

from .models import BookSide, EventMatch, LevelFill, MarketMatch, MatchRejection
from .pricing import evaluate_binary_allocation, optimize_binary_hedge

DISCOVERY_INTERVAL = timedelta(minutes=5)
BOOK_TTL = timedelta(seconds=90)
DEFAULT_WINDOW = timedelta(hours=24)


@dataclass(frozen=True, slots=True)
class DiscoveredMarket:
    event_match: EventMatch
    market_match: MarketMatch


@dataclass(frozen=True, slots=True)
class DiscoverySnapshot:
    items: tuple[DiscoveredMarket, ...]
    errors: tuple[str, ...] = ()
    rejection_count: int = 0
    rejections: tuple[MatchRejection, ...] = ()


@dataclass(frozen=True, slots=True)
class BookSnapshot:
    event_match: EventMatch
    market_match: MarketMatch
    polymarket_one: BookSide
    polymarket_two: BookSide
    sx_one: BookSide
    sx_two: BookSide

    @property
    def observed_times(self) -> tuple[datetime, ...]:
        return tuple(
            item.observed_at
            for item in (
                self.polymarket_one,
                self.polymarket_two,
                self.sx_one,
                self.sx_two,
            )
            if item.observed_at is not None
        )


@dataclass(frozen=True, slots=True)
class FetchSnapshot:
    items: tuple[BookSnapshot, ...]
    errors: tuple[str, ...] = ()
    rejections: tuple[MatchRejection, ...] = ()


class CrossMarketSource(Protocol):
    def discover(self, *, now: datetime, end_time: datetime) -> DiscoverySnapshot: ...

    def fetch(self, discovery: DiscoverySnapshot, *, now: datetime) -> FetchSnapshot: ...


@dataclass(frozen=True, slots=True)
class LegExecution:
    platform: str
    outcome: str
    market_id: str
    market_url: str
    stake: Decimal
    average_price: Decimal
    shares: Decimal
    fee: Decimal
    levels_used: int
    fills: tuple[LevelFill, ...]


@dataclass(frozen=True, slots=True)
class OutcomeProfit:
    outcome: str
    profit: Decimal


@dataclass(frozen=True, slots=True)
class MatchEvidence:
    kickoff_delta_seconds: int
    home_similarity: Decimal
    away_similarity: Decimal
    settlement_scope: str
    void_policy: str
    polymarket_void_policy: str
    sx_void_policy: str
    settlement_compatible: bool
    settlement_warning: str


@dataclass(frozen=True, slots=True)
class Opportunity:
    opportunity_id: str
    kickoff: datetime
    match_title: str
    league: str
    market_kind: str
    market_label: str
    direction: str
    total_capital: Decimal
    yes_leg: LegExecution
    no_leg: LegExecution
    outcome_profits: tuple[OutcomeProfit, ...]
    yes_profit: Decimal
    no_profit: Decimal
    worst_profit: Decimal
    roi_percent: Decimal
    total_fees: Decimal
    raw_price_gap_percent: Decimal
    fee_assumptions: tuple[str, ...]
    observed_at: datetime
    evidence: MatchEvidence


@dataclass(frozen=True, slots=True)
class HealthStatus:
    status: str
    last_discovery_at: datetime | None
    last_refresh_at: datetime | None
    next_discovery_at: datetime | None
    snapshot_items: int
    rejection_count: int
    rejection_reasons: tuple[str, ...]
    errors: tuple[str, ...]


def _market_label(item: BookSnapshot) -> str:
    market = item.market_match.polymarket
    if market.kind.value == "totals":
        return f"总进球 {market.line}"
    if market.kind.value == "spreads":
        return f"主队让球 {market.line:+}" if market.line is not None else "主队让球"
    labels = {"home_win": "主队获胜", "draw": "平局", "away_win": "客队获胜"}
    return labels.get(market.proposition, market.proposition)


def _opportunity_id(item: BookSnapshot, direction: str) -> str:
    event = item.event_match
    market = item.market_match
    raw = "|".join(
        (
            event.polymarket.event_id,
            event.sx.event_id,
            market.polymarket.market_id,
            market.sx.market_id,
            direction,
        )
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


class CrossMarketMonitor:
    def __init__(
        self,
        source: CrossMarketSource,
        *,
        window: timedelta = DEFAULT_WINDOW,
    ) -> None:
        if window <= timedelta(0):
            raise ValueError("monitor window must be positive")
        self.source = source
        self.window = window
        self._lock = RLock()
        self._discovery: DiscoverySnapshot | None = None
        self._items: tuple[BookSnapshot, ...] = ()
        self._errors: tuple[str, ...] = ()
        self._last_discovery_at: datetime | None = None
        self._last_refresh_at: datetime | None = None

    def refresh(self, *, now: datetime | None = None) -> None:
        current = (now or datetime.now(UTC)).astimezone(UTC)
        try:
            with self._lock:
                needs_discovery = (
                    self._discovery is None
                    or self._last_discovery_at is None
                    or current - self._last_discovery_at >= DISCOVERY_INTERVAL
                )
                discovery = self._discovery
            if needs_discovery:
                discovery = self.source.discover(now=current, end_time=current + self.window)
                with self._lock:
                    self._discovery = discovery
                    self._last_discovery_at = current
            if discovery is None:
                raise RuntimeError("discovery did not return a snapshot")
            fetched = self.source.fetch(discovery, now=current)
        except Exception as error:
            with self._lock:
                self._items = ()
                self._errors = (f"{error.__class__.__name__}: {error}",)
                self._last_refresh_at = current
            return

        with self._lock:
            self._items = fetched.items
            self._errors = discovery.errors + fetched.errors
            self._last_refresh_at = current

    @staticmethod
    def _is_fresh(item: BookSnapshot, *, now: datetime) -> bool:
        times = item.observed_times
        if len(times) != 4:
            return False
        if max(times) - min(times) > timedelta(seconds=10):
            return False
        return all(timedelta(0) <= now - value <= BOOK_TTL for value in times)

    @staticmethod
    def _directions(item: BookSnapshot) -> tuple[tuple[str, BookSide, BookSide], ...]:
        return (
            ("polymarket-one_sx-two", item.polymarket_one, item.sx_two),
            ("sx-one_polymarket-two", item.sx_one, item.polymarket_two),
        )

    def _build_opportunity(
        self,
        item: BookSnapshot,
        direction_key: str,
        yes_book: BookSide,
        no_book: BookSide,
        allocation,
    ) -> Opportunity:
        if allocation.yes_fill.average_price is None or allocation.no_fill.average_price is None:
            raise ValueError("filled opportunity has no average price")
        observed_at = max(item.observed_times)
        yes_leg = LegExecution(
            platform=yes_book.platform,
            outcome=yes_book.outcome,
            market_id=yes_book.market_id,
            market_url=yes_book.market_url,
            stake=allocation.yes_stake,
            average_price=allocation.yes_fill.average_price,
            shares=allocation.yes_fill.shares,
            fee=allocation.yes_fill.fee,
            levels_used=len(allocation.yes_fill.fills),
            fills=allocation.yes_fill.fills,
        )
        no_leg = LegExecution(
            platform=no_book.platform,
            outcome=no_book.outcome,
            market_id=no_book.market_id,
            market_url=no_book.market_url,
            stake=allocation.no_stake,
            average_price=allocation.no_fill.average_price,
            shares=allocation.no_fill.shares,
            fee=allocation.no_fill.fee,
            levels_used=len(allocation.no_fill.fills),
            fills=allocation.no_fill.fills,
        )
        best_sum = yes_book.levels[0].price + no_book.levels[0].price
        raw_gap = ((Decimal("1") - best_sum) * 100).quantize(Decimal("0.01"))
        event = item.event_match
        market = item.market_match.polymarket
        sx_market = item.market_match.sx
        direction = f"{yes_book.platform} {yes_book.outcome} + {no_book.platform} {no_book.outcome}"
        return Opportunity(
            opportunity_id=_opportunity_id(item, direction_key),
            kickoff=event.polymarket.kickoff,
            match_title=f"{event.polymarket.home_team} vs. {event.polymarket.away_team}",
            league=event.polymarket.league,
            market_kind=market.kind.value,
            market_label=_market_label(item),
            direction=direction,
            total_capital=allocation.total_capital,
            yes_leg=yes_leg,
            no_leg=no_leg,
            outcome_profits=(
                OutcomeProfit(outcome=yes_book.outcome, profit=allocation.yes_profit),
                OutcomeProfit(outcome=no_book.outcome, profit=allocation.no_profit),
            ),
            yes_profit=allocation.yes_profit,
            no_profit=allocation.no_profit,
            worst_profit=allocation.worst_profit,
            roi_percent=allocation.roi_percent,
            total_fees=allocation.total_fees,
            raw_price_gap_percent=raw_gap,
            fee_assumptions=(
                "Polymarket fee rate is read from official CLOB market info",
                "SX Bet single-market fee is assumed to be 0",
            ),
            observed_at=observed_at,
            evidence=MatchEvidence(
                kickoff_delta_seconds=event.kickoff_delta_seconds,
                home_similarity=Decimal(str(event.home_similarity)),
                away_similarity=Decimal(str(event.away_similarity)),
                settlement_scope=market.settlement_scope,
                void_policy=market.void_policy,
                polymarket_void_policy=market.void_policy,
                sx_void_policy=sx_market.void_policy,
                settlement_compatible=item.market_match.settlement_compatible,
                settlement_warning=item.market_match.settlement_warning,
            ),
        )

    def opportunities(
        self,
        *,
        capital_usdc: Decimal,
        now: datetime | None = None,
    ) -> list[Opportunity]:
        current = (now or datetime.now(UTC)).astimezone(UTC)
        with self._lock:
            items = self._items
        opportunities: list[Opportunity] = []
        for item in items:
            if not item.market_match.settlement_compatible:
                continue
            kickoff = item.event_match.polymarket.kickoff
            if not current < kickoff <= current + self.window or not self._is_fresh(
                item, now=current
            ):
                continue
            for direction_key, yes_book, no_book in self._directions(item):
                allocation = optimize_binary_hedge(
                    yes_book=yes_book,
                    no_book=no_book,
                    total_capital=capital_usdc,
                )
                if allocation is None or not allocation.is_profitable:
                    continue
                opportunities.append(
                    self._build_opportunity(
                        item,
                        direction_key,
                        yes_book,
                        no_book,
                        allocation,
                    )
                )
        return sorted(opportunities, key=lambda item: (item.kickoff, item.opportunity_id))

    def comparisons(
        self,
        *,
        capital_usdc: Decimal,
        now: datetime | None = None,
    ) -> list[Opportunity]:
        """Return the best fully fillable direction for each non-actionable market."""
        current = (now or datetime.now(UTC)).astimezone(UTC)
        with self._lock:
            items = self._items
        comparisons: list[Opportunity] = []
        for item in items:
            kickoff = item.event_match.polymarket.kickoff
            if not current < kickoff <= current + self.window or not self._is_fresh(
                item, now=current
            ):
                continue
            candidates: list[Opportunity] = []
            for direction_key, yes_book, no_book in self._directions(item):
                allocation = optimize_binary_hedge(
                    yes_book=yes_book,
                    no_book=no_book,
                    total_capital=capital_usdc,
                )
                if allocation is None:
                    continue
                candidates.append(
                    self._build_opportunity(
                        item,
                        direction_key,
                        yes_book,
                        no_book,
                        allocation,
                    )
                )
            if not candidates:
                continue
            if item.market_match.settlement_compatible and any(
                candidate.worst_profit > 0 for candidate in candidates
            ):
                continue
            comparisons.append(
                max(candidates, key=lambda candidate: (candidate.worst_profit, candidate.direction))
            )
        return sorted(
            comparisons,
            key=lambda item: (-item.worst_profit, item.kickoff, item.opportunity_id),
        )

    def detail(
        self,
        opportunity_id: str,
        *,
        capital_usdc: Decimal,
        yes_stake_usdc: Decimal | None = None,
        now: datetime | None = None,
    ) -> Opportunity | None:
        current = (now or datetime.now(UTC)).astimezone(UTC)
        with self._lock:
            items = self._items
        for item in items:
            kickoff = item.event_match.polymarket.kickoff
            if not current < kickoff <= current + self.window or not self._is_fresh(
                item, now=current
            ):
                continue
            for direction_key, yes_book, no_book in self._directions(item):
                if _opportunity_id(item, direction_key) != opportunity_id:
                    continue
                allocation = (
                    evaluate_binary_allocation(
                        yes_book=yes_book,
                        no_book=no_book,
                        total_capital=capital_usdc,
                        yes_stake=yes_stake_usdc,
                    )
                    if yes_stake_usdc is not None
                    else optimize_binary_hedge(
                        yes_book=yes_book,
                        no_book=no_book,
                        total_capital=capital_usdc,
                    )
                )
                if allocation is None:
                    return None
                return self._build_opportunity(
                    item,
                    direction_key,
                    yes_book,
                    no_book,
                    allocation,
                )
        return None

    def health(self, *, now: datetime | None = None) -> HealthStatus:
        del now
        with self._lock:
            if self._errors and not self._items:
                status = "error"
            elif self._errors:
                status = "degraded"
            else:
                status = "ok"
            rejection_count = self._discovery.rejection_count if self._discovery else 0
            counts = Counter(
                rejection.reason
                for rejection in (self._discovery.rejections if self._discovery else ())
            )
            return HealthStatus(
                status=status,
                last_discovery_at=self._last_discovery_at,
                last_refresh_at=self._last_refresh_at,
                next_discovery_at=(
                    self._last_discovery_at + DISCOVERY_INTERVAL
                    if self._last_discovery_at
                    else None
                ),
                snapshot_items=len(self._items),
                rejection_count=rejection_count,
                rejection_reasons=tuple(
                    f"{reason}: {count}" for reason, count in sorted(counts.items())
                ),
                errors=self._errors,
            )

    def run_forever(
        self,
        stop_event: Event,
        *,
        interval_seconds: int = 60,
    ) -> None:
        while not stop_event.is_set():
            self.refresh()
            stop_event.wait(interval_seconds)
