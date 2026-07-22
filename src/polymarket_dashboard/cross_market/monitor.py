"""In-memory one-shot cross-market analysis and atomic result projections."""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from threading import Event, Lock, RLock, Thread
from typing import Protocol
from uuid import uuid4

from .models import (
    BookSide,
    EventMatch,
    HedgeAllocation,
    LevelFill,
    MarketMatch,
    MatchRejection,
)
from .pricing import evaluate_binary_allocation, optimize_binary_hedge

DEFAULT_WINDOW = timedelta(hours=24)
CENT = Decimal("0.01")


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
    analysis_id: str
    direction_key: str
    classification: str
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
    observed_times: tuple[datetime, ...]
    analysis_completed_at: datetime
    evidence: MatchEvidence


@dataclass(frozen=True, slots=True)
class ExclusionCount:
    reason: str
    count: int


@dataclass(frozen=True, slots=True)
class AnalysisReport:
    analysis_id: str | None
    status: str
    capital_usdc: Decimal | None
    started_at: datetime | None
    completed_at: datetime | None
    profitable: tuple[Opportunity, ...]
    non_profitable: tuple[Opportunity, ...]
    excluded_summary: tuple[ExclusionCount, ...]
    errors: tuple[str, ...]
    capital_mismatch: bool = False


@dataclass(frozen=True, slots=True)
class AnalysisStart:
    result: str
    analysis_id: str | None
    status: str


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
    analysis_id: str | None
    analysis_status: str
    capital_usdc: Decimal | None
    analysis_started_at: datetime | None
    analysis_completed_at: datetime | None


@dataclass(frozen=True, slots=True)
class _AnalyzedDirection:
    opportunity_id: str
    item: BookSnapshot
    direction_key: str
    yes_book: BookSide
    no_book: BookSide


@dataclass(frozen=True, slots=True)
class _AnalysisSnapshot:
    report: AnalysisReport
    directions: tuple[_AnalyzedDirection, ...] = ()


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


def _empty_report() -> AnalysisReport:
    return AnalysisReport(
        analysis_id=None,
        status="idle",
        capital_usdc=None,
        started_at=None,
        completed_at=None,
        profitable=(),
        non_profitable=(),
        excluded_summary=(),
        errors=(),
    )


