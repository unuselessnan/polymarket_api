# Limit Sell Execution Ranges Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Validate resting maker SELL take-profit orders with complete official BUY-taker executions and chart each minute's executable low/high range.

**Architecture:** Keep complete raw Data API taker executions in Streamlit session memory, filter the selected Yes token's BUY side for backtesting, and aggregate only at the chart boundary. Carry Gamma's official tick size into backtest data so requested targets are rounded upward to legal SELL limits.

**Tech Stack:** Python 3.11+, httpx, Decimal, Plotly, Streamlit, pytest, Ruff

---

### Task 1: Carry official tick size and fetch both trade sides

**Files:**
- Modify: `src/polymarket_dashboard/models.py`
- Modify: `src/polymarket_dashboard/api.py`
- Test: `tests/test_models.py`
- Test: `tests/test_api.py`

- [ ] **Step 1: Write failing model and API tests**

Add assertions that `MarketInfo.from_api()` parses `orderPriceMinTickSize`, `to_series()` carries it, and `DataApiClient.get_market_trades()` omits the `side` query parameter while retaining `market`, `start`, `end`, `limit`, `offset`, and `takerOnly=true`.

```python
payload["orderPriceMinTickSize"] = 0.001
market = MarketInfo.from_api(payload)
assert market.min_tick_size == 0.001
assert market.to_series(0, event_id="1", event_title="Exact").min_tick_size == 0.001
assert "side" not in captured
```

- [ ] **Step 2: Run tests and confirm the expected failures**

Run: `python -m pytest tests/test_models.py tests/test_api.py -q`

Expected: failures for missing `min_tick_size` and the still-present `side=SELL` filter.

- [ ] **Step 3: Implement the model and request changes**

Add `min_tick_size: float | None` to `MarketInfo` and `MarketSeries`, parse only a positive finite numeric value from Gamma, and propagate it through `to_series()`. Change the market request to:

```python
return self._get_trades(
    {"market": condition_id},
    start_ts=start_ts,
    end_ts=end_ts,
)
```

Do not change the existing recursive pagination/time-slicing algorithm.

- [ ] **Step 4: Run focused tests**

Run: `python -m pytest tests/test_models.py tests/test_api.py -q`

Expected: all focused tests pass, including the 10,000/20,000/20,001-row completeness cases.

- [ ] **Step 5: Commit**

```powershell
git add src/polymarket_dashboard/models.py src/polymarket_dashboard/api.py tests/test_models.py tests/test_api.py
git commit -m "fix: fetch complete maker fill executions"
```

### Task 2: Normalize BUY takers and expose audit counts

**Files:**
- Modify: `src/polymarket_dashboard/trades.py`
- Test: `tests/test_trades.py`

- [ ] **Step 1: Write failing normalization tests**

Use a fake market response containing selected-token BUY and SELL rows, another-token rows, neutral prices, and multiple timestamps. Assert only accepted selected-token BUY rows become `TradePoint`s and all categories are counted.

```python
quality = result.quality["token-1-0"]
assert quality.raw_market_rows == 7
assert quality.selected_token_rows == 5
assert quality.accepted_buy_rows == 2
assert quality.ignored_sell_rows == 1
assert quality.ignored_other_token_rows == 2
assert quality.rejected_neutral_rows == 2
assert [point.side for point in result.trades["token-1-0"]] == ["BUY", "BUY"]
```

- [ ] **Step 2: Run the failing tests**

Run: `python -m pytest tests/test_trades.py -q`

Expected: failure because the current normalizer retains SELL only and exposes no quality metadata.

- [ ] **Step 3: Implement quality metadata and BUY normalization**

Introduce an immutable `TradeQuality` dataclass with the six counters above and add `quality: dict[str, TradeQuality]` to `TradeFetchResult` with a default empty mapping. For each requested market, count the unmodified API rows, retain only the selected token, accept only `side == "BUY"`, reject exact neutral prices, and preserve official timestamp, price, size, and transaction hash. Keep per-token API failures isolated.

- [ ] **Step 4: Run focused tests**

