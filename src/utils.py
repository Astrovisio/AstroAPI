from pathlib import Path

import numpy as np


def getFileType(path: str) -> str:
    """Lower-case extension without the dot: the one check for file type.

    The request validator accepts extensions case-insensitively, so ".FITS"
    must resolve to "fits" here too, or the file is opened with pynbody.
    """
    return Path(path).suffix.lower().lstrip(".")


def getStandardizedVector(vector: np.ndarray):
    mean_v = np.mean(vector)
    std_v = np.std(vector)
    standardized_vector = (vector - mean_v) / std_v

    return standardized_vector
