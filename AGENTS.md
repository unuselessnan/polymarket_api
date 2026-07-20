# Polymarket Data Rules

## Authoritative documentation

- API overview: https://docs.polymarket.com/api-reference/introduction
- Single-token history: https://docs.polymarket.com/api-reference/markets/get-prices-history
- Batch history: https://docs.polymarket.com/api-reference/markets/get-batch-prices-history
- Market WebSocket: https://docs.polymarket.com/market-data/websocket/market-channel

## Non-negotiable data contract

- Read market metadata, token mappings, histories, and trades only from official Polymarket APIs.
- Verify that every exact-score series uses the official Gamma/CLOB token for its configured `Yes` or `No` outcome. Default to `Yes`; never synthesize `No` prices from `Yes` history.
- Verify that every full-match `sportsMarketType=totals` series uses the official Gamma `line` and the token mapped to its configured `Over` or `Under` outcome. Never infer one outcome from the other.
- Do not persist API market, price, trade, or synchronization data in SQLite or another local data store. Session memory is allowed and must be discarded with the Streamlit session.
- Request CLOB history with `fidelity=1`. This is one-minute accuracy, not a guarantee that every wall-clock minute has a returned point.
- Preserve official timestamps. Within one UTC minute keep only the latest returned point.
- Reject exact prices `0.4995`, `0.5000`, and `0.5005` before charting or backtesting. Report their count; never replace, interpolate, or forward-fill them.
- If a minute has no accepted official point, keep it missing and break the chart line.
- A strategy entry requires an accepted point in the configured entry minute. Do not borrow a price from another minute.
- Treat `/prices-history` values as official historical reference prices, not guaranteed executable prices. Only same-token Data API `BUY` taker executions may verify a maker `SELL` take-profit order.
- API failures must be visible to the user. Never silently fall back to stale or locally persisted data.
