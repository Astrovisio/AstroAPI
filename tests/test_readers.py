"""Files read one plane or one array at a time give today's results (S6, S7)."""

from contextlib import contextmanager

import numpy as np
import polars as pl
import pynbody
import pytest
from astropy.io import fits

from api.exceptions import DataProcessingError
from api.models import FileRead, VariableRead
from src import gets, loaders, processors

AXES = ("x", "y", "z", "value")


def write_cube(path, data) -> str:
    fits.PrimaryHDU(data).writeto(path)
    return str(path)


def mixed_cube() -> np.ndarray:
    """Big-endian float32 with zeros, NaN, inf and an empty plane."""
    rng = np.random.default_rng(7)
    data = rng.normal(size=(5, 6, 7)).astype(">f4")
    data[rng.random(data.shape) < 0.2] = 0
    data[0, 1, 2] = data[3, 4, 5] = np.nan
    data[1, 2, 3] = np.inf
    data[:, 4, :] = 0
    return data


def reference_table(data: np.ndarray) -> pl.DataFrame:
    """The point table by definition: y = a0, z = a1, x = a2; rows by z, x, y;
    0 and NaN dropped (research.md R1)."""
    by_zxy = data.transpose(1, 2, 0)
    z, x, y = np.indices(by_zxy.shape)
    values = by_zxy.ravel().astype(data.dtype.newbyteorder("="))
    valid = values != 0
    if values.dtype.kind == "f":
        valid &= ~np.isnan(values)
    return pl.DataFrame(
        {
            "x": x.ravel()[valid].astype(np.uint16),
            "y": y.ravel()[valid].astype(np.uint16),
            "z": z.ravel()[valid].astype(np.uint16),
            "value": values[valid],
        }
    )


def reference_stats(table: pl.DataFrame, nbins: int = 50) -> dict:
    """Statistics as the previous code computed them from the whole table."""
    stats = {}
    for key in AXES:
        values = table[key].to_numpy()
        values = values[np.isfinite(values)]
        if values.size == 0:
            stats[key] = None
            continue
        lo, hi = float(values.min()), float(values.max())
        counts, edges = np.histogram(values, bins=nbins, range=(lo, hi))
        stats[key] = (lo, hi, counts.tolist(), edges.tolist())
    return stats


def stats_of(result: dict) -> dict:
    stats = {}
    for key in AXES:
        if key not in result["thresholds"]:
            stats[key] = None
            continue
        var = result["thresholds"][key]
        bins = result["histograms"][key]
        edges = [b.bin_min for b in bins] + [bins[-1].bin_max]
        stats[key] = (var.thr_min, var.thr_max, [b.count for b in bins], edges)
    return stats


def fits_file(path, downsampling=1.0, thresholds=None) -> FileRead:
    thresholds = thresholds or {}
    return FileRead(
        id=1,
        type="fits",
        name="c",
        path=path,
        downsampling=downsampling,
        variables=[
            VariableRead(
                var_name=name,
                unit=name,
                thr_min=-1e9,
                thr_max=1e9,
                thr_min_sel=thresholds.get(name, (None, None))[0],
                thr_max_sel=thresholds.get(name, (None, None))[1],
                selected=True,
            )
            for name in AXES
        ],
    )


class TestFitsProcessing:
    def test_full_result_equals_the_reference(self, tmp_path):
        data = mixed_cube()
        path = write_cube(tmp_path / "c.fits", data)

        result = processors.convertToDataframe(fits_file(path))

        assert result.equals(reference_table(data))
        assert result.schema == reference_table(data).schema

    def test_thresholds_match_the_reference(self, tmp_path):
        data = mixed_cube()
        path = write_cube(tmp_path / "c.fits", data)
        limits = {"x": (2.0, 5.0), "value": (-0.5, 1.0)}

        result = processors.convertToDataframe(fits_file(path, thresholds=limits))

        expected = reference_table(data).filter(
            pl.col("x").is_between(2.0, 5.0), pl.col("value").is_between(-0.5, 1.0)
        )
        assert expected.height > 0
        assert result.equals(expected)

    def test_int_cube_keeps_its_type(self, tmp_path):
        data = np.arange(60, dtype=">i2").reshape(3, 4, 5) % 7
        path = write_cube(tmp_path / "i.fits", data)

        result = processors.convertToDataframe(fits_file(path))

        assert result.equals(reference_table(data))
        assert result["value"].dtype == pl.Int16

    def test_downsampling_keeps_a_subset_in_order(self, tmp_path):
        data = np.ones((40, 50, 60), dtype=">f4")
        path = write_cube(tmp_path / "d.fits", data)
        full = reference_table(data).with_row_index("row")

        half = processors.convertToDataframe(fits_file(path, downsampling=0.5))

        n, f = full.height, 0.5
        assert abs(half.height - f * n) < 5 * np.sqrt(n * f * (1 - f))
        rows = half.join(full, on=["x", "y", "z", "value"], how="left")["row"]
        assert rows.null_count() == 0
        assert rows.is_sorted()

    def test_sparse_planes_are_not_emptied(self, tmp_path):
        # One point per plane: an exact share per plane would round every one to 0.
        data = np.zeros((2, 2000, 2), dtype=">f4")
        data[0, :, 0] = 1
        path = write_cube(tmp_path / "s.fits", data)

        tenth = processors.convertToDataframe(fits_file(path, downsampling=0.1))

        assert 100 < tenth.height < 300


