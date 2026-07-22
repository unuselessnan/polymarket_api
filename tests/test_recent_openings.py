from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from polymarket_dashboard.recent_openings import discover_recent_openings

NOW = datetime(2026, 7, 22, 10, 0, tzinfo=UTC)
CUTOFF = NOW - timedelta(hours=12)


def candidate_market(
    market_id: str,
    *,
    opened_at: datetime | None = None,
    event_id: str | None = "event-1",
    parent_event_id: str | None = None,
    market_type: str = "moneyline",
    active: bool = True,
    closed: bool = False,
    enable_order_book: bool = True,
    accepting_orders: bool = True,
) -> dict[str, object]:
    event: dict[str, object] = {"id": event_id} if event_id is not None else {}
    if parent_event_id is not None:
        event["parentEventId"] = parent_event_id
    return {
        "id": market_id,
        "acceptingOrdersTimestamp": opened_at.isoformat() if opened_at else None,
        "active": active,
        "closed": closed,
        "enableOrderBook": enable_order_book,
        "acceptingOrders": accepting_orders,
        "sportsMarketType": market_type,
        "events": [event] if event_id is not None else [],
    }


def root_event(
    event_id: str,
    *,
    opened_at: tuple[datetime | None, ...],
    title: str | None = None,
    slug: str | None = None,
    active: bool = True,
    closed: bool = False,
    archived: bool = False,
    league: str | None = None,
    series_title: str | None = "Official Series",
    series_slug: str = "official-series",
    liquidity: float = 1234.56,
) -> dict[str, object]:
    metadata = {"league": league} if league is not None else {}
    series = [{"title": series_title}] if series_title is not None else []
    return {
        "id": event_id,
        "title": title or f"Match {event_id}",
        "slug": slug if slug is not None else f"match-{event_id}",
        "active": active,
        "closed": closed,
        "archived": archived,
        "startTime": (NOW + timedelta(hours=5)).isoformat(),
        "markets": [
            {
                "id": f"root-market-{index}",
                "acceptingOrdersTimestamp": value.isoformat() if value else None,
            }
            for index, value in enumerate(opened_at)
        ],
        "eventMetadata": metadata,
        "series": series,
        "seriesSlug": series_slug,
        "liquidity": liquidity,
    }


class FakeGamma:
    def __init__(
        self,
        *,
        soccer: list[dict[str, object]] | None = None,
        esports: list[dict[str, object]] | None = None,
        roots: dict[str, dict[str, object] | None] | None = None,
    ) -> None:
        self.by_tag = {"100350": soccer or [], "64": esports or []}
        self.roots = roots or {}
        self.market_calls: list[tuple[str, datetime]] = []
        self.root_calls: list[str] = []

    def get_tag_by_slug(self, slug: str) -> dict[str, object]:
        return {"id": {"soccer": "100350", "esports": "64"}[slug]}

    def list_markets_opened_since(
        self, tag_id: str, *, cutoff: datetime
    ) -> list[dict[str, object]]:
        self.market_calls.append((tag_id, cutoff))
        return self.by_tag[tag_id]

    def get_event_by_id(self, event_id: str) -> dict[str, object] | None:
        self.root_calls.append(event_id)
        return self.roots.get(event_id)


