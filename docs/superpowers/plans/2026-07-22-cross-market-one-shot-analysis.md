# Cross-Market One-Shot Analysis Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace automatic Polymarket × SX Bet monitoring with a user-triggered, atomic 24-hour full-market analysis that exposes both directions, profitable and non-profitable tables, exclusion counts, details, and one BOM-prefixed CSV.

**Architecture:** `CrossMarketMonitor` will own one immutable in-memory analysis snapshot tied to a capital amount and analysis ID. A synchronous analysis path will build discovery, books, classifications, exclusions, and detail indexes locally before one atomic publish; FastAPI will wrap it with a deduplicated asynchronous starter, and Streamlit will call it only after the user presses “开始分析”. Compatibility fields and the refresh endpoint will project the same snapshot instead of recomputing it.

**Tech Stack:** Python 3.11+, dataclasses, threading, FastAPI, httpx, Streamlit, pandas, pytest, Streamlit AppTest, Ruff.

---

## File map

- Modify `src/polymarket_dashboard/cross_market/clients.py`: preserve complete SX market and order pagination behavior.
- Modify `src/polymarket_dashboard/cross_market/source.py`: remove snapshot-age/skew rejection and return structured per-market fetch exclusions.
- Modify `src/polymarket_dashboard/cross_market/monitor.py`: immutable analysis state, async coordination, both-direction classification, exclusion summaries, compatible projections, and snapshot-bound detail.
- Modify `src/polymarket_dashboard/cross_market/server.py`: analysis trigger, refresh alias, no automatic background worker, and atomic list serialization.
- Modify `src/polymarket_dashboard/cross_market/page.py`: explicit analysis button, running-only polling, two result tables, detail selection, invalidation, and merged CSV.
- Modify `.agents/skills/compare-polymarket-sxbet/scripts/scan_opportunities.py`: synchronous one-shot analysis and explicit watch loop.
- Modify `.agents/skills/compare-polymarket-sxbet/SKILL.md`: document the new one-shot classification contract.
- Modify `.agents/skills/compare-polymarket-sxbet/references/api-and-calculation.md`: remove freshness/skew actionability rules and describe both directions.
- Modify `README.md`: document button-only analysis, API fields, CSV, and CLI watch behavior.
- Modify `tests/test_cross_market_clients.py`: Polymarket/SX complete pagination and 24-hour boundary tests.
- Modify `tests/test_cross_market_monitor.py`: atomic analysis, both directions, classification, excluded reasons, timestamps, failures, and details.
- Modify `tests/test_cross_market_api.py`: asynchronous trigger, compatibility alias, atomic response, failure and no-background contracts.
- Modify `tests/test_cross_market_page.py`: button-only interaction, state clearing, running/failure/empty displays, tables, and CSV bytes.
- Modify `tests/test_cross_market_skill.py`: CLI and Skill contract validation.

### Task 1: Prove complete official pagination and timestamp-audit-only collection

**Files:**
- Modify: `tests/test_cross_market_clients.py`
- Modify: `tests/test_cross_market_monitor.py`
- Modify: `src/polymarket_dashboard/cross_market/source.py`

- [ ] **Step 1: Write failing Gamma and SX order pagination tests**

Extend the Gamma handler to return a second `next_cursor` page, and add an SX `/orders` test whose first page has 1000 rows and whose second page has one row:

```python
def test_gamma_and_sx_clients_read_every_official_page():
    gamma_calls: list[httpx.Request] = []

    def gamma_handler(request: httpx.Request) -> httpx.Response:
        gamma_calls.append(request)
        cursor = request.url.params.get("cursor")
        if cursor is None:
            return httpx.Response(
                200,
                json={"events": [{"id": "one"}], "next_cursor": "page-two"},
            )
        return httpx.Response(200, json={"events": [{"id": "two"}], "next_cursor": None})

    gamma = GammaClient(http_client=httpx.Client(transport=httpx.MockTransport(gamma_handler)))
    assert [item["id"] for item in gamma.list_events_by_tag(
        "soccer", start_time_min=NOW, start_time_max=NOW + timedelta(hours=24)
    )] == ["one", "two"]
    assert gamma_calls[1].url.params["cursor"] == "page-two"
```

