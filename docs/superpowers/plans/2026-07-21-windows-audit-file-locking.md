# Windows Audit File Locking Fix Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prevent Windows `WinError 5` failures when concurrent strategy workers read and atomically replace the global rejection audit.

**Architecture:** Serialize public audit reads and writes with the existing per-archive-root lock. Close every PyArrow `ParquetFile` explicitly before returning its in-memory table so no Windows handle survives beyond the locked read operation.

**Tech Stack:** Python 3.12, PyArrow/Parquet, `threading.Lock`, pytest, Ruff, Streamlit.

---

## File Structure

- Modify `src/polymarket_dashboard/archive/storage.py`: manage `ParquetFile` lifetime explicitly and acquire the audit lock in the public reader.
- Modify `tests/test_archive_audit.py`: add deterministic handle-lifetime and reader/writer synchronization regressions.
- Preserve the v2 schemas and every official-data table unchanged.

### Task 1: Reproduce Handle and Reader/Writer Races

**Files:**
- Modify: `tests/test_archive_audit.py`
- Test: `tests/test_archive_audit.py`

- [ ] **Step 1: Add imports for controlled concurrency**

Add these standard-library imports and the storage-module alias:

```python
import os
from threading import Event, current_thread

from polymarket_dashboard.archive import storage as storage_module
```

- [ ] **Step 2: Add a failing handle-lifetime regression**

Add this test after the repeating-coverage audit test:

```python
def test_audit_reader_closes_parquet_handle_before_returning(tmp_path, monkeypatch):
    result = append_audit_rejections(tmp_path, [rejection()])
    original_parquet_file = storage_module.pq.ParquetFile
    opened = []

    class TrackingParquetFile:
        def __init__(self, *args, **kwargs):
            self.delegate = original_parquet_file(*args, **kwargs)
            self.closed = False
            opened.append(self)

        @property
        def schema_arrow(self):
            return self.delegate.schema_arrow

        def read(self):
            return self.delegate.read()

        def close(self):
            self.closed = True
            self.delegate.close()

    monkeypatch.setattr(storage_module.pq, "ParquetFile", TrackingParquetFile)

    table = read_audit_rejections(tmp_path)

    assert table.num_rows == 1
    assert opened
    assert all(parquet_file.closed for parquet_file in opened)
    assert result.path.exists()
```

- [ ] **Step 3: Add a failing public reader/writer lock regression**

Add this test after the handle-lifetime test:

```python
def test_audit_reader_blocks_replacement_until_its_handle_is_closed(
    tmp_path, monkeypatch
):
    first = append_audit_rejections(tmp_path, [rejection()])
    original_verified_reader = storage_module._verified_audit_table
    reader_started = Event()
    release_reader = Event()
    writer_started = Event()
    replace_started = Event()

    def blocking_verified_reader(path):
        if current_thread().name.startswith("audit-reader"):
            held_reader = storage_module.pq.ParquetFile(path)
            try:
                held_reader.read()
                reader_started.set()
                assert release_reader.wait(timeout=5)
            finally:
                held_reader.close()
        return original_verified_reader(path)

    def tracked_replace(source, destination):
        replace_started.set()
        os.replace(source, destination)

    def write_second_record():
        writer_started.set()
        return append_audit_rejections(
            tmp_path, [rejection(2)], replace=tracked_replace
        )

    monkeypatch.setattr(
        storage_module, "_verified_audit_table", blocking_verified_reader
    )
    with (
        ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="audit-reader"
        ) as reader_executor,
        ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="audit-writer"
        ) as writer_executor,
    ):
        read_future = reader_executor.submit(read_audit_rejections, tmp_path)
        assert reader_started.wait(timeout=5)
        write_future = writer_executor.submit(write_second_record)
        assert writer_started.wait(timeout=5)
        try:
            assert not replace_started.wait(timeout=1)
        finally:
            release_reader.set()

        assert read_future.result(timeout=5).num_rows == 1
        assert write_future.result(timeout=5).row_count == 2

    assert replace_started.is_set()
    assert read_audit_rejections(tmp_path).num_rows == 2
    assert first.path.exists()
```

