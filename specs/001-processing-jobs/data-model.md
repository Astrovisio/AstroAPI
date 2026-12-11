# Data Model: Processing jobs that are safe, bounded and checked

No schema change (FR-009). Existing entities, with the rules this feature adds.

## ProcessJob (table `processjob`)

| Field | Use |
|---|---|
| `project_id`, `file_id` | Key for the duplicate check: at most one job in `pending`/`processing` per pair (enforced in the service, R2) |
| `status` | `pending` (queued or waiting for a worker) → `processing` → `done` \| `error` |
| `progress` | 0 while pending; monotonic; 1.0 on `done`/`error` |
| `error` | Message on error, including "settings changed" and the row-limit message |
| `result_path` | Set only on `done` |

## FileProjectLink (table `fileprojectlink`)

- `processed = True` is written only in the transaction that confirms the settings
  used equal the current ones (R4).

## Processing settings (read model, `FileRead`)

The values compared at the end of a job: `downsampling` and, per variable,
`selected`, `x_axis`, `y_axis`, `z_axis`, `thr_min_sel`, `thr_max_sel` (plus the
immutable variable fields). `order`, `processed` and `processed_path` are not
settings.
