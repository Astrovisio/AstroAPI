# Quickstart: validate bounded file reading

Commands are PowerShell from `d:\Metaverso\Astrovisio\AstroAPI`, image
`astroapi:latest`.

## 1. Test suite

```powershell
$src = (Get-Location).Path
docker run --rm -e API_TEST=1 -e PYTHONDONTWRITEBYTECODE=1 `
  -v "${src}\api:/app/api:ro" -v "${src}\src:/app/src:ro" -v "${src}\tests:/app/tests:ro" `
  astroapi:latest uv run --frozen pytest -q -p no:cacheprovider
```

Expected: all pass. The known-file test fails on the previous code.

## 2. Equivalence with the previous code

Extract the previous commit's `src/` (`git archive HEAD~1 src`), run
`get_file_stats` and the processing (downsampling 1.0) with old and new code on:
a synthetic cube with zeros, NaN, inf and big-endian data; the FITS files in the data
volume; a Gadget HDF5 and a Tipsy snapshot. Expected: 0 differing values.

## 3. Memory probe (constitution I)

Sample `RssAnon` and `RssFile` every few ms in a thread, with
`_RJEM_MALLOC_CONF=dirty_decay_ms:0,muzzy_decay_ms:0`, old vs new, for: statistics
and processing (f = 1.0 and 0.1) of a synthetic 300³ float32 cube (108 MB), and of a
Gadget HDF5 gas snapshot from the data volume. Record peaks in plan.md.
Memory-mapped FITS pages appear as `RssFile`: they are page cache the kernel can
drop, so the budget is judged on `RssAnon`.

## 4. With Unity

`docker compose up -d --build`, create a project with a cube and a snapshot, process
both with and without downsampling: the viewer shows the same data as before.