Use a compact generated first order page rather than hand-writing 1000 records, and assert that requests use `page=0` and `page=1` with `perPage=1000`.

- [ ] **Step 2: Run the pagination tests and verify RED or existing coverage**

Run:

```powershell
python -m pytest -q tests/test_cross_market_clients.py -k "every_official_page or orders_follow_all_pages"
```

Expected: the new SX orders test fails if pagination does not expose both pages; the Gamma test confirms the existing keyset helper. If Gamma is already green, retain it as regression coverage and verify the SX test fails for the intended missing assertion or behavior.

- [ ] **Step 3: Write failing source tests for skew, future observations, and partial market errors**

Replace the old skew rejection with:

```python
def test_official_source_keeps_books_when_collection_times_differ_or_are_future():
    # Arrange valid books and market info; the source clock returns NOW + 20s and NOW + 40s.
    result = source.fetch(discovery, now=NOW)
    assert len(result.items) == 1
    assert result.items[0].polymarket_one.observed_at == NOW + timedelta(seconds=20)
    assert result.items[0].sx_one.observed_at == NOW + timedelta(seconds=40)
```

Add a two-market test where one `get_clob_market_info` call raises and assert the valid market remains in `items` while the failed market produces a structured rejection with reason `market_response_error`.

- [ ] **Step 4: Run source tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_cross_market_monitor.py -k "collection_times or partial_market"
```

Expected: FAIL because `OfficialCrossMarketSource.fetch` currently discards all items when skew exceeds ten seconds and `FetchSnapshot` has no structured rejections.

- [ ] **Step 5: Implement audit-only timestamps and structured fetch rejections**

Extend `FetchSnapshot` without weakening official mappings:

```python
@dataclass(frozen=True, slots=True)
class FetchSnapshot:
    items: tuple[BookSnapshot, ...]
    errors: tuple[str, ...] = ()
    rejections: tuple[MatchRejection, ...] = ()
```

Delete the absolute skew early return. Convert missing market info, invalid official token mapping, missing SX side, and per-market response failures into `MatchRejection(source_id, reason, details)` while preserving other valid `BookSnapshot` objects. Keep whole-request failures visible by allowing them to raise to the monitor.

- [ ] **Step 6: Run focused client/source tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_cross_market_clients.py tests/test_cross_market_monitor.py -k "pagination or page or collection_times or partial_market or official_source"
```

Expected: all selected tests pass.

- [ ] **Step 7: Commit Task 1**

```powershell
git add src/polymarket_dashboard/cross_market/source.py tests/test_cross_market_clients.py tests/test_cross_market_monitor.py
git commit -m "feat: collect complete cross-market snapshots"
```

### Task 2: Build one immutable analysis result with both directions

**Files:**
- Modify: `tests/test_cross_market_monitor.py`
- Modify: `src/polymarket_dashboard/cross_market/monitor.py`

- [ ] **Step 1: Write failing tests for both directions and profit classes**

Add a helper that accepts four book prices, then assert both fully fillable directions are retained:

```python
def test_analysis_keeps_both_directions_and_classifies_each_independently():
    monitor = CrossMarketMonitor(FakeSource([two_direction_snapshot()]))
    report = monitor.analyze(capital_usdc=D("100"), now=NOW)

    all_rows = [*report.profitable, *report.non_profitable]
    assert {row.direction_key for row in all_rows} == {
        "polymarket-one_sx-two",
        "sx-one_polymarket-two",
    }
    assert all(row.analysis_id == report.analysis_id for row in all_rows)
```

Add separate fixtures whose `worst_profit` is positive, exactly zero, and negative, and assert positive rows are in `profitable`, while zero and negative rows are in `non_profitable` ordered by worst profit descending.

- [ ] **Step 2: Write failing tests proving timestamps do not filter results**

```python
@pytest.mark.parametrize(
    "observed_at",
    [NOW - timedelta(minutes=30), NOW + timedelta(minutes=1)],
)
def test_analysis_treats_observed_time_as_audit_only(observed_at):
    monitor = CrossMarketMonitor(FakeSource([snapshot(
        kickoff=NOW + timedelta(hours=2), observed_at=observed_at
    )]))
    report = monitor.analyze(capital_usdc=D("100"), now=NOW)
    assert len(report.profitable) == 1
```

Use different observed times on the four books with more than ten seconds between them and assert the directions remain eligible.

