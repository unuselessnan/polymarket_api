# Official APIs and calculation contract

## Sources

- Polymarket API overview: <https://docs.polymarket.com/api-reference/introduction>
- Polymarket order books: <https://docs.polymarket.com/trading/orderbook>
- Polymarket fees: <https://docs.polymarket.com/trading/fees>
- SX Bet active markets: <https://docs.sx.bet/api-reference/get-markets-active>
- SX Bet order/odds conversion: <https://docs.sx.bet/developers/fetching-odds>
- SX Bet fees: <https://docs.sx.bet/user-guides/trading/fees>

Use official API responses only. Read every Gamma keyset page, SX `nextKey` page, SX order page, and required CLOB batch. Do not scrape either website's DOM. Live market data and analysis results stay in memory and are never written to SQLite, `D:\poly_data`, or another file.

## Strict matching

An event match requires all of the following:

- kickoff is in `(now, now + window]` and differs across platforms by at most 10 minutes;
- home and away order is unchanged;
- both normalized team similarities pass the threshold;
- the candidate is unique.

A market match requires full-match regulation scope, the same market kind and proposition, an exact decimal line for totals/spreads, complementary official outcomes, and a unique candidate. Cancellation/void policy is not part of the normal-settlement match key. Preserve both platforms' official policies and set an explicit warning when they differ; such a direction may still be classified as profitable when its normal-settlement worst profit is positive.

## Order-book execution

Walk every consumed level and allow a partial fill only on the final level. Reject a direction if the two legs cannot consume the complete requested capital.

- Polymarket buys consume asks for the official outcome token.
- SX maker orders are converted to the taker complement. For maker probability `p`, taker price is `1 - p`; remaining taker shares include official pending fills and are derived from the maker-side remaining amount.
- Read complete order books rather than top-of-book prices.
- Preserve all official collection timestamps. The observed timestamps are audit data: age, cross-platform collection skew, and a future observed timestamp do not filter analysis rows.

For a Polymarket fill at price `p` with `q` shares and the market's dynamic official rate `r`:

```text
fee = q × r × p × (1 - p)
```

Apply the official five-decimal fee precision per fill. Do not hard-code a sports fee rate. SX Bet single-market fee is currently configured as zero and remains visible as an assumption.

## Capital allocation and classification

For total capital `B`, enumerate the first-leg budget `x` in 0.01 USDC increments and place `B - x` on the complementary leg. Fees are paid from each leg's budget, so they reduce acquired shares and are not subtracted twice:

```text
outcome_one_profit = outcome_one_payout - B
outcome_two_profit = outcome_two_payout - B
worst_profit       = min(outcome_one_profit, outcome_two_profit)
roi                = worst_profit / B × 100
```

Evaluate both cross-platform directions independently. Keep every fully fillable direction and sort each result class by `worst_profit` descending:

- `worst_profit > 0`: profitable;
- `worst_profit <= 0`: non-profitable.

Missing matches, ambiguous matches, invalid official token mappings, missing book sides, upstream market errors, and insufficient depth do not enter result arrays. Count them in the atomic analysis `excluded_summary`.

The raw top-price gap is informational, not a filter. Actual execution and exceptional settlement remain operational risks, so describe the metric as normal-settlement worst-case net return rather than guaranteed profit.
