# Tasks: Processing jobs that are safe, bounded and checked

**Input**: Design documents from `specs/001-processing-jobs/`
**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/processing.md

**Tests**: included. The constitution requires a regression test for every bug fix,
and each one is run once against the previous code to prove it catches the bug.

## Format: `[ID] [P?] [Story] Description`

## Phase 1: Setup

- [X] T001 Record the baseline: full suite green in the container (quickstart.md §1)

## Phase 2: Foundational

- [X] T002 Change `ProcessJobService._run_file_processing(job_id, project_id, file_id)` to read the settings itself with `FileService(session).get_file` in its own `SessionLocal()` session, inside the `try`, so a missing file or project ends the job in error (research.md R3); update the `TestFailedProcessing` callers in tests/test_jobs.py to stub the settings read in api/services/job.py

**Checkpoint**: suite green, behaviour unchanged except settings are read at start.

## Phase 3: User Story 1 - Result always matches the settings (P1) 🎯 MVP

**Goal**: no corrupt result, no result built from old settings.

**Independent Test**: duplicate request returns the same job; a settings change during a job ends it in error and leaves the file unprocessed.

### Tests

- [X] T003 [P] [US1] Test: a second `POST .../process` while a job for the same pair is `pending` or `processing` returns the same `job_id` and creates no row, in tests/test_jobs.py (data-model.md `ProcessJob.project_id`, `ProcessJob.file_id`, `ProcessJob.status`)
- [X] T004 [P] [US1] Test: the temporary path contains the job id, so two jobs never share it, in tests/test_jobs.py
- [X] T005 [P] [US1] Test: settings changed between start and the end-of-job check → job `error` with the "settings changed" message, link not processed, no final file, temp removed, in tests/test_jobs.py (data-model.md `FileProjectLink.processed`, `ProcessJob.error`)
- [X] T006 [P] [US1] Test: settings changed before the job starts → job uses the new settings and ends `done`, in tests/test_jobs.py

### Implementation

- [X] T007 [US1] Merge duplicates in `start_file_processing`: return the id of an existing `pending`/`processing` job for the pair (research.md R2) in api/services/job.py
- [X] T008 [US1] Per-job temporary path `f"{result_path}.{job_id}.tmp"` (research.md R5) in api/services/job.py
- [X] T009 [US1] End-of-job check: update the link and flush, re-read the settings in the same session, compare `downsampling` and `variables` with those used; equal → `os.replace` and commit; different → rollback, discard temp, raise with the contract message (research.md R4, contracts/processing.md) in api/services/job.py

**Checkpoint**: US1 tests pass; T003–T005 fail on the previous code.

## Phase 4: User Story 2 - Bounded queue (P2)

**Goal**: at most `API_MAX_JOBS` jobs processing; the rest `pending`.

**Independent Test**: six submissions with the default never have two `processing` at once and all finish.

### Tests

- [X] T010 [P] [US2] Test: with the semaphore at 1 slot, jobs submitted together never overlap (record concurrent entries in a stubbed `process_data`), all end `done`, and a failing job does not block the next, in tests/test_jobs.py
- [X] T011 [P] [US2] Test: `API_MAX_JOBS` parsing — unset → 1, "2" → 2, "0"/"-1"/"x" → 1, in tests/test_jobs.py

### Implementation

- [X] T012 [US2] Module-level `BoundedSemaphore(_max_jobs())` held by `_run_file_processing` while it processes (research.md R1) in api/services/job.py
- [X] T013 [US2] Document `API_MAX_JOBS` next to `API_HOST`/`API_PORT` in README.md and docker-compose.yml

**Checkpoint**: US2 tests pass; T010 fails on the previous code.

## Phase 5: User Story 3 - Fail at once when no usable result (P3)

**Goal**: missing axes refused at request time; oversize result never written.

**Independent Test**: request without y axis → 422 `MISSING_AXES`, no job row; frame over the limit → `DataProcessingError`, no file.

### Tests

- [X] T014 [P] [US3] Test: no selected x/y/z → 422 `MISSING_AXES` with `context.missing_axes`, no job created; axis flag on an unselected variable counts as missing, in tests/test_errors.py (real `get_session`)
- [X] T015 [P] [US3] Test: `write_datapack` refuses 0 columns and `MAX_ROWS + 1` rows before creating the file, accepts exactly `MAX_ROWS` (checked without allocating: stub `df.height`), in tests/test_datapack.py

### Implementation

- [X] T016 [US3] `MissingAxesError(missing_axes)` → 422 `MISSING_AXES` in api/error_handlers.py
- [X] T017 [US3] Axis check in `start_file_processing` before creating the job (research.md R6) in api/services/job.py
- [X] T018 [US3] `MAX_ROWS` and the column/row checks at the top of `write_datapack` with the contract message (research.md R7) in api/datapack.py

**Checkpoint**: US3 tests pass and fail on the previous code.

## Phase 6: Polish

- [X] T019 Run the full suite; run the new tests against the previous commit's `api/` and confirm they fail
- [X] T020 Memory probe: three simultaneous jobs on a synthetic FITS cube, old vs new, record peak RSS in plan.md (quickstart.md §2)
- [X] T021 Check that Unity shows the 422 detail when processing starts (`ProjectManager.StartFileProcessing`/`ProcessFile` → `ReportError`): shown as a toast with the raw JSON body (`APIManager.DescribeError`); job errors arrive as plain text. No client change required
- [X] T022 Tick these tasks and commit spec, plan and code on `audit_fixes`

## Dependencies & Execution Order

- T001 → T002 → US1, US2, US3. The stories touch the same file (api/services/job.py), so implementation is sequential: US1 → US2 → US3. Test tasks marked [P] within a story can be written together.
- US3's datapack part (T015, T018) is independent of job.py and can go in any order.

## Implementation Strategy

MVP is US1 (correct results). US2 then removes the memory risk; US3 improves feedback. Each phase ends with the suite green and its tests proven against the old code.