class CrossMarketMonitor:
    def __init__(
        self,
        source: CrossMarketSource,
        *,
        window: timedelta = DEFAULT_WINDOW,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if window <= timedelta(0):
            raise ValueError("monitor window must be positive")
        self.source = source
        self.window = window
        self._clock = clock
        self._lock = RLock()
        self._analysis_gate = Lock()
        self._worker: Thread | None = None
        self._analysis = _AnalysisSnapshot(_empty_report())
        self._discovery: DiscoverySnapshot | None = None
        self._items: tuple[BookSnapshot, ...] = ()
        self._errors: tuple[str, ...] = ()
        self._last_discovery_at: datetime | None = None
        self._last_refresh_at: datetime | None = None

    def _current(self, now: datetime | None) -> datetime:
        return (now or self._clock()).astimezone(UTC)

    @staticmethod
    def _capital(value: Decimal) -> Decimal:
        capital = Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)
        if not capital.is_finite() or capital < CENT * 2:
            raise ValueError("total capital must fund both legs")
        return capital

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
        *,
        analysis_id: str,
        completed_at: datetime,
    ) -> Opportunity:
        if allocation.yes_fill.average_price is None or allocation.no_fill.average_price is None:
            raise ValueError("filled opportunity has no average price")
        observed_times = item.observed_times
        observed_at = max(observed_times, default=completed_at)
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
        classification = "profitable" if allocation.worst_profit > 0 else "non_profitable"
        return Opportunity(
            opportunity_id=_opportunity_id(item, direction_key),
            analysis_id=analysis_id,
            direction_key=direction_key,
            classification=classification,
            kickoff=event.polymarket.kickoff,
            match_title=f"{event.polymarket.home_team} vs. {event.polymarket.away_team}",
            league=event.polymarket.league,
            market_kind=market.kind.value,
            market_label=_market_label(item),
            direction=(
                f"{yes_book.platform} {yes_book.outcome} + "
                f"{no_book.platform} {no_book.outcome}"
            ),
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
            observed_times=observed_times,
            analysis_completed_at=completed_at,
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

    @staticmethod
    def _exclusion_summary(rejections: tuple[MatchRejection, ...]) -> tuple[ExclusionCount, ...]:
        counts = Counter(rejection.reason for rejection in rejections)
        return tuple(ExclusionCount(reason, count) for reason, count in sorted(counts.items()))

    def _classify(
        self,
        *,
        analysis_id: str,
        capital: Decimal,
        current: datetime,
        discovery: DiscoverySnapshot,
        fetched: FetchSnapshot,
    ) -> _AnalysisSnapshot:
        profitable: list[Opportunity] = []
        non_profitable: list[Opportunity] = []
        directions: list[_AnalyzedDirection] = []
        evaluated: list[tuple[_AnalyzedDirection, HedgeAllocation]] = []
        rejections = [*discovery.rejections, *fetched.rejections]

        for item in fetched.items:
            kickoff = item.event_match.polymarket.kickoff
            if not current < kickoff <= current + self.window:
                rejections.append(
                    MatchRejection(
                        source_id=item.market_match.polymarket.market_id,
                        reason="outside_upcoming_window",
                    )
                )
                continue
            for direction_key, yes_book, no_book in self._directions(item):
                opportunity_id = _opportunity_id(item, direction_key)
                if not yes_book.levels or not no_book.levels:
                    rejections.append(
                        MatchRejection(opportunity_id, "missing_orderbook_side")
                    )
                    continue
                allocation = optimize_binary_hedge(
                    yes_book=yes_book,
                    no_book=no_book,
                    total_capital=capital,
                )
                if allocation is None:
                    rejections.append(MatchRejection(opportunity_id, "insufficient_depth"))
                    continue
                direction = _AnalyzedDirection(
                    opportunity_id=opportunity_id,
                    item=item,
                    direction_key=direction_key,
                    yes_book=yes_book,
                    no_book=no_book,
                )
                directions.append(direction)
                evaluated.append((direction, allocation))

        completed_at = self._current(None)
        for direction, allocation in evaluated:
            opportunity = self._build_opportunity(
                direction.item,
                direction.direction_key,
                direction.yes_book,
                direction.no_book,
                allocation,
                analysis_id=analysis_id,
                completed_at=completed_at,
            )
            if opportunity.classification == "profitable":
                profitable.append(opportunity)
            else:
                non_profitable.append(opportunity)

        def order(item: Opportunity) -> tuple[Decimal, datetime, str]:
            return (-item.worst_profit, item.kickoff, item.opportunity_id)

        report = AnalysisReport(
            analysis_id=analysis_id,
            status="succeeded",
            capital_usdc=capital,
            started_at=current,
            completed_at=completed_at,
            profitable=tuple(sorted(profitable, key=order)),
            non_profitable=tuple(sorted(non_profitable, key=order)),
            excluded_summary=self._exclusion_summary(tuple(rejections)),
            errors=discovery.errors + fetched.errors,
        )
        return _AnalysisSnapshot(report=report, directions=tuple(directions))

    def _begin_analysis(
        self,
        *,
        capital: Decimal,
        current: datetime,
    ) -> AnalysisStart:
        if not self._analysis_gate.acquire(blocking=False):
            with self._lock:
                report = self._analysis.report
            return AnalysisStart(
                result="already_running",
                analysis_id=report.analysis_id,
                status=report.status,
            )
        analysis_id = uuid4().hex
        running = AnalysisReport(
            analysis_id=analysis_id,
            status="running",
            capital_usdc=capital,
            started_at=current,
            completed_at=None,
            profitable=(),
            non_profitable=(),
            excluded_summary=(),
            errors=(),
        )
        with self._lock:
            self._analysis = _AnalysisSnapshot(running)
            self._discovery = None
            self._items = ()
            self._errors = ()
            self._last_discovery_at = None
            self._last_refresh_at = current
        return AnalysisStart(
            result="started",
            analysis_id=analysis_id,
            status="running",
        )

    def _perform_analysis(
        self,
        *,
        analysis_id: str,
        capital: Decimal,
        current: datetime,
    ) -> AnalysisReport:
        discovery: DiscoverySnapshot | None = None
        try:
            discovery = self.source.discover(now=current, end_time=current + self.window)
            fetched = self.source.fetch(discovery, now=current)
            completed = self._classify(
                analysis_id=analysis_id,
                capital=capital,
                current=current,
                discovery=discovery,
                fetched=fetched,
            )
        except Exception as error:
            errors = tuple(discovery.errors if discovery else ()) + (
                f"{error.__class__.__name__}: {error}",
            )
            failed_report = AnalysisReport(
                analysis_id=analysis_id,
                status="failed",
                capital_usdc=capital,
                started_at=current,
                completed_at=self._current(None),
                profitable=(),
                non_profitable=(),
                excluded_summary=self._exclusion_summary(
                    tuple(discovery.rejections if discovery else ())
                ),
                errors=errors,
            )
            completed = _AnalysisSnapshot(failed_report)

        with self._lock:
            self._analysis = completed
            self._discovery = discovery
            self._items = fetched.items if completed.report.status == "succeeded" else ()
            self._errors = completed.report.errors
            self._last_discovery_at = current if discovery is not None else None
            self._last_refresh_at = current
            return completed.report

    def analyze(
        self,
        *,
        capital_usdc: Decimal,
        now: datetime | None = None,
    ) -> AnalysisReport:
        current = self._current(now)
        capital = self._capital(capital_usdc)
        started = self._begin_analysis(capital=capital, current=current)
        if started.result != "started" or started.analysis_id is None:
            raise RuntimeError("analysis already running")
        try:
            return self._perform_analysis(
                analysis_id=started.analysis_id,
                capital=capital,
                current=current,
            )
        finally:
            self._analysis_gate.release()

    def _analysis_worker(
        self,
        *,
        analysis_id: str,
        capital: Decimal,
        current: datetime,
    ) -> None:
        try:
            self._perform_analysis(
                analysis_id=analysis_id,
                capital=capital,
                current=current,
            )
        finally:
            self._analysis_gate.release()

    def start_analysis(
        self,
        *,
        capital_usdc: Decimal,
        now: datetime | None = None,
    ) -> AnalysisStart:
        current = self._current(now)
        capital = self._capital(capital_usdc)
        started = self._begin_analysis(capital=capital, current=current)
        if started.result != "started" or started.analysis_id is None:
            return started
        worker = Thread(
            target=self._analysis_worker,
            kwargs={
                "analysis_id": started.analysis_id,
                "capital": capital,
                "current": current,
            },
            name="cross-market-analysis",
            daemon=True,
        )
        with self._lock:
            self._worker = worker
        worker.start()
        return started

    def wait_for_analysis(self, timeout: float | None = None) -> bool:
        with self._lock:
            worker = self._worker
        if worker is None:
            return self.report().status != "running"
        worker.join(timeout=timeout)
        return not worker.is_alive()

    def report(self, *, capital_usdc: Decimal | None = None) -> AnalysisReport:
        with self._lock:
            report = self._analysis.report
        mismatch = (
            capital_usdc is not None
            and report.capital_usdc is not None
            and self._capital(capital_usdc) != report.capital_usdc
        )
        if not mismatch:
            return report
        return AnalysisReport(
            analysis_id=report.analysis_id,
            status=report.status,
            capital_usdc=report.capital_usdc,
            started_at=report.started_at,
            completed_at=report.completed_at,
            profitable=(),
            non_profitable=(),
            excluded_summary=report.excluded_summary,
            errors=report.errors,
            capital_mismatch=True,
        )

    def refresh(self, *, now: datetime | None = None) -> None:
        self.analyze(capital_usdc=Decimal("100"), now=now)

    def opportunities(
        self,
        *,
        capital_usdc: Decimal,
        now: datetime | None = None,
    ) -> list[Opportunity]:
        del now
        return list(self.report(capital_usdc=capital_usdc).profitable)

    def comparisons(
        self,
        *,
        capital_usdc: Decimal,
        now: datetime | None = None,
    ) -> list[Opportunity]:
        del now
        return list(self.report(capital_usdc=capital_usdc).non_profitable)

    def detail(
        self,
        opportunity_id: str,
        *,
        capital_usdc: Decimal,
        yes_stake_usdc: Decimal | None = None,
        now: datetime | None = None,
    ) -> Opportunity | None:
        del now
        capital = self._capital(capital_usdc)
        with self._lock:
            analysis = self._analysis
        report = analysis.report
        if report.status != "succeeded" or report.capital_usdc != capital:
            return None
        for direction in analysis.directions:
            if direction.opportunity_id != opportunity_id:
                continue
            existing = next(
                (
                    item
                    for item in (*report.profitable, *report.non_profitable)
                    if item.opportunity_id == opportunity_id
                ),
                None,
            )
            if yes_stake_usdc is None:
                return existing
            allocation = evaluate_binary_allocation(
                yes_book=direction.yes_book,
                no_book=direction.no_book,
                total_capital=capital,
                yes_stake=yes_stake_usdc,
            )
            if allocation is None or report.analysis_id is None or report.completed_at is None:
                return None
            return self._build_opportunity(
                direction.item,
                direction.direction_key,
                direction.yes_book,
                direction.no_book,
                allocation,
                analysis_id=report.analysis_id,
                completed_at=report.completed_at,
            )
        return None

    def health(self, *, now: datetime | None = None) -> HealthStatus:
        del now
        with self._lock:
            report = self._analysis.report
            snapshot_items = len(self._items)
            last_discovery_at = self._last_discovery_at
            last_refresh_at = self._last_refresh_at
        status = report.status
        if report.status == "succeeded":
            status = "degraded" if report.errors else "ok"
        elif report.status == "failed":
            status = "error"
        rejection_count = sum(item.count for item in report.excluded_summary)
        return HealthStatus(
            status=status,
            last_discovery_at=last_discovery_at,
            last_refresh_at=last_refresh_at,
            next_discovery_at=None,
            snapshot_items=snapshot_items,
            rejection_count=rejection_count,
            rejection_reasons=tuple(
                f"{item.reason}: {item.count}" for item in report.excluded_summary
            ),
            errors=report.errors,
            analysis_id=report.analysis_id,
            analysis_status=report.status,
            capital_usdc=report.capital_usdc,
            analysis_started_at=report.started_at,
            analysis_completed_at=report.completed_at,
        )

    def run_forever(
        self,
        stop_event: Event,
        *,
        interval_seconds: int = 60,
        capital_usdc: Decimal = Decimal("100"),
    ) -> None:
        while not stop_event.is_set():
            self.analyze(capital_usdc=capital_usdc)
            stop_event.wait(interval_seconds)
