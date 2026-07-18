# Market-Close Price History Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Preserve and chart every one-minute Polymarket CLOB price returned from one hour before kickoff through each exact-score market's real `closedTime`, including the post-final settlement phase.

**Architecture:** Carry Gamma `closedTime` from `MarketInfo` into strategy series, SQLite, and backtest-ready models. Track a separate per-token history scan watermark so successful coverage is independent of the timestamp of the last returned point. Fetch each match through the latest selected market close, trim each token to its own close, and let detail charts extend the raw CLOB line beyond the match final whistle without changing backtest trade semantics.

**Tech Stack:** Python 3.11+, dataclasses, SQLite, httpx, Streamlit, Plotly, pytest, Ruff

---

## File map

- `src/polymarket_dashboard/models.py`: carry per-market `closed_time` on `MarketSeries`.
- `src/polymarket_dashboard/backtest.py`: expose cached market close time to detail charts.
- `src/polymarket_dashboard/cache.py`: SQLite v5 migration, close-time persistence, history scan watermark, and freeze guards.
- `src/polymarket_dashboard/history.py`: validate and normalize raw CLOB points and trim each token to its own close.
- `src/polymarket_dashboard/strategy_sync.py`: choose the correct per-token history target and keep trade/backtest windows unchanged.
- `src/polymarket_dashboard/strategy_detail_chart.py`: display post-final prices and lifecycle markers.
- `tests/test_cache.py`: v5 migration, watermark, persistence, and old-cache repair.
- `tests/test_history.py`: raw response validation, ordering, deduplication, and close-time trimming.
- `tests/test_strategy_sync.py`: request-to-close behavior and missing-close failure behavior.
- `tests/test_strategy_detail_chart.py`: post-final point and marker regression tests.
- `tests/test_models.py`, `tests/test_backtest.py`, `tests/test_strategy_page.py`: fixture updates for the new optional close-time field.
- `README.md`: document the strategy detail price window and raw-data contract.

### Task 1: Persist market close time and a trustworthy history scan watermark

**Files:**
- Modify: `tests/test_cache.py`
- Modify: `src/polymarket_dashboard/cache.py`
- Modify: `src/polymarket_dashboard/backtest.py`

- [ ] **Step 1: Extend cache tests with close time, watermark, and v5 expectations**

Add a shared close timestamp and pass it through every cached market fixture:

```python
CLOSED_TIME = KICKOFF + timedelta(hours=3)


def cached_market(score: str, settlement: float) -> CachedMarket:
    return CachedMarket(
        market_id=f"market-{score}",
        match_id="636329",
        score=score,
        token_id=f"token-{score}",
        settlement_value=settlement,
        closed=True,
        closed_time=CLOSED_TIME,
    )
```

In `test_cache_persists_normalized_backtest_data_and_deduplicates_prices`, replace the direct completion call with:

```python
repository.mark_history_scanned("token-1-0", CLOSED_TIME, complete=True)

assert one_zero.closed_time == CLOSED_TIME
assert reopened.history_scanned_through("token-1-0") == CLOSED_TIME
assert reopened.is_history_complete("token-1-0")
assert connection.execute("PRAGMA user_version").fetchone()[0] == 5
```

Update freeze tests to call `mark_history_scanned(token_id, CLOSED_TIME, complete=True)` so a boolean flag alone can no longer freeze a match.

Add a v4 migration regression that creates a version-4 database containing `history_complete=1`, a frozen match, and an existing price point, then opens `CacheRepository` and asserts:

```python
assert connection.execute("PRAGMA user_version").fetchone()[0] == 5
assert connection.execute(
    "SELECT history_complete, history_scanned_through, closed_time FROM markets"
).fetchone() == (0, None, None)
assert connection.execute("SELECT frozen FROM matches").fetchone()[0] == 0
assert connection.execute("SELECT COUNT(*) FROM price_points").fetchone()[0] == 1
```

- [ ] **Step 2: Run the focused cache tests and verify RED**

Run:

```powershell
python -m pytest tests/test_cache.py -q
```

Expected: FAIL because `CachedMarket` lacks `closed_time`, schema version is still 4, and history watermark methods do not exist.

- [ ] **Step 3: Add the v5 schema and domain fields**

In `src/polymarket_dashboard/backtest.py`, add the optional field after `prices` so existing keyword construction remains compatible:

