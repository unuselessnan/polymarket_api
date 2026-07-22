---
name: compare-polymarket-sxbet
description: Scan official Polymarket and SX Bet football order books for executable cross-platform Yes/No hedges. Use when asked to compare upcoming football prices, calculate capital allocation and worst-case net return, run a one-off scan, or continuously watch the next 24 hours without placing orders or persisting live data.
---

# Compare Polymarket and SX Bet

Use the project core to run a read-only analysis of strictly matched, not-yet-started football markets. Each run discovers the next 24 hours again, reads complete official order books and dynamic Polymarket fees, and evaluates both cross-platform directions independently.

## Run an analysis

Run from the repository root:

```powershell
python .agents/skills/compare-polymarket-sxbet/scripts/scan_opportunities.py --capital-usdc 100 --window-hours 24
```

Add `--json` for machine-readable stdout. A normal invocation performs exactly one analysis. Add `--watch --interval 60` only when repeated explicit CLI monitoring is wanted; stop watch mode with Ctrl+C.

## Follow the workflow

1. Read [references/api-and-calculation.md](references/api-and-calculation.md) before changing source adapters, matching, fees, allocation, or classification logic.
2. Use only the official Gamma/CLOB and SX Bet APIs already wrapped by the project, including every official pagination page.
3. Keep both cross-platform directions when both legs can consume the complete requested capital. Classify each direction by normal-settlement `worst_profit`: positive is profitable; zero or negative is non-profitable.
4. Treat collection timestamps only as audit data. Do not exclude a result because a book is older than 90 seconds, the two platforms were collected more than 10 seconds apart, or an observed timestamp is later than the analysis reference time.
5. A void-policy mismatch does not change normal-settlement classification. Preserve both official policies and show an explicit exceptional-settlement warning.
6. Report API errors and exclusion counts. A new failed run must remain empty; never substitute the previous analysis.
7. Keep the workflow read-only. Never connect a wallet, place an order, scrape webpage DOM, or save live odds or analysis results to disk.

## Interpret results

- `profitable` and `non_profitable` are projections of one atomic analysis ID, capital amount, and completion time.
- Every fully fillable market direction has its own row; the output does not collapse a market to its best direction.
- `worst_profit` is the smaller of the two normal-settlement profits.
- `roi_percent` is `worst_profit / total_capital × 100`.
- `raw_price_gap_percent` is diagnostic only and is not a display filter.
- Empty result arrays mean no direction passed matching and full-depth requirements; inspect `excluded_summary` and `errors` for the reason.
- Prices are analysis-time reference data, not a guarantee that the same depth remains executable later.

When changing project code, run the focused cross-market tests, full pytest suite, and project lint checks before reporting success.
