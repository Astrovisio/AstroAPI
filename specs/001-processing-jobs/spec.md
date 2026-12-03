# Feature Specification: Processing jobs that are safe, bounded and checked

**Feature Branch**: `audit_fixes`

**Created**: 2026-12-03

**Status**: Implemented

**Input**: User description: "Processing jobs: safe, bounded and checked. (S4) Two jobs on the same project file must never corrupt the result: each job writes its own temporary file; the last one to finish wins. [Revised in planning: a duplicate request is merged with the active job, per constitution IV.] A job reads the file settings when it actually starts running, not when it was requested; if the settings change while it runs, the job ends in error ("settings changed, process again") and the file is not marked processed. (S5) Jobs run through a queue with a bounded number of workers, default 1, configurable with the API_MAX_JOBS environment variable; queued jobs stay "pending". (S13) A process request for a file with no x, y or z axis selected is rejected at once with 422; a job whose result would exceed the client limit of 536,870,911 rows (one float32 column must stay under 2 GB) ends in error with a clear message before any datapack is written. No database schema change. Unity client unchanged."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - The processed result always matches what the user asked for (Priority: P1)

A researcher processes a file, then the viewer loads the result. The result is never
corrupt, and it is never built from settings other than the ones the file had when
processing ran. If two processing requests for the same file overlap, or the user
changes the file's settings while it is being processed, the user either gets a
correct result or a clear message telling them to process again.

**Why this priority**: A corrupt or stale result is silent data loss: the user looks
at the wrong points and does not know it. Every other improvement is worthless if
the result cannot be trusted.

**Independent Test**: Request processing twice for the same file while the first job
waits; both answers carry the same job, and the result served afterwards is a valid
file. Change the file's thresholds while a job
runs; that job ends in error and the file is not marked processed.

**Acceptance Scenarios**:

1. **Given** a job for a file that is waiting or running, **When** a second
   processing request for the same file arrives, **Then** the server answers with the
   job already in progress instead of starting another one, and the served result is
   a complete, valid file.
2. **Given** a processing request that waits before it starts running, **When** the
   user changes the file's settings in the meantime, **Then** the job processes the
   settings as they are when it starts.
3. **Given** a job that is running, **When** the user changes the file's settings
   before it finishes, **Then** the job ends in error with the message that the
   settings changed and the file must be processed again, and the file is not
   marked processed with the old result.

---

### User Story 2 - Many processing requests never take the server down (Priority: P2)

The client sends several processing requests together (the batch tool sends up to
six). The server runs at most a configured number of jobs at the same time, one by
default, and keeps the others waiting. Memory use stays that of the running jobs, so
the server is not killed for running out of memory and no work is lost.

**Why this priority**: Running every job at once multiplies the memory peak by the
number of requests. When the server is killed, every job in progress is lost.

**Independent Test**: Send six processing requests together with the default
setting; at no moment does more than one job report it is processing, the others
report they are waiting, and all six eventually finish.

**Acceptance Scenarios**:

1. **Given** the default configuration, **When** six processing requests arrive
   together, **Then** exactly one job is processing at any moment and the others
   are reported as waiting until their turn.
2. **Given** the operator sets the maximum to 2, **When** six requests arrive,
   **Then** at most two jobs are processing at any moment.
3. **Given** a job that fails, **When** the next job is waiting, **Then** the next
   job still runs.

---

### User Story 3 - Processing that cannot produce a usable result fails at once (Priority: P3)

A request that can never give the viewer something to show is refused before any
work is done, or stopped before any large file is written, with a message saying
what to change.

**Why this priority**: Today the user can wait for a long job and a multi-gigabyte
download only for the viewer to refuse the result at the end.

**Independent Test**: Request processing for a file with no x axis selected; the
request is refused at once with a message naming the missing axis. Process a file
whose result would have more rows than the viewer can hold; the job ends in error
naming the limit and no result is written.

**Acceptance Scenarios**:

1. **Given** a file with no variable selected as x, y or z axis, **When** processing
   is requested, **Then** the request is refused at once as invalid input, the
   message names the missing axes, and no job is created.
2. **Given** a file whose processed result would have more than 536,870,911 rows,
   **When** the job runs, **Then** it ends in error with a message giving the row
   count, the limit, and the advice to raise downsampling or narrow the thresholds,
   and no result file is written.

---

### Edge Cases

- A job waiting in the queue when its file or project is removed: it ends in error
  without writing a result.
- A job waiting in the queue when the server restarts: it is lost, as jobs in
  progress are today; the client sees it as failed or never finished.
- The settings change between the request and the job start: not an error, the job
  uses the new settings (Story 1, scenario 2).
- Exactly 536,870,911 rows: accepted; one more row: refused.
- The operator sets the maximum to zero, a negative number or text: the server uses
  the default of 1.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: A processing request for a project file that already has a waiting
  or running job MUST be answered with that job instead of starting a new one. Even
  if two jobs for the same file ever run, they MUST NOT write to the same temporary
  location; the result served is always one complete job's output.
- **FR-002**: A job MUST read the file's processing settings when it starts running,
  not when it was requested.
- **FR-003**: When a job finishes, it MUST compare the settings it used with the
  file's current settings; if they differ, the job MUST end in error with a message
  telling the user that the settings changed and to process again, and MUST NOT mark
  the file processed or replace the existing result.
- **FR-004**: At most N jobs MUST be processing at the same time, where N is set by
  the operator through the `API_MAX_JOBS` environment variable and defaults to 1.
- **FR-005**: Jobs waiting for their turn MUST report the status `pending`.
- **FR-006**: A failed job MUST NOT stop later jobs from running.
- **FR-007**: A processing request for a file with no selected x, y or z axis MUST
  be refused at once as invalid input, naming the missing axes, without creating a
  job.
- **FR-008**: A job whose result would have more than 536,870,911 rows MUST end in
  error before any result is written, with a message giving the row count, the
  limit and how to reduce it.
- **FR-009**: The stored data layout MUST NOT change.
- **FR-010**: The existing client MUST keep working unchanged: the request, status
  and result exchanges keep their current shape.

### Key Entities

- **Processing job**: one request to process one file of one project; has a status
  (pending, processing, done, error), a progress and, on error, a message.
- **File processing settings**: what decides the result: selected variables, axes,
  thresholds and downsampling of a file within a project.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Overlapping requests for the same file start one job, and 0 served
  results are corrupt.
- **SC-002**: A settings change during processing never leaves the file marked
  processed with a result built from the old settings.
- **SC-003**: With six simultaneous requests, peak memory is that of the single
  largest job, not the sum of six.
- **SC-004**: A request without axes is answered in under 1 second, without waiting
  for any processing.
- **SC-005**: A result over the row limit is reported without writing or sending
  any result data.

## Assumptions

- The client already avoids overlapping requests for the same file; overlaps come
  from edge cases (batch run plus a manual click, two client instances, manual calls).
  Merging them with the active job is safe because a job reads the settings when it
  starts and fails if they change while it runs (constitution IV: a second job for
  the same file is rejected or merged).
- Job state stays in memory as today; surviving a restart is out of scope.
- The row limit comes from the client: one column of 32-bit values must fit a 2 GB
  array. Raising it needs a different data layout and is out of scope.
- Processing a file twice costs time, not memory, once jobs run one at a time.
- No database schema change (constitution principle and independence from S15).
