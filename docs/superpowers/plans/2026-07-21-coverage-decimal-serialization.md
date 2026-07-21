# Coverage Decimal Serialization Fix Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Allow repeating price-history coverage ratios to be archived in the v2 Parquet schema without changing exact quality decisions or official Decimal values.

**Architecture:** Keep `PriceHistoryAssessment.coverage_ratio` exact while quality rules run. Normalize only schema fields named `coverage` to 18 decimal places at `table_from_rows`, which is the shared serialization boundary for formal partitions and rejection audits; leave every official Decimal field unchanged.

**Tech Stack:** Python 3.12, `decimal.Decimal`, PyArrow/Parquet, pytest, Ruff, Streamlit.

---

## File Structure

- Modify `src/polymarket_dashboard/archive/schemas.py`: add deterministic fixed-scale normalization for derived coverage fields only.
- Modify `tests/test_archive_storage.py`: cover a repeating ratio in a complete, checksum-verified match partition.
- Modify `tests/test_archive_audit.py`: cover the same ratio in the atomic rejection-audit path.
- Preserve `tests/test_archive_schemas.py`: its official 18-place price round trip protects the source-value path from accidental changes.

### Task 1: Lock Down Both Failing Storage Paths

**Files:**
- Modify: `tests/test_archive_storage.py`
- Modify: `tests/test_archive_audit.py`
- Test: `tests/test_archive_storage.py`
- Test: `tests/test_archive_audit.py`

- [ ] **Step 1: Add the formal partition regression**

Add this test after `test_write_builds_exact_verified_partition_with_checksums_and_zstd` in `tests/test_archive_storage.py`:

```python
def test_write_quantizes_repeating_coverage_and_preserves_exact_counts(tmp_path):
    coverage = Decimal(150) / Decimal(151)
    data = replace(
        sample_data(),
        price_quality=(
            {
                "match_id": "event-123",
                "market_id": "market-1",
                "token_id": "token-yes",
                "raw_count": 150,
                "accepted_count": 150,
                "neutral_rejected_count": 0,
                "expected_minutes": 151,
                "missing_minutes": 1,
                "coverage": coverage,
                "max_gap_minutes": 1,
                "entry_present": True,
                "anomaly_count": 0,
            },
        ),
    )

    result = write_match_partition(tmp_path, data)
    row = read_verified_table(result.path, "price_quality").to_pylist()[0]

    assert result.verification.valid
    assert row["coverage"] == Decimal("0.993377483443708609")
    assert row["accepted_count"] == 150
    assert row["expected_minutes"] == 151
```

- [ ] **Step 2: Add the rejection-audit regression**

Add this test after `test_audit_is_schema_bound_atomic_and_idempotently_deduplicated` in `tests/test_archive_audit.py`:

```python
def test_audit_quantizes_repeating_coverage_and_preserves_exact_counts(tmp_path):
    record = replace(
        rejection(),
        accepted_count=150,
        rejected_count=1,
        expected_minutes=151,
        coverage=Decimal(150) / Decimal(151),
    )

    result = append_audit_rejections(tmp_path, [record])
    row = read_audit_rejections(tmp_path).to_pylist()[0]

    assert result.row_count == 1
    assert row["coverage"] == Decimal("0.993377483443708609")
    assert row["accepted_count"] == 150
    assert row["expected_minutes"] == 151
```

- [ ] **Step 3: Run both tests and verify the original failure**

Run:

```powershell
python -m pytest -q tests/test_archive_storage.py::test_write_quantizes_repeating_coverage_and_preserves_exact_counts tests/test_archive_audit.py::test_audit_quantizes_repeating_coverage_and_preserves_exact_counts
```

Expected: both tests fail with `pyarrow.lib.ArrowInvalid: Rescaling Decimal value would cause data loss`.

### Task 2: Normalize Only Derived Coverage Values

