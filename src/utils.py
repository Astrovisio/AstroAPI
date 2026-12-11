from pathlib import Path


def getFileType(path: str) -> str:
    """Lower-case extension without the dot: the one check for file type.

    The request validator accepts extensions case-insensitively, so ".FITS"
    must resolve to "fits" here too, or the file is opened with pynbody.
    """
    return Path(path).suffix.lower().lstrip(".")
