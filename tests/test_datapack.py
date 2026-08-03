import struct

import numpy as np
import polars as pl
import pytest

from api.datapack import MAGIC, is_datapack, read_datapack, write_datapack


def frame(**columns) -> pl.DataFrame:
    return pl.DataFrame({k: np.asarray(v, dtype=np.float32) for k, v in columns.items()})


class TestRoundTrip:
    def test_values_and_names_survive(self, tmp_path):
        df = frame(x=[1.5, 2.5, 3.5], y=[-1.0, 0.0, 1.0])
        out = tmp_path / "d.avd"

        write_datapack(str(out), df)
        names, data = read_datapack(str(out))

        assert names == ["x", "y"]
        assert data["x"].tolist() == [1.5, 2.5, 3.5]
        assert data["y"].tolist() == [-1.0, 0.0, 1.0]

    def test_column_major_layout(self, tmp_path):
        # Whole columns must be contiguous: the client uploads each one to a
        # separate GPU buffer without reshuffling.
        df = frame(a=[1.0, 2.0, 3.0], b=[10.0, 20.0, 30.0])
        out = tmp_path / "d.avd"

        write_datapack(str(out), df)
        payload = out.read_bytes()
        header_size = struct.calcsize("<4siii") + 2 * (4 + 1)
        values = np.frombuffer(payload[header_size:], dtype="<f4")

        assert values.tolist() == [1.0, 2.0, 3.0, 10.0, 20.0, 30.0]

    def test_unicode_and_dotted_column_names(self, tmp_path):
        df = frame(**{"cloudy_clump_OIII_88.3323m": [1.0], "vel-0": [2.0]})
        out = tmp_path / "d.avd"

        write_datapack(str(out), df)
        names, _ = read_datapack(str(out))

        assert names == ["cloudy_clump_OIII_88.3323m", "vel-0"]

    def test_empty_frame(self, tmp_path):
        df = frame(a=[])
        out = tmp_path / "d.avd"

        write_datapack(str(out), df)
        names, data = read_datapack(str(out))

        assert names == ["a"]
        assert data["a"].size == 0

    def test_special_float_values(self, tmp_path):
        df = frame(a=[np.nan, np.inf, -np.inf, 0.0, -0.0, 3.4028235e38])
        out = tmp_path / "d.avd"

        write_datapack(str(out), df)
        _, data = read_datapack(str(out))

        got = data["a"]
        assert np.isnan(got[0])
        assert got[1] == np.inf
        assert got[2] == -np.inf
        assert got[3] == 0.0
        assert np.signbit(got[4])
        assert got[5] == np.float32(3.4028235e38)

    @pytest.mark.parametrize("dtype", [np.uint16, np.int32, np.float64])
    def test_non_float32_columns_are_cast(self, tmp_path, dtype):
        # The FITS path yields UInt16 columns, so the writer must not assume Float32.
        df = pl.DataFrame({"a": np.array([1, 2, 3], dtype=dtype)})
        out = tmp_path / "d.avd"

        write_datapack(str(out), df)
        _, data = read_datapack(str(out))

        assert data["a"].dtype == np.float32
        assert data["a"].tolist() == [1.0, 2.0, 3.0]


class TestSizeBudget:
    def test_four_bytes_per_value_plus_header(self, tmp_path):
        rows, cols = 1000, 26
        df = pl.DataFrame(
            {f"c{i}": np.zeros(rows, dtype=np.float32) for i in range(cols)}
        )
        out = tmp_path / "d.avd"

        write_datapack(str(out), df)

        names_size = sum(4 + len(f"c{i}".encode()) for i in range(cols))
        expected = struct.calcsize("<4siii") + names_size + rows * cols * 4
        assert out.stat().st_size == expected
        # The old msgpack layout spent 237 bytes per row for the same 26 columns.
        assert out.stat().st_size < rows * 237


class TestIsDatapack:
    def test_true_for_written_file(self, tmp_path):
        out = tmp_path / "d.avd"
        write_datapack(str(out), frame(a=[1.0]))

        assert is_datapack(str(out))

    def test_false_for_msgpack_payload(self, tmp_path):
        # 0x82 is a msgpack 2-entry map header: what the old writer produced.
        legacy = tmp_path / "old.msgpack"
        legacy.write_bytes(b"\x82\xa7columns")

        assert not is_datapack(str(legacy))

    def test_false_for_missing_file(self, tmp_path):
        assert not is_datapack(str(tmp_path / "nope.avd"))

    def test_rejects_foreign_magic_on_read(self, tmp_path):
        bad = tmp_path / "bad.avd"
        bad.write_bytes(b"XXXX" + b"\x00" * 12)

        with pytest.raises(ValueError, match="not a datapack"):
            read_datapack(str(bad))

    def test_rejects_truncated_payload(self, tmp_path):
        out = tmp_path / "d.avd"
        write_datapack(str(out), frame(a=[1.0, 2.0, 3.0]))
        out.write_bytes(out.read_bytes()[:-4])

        with pytest.raises(ValueError, match="truncated"):
            read_datapack(str(out))

    def test_magic_is_stable(self):
        # The Unity reader hardcodes this; changing it breaks every client.
        assert MAGIC == b"AVD1"