- [ ] **Step 3: Write failing depth and void-policy tests**

Assert an unfillable direction increments `excluded_summary["insufficient_depth"]`, and a profitable void-policy mismatch remains in `profitable` with `settlement_compatible=False` and a non-empty warning.

- [ ] **Step 4: Run monitor classification tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_cross_market_monitor.py -k "both_directions or classifies or audit_only or insufficient_depth or void_policy"
```

Expected: FAIL because the monitor currently has separate live projections, freshness filtering, one comparison direction, and void mismatches cannot be profitable.

- [ ] **Step 5: Introduce public immutable analysis types**

Add stable types and make classification explicit:

```python
@dataclass(frozen=True, slots=True)
class AnalysisReport:
    analysis_id: str | None
    status: str
    capital_usdc: Decimal | None
    started_at: datetime | None
    completed_at: datetime | None
    profitable: tuple[Opportunity, ...]
    non_profitable: tuple[Opportunity, ...]
    excluded_summary: tuple[ExclusionCount, ...]
    errors: tuple[str, ...]
    capital_mismatch: bool = False


@dataclass(frozen=True, slots=True)
class ExclusionCount:
    reason: str
    count: int
```

Extend `Opportunity` with `analysis_id`, `direction_key`, `classification`, `analysis_completed_at`, and all four observed timestamps. Keep `_opportunity_id` stable from event, market, and direction.

- [ ] **Step 6: Implement synchronous local-build then atomic-publish analysis**

Add:

```python
def analyze(self, *, capital_usdc: Decimal, now: datetime | None = None) -> AnalysisReport:
    current = self._utc(now)
    capital = self._capital(capital_usdc)
    discovery = self.source.discover(now=current, end_time=current + self.window)
    fetched = self.source.fetch(discovery, now=current)
    # Build both directions and Counter exclusions in local variables.
    # Publish exactly one immutable internal snapshot under self._lock.
    return self.report(capital_usdc=capital)
```

Do not call `_is_fresh`. For each upcoming `BookSnapshot`, evaluate both `_directions`; detect an empty required book as `missing_orderbook_side`, and count an optimizer `None` as `insufficient_depth`. Classify only fully fillable allocations. Merge discovery and fetch rejections into a deterministic `Counter`-based summary.

- [ ] **Step 7: Preserve compatibility projections from the same snapshot**

Implement `opportunities(...)` as `list(report.profitable)` and `comparisons(...)` as `list(report.non_profitable)`. A capital mismatch returns empty tuples and `capital_mismatch=True`; it never recalculates or exposes the previous capital's rows.

- [ ] **Step 8: Run monitor tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_cross_market_monitor.py
```

Expected: all monitor tests pass after obsolete freshness/best-only expectations are replaced with the approved contract.

- [ ] **Step 9: Commit Task 2**

```powershell
git add src/polymarket_dashboard/cross_market/monitor.py tests/test_cross_market_monitor.py
git commit -m "feat: publish atomic cross-market analyses"
```

### Task 3: Coordinate asynchronous starts, clearing, and failures

**Files:**
- Modify: `tests/test_cross_market_monitor.py`
- Modify: `src/polymarket_dashboard/cross_market/monitor.py`

- [ ] **Step 1: Write failing concurrency and immediate-clear tests**

Use a blocking source with `started` and `release` events:

```python
def test_start_analysis_clears_old_rows_and_deduplicates_running_work():
    monitor = CrossMarketMonitor(success_then_blocking_source)
    monitor.analyze(capital_usdc=D("100"), now=NOW)

    first = monitor.start_analysis(capital_usdc=D("200"), now=NOW + timedelta(minutes=1))
    source.started.wait(timeout=1)
    second = monitor.start_analysis(capital_usdc=D("200"), now=NOW + timedelta(minutes=1))

    assert first.result == "started"
    assert second.result == "already_running"
    assert monitor.report().status == "running"
    assert monitor.report().profitable == ()
    assert monitor.report().non_profitable == ()
```

- [ ] **Step 2: Write failing failure and empty-success tests**

Assert an exception after a successful run produces `failed` with no old rows, while a valid analysis with zero matches produces `succeeded` with empty rows and current exclusions.

