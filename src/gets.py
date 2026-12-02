import gc
import logging
from typing import Dict, List

import numpy as np

from api.exceptions import DataProcessingError
from api.models import HistoBase, VariableBase
from src.loaders import load_data
from src.processors import fits_to_dataframe
from src.utils import getFileType

logger = logging.getLogger(__name__)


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
            skipped.append(var_name)
            return
        thr_min, thr_max = float(values.min()), float(values.max())
        thresholds[var_name] = VariableBase(
            var_name=var_name, thr_min=thr_min, thr_max=thr_max, unit=unit
        )
        try:
            counts, edges = np.histogram(values, bins=nbins, range=(thr_min, thr_max))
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
        cube = fits_to_dataframe(file)
        total_points = cube.shape[0]
        for key in ("x", "y", "z", "value"):
            if key in cube.columns:
                add(key, cube[key].to_numpy(), unit=key)
        del cube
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
