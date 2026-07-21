# Polymarket Data Rules

## Authoritative documentation

- API overview: https://docs.polymarket.com/api-reference/introduction
- Single-token history: https://docs.polymarket.com/api-reference/markets/get-prices-history
- Batch history: https://docs.polymarket.com/api-reference/markets/get-batch-prices-history
- Data API trades: https://docs.polymarket.com/api-reference/core/get-trades-for-a-user-or-markets
- CLOB order rules: https://docs.polymarket.com/trading/orders/overview
- Market WebSocket: https://docs.polymarket.com/market-data/websocket/market-channel

## Non-negotiable data contract

- Read market metadata, token mappings, histories, and trades only from official Polymarket APIs.
- Verify that every exact-score series uses the official Gamma/CLOB token for its configured `Yes` or `No` outcome. Default to `Yes`; never synthesize `No` prices from `Yes` history.
- Verify that every full-match `sportsMarketType=totals` series uses the official Gamma `line` and the token mapped to its configured `Over` or `Under` outcome. Never infer one outcome from the other.
- The only permitted persistent data store is the schema-v2, checksum-verified Parquet match archive under `D:\poly_data`, written through `MatchArchiveService`. Do not persist API market, price, trade, or synchronization data in SQLite or any other local store. Never write partial or live-match partitions.
- A local archive is usable only when its complete manifest, official-source declarations, exact schemas, row counts, file inventory, and SHA-256 checksums all verify. Reject v1, incomplete, or corrupt partitions and rebuild them from official APIs; never silently use stale local data.
- Archive terminal matches from kickoff minus 30 minutes through the official finish. If `finishedTimestamp` is absent, use official market `closedTime`, capped at kickoff plus three hours, and record the finish-time source.
- Exclude each outcome token independently when its official history has less than 80% minute coverage (more than 20% missing), a gap longer than five minutes, no accepted entry-minute point, an isolated 0/1 boundary anomaly, or an invalid official outcome-token mapping. Excluded tokens, their prices, and their trades must not enter formal archive tables, charts, allocation, P&L, or summaries; retain only lightweight rejection audit rows.
- Request CLOB history with `fidelity=1`. This is one-minute accuracy, not a guarantee that every wall-clock minute has a returned point.
- Preserve official timestamps. Within one UTC minute keep only the latest returned point.
- Reject exact prices `0.4995`, `0.5000`, and `0.5005` before charting or backtesting. Report their count; never replace, interpolate, or forward-fill them.
- If a minute has no accepted official point, keep it missing and break the chart line.
- A strategy entry requires an accepted point in the configured entry minute. Do not borrow a price from another minute.
- Treat `/prices-history` values as official historical reference prices, not guaranteed executable prices.
- Model take profit as a resting maker SELL on the selected outcome token. Round the requested target upward to Gamma's positive official tick; the highest legal order price is `1 - tick`, and targets above it are unreachable. A selected-token Data API `BUY` taker at or above a reachable legal limit is the only execution proof, including for a 100% target.
- For execution charts, aggregate accepted BUY takers by UTC minute into exact low/high/count/size ranges. Keep missing execution minutes absent and split the range band; never interpolate or forward-fill it.
- API and archive write failures must be visible to the user. Never silently fall back to stale, invalid, or unverified locally persisted data.

## Integration workflow

- After completing requested changes and passing all required verification, automatically merge the feature branch into local `main` without asking the user to choose an integration option.
- Preserve unrelated user changes, and do not merge when required checks are failing.