- [ ] **Step 3: Run coordination tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_cross_market_monitor.py -k "start_analysis or failed_analysis or empty_analysis"
```

Expected: FAIL because asynchronous analysis ownership and immediate clearing do not exist.

- [ ] **Step 4: Implement one non-blocking analysis gate**

Add immutable request metadata:

```python
@dataclass(frozen=True, slots=True)
class AnalysisStart:
    result: str
    analysis_id: str
    status: str
```

Use a dedicated `Lock` for analysis ownership and the existing `RLock` for state. `start_analysis` sets a new running snapshot and clears results before starting one daemon `Thread`. The worker calls a private `_perform_analysis`; on exception it publishes a failed snapshot with the new ID, current capital, errors, and no rows. Add `wait_for_analysis(timeout)` for deterministic tests and shutdown.

- [ ] **Step 5: Run the full monitor suite and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_cross_market_monitor.py
```

Expected: all tests pass.

- [ ] **Step 6: Commit Task 3**

```powershell
git add src/polymarket_dashboard/cross_market/monitor.py tests/test_cross_market_monitor.py
git commit -m "feat: coordinate one-shot analysis state"
```

### Task 4: Expose the atomic API without startup analysis

**Files:**
- Modify: `tests/test_cross_market_api.py`
- Modify: `src/polymarket_dashboard/cross_market/server.py`

- [ ] **Step 1: Write failing trigger and compatibility endpoint tests**

```python
def test_analysis_and_refresh_endpoints_share_one_async_start():
    app = create_app(blocking_monitor, clock=lambda: NOW)
    with TestClient(app) as client:
        first = client.post("/api/v1/analysis", params={"capital_usdc": "100"})
        second = client.post(
            "/api/v1/refresh",
            params={"capital_usdc": "100", "trigger": "manual"},
        )
    assert first.json()["result"] == "started"
    assert second.json()["result"] == "already_running"
```

Assert constructing `TestClient(create_app(monitor))` does not call `discover` or `fetch` before either POST.

- [ ] **Step 2: Write failing atomic list and capital mismatch tests**

Assert one response contains `profitable`, `non_profitable`, `excluded_summary`, compatible `opportunities` and `comparisons`, and one identical `analysis_id`/`completed_at`. Querying a different capital must return `capital_mismatch=true` and empty result lists.

- [ ] **Step 3: Write failing API failure, partial failure, and empty-result tests**

Verify `running`, `failed`, and empty `succeeded` statuses serialize without stale rows. A structured partial-market error remains `succeeded` and appears in `excluded_summary`.

- [ ] **Step 4: Run API tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_cross_market_api.py
```

Expected: FAIL because there is no trigger API or atomic report and the default lifespan starts `run_forever`.

- [ ] **Step 5: Implement endpoints and atomic serialization**

Set `create_app(..., start_background=False)` by default. Add both POST routes calling the same `monitor.start_analysis`. Serialize `monitor.report(capital_usdc=...)` directly for the list route and then add compatibility keys from the same tuples:

```python
payload = _serialize(report)
payload["opportunities"] = payload["profitable"]
payload["comparisons"] = payload["non_profitable"]
```

Keep `/health` read-only and update detail error mapping so state/capital conflicts use 409, invalid manual allocations use 422, and missing IDs use 404.

- [ ] **Step 6: Run API tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_cross_market_api.py
```

Expected: all API tests pass.

- [ ] **Step 7: Commit Task 4**

```powershell
git add src/polymarket_dashboard/cross_market/server.py tests/test_cross_market_api.py
git commit -m "feat: expose one-shot analysis API"
```

### Task 5: Create table and UTF-8 BOM CSV projections

**Files:**
- Modify: `tests/test_cross_market_page.py`
- Modify: `src/polymarket_dashboard/cross_market/page.py`

- [ ] **Step 1: Write failing unified row projection tests**

Build one profitable and one non-profitable fixture with full leg fields. Assert every output row contains the approved Chinese columns, stable ID, both links, settlement warning, and analysis completion time. Assert both inputs sort by `worst_profit` descending.

- [ ] **Step 2: Write failing CSV byte and filename tests**