```python
@dataclass(frozen=True, slots=True)
class MarketBacktestData:
    market_id: str
    score: str
    token_id: str
    settlement_value: float | None
    prices: tuple[PricePoint, ...]
    closed_time: datetime | None = None
    history_complete: bool = True
    trades: tuple[TradePoint, ...] = ()
    trades_complete: bool = True
```

In `src/polymarket_dashboard/cache.py`:

```python
@dataclass(frozen=True, slots=True)
class CachedMarket:
    market_id: str
    match_id: str
    score: str
    token_id: str
    settlement_value: float | None
    closed: bool
    closed_time: datetime | None
```

Advance initialization to version 5 and add:

```python
@staticmethod
def _migrate_v4_to_v5(connection: sqlite3.Connection) -> None:
    connection.execute("ALTER TABLE markets ADD COLUMN closed_time TEXT")
    connection.execute(
        "ALTER TABLE markets ADD COLUMN history_scanned_through INTEGER"
    )
    connection.execute("UPDATE markets SET history_complete = 0")
    connection.execute("UPDATE matches SET frozen = 0")
    connection.execute("PRAGMA user_version = 5")
```

Call this migration after every path that reaches version 4, reject versions above 5, and ensure new databases run v2 → v3 → v4 → v5.

Update `upsert_markets` to insert and update `closed_time` using `_iso(item.closed_time)`. Update `load_backtest_matches` to populate `MarketBacktestData.closed_time` using `_datetime(market_row["closed_time"])`.

- [ ] **Step 4: Add monotonic history watermark methods and freeze defense**

Add methods parallel to the existing trade watermark:

```python
def mark_history_scanned(
    self,
    token_id: str,
    through: datetime,
    *,
    complete: bool = False,
) -> None:
    timestamp = int(through.timestamp())
    with self._connection() as connection:
        connection.execute(
            """
            UPDATE markets SET
                history_scanned_through = CASE
                    WHEN history_scanned_through IS NULL
                         OR history_scanned_through < ? THEN ?
                    ELSE history_scanned_through
                END,
                history_complete = CASE
                    WHEN ? THEN 1 ELSE history_complete
                END
            WHERE token_id = ?
            """,
            (timestamp, timestamp, int(complete), token_id),
        )

def history_scanned_through(self, token_id: str) -> datetime | None:
    with self._connection() as connection:
        row = connection.execute(
            "SELECT history_scanned_through FROM markets WHERE token_id = ?",
            (token_id,),
        ).fetchone()
    if row is None or row["history_scanned_through"] is None:
        return None
    return datetime.fromtimestamp(row["history_scanned_through"], tz=UTC)
```

Strengthen `freeze_match_if_complete` so each counted market must also have a non-null `closed_time` and a scan watermark at or beyond it:

```sql
mk.closed_time IS NOT NULL
AND mk.history_scanned_through >= CAST(strftime('%s', mk.closed_time) AS INTEGER)
```

Keep `mark_history_complete` only if existing callers still require it during the transition, but production synchronization and updated tests must use `mark_history_scanned`; the freeze query prevents the legacy helper from bypassing the watermark.

- [ ] **Step 5: Run cache tests and verify GREEN**

Run:

```powershell
python -m pytest tests/test_cache.py -q
```

Expected: all cache tests PASS, including v1 → v5 and v4 → v5 migration paths.

- [ ] **Step 6: Commit the cache contract**

```powershell
git add src/polymarket_dashboard/cache.py src/polymarket_dashboard/backtest.py tests/test_cache.py
git commit -m "fix: track complete market price windows"
```

### Task 2: Validate raw CLOB points and trim each token to its real close

**Files:**
- Modify: `tests/test_models.py`
- Modify: `tests/test_history.py`
- Modify: `src/polymarket_dashboard/models.py`
- Modify: `src/polymarket_dashboard/history.py`

- [ ] **Step 1: Write failing tests for per-token close trimming and response validation**

Extend the test helper to accept a close time:

```python
def series(token_id: str, *, closed_time: datetime | None = None) -> MarketSeries:
    return MarketSeries(
        market_id=f"market-{token_id}",
        event_id="654635",
        event_title="Brazil vs. Norway - Exact Score",
        market_type="soccer_exact_score",
        label=token_id,
        outcome_index=0,
        outcome_label="Yes",
        token_id=token_id,
        closed_time=closed_time,
    )
```

Add a test proving response order is normalized, duplicate timestamps retain the last API value, and points between a token's close and the batch end are omitted without interpolation:

