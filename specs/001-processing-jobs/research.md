# Research: Processing jobs that are safe, bounded and checked

## R1. Bounded concurrency

- **Decision**: one module-level `threading.BoundedSemaphore(N)`, N from `API_MAX_JOBS`
  (invalid or < 1 → 1). Each request still starts a daemon thread, which waits on the
  semaphore with its row `pending` and switches to `processing` once it holds a slot.
- **Rationale**: stdlib, a few lines. Waiters are served in arrival order (CPython's
  `Condition` wakes waiters FIFO). Threads stay daemon, so stopping the server does
  not wait for the queue: interrupted jobs are failed at the next startup as today.
- **Alternatives**: `ThreadPoolExecutor(max_workers=N)` (first choice in the plan; its
  workers are not daemon and the interpreter drains the whole queue on exit, so
  `docker stop` would hang until killed); a process pool (memory isolation, but
  pickling and own sessions, heavier); an external queue (new dependency).

## R2. Duplicate requests

- **Decision**: merge. In the request, look up a `ProcessJob` for the same
  (project, file) in `pending` or `processing`; if found, return its id.
- **Rationale**: constitution IV requires reject or merge. Merge needs no client
  change (Unity polls whatever id it gets) and is safe because the job reads the
  settings at start (R3) and fails if they change while it runs (R4).
- **Alternatives**: run both, last wins (first choice in discussion; violates IV);
  reject with 409 (Unity would show an error for a harmless case).
- **Residual race**: two requests checking at the same instant can both create a
  job. Harmless: each job has its own temporary file (R5) and both produce the same
  result. Not worth a lock.

## R3. Settings read at job start

- **Decision**: the worker calls `FileService(session).get_file(project_id, file_id)`
  in its own session when it starts. The request still validates that the file is
  in the project and has its axes (R6), so the client gets 404/422 at once.
- **Rationale**: with a queue, the gap between request and start can be minutes.

## R4. Settings changed while running

- **Decision**: after writing the temporary file, open a session, update the link
  (`processed = True`, `processed_path`) and flush: SQLite takes its write lock, so a
  concurrent `PUT .../file/{id}` waits. Re-read the settings in the same transaction
  and compare `downsampling` and `variables` with those used. Equal → `os.replace`
  temp → final, commit. Different → roll back, delete temp, job `error`:
  "The file settings changed while it was being processed. Process it again."
- **Rationale**: no schema change (no version column), and the comparison and the
  flag write cannot interleave with an edit. The previous result is not overwritten
  by a stale one: the edit already deleted it.
- **Alternatives**: version or `updated_at` column on the link (schema change,
  depends on S15); compare without the lock (window between compare and commit).

## R5. Temporary path per job

- **Decision**: `f"{result_path}.{job_id}.tmp"`.
- **Rationale**: one line; makes overlapping writes impossible even with
  `API_MAX_JOBS > 1` or the residual race in R2.

## R6. Axis check

- **Decision**: at request time, each of x, y, z needs a variable that is both
  `selected` and flagged for that axis; otherwise `MissingAxesError` (422,
  `MISSING_AXES`, context lists the missing axes). No job is created.
- **Rationale**: only selected variables become columns, so an axis on an unselected
  variable is a missing column (what Unity's `FindAxisProblem` reports after
  downloading).

## R7. Row and column limits

- **Decision**: `MAX_ROWS = 536_870_911` in `api/datapack.py`; `write_datapack` raises
  `DataProcessingError` before opening the file when `df.height > MAX_ROWS` or
  `df.width == 0`, with the row count, the limit and "raise downsampling or narrow the
  thresholds".
- **Rationale**: one place every datapack passes through; constitution II puts the
  limit with the format. The job's `except` stores the message.
