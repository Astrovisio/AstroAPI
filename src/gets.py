import gc
import logging
from typing import Dict, List

import numpy as np

from api.exceptions import DataProcessingError
from api.models import HistoBase, VariableBase
from src.loaders import fits_planes, load_data, release
from src.utils import getFileType

logger = logging.getLogger(__name__)


def _fits_stats(path: str, nbins: int, record) -> int:
    """x, y, z and value statistics of a cube without building its point table.

    Pass 1 counts valid voxels per x, y and z index and finds the value range;
    pass 2 adds up the value histogram plane by plane. With a fixed range the bin
    edges are those of the whole array, so the counts equal today's exactly. The
    axis histograms weight each index by its count, which bins the same values as
    the repeated indices did. Returns the number of valid voxels.
    """
    counts = {}
    value_min = value_max = None
    for z, planes, plane, valid in fits_planes(path):
        if not counts:
            counts = {
                "x": np.zeros(plane.shape[1], dtype=np.int64),
                "y": np.zeros(plane.shape[0], dtype=np.int64),
                "z": np.zeros(planes, dtype=np.int64),
            }
        counts["x"] += valid.sum(axis=0)
        counts["y"] += valid.sum(axis=1)
        counts["z"][z] = valid.sum()
        values = plane[valid]
        values = values[np.isfinite(values)]
        if values.size:
            lo, hi = values.min(), values.max()
            value_min = lo if value_min is None else min(value_min, lo)
            value_max = hi if value_max is None else max(value_max, hi)

    for axis in ("x", "y", "z"):
        indices = np.nonzero(counts[axis])[0]
        if indices.size == 0:
            record(axis, axis, None, None, None)
            continue
        weights = counts[axis]
        # uint16: the dtype the indices had in the point table, so the same edges.
        positions = np.arange(weights.size, dtype=np.uint16)
        record(
            axis,
            axis,
            float(indices[0]),
            float(indices[-1]),
            lambda bounds, p=positions, w=weights: np.histogram(
                p, bins=nbins, range=bounds, weights=w
            ),
        )

    def value_histogram(bounds):
        total, edges = None, None
        for _, _, plane, valid in fits_planes(path):
            values = plane[valid]
            part, edges = np.histogram(
                values[np.isfinite(values)], bins=nbins, range=bounds
            )
            total = part if total is None else total + part
        return total, edges

    if value_min is None:
        record("value", "value", None, None, None)
    else:
        record("value", "value", float(value_min), float(value_max), value_histogram)

    return int(counts["x"].sum())


def getSimFamily(path: str) -> List[str]:

    with load_data(path) as sim:
        families = [str(el) for el in sim.families()]

    return families


def getKeys(path: str, family=None) -> list:

    if getFileType(path) == "fits":
        return ["x", "y", "z", "value"]

    else:
        with load_data(path) as sim:
            keys = sim.loadable_keys()

        del sim
        gc.collect()

        return keys


def get_file_stats(file: str, nbins: int = 50) -> Dict[str, object]:
    """Thresholds and histograms per variable, plus the point count.

    A variable without any finite value cannot be thresholded or displayed: it
    is left out and logged instead of failing the whole project creation. A file
    left with no variable at all is an error, since there is nothing to show.
    """
    thresholds: Dict[str, VariableBase] = {}
    histograms: Dict[str, List[HistoBase]] = {}
    skipped: List[str] = []

    def add(var_name: str, values: np.ndarray, unit: str) -> None:
        values = values[np.isfinite(values)]
        if values.size == 0:
            record(var_name, unit, None, None, None)
            return
        record(
            var_name,
            unit,
            float(values.min()),
            float(values.max()),
            lambda bounds: np.histogram(values, bins=nbins, range=bounds),
        )

    def record(var_name, unit, thr_min, thr_max, histogram) -> None:
        """Store one variable; ``histogram(range)`` returns (counts, edges)."""
        if thr_min is None:
            skipped.append(var_name)
            return
        thresholds[var_name] = VariableBase(
            var_name=var_name, thr_min=thr_min, thr_max=thr_max, unit=unit
        )
        try:
            counts, edges = histogram((thr_min, thr_max))
        except ValueError:
            # e.g. max - min overflows float64: thresholds are still usable.
            histograms[var_name] = []
            return
        histograms[var_name] = [
            HistoBase(
                bin_index=i,
                bin_min=float(edges[i]),
                bin_max=float(edges[i + 1]),
                count=int(counts[i]),
            )
            for i in range(len(counts))
        ]

    if getFileType(file) == "fits":
        total_points = _fits_stats(file, nbins, record)
    else:
        with load_data(file) as sim:
            sim.physical_units()
            total_points = len(sim)

            keys = ["x", "y", "z"] + sim.loadable_keys()
            keys.remove("pos")

            for key in keys:
                data = sim[key]
                unit = str(data.units)
                if getattr(data, "ndim", 1) > 1:
                    for i in range(data.shape[1]):
                        add(f"{key}-{i}", np.asarray(data[:, i]), unit)
                else:
                    add(key, np.asarray(data), unit)
                del data
                # One field in memory at a time; x, y, z are views of pos.
                if key not in ("x", "y"):
                    release(sim, "pos" if key == "z" else key)
            del sim

    gc.collect()

    if skipped:
        logger.warning(
            "%s: variables without finite values left out: %s", file, skipped
        )
    if not thresholds:
        raise DataProcessingError(
            f"'{file}' has no finite values to display",
            context={"file_path": file, "skipped_variables": skipped},
        )

    return {
        "total_points": total_points,
        "thresholds": thresholds,
        "histograms": histograms,
        "skipped": skipped,
    }
