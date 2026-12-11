from typing import Optional

import numpy as np
import polars as pl

from api.models import FileRead
from src.loaders import fits_planes, load_data, release
from src.utils import getFileType

# Random draws are made in chunks so the draw costs one byte per point, not eight.
DRAW_CHUNK = 1 << 24


def keep_mask(n: int, fraction: Optional[float], rng: np.random.Generator):
    """Keep each of n points independently with probability ``fraction``.

    None when nothing would be dropped (fraction unset or >= 1): no draw, no copy.
    A per-point draw works on data read in pieces and never empties a sparse piece
    by rounding, unlike an exact count per piece.
    """
    if fraction is None or fraction >= 1:
        return None
    mask = np.empty(n, dtype=bool)
    for start in range(0, n, DRAW_CHUNK):
        stop = min(start + DRAW_CHUNK, n)
        mask[start:stop] = rng.random(stop - start) < fraction
    return mask


def fits_to_dataframe(file: FileRead, progress_callback=None) -> pl.DataFrame:
    """Kept voxels of the cube as x, y, z, value, built one plane at a time.

    Each plane is downsampled and thresholded before the next is read, so memory is
    the kept points plus one plane. Rows come in plane order, then x, then y.
    """
    rng = np.random.default_rng()
    frames = []
    for z, planes, plane, valid in fits_planes(file.path):
        # Transposed so nonzero walks x first, then y within each x.
        xs, ys = np.nonzero(valid.T)
        values = plane.T[xs, ys]
        keep = keep_mask(xs.size, file.downsampling, rng)
        if keep is not None:
            xs, ys, values = xs[keep], ys[keep], values[keep]
        df = pl.DataFrame(
            {
                "x": xs.astype(np.uint16),
                "y": ys.astype(np.uint16),
                "z": np.full(xs.size, z, dtype=np.uint16),
                "value": values,
            }
        )
        frames.append(filter_dataframe(df, file))
        if progress_callback:
            progress_callback((z + 1) / planes)
    # No rechunk: the datapack writer reads one column at a time anyway, and a
    # rechunk would hold the result twice.
    return pl.concat(frames, rechunk=False)


def _source(var_name: str):
    """Loader array holding a variable, and its component (None for a scalar)."""
    if var_name in ("x", "y", "z"):
        return "pos", "xyz".index(var_name)
    if "-" in var_name:
        base, i = var_name.rsplit("-", 1)
        return base, int(i)
    return var_name, None


def pynbody_to_dataframe(file: FileRead, family=None, progress_callback=None):
    """Selected variables as float32 columns, one loader array in memory at a time.

    The particles to keep are drawn once, so every column keeps the same ones.
    Components of one array (x/y/z of pos, vel-0..2) are read together, and the
    array is released before the next one is loaded.
    """
    selected = [v.var_name for v in file.variables if v.selected]
    first_use = {}
    for name in selected:
        first_use.setdefault(_source(name)[0], len(first_use))
    by_source = sorted(selected, key=lambda name: first_use[_source(name)[0]])

    columns = {}
    with load_data(file.path) as sim:
        sim.physical_units()
        keep = keep_mask(len(sim), file.downsampling, np.random.default_rng())
        loaded = None
        for idx, name in enumerate(by_source):
            source, component = _source(name)
            if loaded not in (None, source):
                release(sim, loaded)
            loaded = source
            values = np.asarray(sim[source])
            if component is not None:
                values = values[:, component]
            if keep is not None:
                values = values[keep]
            columns[name] = pl.Series(name, values.astype(np.float32, copy=False))
            del values
            if progress_callback:
                progress_callback((idx + 1) / len(by_source))
        if loaded is not None:
            release(sim, loaded)

    return pl.DataFrame([columns[name] for name in selected])


def filter_dataframe(df: pl.DataFrame, file: FileRead) -> pl.DataFrame:
    filtered_df: pl.DataFrame = df.clone()

    for var in file.variables:
        # "is not None", never truthiness: 0.0 is a real bound (FITS axes start at 0).
        if (
            var.selected
            and var.thr_min_sel is not None
            and var.thr_max_sel is not None
        ):
            filtered_df = filtered_df.filter(
                pl.col(var.var_name).is_between(var.thr_min_sel, var.thr_max_sel)
            )

    return filtered_df


def convertToDataframe(
    file: FileRead, family=None, progress_callback=None
) -> pl.DataFrame:
    if getFileType(file.path) == "fits":
        # Downsampled and thresholded plane by plane.
        return fits_to_dataframe(file, progress_callback)

    df = pynbody_to_dataframe(file, family, progress_callback)
    return filter_dataframe(df, file)
