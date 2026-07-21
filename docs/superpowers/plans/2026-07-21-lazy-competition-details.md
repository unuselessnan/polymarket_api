# Lazy Competition Details Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the strategy page load its football competition selector from two official Gamma metadata requests, then fetch and session-cache official series details only for selected competitions.

**Architecture:** `StrategyDataService` will keep two separate session-owned caches: a lightweight catalog built from the official soccer tag and `/sports`, and an atomic detail cache populated from official series-detail responses for selected IDs. Streamlit will use series IDs as stable multiselect values with local display labels, while dataset synchronization will continue using official series title and slug metadata.

**Tech Stack:** Python 3.12, Streamlit, HTTPX, pytest, Streamlit `AppTest`

---

## File structure

- `src/polymarket_dashboard/strategy_sync.py`: define the lightweight catalog type, load the two-request catalog, atomically cache selected official series details, and consume those details in dataset synchronization.
- `src/polymarket_dashboard/competition_names.py`: format a lightweight catalog label without inventing an official series title.
- `src/polymarket_dashboard/strategy_page.py`: render stable series-ID selections and non-empty exception descriptions.
- `tests/test_strategy_sync.py`: lock down catalog request counts, failure retry behavior, selected-detail scope, and atomic caching.
- `tests/test_competition_names.py`: lock down deterministic lightweight labels.
- `tests/test_strategy_page.py`: verify stable multiselect values and visible empty-text timeout errors.

### Task 1: Replace eager series fan-out with a lightweight session catalog

**Files:**
- Modify: `src/polymarket_dashboard/strategy_sync.py:128-136,380-427,537-585`
- Test: `tests/test_strategy_sync.py:27-115`

- [ ] **Step 1: Extend the fake Gamma client and write failing catalog tests**

Add request recording and failure injection to `FakeGammaClient`:

```python
class FakeGammaClient:
    def __init__(self):
        self.metadata_calls = 0
        self.series_calls: list[list[str]] = []
        self.catalog_failures: list[Exception] = []

    def get_sports_metadata(self):
        self.metadata_calls += 1
        if self.catalog_failures:
            raise self.catalog_failures.pop(0)
        return [
            {"sport": "epl", "series": "10188", "tags": "1,100350"},
            {"sport": "fifwc", "series": "11433", "tags": "1,100350"},
            {"sport": "nba", "series": "10345", "tags": "1,745"},
        ]

    def get_series_by_ids(self, series_ids):
        self.series_calls.append(list(series_ids))
        all_series = [
            {
                "id": "10188",
                "title": "Premier League 2025",
                "slug": "premier-league-2025",
                "startDate": "2025-08-15T00:00:00Z",
                "active": True,
            },
            {
                "id": "11433",
                "title": "FIFA World Cup",
                "slug": "soccer-fifwc",
            },
        ]
        return [item for item in all_series if item["id"] in series_ids]
```

Replace the existing 24-hour eager-catalog test and add the failure retry test:

```python
def test_competition_catalog_uses_only_tag_and_sports_and_reuses_session_cache():
    gamma = FakeGammaClient()
    service = StrategyDataService(gamma, empty_history, empty_trades)

    first = service.load_competition_catalog(now=NOW)
    second = service.load_competition_catalog(now=NOW + timedelta(days=2))

    assert [(item.series_id, item.sport_code) for item in first] == [
        ("10188", "epl"),
        ("11433", "fifwc"),
    ]
    assert second == first
    assert gamma.metadata_calls == 2
    assert gamma.series_calls == []


def test_competition_catalog_failure_is_not_cached():
    gamma = FakeGammaClient()
    gamma.catalog_failures = [RuntimeError("Gamma unavailable")]
    service = StrategyDataService(gamma, empty_history, empty_trades)

    with pytest.raises(RuntimeError, match="Gamma unavailable"):
        service.load_competition_catalog(now=NOW)
    catalog = service.load_competition_catalog(now=NOW)

    assert [item.series_id for item in catalog] == ["10188", "11433"]
    assert gamma.metadata_calls == 4
```