class TestFitsStats:
    @pytest.mark.parametrize(
        "data",
        [mixed_cube(), np.arange(60, dtype=">i2").reshape(3, 4, 5) % 7],
        ids=["float32", "int16"],
    )
    def test_stats_equal_the_reference(self, tmp_path, data):
        path = write_cube(tmp_path / "c.fits", data)
        table = reference_table(data)

        result = gets.get_file_stats(path)

        assert result["total_points"] == table.height
        assert stats_of(result) == reference_stats(table)
        assert result["skipped"] == []

    def test_cube_without_valid_voxels_is_refused(self, tmp_path):
        path = write_cube(tmp_path / "z.fits", np.zeros((2, 3, 4), dtype=">f4"))

        with pytest.raises(DataProcessingError):
            gets.get_file_stats(path)

    def test_axis_over_the_index_limit_is_refused(self, tmp_path, monkeypatch):
        monkeypatch.setattr(loaders, "MAX_AXIS", 3)
        path = write_cube(tmp_path / "w.fits", np.ones((2, 2, 4), dtype=">f4"))

        with pytest.raises(DataProcessingError, match="longer than 3"):
            gets.get_file_stats(path)


N = 2000


def snapshot():
    snap = pynbody.new(gas=N)
    rng = np.random.default_rng(3)
    snap["pos"] = rng.normal(size=(N, 3))
    snap["vel"] = rng.normal(size=(N, 3))
    snap["mass"] = np.arange(N, dtype=np.float64)
    return snap


@pytest.fixture
def particles(monkeypatch):
    snap = snapshot()
    expected = {
        "x": snap["pos"][:, 0].astype(np.float32),
        "mass": snap["mass"].astype(np.float32),
        "vel-1": snap["vel"][:, 1].astype(np.float32),
        "y": snap["pos"][:, 1].astype(np.float32),
    }

    @contextmanager
    def load_data(path, family=None):
        yield snap.gas

    monkeypatch.setattr(processors, "load_data", load_data)
    return pl.DataFrame(expected)


def particle_file(names, downsampling=1.0, thresholds=None) -> FileRead:
    thresholds = thresholds or {}
    return FileRead(
        id=1,
        type="hdf5",
        name="p",
        path="p.hdf5",
        downsampling=downsampling,
        variables=[
            VariableRead(
                var_name=name,
                unit="",
                thr_min=-1e9,
                thr_max=1e9,
                thr_min_sel=thresholds.get(name, (None, None))[0],
                thr_max_sel=thresholds.get(name, (None, None))[1],
                selected=True,
            )
            for name in names
        ],
    )


class TestParticleProcessing:
    NAMES = ["x", "mass", "vel-1", "y"]  # x and y share pos: read together

    def test_full_result_keeps_order_and_columns(self, particles):
        result = processors.convertToDataframe(particle_file(self.NAMES))

        assert result.columns == self.NAMES
        assert result.equals(particles)

    def test_downsampling_keeps_whole_particles(self, particles):
        result = processors.convertToDataframe(
            particle_file(self.NAMES, downsampling=0.5)
        )

        assert abs(result.height - N / 2) < 5 * np.sqrt(N / 4)
        # mass is the particle index: every kept row must match that particle.
        index = result["mass"].cast(pl.Int64)
        assert index.is_sorted()
        assert result.equals(particles[index.to_list()])

    def test_thresholds_are_applied(self, particles):
        result = processors.convertToDataframe(
            particle_file(self.NAMES, thresholds={"mass": (10.0, 19.0)})
        )

        assert result["mass"].to_list() == list(range(10, 20))
