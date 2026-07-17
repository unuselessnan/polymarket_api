# Reliable Trade Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ensure selected exact-score SELL executions are downloaded reliably and incomplete ended matches retry automatically without another button click.

**Architecture:** Replace broad event-level Data API queries with one market-scoped query per selected exact-score condition ID, filtering to taker SELL executions at the API. Preserve successful legs when another leg fails. Keep the strategy fragment active while ended matches have failed trade/history downloads and rerun the full page when all pending work completes.

**Tech Stack:** Python 3.12, httpx, SQLite, Streamlit, pytest, Ruff.

---

### Task 1: Market-scoped trade requests

**Files:**
- Modify: `src/polymarket_dashboard/models.py`
- Modify: `src/polymarket_dashboard/api.py`
- Modify: `tests/test_models.py`
- Modify: `tests/test_api.py`

- [ ] **Step 1: Write failing model and API tests**

Add assertions that `MarketInfo.from_api()` retains `conditionId`, and that `DataApiClient.get_market_trades()` sends `market=<condition id>` plus `side=SELL`, without `eventId`.

- [ ] **Step 2: Verify the tests fail**

Run: `python -m pytest tests/test_models.py tests/test_api.py -q`

Expected: failures because `condition_id` and `get_market_trades` do not exist.

- [ ] **Step 3: Implement the narrow API**

Add `condition_id: str` to `MarketInfo` and `MarketSeries`. Add a market-scoped Data API method that reuses the existing 10,000-row/time-window pagination but sends:

```python
{
    "market": condition_id,
    "side": "SELL",
    "start": window_start,
    "end": window_end,
    "limit": 10000,
    "offset": offset,
    "takerOnly": "true",
}
```

- [ ] **Step 4: Verify focused tests pass**

Run: `python -m pytest tests/test_models.py tests/test_api.py -q`

Expected: all focused tests pass.

### Task 2: Preserve successful score legs

**Files:**
- Modify: `src/polymarket_dashboard/trades.py`
- Modify: `src/polymarket_dashboard/strategy_sync.py`
- Modify: `src/polymarket_dashboard/app.py`
- Modify: `tests/test_trades.py`
- Modify: `tests/test_strategy_sync.py`

- [ ] **Step 1: Write failing per-leg failure tests**

Create two selected `MarketSeries` values. Make the first market request succeed and the second raise. Assert that `TradeFetchResult.trades` contains the first token and `TradeFetchResult.failures` contains only the second token. At the service seam, assert the successful token is marked complete and the failed token remains retryable.

- [ ] **Step 2: Verify the tests fail**

Run: `python -m pytest tests/test_trades.py tests/test_strategy_sync.py -q`

Expected: failures because trade fetching is event-scoped and exposes only one event failure.

- [ ] **Step 3: Implement per-market synchronization**

Change the trade loader to receive selected `MarketSeries` values. Fetch each condition independently, normalize only its Yes token, and return:

```python
TradeFetchResult(
    trades: dict[str, tuple[TradePoint, ...]],
    failures: dict[str, str],
)
```

Update `StrategyDataService.sync()` to insert and mark each successful token independently, count failed tokens, and retain successful history/trade cache rows.

- [ ] **Step 4: Verify focused tests pass**

Run: `python -m pytest tests/test_trades.py tests/test_strategy_sync.py -q`

Expected: all focused tests pass.

### Task 3: Retry ended failures automatically

**Files:**
- Modify: `src/polymarket_dashboard/strategy_page.py`
- Modify: `tests/test_strategy_page.py`

- [ ] **Step 1: Write failing retry-state tests**

Extract a pure helper that returns whether another 60-second sync is needed. Assert it returns true for open matches, failed price tokens, or failed trade tokens, and false only when all three counts are zero.

- [ ] **Step 2: Verify the test fails**

Run: `python -m pytest tests/test_strategy_page.py -q`

Expected: failure because ended failures currently disable automatic refresh.

- [ ] **Step 3: Implement retry lifecycle**

After manual sync, retain `strategy_auto_scope` when the report contains any failure even if all matches ended. In the 60-second fragment, retry the same scope, keep retrying while failures remain, and invoke a full rerun once the retry report is clean so summary/exclusion tables reload from SQLite.

- [ ] **Step 4: Verify focused tests pass**

Run: `python -m pytest tests/test_strategy_page.py -q`

Expected: all focused tests pass.

### Task 4: Real cache recovery and verification

**Files:**
- Modify: `README.md` only if the sync behavior description is stale.

- [ ] **Step 1: Run focused and full verification**

Run:

```powershell
python -m pytest -q
python -m ruff check .
git diff --check
```

Expected: all tests pass, Ruff reports no errors, and diff check is clean.

- [ ] **Step 2: Retry the real World Cup cache**

Run the normal `StrategyDataService.sync()` for series `11433`, the selected scores `0-1` and `1-0`, and the requested date range. Verify every ended selected token has `trades_complete=1` and the backtest reports zero `成交历史尚未完整` exclusions.

- [ ] **Step 3: Verify the Streamlit page**

Reload `http://localhost:8501/`, select the World Cup scope, and confirm cache counts and exclusions reflect the recovered SQLite state without console errors.

- [ ] **Step 4: Commit**

```powershell
git add docs/superpowers/plans/2026-07-18-reliable-trade-sync.md src tests README.md
git commit -m "fix: make trade history synchronization resilient"
```