- [ ] **Step 4: Run both tests and verify the current defects**

Run:

```powershell
python -m pytest -q tests/test_archive_audit.py::test_audit_reader_closes_parquet_handle_before_returning tests/test_archive_audit.py::test_audit_reader_blocks_replacement_until_its_handle_is_closed
```

Expected: the first test fails because the tracked `ParquetFile` was not explicitly closed; the second fails because replacement starts while the public reader is still holding the target.

### Task 2: Share the Audit Lock and Close PyArrow Handles

**Files:**
- Modify: `src/polymarket_dashboard/archive/storage.py`
- Test: `tests/test_archive_audit.py`

- [ ] **Step 1: Close the ParquetFile inside the verified reader**

Add `from contextlib import closing` with the standard-library imports, then replace `_verified_audit_table` with:

```python
def _verified_audit_table(path: Path) -> pa.Table:
    if not path.is_file():
        raise PartitionIntegrityError("audit_file_missing")
    try:
        with closing(pq.ParquetFile(path)) as parquet_file:
            schema = parquet_file.schema_arrow
            table = parquet_file.read()
    except (OSError, pa.ArrowException) as error:
        raise PartitionIntegrityError("audit_file_unreadable") from error
    expected = ALL_SCHEMAS["rejections"]
    if not schema.equals(expected, check_metadata=True) or not table.schema.equals(
        expected, check_metadata=True
    ):
        raise PartitionIntegrityError("audit_schema_mismatch")
    return table
```

- [ ] **Step 2: Acquire the same per-root lock in the public reader**

Replace `read_audit_rejections` with:

```python
def read_audit_rejections(root: str | os.PathLike[str]) -> pa.Table:
    """Read the global audit only after its exact schema is verified."""
    root = Path(root)
    with _audit_lock(root):
        return _verified_audit_table(root / "audit" / "rejections.parquet")
```

- [ ] **Step 3: Run the two regressions and the complete audit test file**

Run:

```powershell
python -m pytest -q tests/test_archive_audit.py::test_audit_reader_closes_parquet_handle_before_returning tests/test_archive_audit.py::test_audit_reader_blocks_replacement_until_its_handle_is_closed
python -m pytest -q tests/test_archive_audit.py
```

Expected: both regressions pass and all existing audit behavior remains green.

### Task 3: Verify, Restart, and Commit

**Files:**
- Verify: `D:\poly_data`
- Verify: entire repository

- [ ] **Step 1: Validate live archive data without writing it**

Read `D:\poly_data\audit\rejections.parquet`, verify its exact v2 schema and row count, verify every match manifest with `verify_match_partition`, and assert `.staging` is empty.

Expected: the audit and every formal partition are valid; staging contains no entries.

- [ ] **Step 2: Run complete automated verification**

Run:

```powershell
python -m pytest -q
python -m ruff check .
git diff --check
```

Expected: all tests pass, Ruff prints `All checks passed!`, and the diff check prints nothing.

- [ ] **Step 3: Restart and health-check Streamlit**

Stop only the process currently listening on `127.0.0.1:8501`, launch the same Streamlit command with stdout/stderr redirected to `%TEMP%\polymarket-streamlit-8501.*.log`, and poll `http://127.0.0.1:8501/_stcore/health`.

Expected: exactly one listener remains on 8501 and the endpoint returns `200 ok`.

- [ ] **Step 4: Commit the implementation to main**

Run:

```powershell
git add docs/superpowers/specs/2026-07-21-windows-audit-file-locking-design.md docs/superpowers/plans/2026-07-21-windows-audit-file-locking.md src/polymarket_dashboard/archive/storage.py tests/test_archive_audit.py
git commit -m "fix: serialize Windows audit readers and writers"
```

Expected: the working tree is clean and `main` contains the tested fix without pushing or deleting branches.
