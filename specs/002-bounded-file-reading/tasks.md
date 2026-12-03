# Tasks: Reading data files with bounded memory

**Input**: Design documents from `specs/002-bounded-file-reading/`
**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/processed-result.md

**Tests**: included. Equivalence with the previous code is the core requirement
(FR-001, FR-005), so tests compare against a brute-force reference built from the
definition in research.md R1, and quickstart.md §2 compares old and new code on real
files.

## Format: `[ID] [P?] [Story] Description`

## Phase 1: Setup

- [X] T001 Record the baseline: full suite green; extract the current `src/` to the scratchpad as the "previous code" for quickstart.md §2–3
- [X] T002 Memory probe script (RssAnon/RssFile sampler, quickstart.md §3) in the scratchpad; record the "before" peaks for FITS statistics, FITS processing (f = 1.0, 0.1), Gadget HDF5 statistics and processing

## Phase 2: Foundational

- [X] T003 `fits_planes(path)` in src/loaders.py: open the cube memory-mapped, refuse an axis longer than 65,536 with `DataProcessingError`, yield per plane z the native-byte-order plane `data[:, z, :]` and its valid mask (≠ 0, not NaN) (research.md R1)
- [X] T004 `release(sim, key)` in src/loaders.py: delete the array from the family view, else from `sim.ancestor` (research.md R5)
- [X] T005 `keep_mask(n, fraction, rng)` in src/processors.py: `None` for fraction None or ≥ 1, else a boolean mask drawn in chunks of 2^24 (research.md R3)

**Checkpoint**: suite green, nothing uses the helpers yet.

## Phase 3: User Story 1 - Processing a large file does not run out of memory (P1) 🎯 MVP

**Goal**: processing holds the kept points plus one plane or one source array.

**Independent Test**: the processed frame without downsampling equals the reference; with f < 1 it is a subset of it of about f·N rows.

### Tests

- [X] T006 [P] [US1] Test: FITS processing at f = 1.0 equals the brute-force reference (data-model.md processed result: columns, `UInt16` types, native value type, row order) on a cube with zeros, NaN, inf, big-endian data, and with thresholds on x and value, in tests/test_readers.py
- [X] T007 [P] [US1] Test: FITS processing at f = 0.5 returns a subset of the f = 1.0 rows in the same order, with a count within 5σ of f·N; a cube of one-point planes is not emptied, in tests/test_readers.py
- [X] T008 [P] [US1] Test: snapshot processing (in-memory pynbody snapshot) keeps particle order and Float32 at f = 1.0; at f = 0.5 every kept row is a whole particle (columns consistent with each other); thresholds applied, in tests/test_readers.py
- [X] T009 [P] [US1] Test: `keep_mask` returns None at 1.0 and None, and a mask of length n otherwise; replace `TestDownsample` in tests/test_processors.py

### Implementation

- [X] T010 [US1] `fits_to_dataframe(file, progress_callback)` in src/processors.py: per plane from `fits_planes`, `nonzero(valid.T)`, draw, `filter_dataframe`, `pl.concat(rechunk=False)`; keep the empty-result schema (research.md R1, R3, R4)
- [X] T011 [US1] `pynbody_to_dataframe` in src/processors.py: keep-mask once, selected variables grouped by source array, components read consecutively, `release` when the source changes, Float32 (research.md R5)
- [X] T012 [US1] `convertToDataframe` in src/processors.py: thresholds for snapshots once at the end; remove `downsample_dataframe`

**Checkpoint**: US1 tests pass.

## Phase 4: User Story 2 - Creating a project does not run out of memory (P2)

**Goal**: statistics without the FITS table; snapshot fields released.

**Independent Test**: `get_file_stats` equals the brute-force reference on synthetic cubes.

### Tests

- [X] T013 [P] [US2] Test: FITS `get_file_stats` equals the reference (thresholds, histogram bins and counts, `total_points`, skipped) on float32 big-endian with NaN/inf/zeros and on int16; a cube with no valid voxel raises `DataProcessingError`, in tests/test_readers.py (data-model.md `File.total_points`, `Variable.thr_min`, `Variable.thr_max`)
- [X] T014 [P] [US2] Test: an axis longer than 65,536 raises `DataProcessingError` without reading the data, in tests/test_readers.py

### Implementation

- [X] T015 [US2] Streaming FITS statistics in src/gets.py: pass 1 counts per x/y/z index and finite min/max, pass 2 value histogram per plane; x/y/z histograms with weights (research.md R2)
- [X] T016 [US2] Snapshot statistics in src/gets.py: `release` each source array after its statistics, `pos` after z

**Checkpoint**: US2 tests pass.

## Phase 5: User Story 3 - A file already known is not read again (P3)

**Goal**: known paths reuse their stored description.

**Independent Test**: second project with the same path does not call the reader.

### Tests

- [X] T017 [US3] Test: creating P2 with P1's path calls the reader with no path, P2's variables, `total_points` and histograms equal P1's; a replace adding a known path does not read it, in tests/test_projects.py (data-model.md `File.path`)

### Implementation

- [X] T018 [US3] Read only paths without a `File` row in `create_project` and `replace_project_files`, in api/services/project.py (research.md R6)

**Checkpoint**: US3 test passes and fails on the previous code.

## Phase 6: Polish

- [X] T019 Equivalence on real files, old vs new `src/` (quickstart.md §2): FITS files and snapshots in the data volume, statistics and f = 1.0 processing
- [X] T020 Memory probe "after" (quickstart.md §3); record before/after in plan.md; check spec SC-001…SC-003
- [X] T021 Full suite; tick tasks; mark spec Implemented; commit on `audit_fixes`

## Dependencies & Execution Order

- T001–T002 → T003–T005 → US1 → US2 → US3 → Polish. US1 and US2 share src/loaders.py helpers, US2 and US1 touch different modules after that; US3 is independent of both and could go first.
- Test tasks marked [P] are in the same file but independent; written together before their implementation.

## Implementation Strategy

MVP is US1 (processing, the larger and repeated cost). US2 removes the creation peak; US3 removes repeated reads. Each phase ends with the suite green.