```python
def test_fetch_price_histories_preserves_raw_points_through_each_token_close():
    close = datetime.fromtimestamp(1782900120, tz=UTC)

    class Client(FakeClobClient):
        def get_batch_price_history(self, token_ids, *, start_ts, end_ts, fidelity):
            return {
                "token-1": [
                    {"t": 1782900060, "p": 0.50},
                    {"t": 1782900000, "p": 0.42},
                    {"t": 1782900060, "p": 0.55},
                    {"t": 1782900180, "p": 0.9995},
                ]
            }

    result = fetch_price_histories(
        [series("token-1", closed_time=close)],
        start_ts=1782900000,
        end_ts=1782900300,
        fidelity=1,
        client=Client(),
    )

    assert [(int(p.timestamp_utc.timestamp()), p.probability) for p in result.histories["token-1"]] == [
        (1782900000, 0.42),
        (1782900060, 0.55),
    ]
```

Add one test with a valid token and a token containing `NaN`, a price above 1, a missing `t`, or a timestamp outside the global request. Assert only the invalid token appears in `failures` and no invalid point is returned. Add another test where the API returns an unknown token key and assert every requested token in that batch fails with a protocol-error message and `failed_batches == 1`.

Keep the existing empty-history test: an omitted requested key remains a successful empty official history and no point is synthesized.

- [ ] **Step 2: Run history/model tests and verify RED**

Run:

```powershell
python -m pytest tests/test_models.py tests/test_history.py -q
```

Expected: FAIL because `MarketSeries.closed_time` and strict point validation do not exist.

- [ ] **Step 3: Carry `closed_time` on every market series**

In `src/polymarket_dashboard/models.py`:

```python
@dataclass(frozen=True, slots=True)
class MarketSeries:
    market_id: str
    event_id: str
    event_title: str
    market_type: str
    label: str
    outcome_index: int
    outcome_label: str
    token_id: str
    condition_id: str = ""
    closed_time: datetime | None = None
```

Update `MarketInfo.to_series` to pass `closed_time=self.closed_time`. Extend `tests/test_models.py` to assert a Gamma `closedTime` becomes a UTC `MarketSeries.closed_time`.

- [ ] **Step 4: Normalize each requested token independently**

In `src/polymarket_dashboard/history.py`, import `math`, build a token-to-series map, reject unknown response keys at batch scope, and normalize each requested token with logic equivalent to:

```python
token_end = min(
    end_ts,
    int(item.closed_time.timestamp()) if item.closed_time is not None else end_ts,
)
unique: dict[int, float] = {}
for raw_point in raw_histories.get(token_id, []):
    if "t" not in raw_point or "p" not in raw_point:
        raise ValueError("价格点缺少 t 或 p")
    timestamp = int(raw_point["t"])
    probability = float(raw_point["p"])
    if not start_ts <= timestamp <= end_ts:
        raise ValueError("价格时间戳超出请求窗口")
    if not math.isfinite(probability) or not 0 <= probability <= 1:
        raise ValueError("价格必须是 [0, 1] 内的有限数")
    if timestamp <= token_end:
        unique[timestamp] = probability

histories[token_id] = tuple(
    PricePoint(datetime.fromtimestamp(timestamp, tz=UTC), probability)
    for timestamp, probability in sorted(unique.items())
)
```

Catch normalization errors per token and store their explicit messages in `failures`. If the response contains an unknown key, reject the batch before writing any of its histories, increment `failed_batches`, and set the same protocol error on every requested token in that batch.

- [ ] **Step 5: Run history/model tests and verify GREEN**

Run:

```powershell
python -m pytest tests/test_models.py tests/test_history.py -q
```

Expected: all tests PASS with raw values unchanged, sorted, deduplicated, and bounded by each token's close.

- [ ] **Step 6: Commit response integrity checks**

```powershell
git add src/polymarket_dashboard/models.py src/polymarket_dashboard/history.py tests/test_models.py tests/test_history.py
git commit -m "fix: validate minute price histories"
```

### Task 3: Synchronize prices to market close without changing the backtest trade window

**Files:**
- Modify: `tests/test_strategy_sync.py`
- Modify: `src/polymarket_dashboard/strategy_sync.py`

- [ ] **Step 1: Give ended-market fixtures real close times**

In `event_payloads`, add per-market Gamma close times only when the exact market is closed:

```python
"closedTime": (
    (KICKOFF + timedelta(hours=3, minutes=index)).isoformat()
    if closed
    else None
),
```