def test_discovery_aggregates_parent_and_root_events_and_sorts_by_liquidity():
    soccer = [
        candidate_market(
            "score",
            opened_at=NOW - timedelta(minutes=20),
            event_id="score-child",
            parent_event_id="football-root",
            market_type="soccer_exact_score",
        ),
        candidate_market(
            "totals",
            opened_at=NOW - timedelta(minutes=15),
            event_id="totals-child",
            parent_event_id="football-root",
            market_type="totals",
        ),
    ]
    esports = [
        candidate_market(
            "winner",
            opened_at=NOW - timedelta(minutes=5),
            event_id="esports-root",
            market_type="moneyline",
        )
    ]
    client = FakeGamma(
        soccer=soccer,
        esports=esports,
        roots={
            "football-root": root_event(
                "football-root",
                opened_at=(NOW - timedelta(hours=2), NOW - timedelta(minutes=15)),
                title="Cartaginés vs Inter",
                series_title="Liga Promerica",
            ),
            "esports-root": root_event(
                "esports-root",
                opened_at=(NOW - timedelta(minutes=5),),
                title="Twisted Minds vs ALTERNATE aTTaX",
                league="VCT Game Changers",
                series_title="Valorant",
                liquidity=987.65,
            ),
        },
    )

    result = discover_recent_openings(client, now=NOW)

    assert result.observed_at == NOW
    assert result.cutoff == CUTOFF
    assert client.market_calls == [("100350", CUTOFF), ("64", CUTOFF)]
    assert client.root_calls == ["esports-root", "football-root"]
    assert [match.event_id for match in result.matches] == [
        "football-root",
        "esports-root",
    ]
    football, esports_match = result.matches
    assert football.sports == ("足球",)
    assert football.competition == "Liga Promerica"
    assert football.opened_at == NOW - timedelta(hours=2)
    assert football.recent_market_count == 2
    assert football.market_types == ("soccer_exact_score", "totals")
    assert esports_match.sports == ("电竞",)
    assert esports_match.competition == "VCT Game Changers"
    assert esports_match.opened_at == NOW - timedelta(minutes=5)
    assert esports_match.url == "https://polymarket.com/event/match-esports-root"
    assert esports_match.liquidity == 987.65
    assert result.ignored_records == 0


def test_default_discovery_window_includes_prior_twelve_hours():
    opened_at = NOW - timedelta(hours=11)
    client = FakeGamma(
        esports=[
            candidate_market(
                "eleven-hours-old",
                opened_at=opened_at,
                event_id="long-window-root",
            )
        ],
        roots={
            "long-window-root": root_event(
                "long-window-root",
                opened_at=(opened_at,),
            )
        },
    )

    result = discover_recent_openings(client, now=NOW)

    assert result.cutoff == NOW - timedelta(hours=12)
    assert [match.event_id for match in result.matches] == ["long-window-root"]


def test_discovery_sorts_by_liquidity_then_opening_time_and_event_id():
    candidates = [
        candidate_market(
            "low-new", opened_at=NOW - timedelta(minutes=5), event_id="low"
        ),
        candidate_market(
            "high-old", opened_at=NOW - timedelta(hours=2), event_id="high-old"
        ),
        candidate_market(
            "high-new-z", opened_at=NOW - timedelta(hours=1), event_id="high-z"
        ),
        candidate_market(
            "high-new-a", opened_at=NOW - timedelta(hours=1), event_id="high-a"
        ),
    ]
    client = FakeGamma(
        esports=candidates,
        roots={
            "low": root_event(
                "low", opened_at=(NOW - timedelta(minutes=5),), liquidity=100
            ),
            "high-old": root_event(
                "high-old", opened_at=(NOW - timedelta(hours=2),), liquidity=300
            ),
            "high-z": root_event(
                "high-z", opened_at=(NOW - timedelta(hours=1),), liquidity=300
            ),
            "high-a": root_event(
                "high-a", opened_at=(NOW - timedelta(hours=1),), liquidity=300
            ),
        },
    )

    result = discover_recent_openings(client, now=NOW)

    assert [match.event_id for match in result.matches] == [
        "high-a",
        "high-z",
        "high-old",
        "low",
    ]


def test_discovery_keeps_esports_attached_event_as_canonical_root():
    client = FakeGamma(
        esports=[
            candidate_market(
                "winner",
                opened_at=NOW,
                event_id="esports-root",
                parent_event_id="esports-parent",
            )
        ],
        roots={"esports-root": root_event("esports-root", opened_at=(NOW,))},
    )

    result = discover_recent_openings(client, now=NOW)

    assert [match.event_id for match in result.matches] == ["esports-root"]
    assert client.root_calls == ["esports-root"]


