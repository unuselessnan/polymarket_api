# Recent Openings: 12-Hour Liquidity View

## Goal

Expand the default recent-opening discovery window from three hours to twelve hours and
rank qualifying football and esports matches by official Event liquidity.

## Design

- Keep the existing official Gamma candidate and root-Event validation flow unchanged.
- Change the discovery service's default rolling window to the inclusive interval
  `[now - 12 hours, now]`.
- Sort accepted matches by liquidity descending. Break equal-liquidity ties by opening
  time descending and then canonical Event ID ascending so results are deterministic.
- Keep sorting in the discovery service so every consumer receives the same business
  order. The Streamlit page continues to preserve the result order while applying its
  local sport filter.
- Update the hero window, empty state, README, and explanatory copy from three hours and
  newest-first to twelve hours and liquidity-first.

## Failure and data boundaries

Official Gamma APIs remain the only data source. The page still performs no persistent
writes and continues to surface API failures without stale fallback.

## Verification

- A discovery regression proves an opening eleven hours ago is included by default.
- A discovery regression proves liquidity, opening-time, and Event-ID ordering.
- A Streamlit regression proves the visible window and empty-state copy use twelve hours.
- Run the focused recent-opening tests, Ruff, and the complete test suite before merging.
