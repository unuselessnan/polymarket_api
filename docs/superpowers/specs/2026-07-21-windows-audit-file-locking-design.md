# Windows Audit File Locking Fix

## Problem

Strategy synchronization can process up to 72 matches concurrently. Audit
writes are serialized per archive root, but `read_audit_rejections` does not
use the same lock. On Windows, a PyArrow reader can therefore keep
`audit/rejections.parquet` open while another worker executes
`os.replace(staged, target)`. Windows rejects replacement of the open target
with `[WinError 5] Access is denied`.

The failure was reproduced three times with a held `ParquetFile`. The live
archive ACL permits modification, the target is not read-only, and only one
Streamlit process is running. The current audit remains schema-valid and the
failed staging directory is removed, so this is a transient in-process
reader/writer race rather than archive corruption or a D-drive permission
problem.

## Chosen Design

Use the existing per-root audit lock for both public audit reads and writes.
Keep the lock scoped only to schema verification and loading or atomic
replacement; API calls and per-match Parquet partitions remain fully
parallel.

Make `_verified_audit_table` close its `pyarrow.parquet.ParquetFile`
explicitly before returning the in-memory Arrow table. This guarantees that
the Windows file handle is released before the shared lock is released and
also closes the staged-file handle before `os.replace` runs.

No retry or stale-data fallback is added. Invalid/unreadable audit data and
real filesystem failures remain visible.

## Alternatives Rejected

1. Retry `os.replace` after `PermissionError`. This masks the race and can
   still fail under sustained readers.
2. Reduce strategy synchronization to one worker. This avoids the race by
   sacrificing unrelated API concurrency and performance.
3. Introduce a dedicated audit writer process or immutable generation files.
   Either would handle multi-process writers but adds unnecessary machinery
   for the verified single-process deployment.

## Tests

- Wrap `ParquetFile` in a tracking test double and assert every audit read
  closes it before returning.
- Hold a real Windows Parquet reader open inside the public read path while a
  writer starts; assert replacement does not begin until the reader releases
  the shared lock, then verify both rows are present.
- Retain the existing concurrent-writer, atomicity, schema, and Decimal
  coverage tests.
- Run the focused audit tests, the controlled public-reader/writer
  reproduction, the complete pytest suite, Ruff, and a read-only validation
  of `D:\poly_data`.
- Restart the single Streamlit listener on port 8501 only after verification.

## Compatibility

The archive remains schema v2. Existing match partitions and the current
audit file require no migration or rewrite. The fix changes synchronization
and handle lifetime only.