- [ ] **Step 2: Run the focused tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_strategy_sync.py -k "competition_catalog"
```

Expected: FAIL because `CompetitionCatalogEntry` and `load_competition_catalog` do not exist, and the old loader calls `get_series_by_ids`.

- [ ] **Step 3: Implement the lightweight immutable catalog**

Add the model beside `CompetitionInfo`:

```python
@dataclass(frozen=True, slots=True)
class CompetitionCatalogEntry:
    series_id: str
    sport_code: str
    updated_at: datetime
```

Replace `self._competition_catalog` with an immutable session cache and add a separate detail cache for Task 2:

```python
self._competition_catalog: tuple[CompetitionCatalogEntry, ...] = ()
self._competition_details: dict[str, CompetitionInfo] = {}
```

Replace `load_competitions` with:

```python
def load_competition_catalog(
    self, *, now: datetime
) -> list[CompetitionCatalogEntry]:
    if self._competition_catalog:
        return list(self._competition_catalog)

    tag = self.gamma_client.get_tag_by_slug("soccer")
    soccer_tag = str(tag.get("id") or "")
    if not soccer_tag:
        raise ValueError("Polymarket 元数据中没有 soccer 标签")

    entries: dict[str, CompetitionCatalogEntry] = {}
    for sport in self.gamma_client.get_sports_metadata():
        sport_tags = {
            value.strip() for value in str(sport.get("tags") or "").split(",")
        }
        series_id = str(sport.get("series") or "")
        if soccer_tag not in sport_tags or not series_id:
            continue
        entries.setdefault(
            series_id,
            CompetitionCatalogEntry(
                series_id=series_id,
                sport_code=str(sport.get("sport") or ""),
                updated_at=now,
            ),
        )
    catalog = tuple(entries.values())
    self._competition_catalog = catalog
    return list(catalog)
```

Do not assign `_competition_catalog` until tag parsing and the complete sports response have succeeded.

- [ ] **Step 4: Run the focused tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_strategy_sync.py -k "competition_catalog"
```

Expected: PASS with two tests passing.

- [ ] **Step 5: Commit the catalog slice**

```powershell
git add -- src/polymarket_dashboard/strategy_sync.py tests/test_strategy_sync.py
git commit -m "fix: load lightweight competition catalog"
```

### Task 2: Fetch and atomically session-cache only selected series details

**Files:**
- Modify: `src/polymarket_dashboard/strategy_sync.py:380-427,537-585,1044-1064`
- Test: `tests/test_strategy_sync.py:27-100,103-140,326-505`

- [ ] **Step 1: Write failing selected-detail cache tests**

Make the fake configurable while preserving its default official fixtures:

```python
class FakeGammaClient:
    def __init__(self):
        self.series_results: list[list[dict]] = []

    def get_series_by_ids(self, series_ids):
        self.series_calls.append(list(series_ids))
        if self.series_results:
            return deepcopy(self.series_results.pop(0))
        all_series = [
            {
                "id": "10188",
                "title": "Premier League 2025",
                "slug": "premier-league-2025",
                "startDate": "2025-08-15T00:00:00Z",
                "active": True,
            },
            {
                "id": "11433",
                "title": "FIFA World Cup",
                "slug": "soccer-fifwc",
            },
        ]
        return [item for item in all_series if item["id"] in series_ids]
```

Add tests through the real `fetch_dataset` seam:

```python
def test_fetch_dataset_requests_only_selected_series_details_and_reuses_them():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    service = StrategyDataService(gamma, empty_history, empty_trades)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    service.fetch_dataset(selected, now=NOW)
    service.fetch_dataset(selected, now=NOW)

    assert gamma.series_calls == [["10188"]]


def test_selected_series_detail_batch_is_cached_only_after_complete_success():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    gamma.series_results = [
        [{"id": "10188", "title": "Premier League", "slug": "premier-league"}],
    ]
    service = StrategyDataService(gamma, empty_history, empty_trades)
    selected = BacktestConfig(
        competition_ids=("10188", "11433"),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    with pytest.raises(ValueError, match="series detail response is incomplete"):
        service.fetch_dataset(selected, now=NOW)
    service.fetch_dataset(selected, now=NOW)

    assert gamma.series_calls == [
        ["10188", "11433"],
        ["10188", "11433"],
    ]
```

