# Contract: processing endpoints

Shapes are unchanged; only the cases below are new. Client: `APIManager.StartProcessing`,
`WaitForJob`, `GetJobResult` in Astrovisio.

## `POST /api/projects/{project_id}/file/{file_id}/process`

| Case | Before | After |
|---|---|---|
| Valid request, no active job | 200 `{"job_id": n}`, job starts | 200 `{"job_id": n}`, job `pending` until a worker is free |
| Valid request, a job for the same pair is `pending`/`processing` | new job | 200 `{"job_id": <active id>}` |
| x, y or z not selected | 200, job fails later or client rejects result | 422 `{"error_code": "MISSING_AXES", "detail": "...", "context": {"missing_axes": ["y"]}}`, no job |
| Project or file missing | 404 | 404 (unchanged) |

## `GET /api/jobs/{job_id}/progress`

Unchanged shape. New error messages a job can end with (`status: "error"`):

- `The file settings changed while it was being processed. Process it again.`
- `The result has {rows} rows, more than the {MAX_ROWS} the viewer can load. Raise the downsampling or narrow the thresholds.`

## `GET /api/jobs/{job_id}/result`

Unchanged.
