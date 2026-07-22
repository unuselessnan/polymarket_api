# Official APIs and calculation contract

## Sources

- Polymarket API overview: <https://docs.polymarket.com/api-reference/introduction>
- Polymarket order books: <https://docs.polymarket.com/trading/orderbook>
- Polymarket fees: <https://docs.polymarket.com/trading/fees>
- SX Bet active markets: <https://docs.sx.bet/api-reference/get-markets-active>
- SX Bet order/odds conversion: <https://docs.sx.bet/developers/fetching-odds>
- SX Bet fees: <https://docs.sx.bet/user-guides/trading/fees>

Use official API responses only. Do not scrape either website's DOM. The monitor keeps live data in memory and never writes market, price, or synchronization data to SQLite, `D:\poly_data`, or another file.

## Strict matching

An event match requires all of the following:

- kickoff is in `(now, now + window]` and differs across platforms by at most 10 minutes;
- home and away order is unchanged;
- both normalized team similarities pass the threshold;
- the candidate is unique.

A market match additionally requires full-match scope, the same market kind and proposition, an exact decimal line for totals/spreads, complementary official outcomes, and the same void/cancellation cashflow. Treat a Polymarket 50/50 split as `split_0.5` and an SX Bet return of the original wager as `stake_refund`; these are not equivalent and must not match. Reject ambiguous or mismatched candidates and retain their diagnostic count.

For the website's non-actionable comparison list only, a second unique match may ignore the void-policy field while keeping every normal-result requirement above. Mark the two policies and an exceptional-settlement warning explicitly. Never promote such a row into the strict opportunity list, even when its normal-settlement return is positive.

## Order-book execution

Walk every consumed level and allow a partial fill only on the final level. Reject an allocation if either requested stake cannot be filled completely.

- Polymarket buys consume asks for the official outcome token.
- SX maker orders are converted to the taker complement. For maker probability `p`, taker price is `1 - p`; remaining taker shares include official pending fills and are derived from the maker-side remaining amount.
- The four source books must be no more than 90 seconds old and their collection timestamps may differ by no more than 10 seconds.

For a Polymarket fill at price `p` with `q` shares and the market's dynamic official rate `r`:

```text
fee = q × r × p × (1 - p)
```

Apply the official precision per fill. Do not hard-code a sports fee rate. SX Bet single-market fee is currently configured as zero and must remain visible as an assumption.

## Capital allocation

For total capital `B`, enumerate the all-in Yes-leg budget `x` in 0.01 USDC increments and place the all-in budget `B - x` on the complementary No leg. Fees are paid from each leg's budget, so they reduce the acquired shares and are not subtracted a second time:

```text
yes_profit = yes_payout - B
no_profit  = no_payout  - B
objective  = max_x min(yes_profit, no_profit)
roi        = min(yes_profit, no_profit) / B × 100
```

Evaluate both cross-platform directions. The actionable list returns only strict rows where `min(yes_profit, no_profit) > 0`. The diagnostic comparison list keeps the best fully fillable direction per remaining market, including negative values, and sorts it by best worst-profit first. The raw top-price gap is informational, not a filter. Actual execution and exceptional settlement remain operational risks, so describe the metric as normal-settlement worst-case net return rather than guaranteed profit.
