from types import SimpleNamespace

import numpy as np
import polars as pl

from src.processors import downsample_dataframe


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