Build `exact_markets` with `enumerate(EXACT_SCORE_KEYS)` so different score markets exercise the common batch end and per-token close behavior.

Update existing assertions that expected history to end at `finishedTimestamp`; trade calls must continue to end at `finishedTimestamp`, while price calls end at the largest selected `closedTime`.

- [ ] **Step 2: Write the closing-window and missing-close regression tests**

Add:

```python
def test_ended_price_history_runs_to_each_market_close(tmp_path):
    repository, _gamma, history, trades, service = make_service(tmp_path)
    selected = BacktestConfig(competition_ids=("10188",), date_mode="season")

    service.sync(selected, now=NOW)

    one_zero_close = KICKOFF + timedelta(
        hours=3, minutes=EXACT_SCORE_KEYS.index("1-0")
    )
    zero_one_close = KICKOFF + timedelta(
        hours=3, minutes=EXACT_SCORE_KEYS.index("0-1")
    )
    latest_selected_close = max(one_zero_close, zero_one_close)
    assert history.calls[0][2] == int(latest_selected_close.timestamp())
    assert trades.calls[0][2] == int((KICKOFF + timedelta(hours=2)).timestamp())
    assert repository.history_scanned_through("token-1-0") == one_zero_close
    assert repository.history_scanned_through("token-0-1") == zero_one_close
    loaded = repository.load_backtest_matches(("10188",))[0]
    assert {market.score: market.closed_time for market in loaded.markets} == {
        "1-0": one_zero_close,
        "0-1": zero_one_close,
    }
```

Add a second test that removes `closedTime` from a closed selected market. Assert that token is not sent to the history loader, remains incomplete, increments `failed_tokens`, and does not prevent another selected market with a valid close time from completing.

Add a live-market test where `closed=False` and `closedTime=None`: price history must scan through `now`, advance `history_scanned_through`, remain incomplete, and use the watermark minus one minute on the next run even if the API returned no point at the watermark.

- [ ] **Step 3: Run focused strategy sync tests and verify RED**

Run:

```powershell
python -m pytest tests/test_strategy_sync.py -q
```

Expected: FAIL because the service still ends price history at `finished_time`, does not persist close time, and has no history scan watermark.

- [ ] **Step 4: Add a pure history-target policy**

Add a helper near `_effective_finished_time`:

```python
def _history_target(
    market: MarketInfo,
    *,
    ended: bool,
    now: datetime,
) -> tuple[datetime, bool] | None:
    if ended and market.closed:
        if market.closed_time is None:
            return None
        return market.closed_time, True
    return now, False
```

`None` means a closed market is missing authoritative `closedTime`; do not invent a fallback.

- [ ] **Step 5: Persist close times and build series with per-token boundaries**

When constructing `CachedMarket` and `MarketSeries`, pass `market.closed_time`:

```python
CachedMarket(
    market_id=market.id,
    match_id=root.id,
    score=score,
    token_id=market.token_ids[0],
    settlement_value=_settlement_value(market),
    closed=market.closed,
    closed_time=market.closed_time,
)

MarketSeries(
    market_id=market.id,
    event_id=exact.id,
    event_title=exact.title,
    market_type="soccer_exact_score",
    label=score,
    outcome_index=0,
    outcome_label="Yes",
    token_id=market.token_ids[0],
    condition_id=market.condition_id,
    closed_time=market.closed_time,
)
```

- [ ] **Step 6: Separate price targets from the trade/backtest end**

Create `history_targets` for needed tokens using `_history_target`. Count a missing authoritative close as one failed token and leave it incomplete. For valid tokens:

```python
target, complete = target_result
scanned = self.repository.history_scanned_through(item.token_id)
last_point = self.repository.last_price_timestamp(item.token_id)
anchor = scanned or last_point
history_start = (
    max(window_start, anchor - timedelta(minutes=1))
    if anchor is not None
    else window_start
)
```

If a token's existing watermark is already at or beyond its target, do not construct a request with `start_ts > end_ts`; mark it complete when eligible and exclude it from the loader call. Otherwise call `history_loader` once with the minimum start and maximum target. After a requested token succeeds, insert its returned points and call:

```python
self.repository.mark_history_scanned(
    item.token_id,
    target,
    complete=complete,
)
```

Keep trade synchronization on:

```python
trade_end = finished_time if ended else now
```

