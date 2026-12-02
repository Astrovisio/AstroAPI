from types import SimpleNamespace

import numpy as np
import polars as pl

from src.processors import downsample_dataframe, filter_dataframe
from src.utils import getFileType


def frame(rows: int) -> pl.DataFrame:
    return pl.DataFrame({"a": np.arange(rows, dtype=np.float32)})


class TestDownsample:
    def test_full_fraction_returns_the_same_frame(self):
        # 1.0 is the default: sampling it would copy the whole dataset for nothing.
        df = frame(100)

        assert downsample_dataframe(SimpleNamespace(downsampling=1.0), df) is df

    def test_fraction_below_one_samples(self):
        out = downsample_dataframe(SimpleNamespace(downsampling=0.5), frame(100))

        assert out.height == 50


class TestFilterThresholds:
    def frame_with(self, lo: float, hi: float):
        from api.models import FileRead, VariableRead

        file = FileRead(
            id=1,
            type="hdf5",
            name="n",
            path="p.hdf5",
            variables=[
                VariableRead(
                    var_name="a",
                    unit="",
                    thr_min=-10.0,
                    thr_max=10.0,
                    thr_min_sel=lo,
                    thr_max_sel=hi,
                    selected=True,
                )
            ],
        )
        df = pl.DataFrame({"a": np.arange(-10, 11, dtype=np.float32)})
        return filter_dataframe(df, file)

    def test_zero_lower_bound_is_applied(self):
        # 0.0 used to read as "no threshold": FITS axes start at 0.
        assert self.frame_with(0.0, 5.0)["a"].to_list() == [0, 1, 2, 3, 4, 5]

    def test_zero_upper_bound_is_applied(self):
        assert self.frame_with(-2.0, 0.0)["a"].to_list() == [-2, -1, 0]


class TestFileType:
    def test_extension_is_case_insensitive(self):
        assert getFileType("cube.FITS") == "fits"
        assert getFileType("/d/snap_010.HDF5") == "hdf5"
        assert getFileType("dotted.name.fits") == "fits"
