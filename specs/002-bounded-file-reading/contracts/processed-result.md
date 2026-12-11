# Contract: processed result and file statistics

No HTTP change: requests, responses and the `AVD1` datapack keep their shape.
What this feature must preserve, and what it changes:

## Preserved exactly

- FITS result without downsampling: same rows, values, columns, types and order as
  the previous code (data-model.md, research R1), thresholds applied with inclusive
  bounds.
- Snapshot result without downsampling: same rows and values, `Float32`.
- File statistics on creation: `thr_min`, `thr_max`, histogram bins and counts,
  `total_points`, skipped variables.

## Changed

- Downsampling `f < 1`: each point kept independently with probability `f`; the row
  count is about `f·N` instead of exactly `round(f·N)`. For snapshots, one decision
  per particle across all its variables.
- A FITS axis longer than 65,536: `DataProcessingError` (422) at creation, job error
  at processing, instead of an internal error.
- A known path in project creation or file replace: not read; stored description
  reused.