This prevents post-final price coverage from changing which SELL trades qualify in the existing backtest.

- [ ] **Step 7: Run strategy sync tests and verify GREEN**

Run:

```powershell
python -m pytest tests/test_strategy_sync.py tests/test_cache.py tests/test_history.py -q
```

Expected: all selected tests PASS; prices scan to each market close, trades stop at the match final, and missing closes remain explicitly incomplete.

- [ ] **Step 8: Commit synchronization behavior**

```powershell
git add src/polymarket_dashboard/strategy_sync.py tests/test_strategy_sync.py
git commit -m "fix: sync prices through market close"
```

### Task 4: Extend detail charts through settlement while preserving backtest semantics

**Files:**
- Modify: `tests/test_strategy_detail_chart.py`
- Modify: `tests/test_backtest.py`
- Modify: `tests/test_strategy_page.py`
- Modify: `src/polymarket_dashboard/strategy_detail_chart.py`

- [ ] **Step 1: Write a failing post-final chart test**

Add a market close and raw points after the final whistle:

```python
CLOSED_TIME = FINISHED + timedelta(hours=1)


def test_score_chart_keeps_post_final_prices_through_market_close():
    market = MarketBacktestData(
        market_id="market-1-1",
        score="1-1",
        token_id="token-1-1",
        settlement_value=1.0,
        prices=(
            PricePoint(ENTRY, 0.10),
            PricePoint(FINISHED, 0.50),
            PricePoint(FINISHED + timedelta(minutes=2), 0.995),
            PricePoint(CLOSED_TIME, 0.9995),
            PricePoint(CLOSED_TIME + timedelta(minutes=1), 1.0),
        ),
        closed_time=CLOSED_TIME,
    )
    leg = LegResult(
        score="1-1",
        stake=10.0,
        entry_time=ENTRY,
        entry_price=0.10,
        shares=100.0,
        target_price=0.30,
        exit_type="settlement",
        exit_time=FINISHED,
        exit_price=1.0,
        proceeds=100.0,
        pnl=90.0,
    )

    view = build_score_chart(
        market,
        leg,
        kickoff=KICKOFF,
        finished=FINISHED,
        compact=False,
    )

    price_trace = next(trace for trace in view.figure.data if trace.name == "1-1 价格")
    assert tuple(price_trace.y) == (0.10, 0.50, 0.995, 0.9995)
    assert view.figure.layout.xaxis.range[1] == CLOSED_TIME.astimezone(SHANGHAI)
    annotations = {item.text for item in view.figure.layout.annotations}
    assert {"开赛", "终场", "盘口关闭"} <= annotations
```

Also assert that SELL/status logic still ignores a post-final SELL by putting one above the target after `FINISHED` and expecting the existing non-hit status.

Update constructors in `tests/test_backtest.py` and `tests/test_strategy_page.py` to pass `closed_time` only where their assertions inspect chart lifecycle; the optional default keeps unrelated tests concise.

- [ ] **Step 2: Run detail chart tests and verify RED**

Run:

```powershell
python -m pytest tests/test_strategy_detail_chart.py tests/test_strategy_page.py tests/test_backtest.py -q
```

Expected: FAIL because price filtering and the x-axis still stop at `finished` and lifecycle annotations are missing.

- [ ] **Step 3: Separate chart end from backtest final**

In `build_score_chart`:

```python
chart_end = market.closed_time or finished
prices = tuple(
    point
    for point in market.prices
    if leg.entry_time <= point.timestamp_utc <= chart_end
)
```

Continue filtering `sells`, `_status`, and `qualifying_sell` through `finished` exactly as before. Change only the x-axis range end to `chart_end`.

Keep the kickoff line and add:

```python
if leg.entry_time <= finished <= chart_end:
    figure.add_vline(
        x=finished.astimezone(SHANGHAI).timestamp() * 1000,
        line_color="#b45309",
        line_dash="dot",
        line_width=1,
        annotation_text="终场",
        annotation_position="top",
    )
if market.closed_time is not None and leg.entry_time <= market.closed_time:
    figure.add_vline(
        x=market.closed_time.astimezone(SHANGHAI).timestamp() * 1000,
        line_color="#7c3aed",
        line_dash="dash",
        line_width=1,
        annotation_text="盘口关闭",
        annotation_position="top right",
    )
```

- [ ] **Step 4: Run chart/backtest/page tests and verify GREEN**

Run:

