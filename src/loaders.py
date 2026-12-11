from contextlib import contextmanager
from typing import Iterator, Tuple

import numpy as np
import pynbody
from astropy.io import fits

from api.exceptions import DataProcessingError
from src.utils import getFileType

# Axis indices are stored as UInt16 in the processed result.
MAX_AXIS = 1 << 16


@contextmanager
def load_data(path: str, family=None):
    filetype = getFileType(path)
    if filetype == "fits":
        obs = fits.open(path)
        try:
            yield obs
        finally:
            obs.close()
    else:
        if family is None:
            sim = pynbody.load(path)
            sim = getattr(sim, str(sim.families()[0]))
        else:
            sim = getattr(pynbody.load(path), family)
        yield sim


def fits_planes(path: str) -> Iterator[Tuple[int, int, np.ndarray, np.ndarray]]:
    """Yield (z, plane count, plane, valid mask) for each plane of the primary cube.

    The cube stays memory-mapped and is read one plane at a time, so memory is one
    plane, not the cube. For ``data[a0, a1, a2]`` the axes are y = a0, z = a1,
    x = a2, the mapping the client has always received. A voxel is valid when it is
    neither 0 nor NaN; infinite values are valid points.
    """
    with load_data(path) as obs:
        hdu = obs[0]
        if len(hdu.shape) != 3:
            raise DataProcessingError(
                f"'{path}' has no 3D cube in its primary HDU",
                context={"file_path": path},
            )
        if max(hdu.shape) > MAX_AXIS:
            raise DataProcessingError(
                f"'{path}' has an axis longer than {MAX_AXIS} voxels, "
                "more than the processed result can index",
                context={"file_path": path, "shape": list(hdu.shape)},
            )
        planes = hdu.shape[1]
        for z in range(planes):
            # section reads (and scales, with BSCALE/BZERO) one plane; .data would
            # load a scaled cube whole.
            plane = hdu.section[:, z, :]
            plane = plane.astype(plane.dtype.newbyteorder("="), copy=False)
            valid = plane != 0
            if plane.dtype.kind in "fc":
                valid &= ~np.isnan(plane)
            yield z, planes, plane, valid


def release(sim, key: str) -> None:
    """Drop a loaded array, and its cached component views, from the pynbody cache.

    The views (x/y/z of pos, vx/vy/vz of vel) keep the whole array alive, so they go
    too. pynbody has no public call for those names: the private mapping is pinned
    by uv.lock. A family view refuses to delete arrays held by the whole snapshot,
    so those are deleted from the ancestor. Names that do not exist are ignored.
    """
    # For a scalar this gives names like mass_x that do not exist: ignored below.
    views = sim.ancestor._array_name_ND_to_1D(key)
    for name in (*views, key):
        for snap in (sim, sim.ancestor):
            try:
                del snap[name]
                break
            except (KeyError, ValueError):
                continue
            except AssertionError:
                # Tipsy can hold one name both globally and per family, which
                # pynbody refuses to delete. Tipsy loads every field at open
                # anyway, so keeping it costs nothing more.
                break