def test_discovery_applies_boundaries_trading_flags_and_root_validation():
    valid = candidate_market("boundary", opened_at=CUTOFF, event_id="boundary-root")
    candidates = [
        valid,
        candidate_market("future", opened_at=NOW + timedelta(seconds=1)),
        candidate_market("missing-time"),
        candidate_market("inactive", opened_at=NOW, active=False),
        candidate_market("closed", opened_at=NOW, closed=True),
        candidate_market("no-book", opened_at=NOW, enable_order_book=False),
        candidate_market("not-accepting", opened_at=NOW, accepting_orders=False),
        candidate_market("no-event", opened_at=NOW, event_id=None),
        candidate_market("old-root-market", opened_at=NOW, event_id="old-root"),
        candidate_market("missing-root-market", opened_at=NOW, event_id="missing-root"),
        candidate_market("inactive-root-market", opened_at=NOW, event_id="inactive-root"),
        candidate_market("closed-root-market", opened_at=NOW, event_id="closed-root"),
        candidate_market("archived-root-market", opened_at=NOW, event_id="archived-root"),
        candidate_market("slugless-root-market", opened_at=NOW, event_id="slugless-root"),
    ]
    client = FakeGamma(
        soccer=candidates,
        roots={
            "boundary-root": root_event("boundary-root", opened_at=(CUTOFF, None)),
            "old-root": root_event(
                "old-root", opened_at=(CUTOFF - timedelta(seconds=1), NOW)
            ),
            "missing-root": None,
            "inactive-root": root_event("inactive-root", opened_at=(NOW,), active=False),
            "closed-root": root_event("closed-root", opened_at=(NOW,), closed=True),
            "archived-root": root_event("archived-root", opened_at=(NOW,), archived=True),
            "slugless-root": root_event("slugless-root", opened_at=(NOW,), slug=""),
        },
    )

    result = discover_recent_openings(client, now=NOW)

    assert [match.event_id for match in result.matches] == ["boundary-root"]
    assert result.matches[0].opened_at == CUTOFF
    assert result.ignored_records == 13


def test_discovery_deduplicates_markets_across_sports_and_sorts_ties_by_event_id():
    shared = candidate_market(
        "shared",
        opened_at=NOW,
        event_id="child-b",
        parent_event_id="root-b",
    )
    other = candidate_market("other", opened_at=NOW, event_id="root-a")
    roots = {
        "root-a": root_event("root-a", opened_at=(NOW,)),
        "root-b": root_event("root-b", opened_at=(NOW,)),
    }
    client = FakeGamma(soccer=[shared, other], esports=[shared], roots=roots)

    result = discover_recent_openings(client, now=NOW)

    assert [match.event_id for match in result.matches] == ["root-a", "root-b"]
    root_b = result.matches[1]
    assert root_b.sports == ("足球", "电竞")
    assert root_b.recent_market_count == 1
    assert client.root_calls == ["root-a", "root-b"]


def test_discovery_uses_official_competition_fallbacks():
    client = FakeGamma(
        esports=[candidate_market("market", opened_at=NOW, event_id="root")],
        roots={
            "root": root_event(
                "root",
                opened_at=(NOW,),
                series_title=None,
                series_slug="league-of-legends",
            )
        },
    )

    result = discover_recent_openings(client, now=NOW)

    assert result.matches[0].competition == "league-of-legends"


def test_discovery_propagates_official_api_failures_and_rejects_invalid_clock():
    class FailingGamma(FakeGamma):
        def get_event_by_id(self, event_id: str) -> dict[str, object] | None:
            raise RuntimeError("Gamma unavailable")

    client = FailingGamma(
        soccer=[candidate_market("market", opened_at=NOW, event_id="root")]
    )

    with pytest.raises(RuntimeError, match="Gamma unavailable"):
        discover_recent_openings(client, now=NOW)
    with pytest.raises(ValueError, match="timezone-aware"):
        discover_recent_openings(client, now=NOW.replace(tzinfo=None))


def test_discovery_rejects_missing_official_tag_id():
    class MissingTagGamma(FakeGamma):
        def get_tag_by_slug(self, slug: str) -> dict[str, object]:
            return {}

    with pytest.raises(ValueError, match="tag"):
        discover_recent_openings(MissingTagGamma(), now=NOW)