- [ ] **Step 2: Run the focused tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_strategy_sync.py -k "selected_series_detail"
```

Expected: FAIL because `fetch_dataset` still depends on the removed eager loader and no selected-detail cache is populated.

- [ ] **Step 3: Implement atomic selected-detail loading**

Add this private service method:

```python
def _load_competition_details(
    self,
    series_ids: tuple[str, ...],
    *,
    now: datetime,
) -> dict[str, CompetitionInfo]:
    requested = tuple(dict.fromkeys(series_ids))
    missing = [item for item in requested if item not in self._competition_details]
    if missing:
        catalog = {
            item.series_id: item for item in self.load_competition_catalog(now=now)
        }
        payloads = self.gamma_client.get_series_by_ids(missing)
        payload_by_id = {str(item.get("id") or ""): item for item in payloads}
        pending: dict[str, CompetitionInfo] = {}
        for series_id in missing:
            payload = payload_by_id.get(series_id)
            option = catalog.get(series_id)
            if (
                payload is None
                or option is None
                or not payload.get("title")
                or not payload.get("slug")
            ):
                raise ValueError("Gamma series detail response is incomplete")
            pending[series_id] = CompetitionInfo(
                series_id=series_id,
                sport_code=option.sport_code,
                title=str(payload["title"]),
                slug=str(payload["slug"]),
                season_start=_datetime(payload.get("startDate")),
                active=bool(payload.get("active")),
                updated_at=now,
            )
        self._competition_details.update(pending)
    return {series_id: self._competition_details[series_id] for series_id in requested}
```

At the start of `fetch_dataset`, load the selected official details before loading event groups:

```python
competitions = self._load_competition_details(
    config.competition_ids,
    now=now,
)
start_time, end_time = _date_bounds(config)
```

Delete the old call that rebuilt `competitions` from `load_competitions`. Keep the existing event-group cache and all official event-detail validation unchanged.

- [ ] **Step 4: Run service regression tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_strategy_sync.py tests/test_totals_discovery.py
```

Expected: PASS. In `test_fetch_dataset_reads_everything_directly_without_a_repository`, add `assert gamma.series_calls == [["10188"]]`; catalog request counts remain covered only by the Task 1 tests, while series-detail request counts remain covered only by the Task 2 tests.

- [ ] **Step 5: Commit the selected-detail slice**

```powershell
git add -- src/polymarket_dashboard/strategy_sync.py tests/test_strategy_sync.py tests/test_totals_discovery.py
git commit -m "fix: cache selected competition details"
```

### Task 3: Use stable series-ID UI values and show non-empty timeout errors

**Files:**
- Modify: `src/polymarket_dashboard/competition_names.py:130-141`
- Modify: `src/polymarket_dashboard/strategy_page.py:20-38,740-795,1018-1040`
- Test: `tests/test_competition_names.py`
- Test: `tests/test_strategy_page.py:80-160,432-485,652-735`

- [ ] **Step 1: Write failing label and exception-description tests**

Add to `tests/test_competition_names.py`:

```python
from polymarket_dashboard.competition_names import competition_catalog_display_name


def test_competition_catalog_name_uses_local_name_and_official_identity_fields():
    assert competition_catalog_display_name("epl", "10188") == (
        "英格兰超级联赛（epl · 10188）"
    )
    assert competition_catalog_display_name("new", "999") == (
        "待补充中文名（new · 999）"
    )
```

Import `_describe_exception` in `tests/test_strategy_page.py` and add:

```python
def test_exception_description_keeps_type_when_message_is_empty():
    assert _describe_exception(httpx.ReadTimeout("")) == "ReadTimeout"
    assert _describe_exception(RuntimeError("Gamma unavailable")) == (
        "RuntimeError: Gamma unavailable"
    )
```

Update the strategy page fake services to return `CompetitionCatalogEntry` from
`load_competition_catalog`, then change the main page assertion to select the raw series ID:

```python
app.multiselect[0].set_value(["11433"])
app.run()
assert app.multiselect[0].value == ["11433"]
assert any("世界杯（fifwc · 11433）" in str(item.options) for item in app.multiselect)
```

Add an `AppTest` fake whose `load_competition_catalog` raises `httpx.ReadTimeout("")` and assert an alert contains `赛事目录加载失败：ReadTimeout`.

