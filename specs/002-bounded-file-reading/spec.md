# Feature Specification: Reading data files with bounded memory

**Feature Branch**: `audit_fixes`

**Created**: 2026-12-03

**Status**: Implemented

**Input**: User description: "Reading data files with bounded memory. (S6) Project creation computes per-variable range, histogram and point count without building the whole point table: FITS cubes are read one plane at a time (x/y/z statistics from per-index counts of valid voxels, value statistics in two streaming passes); particle files drop each field from the loader cache once its statistics are computed. Results (thresholds, histograms, total_points, skipped variables) must be identical to today. A file already known to the server (same path, used by another project) is not read again: the stored variables, point count and histograms are reused. (S7) Processing a FITS cube works one plane at a time: valid voxels (non-zero, not NaN) of each plane are extracted with numpy, downsampled and filtered by the selected thresholds right away, so the full table never exists; output columns, types, row order and axis mapping identical to today. Particle processing decides which particles to keep (downsampling) once, before reading, then reads one selected variable at a time, keeps only those particles as float32, and drops the field from the loader cache. Downsampling becomes a per-point random draw with probability equal to the fraction (statistically identical, total count approximately the fraction instead of exact); sampling already had no fixed seed. Memory peaks measured before and after with real and synthetic files. No database schema change. Unity client unchanged."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Processing a large file does not run out of memory (Priority: P1)

A researcher processes a large data cube or particle snapshot, often with
downsampling or thresholds to keep only part of it. The server needs memory in
proportion to what it keeps, not to several copies of the whole file, so files that
fit on the machine can be processed without the server being killed.

**Why this priority**: Today processing a cube needs about 7 times its size in
memory (a 2 GB cube needs about 14 GB). When memory runs out the server is killed
and the user sees a connection error with no explanation.

**Independent Test**: Process the same cube and the same snapshot before and after
the change, with and without downsampling; compare the result and the measured
memory peak.

**Acceptance Scenarios**:

1. **Given** a cube processed without downsampling or thresholds, **When** the job
   runs, **Then** the result has exactly the same points, columns, types and order
   as before, and the memory peak is lower.
2. **Given** a cube or snapshot processed with downsampling 0.1, **When** the job
   runs, **Then** the memory peak is a fraction of today's, and about 10% of the
   points are kept, each point with the same chance.
3. **Given** thresholds on any variable, **When** the job runs, **Then** exactly the
   points within the thresholds are kept, as today.

---

### User Story 2 - Creating a project does not run out of memory (Priority: P2)

When a file is added to a project, the server computes each variable's range,
histogram and point count. This uses memory close to one slice of the file, not
several copies of it.

**Why this priority**: Today a cube needs about 8.7 times its size and a snapshot
about 2.7 times just to be added to a project, before any processing.

**Independent Test**: Add the same cube and snapshot to a project before and after
the change; ranges, histograms, point counts and skipped variables are identical,
and the memory peak is lower.

**Acceptance Scenarios**:

1. **Given** a cube, **When** it is added to a project, **Then** ranges, histograms
   and point count are identical to today's, and the peak memory is about one slice
   of the cube plus a fixed overhead.
2. **Given** a particle snapshot, **When** it is added to a project, **Then** the
   statistics are identical to today's, and memory used by a field is released once
   its statistics are computed.

---

### User Story 3 - A file already known is not read again (Priority: P3)

When a project is created with a file the server already knows (it is used by
another project), the stored description of the file is reused: the file is not
read again, and the project is ready at once.

**Why this priority**: Today such a file is read again in full (minutes and
gigabytes of memory) and then only its histograms are replaced, leaving ranges and
histograms possibly out of step.

**Independent Test**: Create two projects with the same file; the second is created
without reading the file, and both show the same ranges and histograms.

**Acceptance Scenarios**:

1. **Given** a file used by project P1, **When** project P2 is created with the same
   file, **Then** the file is not read, and P2 shows the same ranges, point count and
   histograms as P1.
2. **Given** a project creation with one known and one new file, **When** it runs,
   **Then** only the new file is read.
3. **Given** a file replace that adds a known file, **When** it runs, **Then** the
   known file is not read either.

---

### Edge Cases

- A cube plane with no valid point (all zero or NaN): contributes nothing, as today.
- A cube with no valid point at all: the file is refused at creation, as today.
- A variable whose values are all non-finite: left out and reported, as today.
- Downsampling 1.0: every valid point is kept, no random draw.
- Downsampling over a very sparse plane: each point keeps its own chance; sparse
  planes are not emptied.
- Values that are infinite in a cube: kept as points, excluded from the value
  range, as today.
- A cube axis longer than 65,536: refused with a clear error, since axis indices do
  not fit the output type (today it fails with an internal error).
- A known file that changed on disk since it was first read: not detected; the
  stored description is used (it was only partly refreshed before).

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Processing a cube MUST produce the same columns (x, y, z, value), the
  same types and the same row order as today when no downsampling is set, and the
  same axis mapping in every case.
- **FR-002**: Processing MUST apply the selected thresholds with the same inclusive
  bounds as today.
- **FR-003**: Downsampling with fraction f < 1 MUST keep each point independently
  with probability f, for cubes and for snapshots; for snapshots one decision per
  particle applies to all its variables.
- **FR-004**: Processing MUST NOT hold the whole point table of a cube, nor every
  field of a snapshot, at the same time: memory MUST scale with the points kept plus
  one slice or one field.
- **FR-005**: Adding a file to a project MUST produce the same ranges, histograms,
  point count and skipped variables as today.
- **FR-006**: Adding a cube MUST NOT build the cube's point table; adding a snapshot
  MUST release each field after its statistics are computed.
- **FR-007**: A file whose path is already stored MUST NOT be read again when it is
  added to a project; its stored variables, point count and histograms are reused.
- **FR-008**: The stored data layout MUST NOT change.
- **FR-009**: The client MUST keep working unchanged.
- **FR-010**: Memory peaks before and after MUST be measured and recorded, for
  creation and processing, on a synthetic cube and a real snapshot.

### Key Entities

- **File description**: per file, shared by all projects: variables with their full
  range, point count and histograms.
- **Processed result**: the table of kept points sent to the viewer.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Processing a cube without downsampling peaks at no more than the size
  of its result plus one plane; with downsampling 0.1, at no more than a quarter of
  today's peak. (Revised after measuring: the first wording, "half of today's"
  without downsampling, is below the result's own size on the test cube.)
- **SC-002**: Adding a cube to a project peaks at no more than 1.5 times the cube's
  size (today 8.7 times).
- **SC-003**: Adding a snapshot whose loader reads one field at a time peaks below
  today's peak.
- **SC-004**: Results without downsampling, and all statistics, are identical to
  today's on the test files: 0 differing values.
- **SC-005**: Creating a project with an already known file takes under 1 second
  whatever the file's size.

## Assumptions

- Sampling had no fixed seed: results with downsampling already changed at every
  run, so a per-point draw does not break any reproducibility.
- Some snapshot formats (Tipsy) load every field at the first access: their loading
  peak cannot be lowered without a different reader, out of scope; fields are still
  released one by one.
- A file is identified by its path; detecting a changed file needs a stored
  fingerprint (schema change) and is out of scope.
- The FITS layout supported is the one in the README: a 3D cube in the primary HDU.
