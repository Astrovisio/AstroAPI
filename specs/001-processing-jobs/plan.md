# Implementation Plan: Processing jobs that are safe, bounded and checked

**Branch**: `audit_fixes` | **Date**: 2026-12-03 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/001-processing-jobs/spec.md`

## Summary

Audit findings S4, S5 and S13. Processing jobs today start one unbounded thread each,
snapshot the file settings at request time, share one temporary path per
(project, file), and write any datapack whatever its size or columns. The fix:

- a module-level `BoundedSemaphore` sized by `API_MAX_JOBS` (default 1) around the
  job threads;
- a duplicate request returns the active job (`pending`/`processing`) for the same
  (project, file);
- the job reads the settings when it starts and, before marking the link processed,
  re-reads them under the SQLite write lock; a difference fails the job and drops its
  result;
- one temporary file per job (`...processed.avd.<job_id>.tmp`);
- x/y/z selected is checked at request time (422); the row and column limits are
  checked in `write_datapack`, the single place every datapack goes through.

## Technical Context

**Language/Version**: Python 3.10

**Primary Dependencies**: FastAPI, SQLModel/SQLAlchemy (SQLite), polars, numpy; stdlib
`threading`

**Storage**: SQLite `data/astrovisio_files/prod.db`; datapacks in `data/astrovisio_files/`

**Testing**: pytest in the `astroapi:latest` container (`API_TEST=1`)

**Target Platform**: Linux container (docker compose), single uvicorn process

**Project Type**: web service (local, single user)

**Performance Goals**: total processing time for a batch no worse than today; a
request without axes answered without queueing

**Constraints**: container RAM budget; no schema change; Unity client unchanged

**Scale/Scope**: up to 6 simultaneous requests from the BotManager; datasets of
10^8–10^9 values

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Status |
|---|---|
| I. Memory budget: bounded concurrency, peak stated and measured | Pass: this is the feature. See Memory & File-Size Impact |
| II. Datapack never exceeds client limits; at least one column | Pass: checked in `write_datapack` before the header is written |
| II. One processed file per (project, file), temp + `os.replace` | Pass: temp path becomes per job, final path unchanged |
| III. One commit per request; no file side effect before the commit | Pass: the duplicate check and the job row share the request's single commit. The job's `os.replace` happens inside the transaction that marks the link, and only when the settings still match |
| III. `processed = true` means result from current settings | Pass: enforced by the end-of-job comparison (FR-003) |
| IV. Bounded queue; second job rejected or merged; no stale processed flag | Pass: semaphore, merge, comparison. The spec's first wording ("both run, last wins") violated this and was revised to merge |
| IV. Startup reconciliation of `pending`/`processing` | Pass: unchanged; queued jobs lost on restart become `error` |
| V. Client errors are `APIException` 4xx; x/y/z checked before processing | Pass: new `MissingAxesError` (422) |
| VI. No new dependency, no single-implementation abstraction | Pass: stdlib semaphore, no wrapper class |
| Stack: status codes are a contract | Pass: Unity treats any non-2xx as an error and shows its detail; 422 is new but needs no client change |

No violations. Post-design re-check: unchanged.

## Memory & File-Size Impact

- Per job: unchanged. Peak P(job) = the processing peak measured in the audit (FITS
  ≈ 7.1× the cube, particles ≈ 2.7× the snapshot) plus one float32 column while
  writing (`4·N` bytes).
- Server: before, peak = Σ P over all simultaneous requests (up to 6 from the
  BotManager). After, peak = Σ P over the `API_MAX_JOBS` largest concurrent jobs;
  with the default 1, peak = max P.
- Disk: one temporary file per running job (≤ `API_MAX_JOBS` at a time), removed on
  error. A job over the row limit writes nothing.
- Measure: RSS probe of 3 simultaneous jobs on a synthetic dataset of known size,
  old code vs new, with `_RJEM_MALLOC_CONF=dirty_decay_ms:0,muzzy_decay_ms:0`
  (see [quickstart.md](quickstart.md)). Expected: new ≈ 1/3 of old.
- Measured (2026-12-03, three `process_data` runs on one synthetic FITS cube, peak RSS
  over baseline):

  | Cube | Before (3 threads free) | After (`API_MAX_JOBS=1`) |
  |---|---|---|
  | 16 MB (160³) | 245–249 MB | 146 MB |
  | 108 MB (300³) | 1342 MB | 644 MB |

  After ≈ one job's peak (≈ 6× the cube). Before is ≈ 2× rather than 3×: the three
  peaks only partly overlap, and they overlap more as files grow.

## Project Structure

### Documentation (this feature)

```text
specs/001-processing-jobs/
├── spec.md
├── plan.md              # this file
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/
│   └── processing.md
├── checklists/requirements.md
└── tasks.md             # /speckit-tasks
```

### Source Code (repository root)

```text
api/
├── datapack.py          # MAX_ROWS, column/row checks in write_datapack
├── error_handlers.py    # MissingAxesError (422)
└── services/job.py      # semaphore, merge, settings read at start, end-of-job check, per-job temp
tests/
├── test_jobs.py         # queue, merge, stale settings, per-job temp, axes
└── test_datapack.py     # limits
```

**Structure Decision**: existing single-project layout; no new module.

## Complexity Tracking

No violations to justify.
