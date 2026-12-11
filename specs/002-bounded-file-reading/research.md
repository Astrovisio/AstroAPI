# Research: Reading data files with bounded memory

## R1. FITS layout today (the contract to keep)

- **Finding** (probe on a 2×3×4 cube): `Table(obs[0].data)` turns numpy axis 1 into
  columns, so for `data[a0, a1, a2]` the output is `y = a0`, `z = a1`, `x = a2`.
  Rows are ordered by z (plane), then x, then y. Voxels equal to 0 or NaN are dropped
  (NaN becomes null in `from_pandas`, then `drop_nulls`); ±inf are kept. Types: x, y,
  z `UInt16`; value in the cube's native type (big-endian `>f4` → `Float32`).
- **Decision**: iterate `plane = data[:, z, :]`; valid = `plane != 0` and not NaN;
  `np.nonzero(valid.T)` gives (x, y) in x-major order, the same as the unpivot.
  Values are converted to native byte order. An axis longer than 65,536 is refused
  (`DataProcessingError`): indices would not fit `UInt16` (today a polars cast error).

## R2. FITS statistics without the table

- **Decision**: pass 1 over the planes accumulates the valid-voxel count per x, per y
  and per z index, the total, and the min/max of the finite valid values; pass 2
  accumulates the value histogram with `np.histogram(..., range=(min, max))` per
  plane. x/y/z histograms come from `np.histogram(indices, weights=counts)`.
- **Rationale**: with a fixed range the bin edges depend only on the range and the
  dtype, so per-plane counts add up to the whole-array histogram; weighted counts of
  integer indices equal the counts of the repeated indices. Same dtypes as today, so
  the same edges: results are identical (FR-005), checked against a brute-force
  reference in the tests and against the previous code on real files.
- **Alternatives**: one pass with a guessed range (edges would differ); keeping all
  values (the current peak).

## R3. Per-point downsampling

- **Decision**: keep each point when `rng.random() < f` (`numpy.random.default_rng()`
  without seed). For cubes, a draw per valid voxel of each plane; for snapshots, one
  boolean mask over all particles, drawn in chunks of 2^24 so the draw itself costs
  N bytes, not 8·N. Fraction ≥ 1 (or none) draws nothing.
- **Rationale**: same per-point probability as `DataFrame.sample(fraction)` today;
  works on streams; no sparse plane is emptied by rounding. Decided with the user.
- **Alternatives**: exact count per plane (rounding empties sparse planes); a global
  exact sample (needs all points first).

## R4. Thresholds while reading

- **Decision**: FITS: apply the existing `filter_dataframe` to each plane's frame
  after the draw. Snapshots: apply it once to the final, already downsampled frame.
- **Rationale**: same inclusive `is_between` semantics and dtype handling as today;
  filtering is row-wise, so per plane equals whole-table. Downsampling before or after
  filtering is equivalent for independent per-point draws.

## R5. Releasing snapshot fields

- **Finding** (probes on real files): Gadget HDF5 (`GadgetHDFSnap`) loads one field at
  a time; Tipsy (`TipsySnap`) loads every field at the first access. `del sim[key]` on
  a family view refuses global arrays ("Cannot delete global simulation property from
  sub-view"); `del sim.ancestor[key]` releases them (RSS drops by the field's size).
  `x`, `y`, `z` are views of `pos`; `vel-0..2` are views of `vel`.
- **Decision**: map each variable to its source array (`x/y/z` → `pos`, `name-i` →
  `name`), read components of the same source consecutively, and release the source
  when the next variable uses another one: try the family view, then the ancestor.
- **Rationale**: peak becomes one source array plus what is kept. Tipsy keeps its
  load-time peak (out of scope: needs another reader); its fields are still released.

## R6. Known files

- **Decision**: in project creation and file replace, read only paths with no `File`
  row; `add_files_to_project` already reuses the row, and `add_histos_to_file` then
  only receives the new files, so stored histograms are no longer overwritten.
- **Rationale**: decided with the user (option A). A changed file is not detected:
  it needs a stored fingerprint (schema change).