Run: `python -m pytest tests/test_trades.py -q`

Expected: all trade normalization and partial-failure tests pass.

- [ ] **Step 5: Commit**

```powershell
git add src/polymarket_dashboard/trades.py tests/test_trades.py
git commit -m "fix: normalize maker sell fill executions"
```

### Task 3: Carry tick and trade quality into session datasets

**Files:**
- Modify: `src/polymarket_dashboard/backtest.py`
- Modify: `src/polymarket_dashboard/strategy_sync.py`
- Test: `tests/test_strategy_sync.py`

- [ ] **Step 1: Write failing dataset tests**

Add Gamma tick size to exact-score fixtures and make the recording trade loader return BUY points plus `TradeQuality`. Assert each `MarketBacktestData` retains `min_tick_size` and per-leg quality counters, while `SyncReport` aggregates raw market rows, selected-token rows, accepted BUY rows, and rejected neutral executions.

- [ ] **Step 2: Run the failing tests**

Run: `python -m pytest tests/test_strategy_sync.py -q`

Expected: failures for missing tick and quality fields.

- [ ] **Step 3: Extend session-only backtest data**

Add nullable `min_tick_size` and zero-default trade-quality counters to `MarketBacktestData`. Add aggregate counters to `SyncReport`. Populate all values from Gamma and `TradeFetchResult.quality`; keep `downloaded_trade_points` equal to accepted selected-token BUY executions. Missing/invalid tick on an ended, buyable market must make its history/backtest input explicitly incomplete rather than silently defaulting.

- [ ] **Step 4: Run focused tests**

Run: `python -m pytest tests/test_strategy_sync.py -q`

Expected: all dataset, retry, failure-isolation, and Yes-token-ordering tests pass.

- [ ] **Step 5: Commit**

```powershell
git add src/polymarket_dashboard/backtest.py src/polymarket_dashboard/strategy_sync.py tests/test_strategy_sync.py
git commit -m "feat: expose execution coverage in strategy data"
```

### Task 4: Backtest legal resting SELL limits

**Files:**
- Modify: `src/polymarket_dashboard/backtest.py`
- Test: `tests/test_backtest.py`

- [ ] **Step 1: Write failing limit-order tests**

Cover SELL-above-target ignored, BUY-below-target ignored, BUY-at/above-target accepted, pre-entry/post-final BUY ignored, 100% waiting for execution, and tick rounding:

```python
market = make_market(
    "1-0",
    1.0,
    (price(-60, 0.095),),
    trades=(trade(3, 0.1049, side="BUY"), trade(4, 0.105, side="BUY")),
    min_tick_size=0.001,
)
result = run_backtest([match(market)], config(take_profit_percentages=targets(**{"1-0": 110})))
leg = result.matches[0].legs[0]
assert leg.requested_target_price == pytest.approx(0.1045)
assert leg.target_price == pytest.approx(0.105)
assert leg.exit_time == KICKOFF + timedelta(minutes=4)
```

- [ ] **Step 2: Run the failing tests**

Run: `python -m pytest tests/test_backtest.py -q`

Expected: failures because SELL currently triggers, 100% exits immediately, and targets are not tick-rounded.

- [ ] **Step 3: Implement Decimal ceiling and BUY-triggered exits**

Add a pure helper that validates a positive finite tick and computes:

```python
requested = Decimal(str(entry_price)) * Decimal(str(percent)) / Decimal("100")
limit_price = (requested / tick).to_integral_value(rounding=ROUND_CEILING) * tick
```

Store both `requested_target_price` and the legal `target_price` on `LegResult`. Remove the 100% immediate path. Scan sorted accepted BUY executions inclusively from entry through finish; the first execution at or above the legal limit triggers the whole leg. Record the official execution timestamp and proceeds at the legal limit. Require complete trade data for every buyable leg, including 100% targets.

- [ ] **Step 4: Run focused tests**

Run: `python -m pytest tests/test_backtest.py -q`

Expected: all backtest tests pass with maker SELL semantics.

- [ ] **Step 5: Commit**