```python
def test_analysis_csv_combines_categories_with_utf8_bom_and_stable_order():
    content = analysis_csv_bytes([profitable], [non_profitable])
    assert content.startswith(b"\xef\xbb\xbf")
    frame = pd.read_csv(io.BytesIO(content), encoding="utf-8-sig")
    assert frame["分类"].tolist() == ["盈利", "非盈利"]
    assert len(frame) == 2


def test_csv_filename_contains_analysis_time_and_capital():
    assert analysis_csv_filename(NOW, Decimal("100")) == (
        "polymarket_sxbet_20260722T100000Z_100.00USDC.csv"
    )
```

- [ ] **Step 3: Run projection tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_cross_market_page.py -k "rows or csv"
```

Expected: FAIL because current projections use abbreviated fields and no CSV helper exists.

- [ ] **Step 4: Implement pure row and CSV helpers**

Create one `analysis_rows(items, classification)` projection. Use `io.StringIO(newline="")`, `csv.DictWriter` or pandas with explicit columns, then return `"\ufeff" + text` encoded as UTF-8. Do not include exclusions or issue API calls in these helpers.

- [ ] **Step 5: Run projection tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_cross_market_page.py -k "rows or csv"
```

Expected: all selected tests pass.

- [ ] **Step 6: Commit Task 5**

```powershell
git add src/polymarket_dashboard/cross_market/page.py tests/test_cross_market_page.py
git commit -m "feat: format analysis tables and csv"
```

### Task 6: Replace automatic UI refresh with the explicit analysis workflow

**Files:**
- Modify: `tests/test_cross_market_page.py`
- Modify: `src/polymarket_dashboard/cross_market/page.py`

- [ ] **Step 1: Write failing no-entry-analysis and button tests**

Use an AppTest script with an API fake recording calls. Before clicking, assert there are no calls and no result tables. Click “开始分析” and assert `start_analysis(Decimal("100"))` is called once.

- [ ] **Step 2: Write failing clearing, running, failure, partial, and empty-state tests**

Provide fakes for each state and assert:

- starting a second analysis clears previously rendered rows immediately;
- the button is disabled while running and status text is visible;
- failed state shows its error and exclusion counts without old tables;
- succeeded partial analysis shows result tables plus exclusions;
- succeeded empty analysis shows a clear empty result message;
- changing capital hides old rows and CSV until a new click.

- [ ] **Step 3: Run interaction tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_cross_market_page.py -k "page or button or running or failure or capital"
```

Expected: FAIL because the page currently calls health/results on entry and uses a 60-second fragment.

- [ ] **Step 4: Extend the API client protocol**

Add:

```python
class OpportunityApi(Protocol):
    def start_analysis(self, capital_usdc: Decimal) -> dict[str, Any]: ...
    def health(self) -> dict[str, Any]: ...
    def opportunities(self, capital_usdc: Decimal) -> dict[str, Any]: ...
    def detail(
        self,
        opportunity_id: str,
        capital_usdc: Decimal,
        *,
        yes_stake_usdc: Decimal | None = None,
    ) -> dict[str, Any]: ...
```

Implement `_post` and `start_analysis` in `CrossMarketApiClient`.

- [ ] **Step 5: Implement explicit session state and running-only polling**

Remove `_render_live_snapshot` and its unconditional `run_every="60s"`. Initialize session keys without API calls. On button click, clear payload/selection/download state before POST. Define the timed fragment only while `analysis_running` is true; it may poll status/results, but must never POST or exist while idle. On success store one payload and render both tables; on failure keep tables empty.

- [ ] **Step 6: Render both tables, details, warnings, and one download**

Render profitable and non-profitable sections together. Use unique dataframe keys, route either selected row to `_render_detail`, show a prominent settlement mismatch warning, and build `st.download_button` only from the stored successful payload.

- [ ] **Step 7: Run page tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_cross_market_page.py
```

Expected: all page and launcher tests pass with no entry-triggered analysis.

- [ ] **Step 8: Commit Task 6**

```powershell
git add src/polymarket_dashboard/cross_market/page.py tests/test_cross_market_page.py
git commit -m "feat: add explicit cross-market analysis UI"
```

### Task 7: Preserve explicit CLI watch and update public contracts

**Files:**
- Modify: `.agents/skills/compare-polymarket-sxbet/scripts/scan_opportunities.py`
- Modify: `.agents/skills/compare-polymarket-sxbet/SKILL.md`
- Modify: `.agents/skills/compare-polymarket-sxbet/references/api-and-calculation.md`
- Modify: `README.md`
- Modify: `tests/test_cross_market_skill.py`

