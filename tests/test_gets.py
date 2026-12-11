"""Ingestion statistics on real (tiny, synthetic) files."""

import logging

import numpy as np
import pynbody
import pytest
from astropy.io import fits

from api.exceptions import DataProcessingError
from src.gets import get_file_stats


@pytest.fixture
def snapshot(tmp_path) -> str:
    # Tipsy format, named .hdf5: pynbody detects the format from the content,
    # and the same SimSnap code path is used as for Gadget HDF5.
    n = 100
    sim = pynbody.new(dm=n)
    rng = np.random.default_rng(0)
    sim["pos"] = rng.random((n, 3), dtype=np.float32)
    sim["vel"] = rng.random((n, 3), dtype=np.float32)
    sim["mass"] = rng.random(n, dtype=np.float32)
    sim["eps"] = np.full(n, 0.01, np.float32)
    sim["phi"] = np.full(n, np.nan, np.float32)  # no finite value at all
    path = str(tmp_path / "snap.hdf5")
    sim.write(fmt=pynbody.snapshot.tipsy.TipsySnap, filename=path)
    return path


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
class TestVariablesWithoutFiniteValues:
    def test_variable_is_left_out_not_fatal(self, snapshot, caplog):
        with caplog.at_level(logging.WARNING):
            stats = get_file_stats(snapshot)

        assert "phi" not in stats["thresholds"]
        assert "phi" not in stats["histograms"]
        assert {"x", "y", "z", "mass"} <= set(stats["thresholds"])
        assert stats["total_points"] == 100
        # Left out on purpose, so it must be visible in the log.
        assert any("phi" in r.getMessage() for r in caplog.records)

    def test_file_with_nothing_finite_is_an_error(self, tmp_path):
        path = str(tmp_path / "empty.FITS")
        fits.PrimaryHDU(np.full((2, 3, 4), np.nan, np.float32)).writeto(path)

        with pytest.raises(DataProcessingError, match="no finite values"):
            get_file_stats(path)

    def test_upper_case_fits_is_read_as_fits(self, tmp_path):
        path = str(tmp_path / "cube.FITS")
        fits.PrimaryHDU(np.ones((2, 3, 4), np.float32)).writeto(path)

        stats = get_file_stats(path)

        assert set(stats["thresholds"]) == {"x", "y", "z", "value"}
        assert stats["total_points"] == 24

    def test_skipped_variables_are_returned(self, snapshot):
        assert get_file_stats(snapshot)["skipped"] == ["phi"]
