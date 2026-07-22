# Recent Polymarket Match Openings

## Goal

Add a default Streamlit page that discovers football and esports matches whose first
official root-event market began accepting orders during the rolling twelve hours before
the current UTC time. Display one row per match, highest liquidity first, using only live
official Gamma API data and no persistent cache.

## Chosen approach

Use the official Gamma markets endpoint ordered by `acceptingOrdersTimestamp` descending.
Query the official `soccer` and `esports` tag IDs independently, paginate until the oldest
market on a page is before the cutoff, and discard markets outside the inclusive
`[now - 12 hours, now]` interval.

This is preferred over ordering events by `createdAt`, which describes metadata creation
rather than trading availability. A WebSocket listener is out of scope because this page
only needs a one-minute discovery cadence and must not persist observations.

## Discovery and aggregation

- Resolve the `soccer` and `esports` tag IDs from official Gamma tag metadata; do not embed
  a local taxonomy or infer categories from titles.
- A candidate market must be active, open, order-book enabled, currently accepting orders,
  and have a valid official `acceptingOrdersTimestamp` inside the rolling window.
- Read the market's attached official Event. For football child events, use
  `parentEventId` as the canonical match Event ID; otherwise use the attached Event ID.
- Reload each unique canonical Event from Gamma. Define the match opening time as the
  earliest valid `acceptingOrdersTimestamp` among that root Event's official markets.
  Keep the match only when this time is inside the rolling window and the root Event is
  active and not closed or archived.
- Deduplicate by canonical Event ID. When an Event is returned through both sport queries,
  retain one match and combine its official sport labels.
- Count unique candidate market IDs and list their distinct `sportsMarketType` values for
  the row. Sort matches by liquidity descending, then opening time descending, then
  canonical Event ID ascending for deterministic ties.
- Missing Event relations, invalid timestamps, missing root Events, and malformed payloads
  are rejected and included in an ignored-record count. Future timestamps are never
  treated as open.

## User interface

- Add `最新开盘` as the first and default navigation option. Preserve `单场盘口`,
  `策略回测`, and `跨平台套利` unchanged.
- Default the sport filter to both `足球` and `电竞`. Filtering uses the already fetched
  result and does not change the twelve-hour definition.
- Refresh the discovery fragment every 60 seconds and provide a manual refresh button.
  Display the official-data observation time and the exact Shanghai-time cutoff.
- Show summary counts for all matches, football, esports, and ignored records.
- Render one row per match with sport, match title, competition/game, opening time,
  elapsed-open duration, scheduled start time, new-market count, market types, liquidity,
  and a clickable official `https://polymarket.com/event/{slug}` link.
- Show a clear empty state when no match qualifies. On any Gamma failure, show the error
  and no previous snapshot; never silently fall back to stale data.

## Interfaces and boundaries

- Extend `GammaClient` with a paginated read operation for markets ordered by official
  accepting-orders time. The method accepts an official tag ID and cutoff and returns only
  the fetched payloads needed by the discovery service.
- Add immutable recent-opening result models and a discovery service independent of
  Streamlit. Inject the current time in tests.
- Keep rendering in a separate Streamlit page module. The page consumes the discovery
  result and owns only display filtering and refresh controls.
- Do not write to `D:\poly_data`, SQLite, Parquet, or any other store. Do not involve
  `MatchArchiveService`; this is live discovery metadata only.

## Failure handling

- Reuse the existing Gamma retry and visible logging behavior.
- Raise on pagination loops, non-list API payloads, tag-resolution failure, or root Event
  fetch failure. The page converts the exception into a visible error without rendering
  partial results.
- Ignore malformed individual market/Event records only when the rest of the official
  response is usable, and expose the number ignored.

## Test plan

- Client tests verify official tag resolution, query parameters, descending order,
  pagination, cutoff termination, and failure propagation.
- Discovery tests verify the exact twelve-hour boundaries, future and missing timestamps,
  tradability filters, football parent aggregation, esports root aggregation, cross-query
  deduplication, opening-time calculation, market counts/types, and deterministic sorting.
- Streamlit tests verify the new default page, both sports selected by default, local sport
  filtering, summary/list columns, official links, empty results, manual refresh, and
  visible API errors without stale fallback.
- Run the complete pytest and Ruff suites before merging the feature branch into local
  `main`.