**Files:**
- Modify: `src/polymarket_dashboard/archive/schemas.py`
- Test: `tests/test_archive_storage.py`
- Test: `tests/test_archive_audit.py`
- Test: `tests/test_archive_schemas.py`

- [ ] **Step 1: Add coverage-specific Decimal normalization**

Change the Decimal import and `_decimal` implementation in `src/polymarket_dashboard/archive/schemas.py` to:

```python
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

_COVERAGE_QUANTUM = Decimal("0.000000000000000001")


def _decimal(value: Any, *, field_name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (Decimal, str, int, float)):
        raise ValueError(f"{field_name}_must_be_decimal")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError(f"{field_name}_must_be_decimal") from error
    if not result.is_finite():
        raise ValueError(f"{field_name}_must_be_finite")
    if field_name == "coverage":
        try:
            return result.quantize(_COVERAGE_QUANTUM, rounding=ROUND_HALF_EVEN)
        except InvalidOperation as error:
            raise ValueError(f"{field_name}_must_fit_decimal") from error
    return result
```

Place `_COVERAGE_QUANTUM` beside `DECIMAL_TYPE` so the archive scale and normalization constant remain visible together.

- [ ] **Step 2: Run focused archive tests**

Run:

```powershell
python -m pytest -q tests/test_archive_schemas.py tests/test_archive_storage.py tests/test_archive_audit.py
```

Expected: all tests pass, including both repeating-ratio regressions and the exact official price round trip.

- [ ] **Step 3: Run the original minimal reproducer**

Run:

```powershell
@'
from decimal import Decimal
from polymarket_dashboard.archive.schemas import table_from_rows

row = {
    "match_id": "repro",
    "market_id": "market",
    "token_id": "token",
    "raw_count": 150,
    "accepted_count": 150,
    "neutral_rejected_count": 0,
    "expected_minutes": 151,
    "missing_minutes": 1,
    "coverage": Decimal(150) / Decimal(151),
    "max_gap_minutes": 1,
    "entry_present": True,
    "anomaly_count": 0,
}
print(table_from_rows("price_quality", [row]).to_pylist()[0]["coverage"])
'@ | python -
```

Expected output: `0.993377483443708609`.

### Task 3: Verify, Restart, and Commit

**Files:**
- Verify: `D:\poly_data`
- Verify: entire repository

- [ ] **Step 1: Verify the existing archive remains valid**

Run a read-only Python check that calls `verify_match_partition` for every `manifest.json` under `D:\poly_data\dataset` and asserts every result is valid. Also assert `D:\poly_data\.staging` contains no entries.

Expected: match `472501` and any additional complete partitions report `valid=True`; staging is empty.

- [ ] **Step 2: Run complete automated verification**

Run:

```powershell
python -m pytest -q
python -m ruff check .
git diff --check
```

Expected: all tests pass, Ruff reports `All checks passed!`, and `git diff --check` prints nothing.

- [ ] **Step 3: Restart only the Streamlit listener on port 8501**

Resolve current listener process IDs with `Get-NetTCPConnection -State Listen -LocalPort 8501`, stop those exact processes, and launch:

```powershell
python -m streamlit run src/polymarket_dashboard/app.py --server.address 127.0.0.1 --server.port 8501 --server.headless true
```

Redirect stdout and stderr to the existing `%TEMP%\polymarket-streamlit-8501.*.log` files. Poll the listener and `http://127.0.0.1:8501/_stcore/health` until both are ready.

Expected: exactly one listener owns `127.0.0.1:8501`, and the health endpoint returns `ok`.

- [ ] **Step 4: Commit the implementation**

Run:

```powershell
git add docs/superpowers/plans/2026-07-21-coverage-decimal-serialization.md tests/test_archive_storage.py tests/test_archive_audit.py src/polymarket_dashboard/archive/schemas.py
git commit -m "fix: serialize repeating archive coverage ratios"
```

Expected: a new commit on `main` containing only the plan, regression tests, and coverage-specific schema fix; the working tree is clean.