```powershell
git add src/polymarket_dashboard/backtest.py tests/test_backtest.py
git commit -m "fix: backtest resting limit sell fills"
```

### Task 5: Render minute execution bands and audit labels

**Files:**
- Modify: `src/polymarket_dashboard/strategy_detail_chart.py`
- Modify: `src/polymarket_dashboard/strategy_page.py`
- Test: `tests/test_strategy_detail_chart.py`
- Test: `tests/test_strategy_page.py`

- [ ] **Step 1: Write failing chart and page tests**

Build BUY trades with two prices in one minute, a missing minute, a single-price minute, and one qualifying execution. Assert the minute summary contains exact low/high/count/size, the band is split into separate contiguous runs, the CLOB trace remains separate, and the first-hit marker uses the execution's second-level timestamp. Assert UI captions expose raw/selected/accepted/rejected counts and no longer mention real SELL takers or immediate 100% exits.

- [ ] **Step 2: Run the failing tests**

Run: `python -m pytest tests/test_strategy_detail_chart.py tests/test_strategy_page.py -q`

Expected: failures because the chart currently plots raw SELL dots and has no minute range aggregation.

- [ ] **Step 3: Implement view-only minute aggregation**

Add an immutable minute-range view model and a pure aggregation helper. Bucket accepted BUY points by UTC minute, preserve raw `TradePoint`s on the market, compute minimum, maximum, count, and total size, and partition summaries into consecutive-minute runs. Render each run as paired low/high Plotly traces with `fill="tonexty"`, `connectgaps=False`, a single shared legend entry, and hover data for all four statistics. Use muted gray for the CLOB reference trace and a red marker for the exact first qualifying BUY execution.

- [ ] **Step 4: Update status and audit wording**

Replace `真实 SELL`/`immediate` labels with maker-limit wording. Update sync and per-market captions to report raw market executions, selected-token rows, accepted BUY rows, execution minutes, and rejected neutral executions. Keep API failures prominent.

- [ ] **Step 5: Run focused tests**

Run: `python -m pytest tests/test_strategy_detail_chart.py tests/test_strategy_page.py -q`

Expected: all focused tests pass and missing execution minutes never connect.

- [ ] **Step 6: Commit**

```powershell
git add src/polymarket_dashboard/strategy_detail_chart.py src/polymarket_dashboard/strategy_page.py tests/test_strategy_detail_chart.py tests/test_strategy_page.py
git commit -m "feat: chart minute maker fill ranges"
```

### Task 6: Document and verify the complete behavior

**Files:**
- Modify: `README.md`
- Modify: `AGENTS.md`
- Test: full suite and live official-API audit

- [ ] **Step 1: Update the data contract and user documentation**

Document that take-profit is a resting maker SELL, verified only by selected-token BUY taker executions; targets round upward to the official tick; 100% also needs an execution; minute execution ranges are view-only and break on missing minutes; CLOB history remains reference-only.

- [ ] **Step 2: Run full local verification**

Run:

```powershell
python -m pytest -q
python -m ruff check .
git diff --check
```

Expected: all tests pass, Ruff reports no violations, and diff check is clean.

- [ ] **Step 3: Run the official Mexico–South Africa audit**

Resolve game `90086908`, exact-score `1-1 Yes`, request CLOB history with `fidelity=1`, request complete Data API taker executions for the exact-score condition, and assert:

```text
entry reference = 0.095
requested target = 0.1045
tick = 0.001
legal SELL limit = 0.105
selected-token BUY rows = 98
first qualifying BUY = 2026-06-11T19:03:04Z at approximately 0.11
```

Do not persist the audit response.

- [ ] **Step 4: Verify the Streamlit detail chart**

Open the same leg in the local app and confirm the blue minute range band, missing-minute breaks, gray CLOB reference line, red first-fill marker, legal `$0.105` target, and complete audit counts.

- [ ] **Step 5: Commit**

```powershell
git add README.md AGENTS.md src tests docs/superpowers/plans/2026-07-20-limit-sell-execution-ranges.md
git commit -m "docs: explain maker limit sell backtests"
```
