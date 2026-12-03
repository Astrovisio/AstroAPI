# Quickstart: validate processing jobs

## Prerequisites

Image `astroapi:latest` built (`docker compose build`). Commands are PowerShell from
`d:\Metaverso\Astrovisio\AstroAPI`.

## 1. Test suite

```powershell
$src = (Get-Location).Path
docker run --rm -e API_TEST=1 -e PYTHONDONTWRITEBYTECODE=1 `
  -v "${src}\api:/app/api:ro" -v "${src}\src:/app/src:ro" -v "${src}\tests:/app/tests:ro" `
  astroapi:latest uv run --frozen pytest -q -p no:cacheprovider
```

Expected: all pass. The new tests also fail on the previous commit's `api/` (mount
it instead of the current one), proving they catch S4, S5 and S13.

## 2. Memory probe (constitution I)

Run three jobs at once on a synthetic FITS cube with `API_MAX_JOBS=1`, sampling the
process max RSS, then the same on the previous code. Use
`_RJEM_MALLOC_CONF=dirty_decay_ms:0,muzzy_decay_ms:0`. Expected: peak with the queue
≈ one job's peak; before ≈ three.

## 3. With Unity

1. `docker compose up -d --build`.
2. Run the BotManager on a project with several files: files finish one after the
   other; the queued ones show 0% until their turn.
3. Deselect the y axis of a file and process it: the error toast appears at once.
