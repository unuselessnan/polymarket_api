---
name: compare-polymarket-sxbet
description: Scan official Polymarket and SX Bet football order books for executable cross-platform Yes/No hedges. Use when asked to compare upcoming football prices, calculate capital allocation and worst-case net return, run a one-off scan, or continuously watch the next 24 hours without placing orders or persisting live data.
---

# Compare Polymarket and SX Bet

Use the project core to find strictly matched, not-yet-started football markets and calculate both normal-settlement outcomes after depth and fees.

## Run a scan

Run from the repository root:

```powershell
python .agents/skills/compare-polymarket-sxbet/scripts/scan_opportunities.py --capital-usdc 100 --window-hours 24
```

Add `--json` for machine-readable stdout. Add `--watch --interval 60` to refresh continuously. Stop watch mode with Ctrl+C.

## Follow the workflow

1. Read [references/api-and-calculation.md](references/api-and-calculation.md) before changing source adapters, matching, fees, or allocation logic.
2. Use only the official Gamma/CLOB and SX Bet APIs already wrapped by the project.
3. Treat a row as actionable only when the complete requested capital fills both legs, all four books are fresh and synchronized, and both normal outcomes have strictly positive net profit.
4. Report API errors and rejection counts. Do not substitute an old snapshot for a failed refresh.
5. Keep the workflow read-only. Never connect a wallet, place an order, scrape webpage DOM, or save live odds to disk.

## Interpret results

- `worst_profit` is the smaller of the two normal-settlement profits.
- `roi_percent` is `worst_profit / total_capital × 100`.
- `raw_price_gap_percent` is diagnostic only and is not the display filter.
- Empty output means no opportunity passed every rule; it does not prove that no apparent top-of-book price gap exists.
- The website/API `comparisons` list is diagnostic: it keeps the best fully fillable direction per market even when the return is negative. A void-policy mismatch may appear there with an explicit exceptional-settlement warning, but can never become actionable.

When changing project code, run the focused cross-market tests and the project lint checks before reporting success.