- [ ] **Step 1: Write failing CLI behavior tests**

Patch or inject a fake monitor so a normal invocation calls `analyze` exactly once, while `--watch` repeats until a controlled interrupt. Assert JSON contains `profitable`, `non_profitable`, and `excluded_summary`.

- [ ] **Step 2: Run Skill tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_cross_market_skill.py
```

Expected: new behavior assertions fail because the script still calls `refresh` then reads only positive opportunities.

- [ ] **Step 3: Update the scanner and documentation**

Make `_scan` call `monitor.analyze(capital_usdc=capital)` and serialize the returned atomic report. Keep the `while True` loop only under `--watch`. Update the Skill reference so freshness and skew are audit fields, both directions are retained, settlement mismatches can be classified as profitable with warnings, and no live data is persisted.

Update README API and page sections to describe explicit button-only analysis, result fields, CSV, and compatibility endpoint.

- [ ] **Step 4: Run Skill tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_cross_market_skill.py
```

Expected: all Skill tests pass.

- [ ] **Step 5: Commit Task 7**

```powershell
git add .agents/skills/compare-polymarket-sxbet README.md tests/test_cross_market_skill.py
git commit -m "docs: update one-shot analysis workflow"
```

### Task 8: Full verification, review, local service smoke test, and merge

**Files:**
- Verify all modified files.

- [ ] **Step 1: Run focused cross-market tests**

```powershell
python -m pytest -q tests/test_cross_market_clients.py tests/test_cross_market_discovery.py tests/test_cross_market_matching.py tests/test_cross_market_pricing.py tests/test_cross_market_monitor.py tests/test_cross_market_api.py tests/test_cross_market_page.py tests/test_cross_market_skill.py
```

Expected: all focused tests pass with zero failures.

- [ ] **Step 2: Run the full test suite**

```powershell
python -m pytest -q
```

Expected: the complete project suite passes with zero failures.

- [ ] **Step 3: Run Ruff and diff checks**

```powershell
python -m ruff check .
git diff --check main...HEAD
```

Expected: both commands exit zero with no diagnostics.

- [ ] **Step 4: Validate the project Skill**

Run the repository's Skill tests and the scanner help command:

```powershell
python -m pytest -q tests/test_cross_market_skill.py
python .agents/skills/compare-polymarket-sxbet/scripts/scan_opportunities.py --help
```

Expected: tests pass and help exposes one-shot, `--watch`, `--interval`, capital, window, and JSON options.

- [ ] **Step 5: Request code review and resolve all critical or important findings**

Review the complete branch diff against the approved design, with special attention to atomicity, stale-result leakage, official token mapping, full depth, capital mismatch, and UI auto-trigger regressions. Add a failing regression test before each behavioral fix.

- [ ] **Step 6: Restart the local service and verify read-only behavior**

Start the backend and Streamlit launcher from the feature checkout. Verify `/health` remains `idle` and no official discovery occurs before POST. Trigger one test analysis through the local API, wait for completion, inspect both result arrays and exclusions, and stop both services cleanly.

- [ ] **Step 7: Run a read-only official API smoke scan**

```powershell
python .agents/skills/compare-polymarket-sxbet/scripts/scan_opportunities.py --capital-usdc 100 --window-hours 24 --json
```

Expected: exit zero for a successful empty or populated analysis, or a visible nonzero error with the upstream failure in output; no wallet, order, database, Parquet, or odds-file write occurs.

- [ ] **Step 8: Commit any verification fixes**

```powershell
git add src/polymarket_dashboard/cross_market .agents/skills/compare-polymarket-sxbet tests/test_cross_market_api.py tests/test_cross_market_clients.py tests/test_cross_market_monitor.py tests/test_cross_market_page.py tests/test_cross_market_skill.py README.md
git commit -m "fix: address one-shot analysis verification"
```

Skip this commit only if verification produced no changes.

- [ ] **Step 9: Merge the verified feature branch into local main**

Switch to the main workspace, merge the named `codex/` feature branch without rewriting unrelated user work, then rerun the full pytest and Ruff commands on merged `main`. Delete the feature branch only after both merged-tree checks pass.