```powershell
python -m pytest tests/test_strategy_detail_chart.py tests/test_strategy_page.py tests/test_backtest.py -q
```

Expected: all tests PASS; post-final raw prices are visible while backtest outcomes remain unchanged.

- [ ] **Step 5: Commit chart behavior**

```powershell
git add src/polymarket_dashboard/strategy_detail_chart.py tests/test_strategy_detail_chart.py tests/test_strategy_page.py tests/test_backtest.py
git commit -m "fix: chart prices through settlement"
```

### Task 5: Document, audit the real regression sample, and run full verification

**Files:**
- Modify: `README.md`
- Verify: `data/polymarket_cache.sqlite3` through a temporary copy only

Before making any completion claim or final commit in this task, invoke the `verification-before-completion` skill and follow its fresh-evidence gate.

- [ ] **Step 1: Update the README data contract**

Add a strategy-detail bullet that states:

```markdown
- 策略比分明细使用 CLOB `fidelity=1` 原始价格点：从开赛前一小时持续到各比分盘口自己的 `closedTime`，保留终场后的结算过程；不插值、不替换成交价，也不删除接口返回的 `$0.50`。
```

Do not change the separate single-match dashboard's documented final-whistle window.

- [ ] **Step 2: Run focused and full automated verification**

Run:

```powershell
python -m pytest tests/test_history.py tests/test_cache.py tests/test_strategy_sync.py tests/test_strategy_detail_chart.py -q
python -m pytest -q
python -m ruff check .
```

Expected: every command exits 0; pytest reports zero failures and Ruff reports no errors.

- [ ] **Step 3: Verify a migrated copy of the user's cache**

Create a temporary copy, never mutate the user's original during verification:

```powershell
$auditDir = New-Item -ItemType Directory -Path ([System.IO.Path]::Combine([System.IO.Path]::GetTempPath(), [System.Guid]::NewGuid().ToString()))
$auditDb = Join-Path $auditDir 'polymarket_cache.sqlite3'
Copy-Item -LiteralPath 'data\polymarket_cache.sqlite3' -Destination $auditDb
$env:POLYMARKET_AUDIT_DB = $auditDb
@'
import os
import sqlite3
from polymarket_dashboard.cache import CacheRepository

path = os.environ["POLYMARKET_AUDIT_DB"]
CacheRepository(path)
with sqlite3.connect(path) as connection:
    assert connection.execute("PRAGMA user_version").fetchone()[0] == 5
    assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert connection.execute(
        "SELECT COUNT(*) FROM markets WHERE history_complete != 0"
    ).fetchone()[0] == 0
print("cache migration audit: PASS")
'@ | python -
```

Expected: `cache migration audit: PASS`. Validate the resolved path before removing only the temporary directory:

```powershell
$tempRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
$resolvedAudit = [System.IO.Path]::GetFullPath($auditDir.FullName)
if (-not $resolvedAudit.StartsWith($tempRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Refusing to remove non-temporary audit directory: $resolvedAudit"
}
Remove-Item -LiteralPath $resolvedAudit -Recurse -Force
```

- [ ] **Step 4: Differential-check the Bournemouth regression against live official APIs**

Use Gamma event `235148` to resolve the three Yes tokens and their individual `closedTime`, then call CLOB `/prices-history` with `fidelity=1` from `1772278200` through each close. Assert the last values are exactly the current stable closed-market values:

```python
expected = {
    "Exact Score: 1-1": 0.9995,
    "Exact Score: 1-0": 0.0005,
    "Exact Score: 0-1": 0.0005,
}
```

Also pass the same raw payload through `fetch_price_histories` and assert its final `(timestamp, probability)` pairs equal the API payload point-for-point. If the official API is unavailable, report the network verification as blocked rather than substituting cached values; automated fixture tests must still pass.

- [ ] **Step 5: Commit documentation and final verified state**

```powershell
git add README.md
git commit -m "docs: explain complete minute price windows"
```

- [ ] **Step 6: Inspect the final diff and debug-artifact cleanup**

Run:

```powershell
git status --short
git diff f9d5da1..HEAD --check
$debugMatches = rg -n "\[DEBUG-" src tests
if ($LASTEXITCODE -eq 0) {
    $debugMatches
    throw "Debug instrumentation remains"
}
if ($LASTEXITCODE -ne 1) {
    throw "rg failed with exit code $LASTEXITCODE"
}
```

Expected: no uncommitted files, no whitespace errors, and no debug instrumentation.
