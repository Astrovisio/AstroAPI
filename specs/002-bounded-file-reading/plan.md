# Implementation Plan: Reading data files with bounded memory

**Branch**: `audit_fixes` | **Date**: 2026-12-03 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/002-bounded-file-reading/spec.md`

## Summary

Audit findings S6 and S7. File statistics and processing build whole-file tables
(FITS through `astropy.Table` → pandas → polars → `concat`; snapshots keep every
field in the pynbody cache), so peaks are 7–9× a cube and 2.7× a snapshot. The fix:

- one FITS plane at a time from the memory-mapped cube, shared by statistics and
  processing; statistics in two streaming passes, no table;
- processing applies a per-point downsampling draw and the thresholds to each plane;
- snapshots: one keep-mask drawn before reading, one source array at a time, released
  from the pynbody cache before the next;
- known paths are not read again at project creation or file replace.

## Technical Context

**Language/Version**: Python 3.10

**Primary Dependencies**: numpy, polars, astropy (`fits` memmap), pynbody; no new one

**Storage**: SQLite (unchanged schema); datapacks in `data/astrovisio_files/`

**Testing**: pytest in `astroapi:latest`; equivalence and memory probes against the
previous `src/` with real files from the data volume

**Target Platform**: Linux container, single uvicorn process, `API_MAX_JOBS` = 1

**Project Type**: web service (local, single user)

**Performance Goals**: peaks in spec SC-001…SC-003; processing time not worse

**Constraints**: identical statistics and undownsampled results; Unity unchanged

**Scale/Scope**: cubes and snapshots of 10^8–10^9 values

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Status |
|---|---|
| I. Columnar data, no per-point Python | Pass: numpy masks and `nonzero`, polars frames per plane |
| I. Read one array / one plane at a time, released; no whole copy of memory-mapped FITS | Pass: this is the feature (R1, R5) |
| I. No full-frame copy without need | Pass: `pl.concat(..., rechunk=False)` of already-reduced planes; no whole-frame sample or clone |
| I. Peak stated as f(N, C) and measured | Pass: see Memory & File-Size Impact |
| II. Datapack unchanged, limits enforced | Pass: `write_datapack` untouched |
| III. One commit per request | Pass: known-file reuse only removes reads |
| V. Client errors are 4xx | Pass: axis > 65,536 raises `DataProcessingError` |
| VI. `src/` independent of services; no new dependency; no dead code | Pass: helpers in `src/loaders.py`; `downsample_dataframe` removed with its tests |
| Stack: client contract | Pass: no HTTP or format change (contracts/processed-result.md) |

No violations. Post-design re-check: unchanged.

## Memory & File-Size Impact

Notation: cube with V voxels in P planes of V/P voxels, b bytes per voxel; K kept
points; snapshot with N particles, source arrays of 8·N (scalar) or 24·N (vector)
bytes, C selected columns, kept fraction f.

| Operation | Before (peak, anonymous RAM) | After |
|---|---|---|
| FITS statistics | ≈ 8.7·V·b (audit) | ≈ 30·V/P (one plane: mask, indices, values) |
| FITS processing | ≈ 7.1·V·b (audit) | ≈ 10·K (x, y, z u16 + value) + 4·K (one column while writing) + 30·V/P |
| Snapshot statistics | all fields resident (≈ 2.7× file) | one source array + its finite copy (≈ 16·N, 48·N for vectors) + `pos` (24·N) |
| Snapshot processing | all selected fields + float32 copies + sample copy | `pos` + one source array + N (mask) + 4·f·N·C |

Memory-mapped cube pages count as `RssFile` (page cache, reclaimable) and are not
part of the budget. Tipsy snapshots load every field at the first access, so their
statistics peak stays the file's size (R5). Disk: unchanged. Concurrency: one job at
a time (`API_MAX_JOBS` = 1, feature 001).

Measured (2026-12-03, `RssAnon` peak over baseline, `_RJEM_MALLOC_CONF` decay 0,
`process_data` without the datapack write; synthetic 300³ float32 cube = 108 MB,
24.1 M valid voxels; Gadget HDF5 gas snapshot of 6.0 M particles, 738 MB, x/y/z + 3
scalars):

| Operation | Before | After | Time before → after |
|---|---|---|---|
| Cube statistics | 549 MB (5.1× cube) | 2 MB | 13.0 s → 5.5 s |
| Cube processing, f = 1.0 | 366 MB | 241 MB (= the result: 10 B × 24.1 M) | 11.8 s → 3.3 s |
| Cube processing, f = 0.1 | 480 MB | 26 MB | 11.8 s → 3.1 s |
| Snapshot statistics | 628 MB | 190 MB | 4.2 s → 4.9 s |
| Snapshot processing, f = 1.0 | 207 MB | 138 MB | 0.7 s → 0.6 s |
| Snapshot processing, f = 0.1 | 208 MB | 81 MB | 0.7 s → 0.7 s |

Memory-mapped cube pages (`RssFile`) peak at about the cube's size in both versions
and are reclaimable. The audit's 8.7× and 7.1× were measured with a different probe;
these are the old and new code measured the same way. Cube processing without
downsampling is now bounded by the result itself, which any version must hold: SC-001's
"half" for f = 1.0 is not reachable on this cube (241 of 366 MB, 66%) and was revised
in spec.md. Equivalence (quickstart.md §2): statistics and f = 1.0 results identical,
value for value, on the synthetic cube, 3 FITS files and 3 snapshots (Gadget HDF5
single- and multi-family, Tipsy).

## Project Structure

### Documentation (this feature)

```text
specs/002-bounded-file-reading/
├── spec.md
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/processed-result.md
├── checklists/requirements.md
└── tasks.md
```

### Source Code (repository root)

```text
src/
├── loaders.py      # fits_planes(): valid voxels per plane; release(): drop a pynbody array
├── gets.py         # streaming FITS statistics; snapshot fields released
└── processors.py   # per-plane FITS processing; snapshot keep-mask; keep_mask()
api/services/
└── project.py      # read only unknown paths (create, replace)
tests/
├── test_readers.py     # FITS stats/processing vs brute-force reference, draws, snapshots
└── test_processors.py  # downsample tests replaced
```

**Structure Decision**: existing layout; scientific I/O stays in `src/`.

## Complexity Tracking

No violations to justify.
