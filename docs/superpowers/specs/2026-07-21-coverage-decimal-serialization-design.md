# Coverage Decimal Serialization Fix

## Problem

The archive calculates price-history coverage as the exact ratio of accepted
minutes to expected minutes. Ratios such as `150 / 151` produce a repeating
`Decimal`, while the Parquet v2 schema stores `coverage` as
`DECIMAL(38,18)`. PyArrow refuses to rescale such values when doing so would
discard fractional digits, so an otherwise successful official API sync ends
with `Rescaling Decimal value would cause data loss`.

The failure affects both the formal `price_quality` table and the rejection
audit because both persist the same derived coverage value.

## Chosen Design

Keep coverage calculations and quality decisions exact in memory. At the
schema serialization boundary, normalize only fields named `coverage` to the
declared 18-place scale using deterministic round-half-even behavior. Do not
change the handling of official prices, sizes, volumes, lines, ticks, or any
other Decimal field.

The exact integer inputs (`accepted_count` and `expected_minutes`) remain in
the archive, so the rounded coverage representation is reproducible and does
not lose the inputs used by the quality decision. The 90% inclusion decision
continues to run before serialization against the unrounded ratio.

## Alternatives Rejected

1. Quantize every Decimal field. This could silently alter official market,
   price, or trade values and would weaken the archive's source-fidelity
   contract.
2. Change coverage to a floating-point column or remove it. This would require
   a schema migration and would provide less deterministic storage without
   solving a broader requirement.

## Error Handling and Compatibility

The archive remains schema v2 and existing validated partitions require no
migration. Invalid non-finite or non-numeric values remain rejected. Values
that cannot fit the declared Decimal precision must continue to fail visibly;
the fix only permits the expected scale reduction for the derived coverage
ratio.

## Tests

- Add a formal partition regression using a repeating coverage ratio and
  verify that the partition writes, validates, and restores the 18-place
  value.
- Add a rejection-audit regression using a repeating coverage ratio and
  verify atomic persistence and restoration.
- Preserve a direct check that exact quality comparisons are made before the
  serialization normalization.
- Run the focused archive tests, the complete pytest suite, and Ruff.
- Restart the Streamlit service on port 8501 only after verification passes.
