# AstroAPI Constitution

## Core Principles

### I. Memory Budget First (NON-NEGOTIABLE)

AstroAPI turns HDF5 snapshots and FITS cubes with 10^8–10^9 values into datasets for the
Astrovisio client, inside a container with a fixed RAM budget. An out-of-memory kill takes
down every running job, so every change on the data path MUST preserve these rules:

- Point data MUST stay in columnar arrays (numpy / polars), never in Python objects per
  point: no `to_list()`, `rows()`, `iter_rows()`, `to_dicts()` or Python loops over points.
- Sources MUST be read incrementally: one array/variable (HDF5) or one plane (FITS) at a
  time, released before the next one (`del`, no reference left in caches such as the pynbody
  `SimSnap`). Memory-mapped FITS data MUST NOT be copied whole (e.g. through `astropy.Table`).
- No full-frame copy without need: no-op transforms are skipped (downsampling 1.0), filters
  are combined into one expression, and whole-frame `clone()`, `unique()` or `concat` need
  a written justification.
- Concurrency multiplies peaks: ingestion and processing MUST run with bounded concurrency
  (default: one heavy operation at a time), whatever the client sends; the client batches
  several jobs at once.
- Every plan touching data MUST state the peak (not steady-state) RAM of the operation as a
  function of N (points or voxels) and C (columns), e.g. "peak 4·N·C + 4·N bytes", and
  measure it on a synthetic dataset of known size.

Rationale: a second copy of a dataset is the difference between finishing a job and losing
the container; peaks, not averages, decide it.

### II. Compact Data Formats & Small Files

- Processed point data MUST be served only as the binary `AVD1` datapack
  (`api/datapack.py`): little-endian float32, column-major, written one column at a time and
  streamed with `FileResponse`. JSON and msgpack MUST NOT carry point data; a payload MUST NOT
  be read whole into memory to answer a request.
- `AVD1` is a contract with Astrovisio `Assets/_Astrovisio/Scripts/Data/DataPackReader.cs`.
  Any change to its layout or limits MUST land in lockstep in both repositories, MUST change
  the magic/version so stale payloads fail with a clear error, and MUST update
  `tests/test_datapack.py` and the startup invalidation (`invalidate_incompatible_results`).
- The server MUST NOT produce a datapack the client cannot load: at least one column, and at
  most 536,870,911 rows (one column must fit a .NET array under 2 GiB). Violations fail the
  job with an actionable message before anything is written.
- Metadata (projects, files, variables, histograms, render settings) travels as JSON;
  histograms are fixed-size (50 bins) and stored in SQLite.
- Disk is budgeted like RAM: exactly one processed file per (project, file) under
  `data/astrovisio_files/`, written to a temporary path and moved with `os.replace`. Every
  code path that drops its reference (file edit, file removal, project deletion) MUST delete
  the file.
- Datasets, databases (`*.db`), processed files and the `data/` volume MUST NOT be committed
  or copied into the Docker image.

Rationale: file size drives processing time, disk use, transfer time and the client's peak
memory while parsing.

### III. Consistent State, Reads Never Write

- One request uses one session and commits once, at the end. No commit inside loops, no
  file-system side effect before the commit that makes it consistent.
- Reads MUST NOT commit. The only documented exception is `Project.last_opened`, written once
  after every read of the request has finished.
- Deletes MUST remove everything that depends on the deleted row (variable configs, render
  settings, histograms, links, orphan files, processed files). No orphan may survive its
  parent: SQLite reuses ids, so an orphan silently becomes another entity's data.
- Invariants the server owns:
  - `processed = true` means the link points to an existing `AVD1` file produced from the
    link's current settings.
  - Editing a file (`PUT .../file/{id}`) invalidates its processed file, render settings and
    noise.
  - Render settings exist only for selected variables.
  - A duplicated project reproduces the source's file order, downsampling and variable
    configs.

### IV. Bounded, Observable Background Jobs

- Processing MUST run as a `ProcessJob` outside the request, with its own sessions, never
  sharing ORM instances with a request.
- Job lifecycle: `pending → processing → done | error`. Progress is monotonic in [0, 1] and
  terminal states set it to 1.0. A failed job stores an actionable message and logs the
  traceback.
- Jobs MUST be queued with bounded concurrency. A second job for the same (project, file)
  MUST be rejected or merged with the running one. A job MUST NOT mark a result processed if
  the file's settings changed after it started.
- On startup, interrupted jobs are failed and missing or incompatible payloads are marked
  unprocessed (`reconcile_interrupted_jobs`, `invalidate_incompatible_results`).
