import gc

import polars as pl
from astropy.table import Table

from api.models import FileRead
from src.loaders import load_data
from src.utils import getFileType


def downsample_dataframe(file: FileRead, df: pl.DataFrame) -> pl.DataFrame:
    # sample() always gathers a full copy, even at fraction 1.0 (the default):
    # skip it when nothing would be dropped.
    if file.downsampling is not None and file.downsampling < 1:
        df = df.sample(fraction=file.downsampling)
    return df


def fits_to_dataframe(file_path: str, progress_callback=None):

    # Load the spectral cube
    with load_data(file_path) as obs:
        table = Table(obs[0].data)

        def expand_table(table, progress_callback=None):
            total = len(table.columns)
            for idx, col in enumerate(table.columns):
                df = pl.from_pandas(Table(table[col]).to_pandas())
                df.columns = [str(i) for i in range(len(df.columns))]
                df = df.with_row_index("y").with_columns(pl.col("y").cast(pl.UInt16))
                df = df.unpivot(index="y", variable_name="x").with_columns(
                    pl.col("x").cast(pl.UInt16)
                )
                df = df.with_columns(pl.lit(col.split("col")[1], pl.UInt16).alias("z"))
                df = df.remove(pl.col("value") == 0).drop_nulls(subset=["value"])
                df = df["x", "y", "z", "value"]
                if progress_callback:
                    progress_callback((idx + 1) / total)
                yield (df)

        df = pl.concat(expand_table(table, progress_callback))[["x", "y", "z", "value"]]

        del table

    del obs
    gc.collect()

    return df


def pynbody_to_dataframe(file: FileRead, family=None, progress_callback=None):
    with load_data(file.path) as sim:

        sim.physical_units()

        def variable_series(sim, file, progress_callback=None):
            dtype = pl.Float32
            total = len(file.variables)
            for idx, var in enumerate(file.variables):
                var_name = var.var_name
                if var.selected:
                    if "-" in var_name:
                        base_key, i = var_name.split("-")
                        name = f"{base_key}-{i}"
                        arr = sim[base_key][:, int(i)]
                    else:
                        name = var_name
                        arr = sim[var_name]
                    if progress_callback:
                        progress_callback((idx + 1) / total)
                    yield pl.Series(name=name, values=arr, dtype=dtype)

        df = pl.DataFrame(variable_series(sim, file, progress_callback))

    del sim
    gc.collect()

    return df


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
        df = fits_to_dataframe(file.path, progress_callback)

    else:
        df = pynbody_to_dataframe(file, family, progress_callback)
    df = downsample_dataframe(file, df)

    return filter_dataframe(df, file)
