# Data Model: Reading data files with bounded memory

No schema change (FR-008).

## File (table `file`)

| Field | Rule added |
|---|---|
| `path` | Identity of a file: a path with a row is never read again (FR-007, research R6) |
| `total_points` | Valid voxels (FITS: non-zero, not NaN) or particles; identical to today |

## Variable (table `variable`) and histograms

- `thr_min`, `thr_max`: range of the finite valid values; identical to today (FR-005).
- Histograms: 50 bins over `[thr_min, thr_max]`; written only when the file row is
  created, never refreshed by a later project.

## Processed result (datapack input, not stored in the database)

| Source | Columns | Types | Row order |
|---|---|---|---|
| FITS | `x`, `y`, `z`, `value` | `UInt16` ×3, native value type | plane z, then x, then y (R1) |
| Snapshot | selected variables | `Float32` | particle order in the file |
