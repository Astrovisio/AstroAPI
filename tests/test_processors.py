import numpy as np
import polars as pl

from src import processors
from src.processors import filter_dataframe, keep_mask
from src.utils import getFileType


class TestKeepMask:
    def test_no_draw_when_nothing_is_dropped(self):
        # 1.0 is the default: drawing for it would cost a pass for nothing.
        rng = np.random.default_rng()

        assert keep_mask(100, 1.0, rng) is None
        assert keep_mask(100, None, rng) is None

    def test_each_point_kept_with_the_fraction(self, monkeypatch):
        monkeypatch.setattr(processors, "DRAW_CHUNK", 7)  # several chunks

        mask = keep_mask(10_000, 0.3, np.random.default_rng(1))

        assert mask.shape == (10_000,) and mask.dtype == bool
        assert abs(mask.sum() - 3000) < 5 * np.sqrt(10_000 * 0.3 * 0.7)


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