- uvicorn runs one process without reload: processing threads live in that process.

### V. Fail Loud, With Actionable Errors

- Every error a client can trigger MUST be an `APIException` subclass rendered as
  `{"error_code", "detail", "context"}` with its 4xx status. Unexpected errors return 500
  with a generic message and the full traceback in the server log. Dependencies MUST NOT
  rewrap exceptions (no `except Exception` around a `yield`).
- A missing project, file, link, render setting or job returns 404, never an
  `AttributeError`/`TypeError` 500 and never 200 with an error body. Changing a status code
  the client relies on is a contract change (see Technology Stack).
- Input is validated at the boundary (Pydantic): file extensions case-insensitively and with
  one shared helper, downsampling in (0, 1], `thr_min_sel ≤ thr_max_sel`, at most one
  variable per axis, and x/y/z selected before processing starts.
- Data edge cases MUST NOT be silent: zero is a valid threshold (`is not None`, never
  truthiness); all-NaN variables, ignored particle families or out-of-range axes produce an
  explicit error or a logged, documented skip, never wrong data.

### VI. Python Project Conventions

- Layout: `api/routes` (thin HTTP handlers), `api/services` (business logic per entity,
  constructed with a `Session`), `api/models` (SQLModel tables in `db.py`; DTOs named
  `*Base/*Create/*Read/*Update`), `api/datapack.py` (wire format), `src/` (scientific I/O:
  loaders, statistics, processors). `src/` MUST NOT depend on routes, services or sessions.
- Python 3.10; dependencies managed with uv (`uv.lock` committed, `uv sync --frozen`).
  Test and tooling packages belong in a dev group, not in the runtime image.
- Formatting with black + isort (`--profile black`) via pre-commit; Conventional Commits
  (`feat|fix|docs|refactor|test|ci(scope): ...`).
- Comments explain *why* (memory, format, consistency decisions). No dead code, no
  commented-out code, no test doubles in production modules.
- Simplicity: no abstraction with a single implementation, no new dependency where the
  standard library, numpy or polars suffice (YAGNI).

## Technology Stack & Constraints

- Python 3.10, FastAPI, SQLModel/SQLAlchemy on SQLite (`data/astrovisio_files/prod.db`),
  polars + numpy, astropy (FITS), pynbody (HDF5/Gadget), uv.
- Runs in Docker (`python:3.10-slim`) via docker compose, volume
  `${VOLUME_SOURCE}/astrodata:/app/data`, port 8000. Linux only: pynbody → posix-ipc does not
  build on Windows, so tests run in CI or in a container.
- Single-user local service without authentication: the port MUST be published on localhost
  only (`127.0.0.1:8000:8000`).
- The only client is Astrovisio (Unity), through `APIEndpoints.cs` / `APIManager.cs`. Routes,
  status codes, payload shapes and `AVD1` are a contract: a change lands with the matching
  client change.
- Schema is created with `SQLModel.metadata.create_all` (no migrations). Schema changes
  MUST be additive and ship with an upgrade path (startup migration or an explicit reset
  note in README and release notes); a column added silently breaks existing databases.

## Development Workflow & Quality Gates

- Work happens on feature branches merged through PRs; small, focused commits.
- `pytest` (CI: `.github/workflows/test_on_push.yml`, `API_TEST=true`) MUST pass. At least
  the error-contract tests MUST run through the real `get_session` dependency: an override
  must not hide error handling.
- Every bug fix ships with a regression test, as `tests/test_read_isolation.py` and
  `tests/test_jobs.py` do.
- Plans (`/speckit-plan`) touching data MUST include a **Memory & File-Size Impact** section:
  peak RAM and disk as functions of N and C, the concurrency assumed, and the measured peak
  (RSS probe on a synthetic dataset) before and after.
- Changes to `AVD1` or to any endpoint used by the client MUST reference the matching
  Astrovisio change in the PR.

## Governance

This constitution supersedes other practices. Every spec, plan and PR MUST be checked
against it; violations need an explicit, written justification in the plan's complexity
tracking, or the change is rejected.

Amendments are made via `/speckit-constitution`, reviewed in a PR, and versioned with
semantic versioning: MAJOR for removing/redefining a principle, MINOR for adding a principle
or materially expanding guidance, PATCH for wording fixes. `README.md` remains the runtime
setup guide; the client-side rules live in the Astrovisio constitution.

**Version**: 1.0.0 | **Ratified**: 2026-12-01 | **Last Amended**: 2026-12-01