- [ ] **Step 2: Run the UI-focused tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_competition_names.py tests/test_strategy_page.py -k "catalog_name or exception_description or strategy_page_exposes or catalog_timeout"
```

Expected: FAIL because the catalog formatter and exception helper do not exist and the page still uses display labels as multiselect values.

- [ ] **Step 3: Implement the catalog formatter**

Add to `competition_names.py` without changing the existing detailed-title formatter:

```python
def competition_catalog_display_name(sport_code: str, series_id: str) -> str:
    """Return a stable local label from official catalog identity fields."""
    chinese_name = SERIES_NAME_OVERRIDES_ZH.get(series_id) or COMPETITION_NAMES_ZH.get(
        sport_code,
        "待补充中文名",
    )
    return f"{chinese_name}（{sport_code} · {series_id}）"
```

- [ ] **Step 4: Implement stable UI values and safe exception descriptions**

Import `CompetitionCatalogEntry` and `competition_catalog_display_name`. Add:

```python
def _describe_exception(error: Exception) -> str:
    message = str(error).strip()
    if not message:
        return error.__class__.__name__
    return f"{error.__class__.__name__}: {message}"
```

Replace the eager page catalog block with:

```python
try:
    competitions = service.load_competition_catalog(now=now)
except Exception as error:  # noqa: BLE001 - surface catalog failure in the page
    st.error(f"赛事目录加载失败：{_describe_exception(error)}")
    return

competition_by_id: dict[str, CompetitionCatalogEntry] = {
    item.series_id: item for item in competitions
}
selected_ids = tuple(
    st.multiselect(
        "赛事",
        options=list(competition_by_id),
        default=(
            [DEFAULT_STRATEGY_COMPETITION_ID]
            if DEFAULT_STRATEGY_COMPETITION_ID in competition_by_id
            else []
        ),
        format_func=lambda series_id: competition_catalog_display_name(
            competition_by_id[series_id].sport_code,
            series_id,
        ),
        key=COMPETITION_SELECTION_KEY,
        help="可选择一个或多个足球赛事，并支持搜索中文名、sport code 或 series ID。",
    )
)
```

Use `_describe_exception(error)` in the sync diagnostic line and visible `st.error`, so an empty `ReadTimeout` never renders as a blank failure. Do not change sync failure state cleanup or automatic retry behavior.

- [ ] **Step 5: Run all UI tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_competition_names.py tests/test_strategy_page.py tests/test_app.py
```

Expected: PASS after every fake service uses `load_competition_catalog` and every multiselect test supplies raw series IDs.

- [ ] **Step 6: Commit the UI slice**

```powershell
git add -- src/polymarket_dashboard/competition_names.py src/polymarket_dashboard/strategy_page.py tests/test_competition_names.py tests/test_strategy_page.py tests/test_app.py
git commit -m "fix: render lightweight competition catalog"
```

### Task 4: Verify the original failure and the complete data contract

**Files:**
- Verify only; do not modify unrelated archive or project configuration files.

- [ ] **Step 1: Run the complete automated suite**

Run:

```powershell
python -m pytest -q
```

Expected: all tests PASS with no failures.

- [ ] **Step 2: Audit persistence and official-data invariants**

Run:

```powershell
rg -n "sqlite|pickle|to_json|write_text|st\.cache_data|st\.cache_resource" src/polymarket_dashboard
rg -n "fidelity.*1|NEUTRAL_PRICES|0\.4995|0\.5000|0\.5005" src/polymarket_dashboard tests
```

Expected: no new persistence or Streamlit global cache was introduced; existing fidelity and neutral-price rules remain present.

- [ ] **Step 3: Reproduce a fresh strategy-page load**

Start or reload the local Streamlit app, open a fresh session, and verify:

- The competition selector appears after the soccer tag and sports requests.
- Runtime diagnostics contain no `/series/:id` requests before synchronization.
- Selecting `11433` keeps the multiselect value stable across a rerun.
- Clicking synchronization issues series-detail requests only for selected IDs.
- Repeating synchronization in the same session reuses selected details and the existing event-group cache.

- [ ] **Step 4: Confirm worktree scope**

Run:

```powershell
git status --short
git diff --check
```

Expected: only files named in Tasks 1-3 are changed by this implementation; pre-existing archive, `pyproject.toml`, IDE, log, artifact, and test-code changes remain untouched.
