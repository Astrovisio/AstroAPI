"""Binary wire format for a processed file ("datapack").

The Unity client reads this with Astrovisio.DataPackReader; the two must be kept
in sync. Layout, little-endian throughout:

    magic         4 bytes   b"AVD1"
    column_count  int32
    row_count     int32
    reserved      int32     always 0
    per column:   int32 name_length + name_length bytes of UTF-8
    payload       column_count blocks, each row_count float32, column-major

Column-major is deliberate. Every client consumer wants whole columns: they go
straight into one GPU ComputeBuffer per column, and min/max scans run per axis.
Sending rows would force the client to transpose 200M+ values on load.

float32 is deliberate too. Values are Float32 at the source (src/processors.py)
and the client narrows every value to float anyway, so nothing is lost -- while
float64 msgpack lists cost 237 bytes per row against 4 bytes per value here.
"""

import struct

import numpy as np
import polars as pl

MAGIC = b"AVD1"
SUFFIX = ".avd"
HEADER = struct.Struct("<4siii")
NAME_LENGTH = struct.Struct("<i")

# The client holds one column in one float32 array, which .NET caps at 2 GB.
MAX_ROWS = (2**31 - 1) // 4


def is_datapack(path: str) -> bool:
    """True when ``path`` is a readable file starting with the datapack magic.

    Used to reject payloads left over from the previous msgpack format, which the
    current client cannot parse.
    """
    try:
        with open(path, "rb") as f:
            return f.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


def write_datapack(path: str, df: pl.DataFrame, buffer_size: int = 1 << 22) -> None:
    """Write ``df`` to ``path``, one column at a time.

    Peak memory is one column's worth of float32, not the whole frame.
    """
    row_count = df.height
    columns = df.columns

    # Checked before the file exists: the client would refuse the result only
    # after downloading all of it.
    if not columns:
        raise ValueError("The result has no columns: select at least one variable.")
    if row_count > MAX_ROWS:
        raise ValueError(
            f"The result has {row_count} rows, more than the {MAX_ROWS} the viewer "
            "can load. Raise the downsampling or narrow the thresholds."
        )

    with open(path, "wb", buffering=buffer_size) as f:
        f.write(HEADER.pack(MAGIC, len(columns), row_count, 0))
        for name in columns:
            encoded = name.encode("utf-8")
            f.write(NAME_LENGTH.pack(len(encoded)))
            f.write(encoded)
        for name in columns:
            values = df.get_column(name).to_numpy()
            # No copy when the column is already contiguous little-endian float32,
            # the common case; writing the buffer itself avoids the extra copy
            # tobytes() would make (one more column of RAM at peak).
            f.write(np.ascontiguousarray(values, dtype="<f4").data)


def read_datapack(path: str) -> tuple[list[str], dict[str, np.ndarray]]:
    """Read back a datapack. Used by the tests, not by the API itself."""
    with open(path, "rb") as f:
        magic, column_count, row_count, _reserved = HEADER.unpack(
            f.read(HEADER.size)
        )
        if magic != MAGIC:
            raise ValueError(f"not a datapack: magic={magic!r}")

        names = []
        for _ in range(column_count):
            (length,) = NAME_LENGTH.unpack(f.read(NAME_LENGTH.size))
            names.append(f.read(length).decode("utf-8"))

        data = {}
        for name in names:
            raw = f.read(row_count * 4)
            if len(raw) != row_count * 4:
                raise ValueError(f"truncated payload for column {name!r}")
            data[name] = np.frombuffer(raw, dtype="<f4")

        if f.read(1):
            raise ValueError("trailing bytes after payload")

    return names, data
