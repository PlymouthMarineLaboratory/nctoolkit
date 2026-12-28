import hashlib

import netCDF4
import numpy as np
import pandas as pd
import pytest

import nctoolkit as nc
from nctoolkit.session import session_info

nc.options(lazy=True)

# uneven time steps
DAYS = np.array([0, 1, 2, 5, 6, 7, 9, 10, 14, 15, 16, 17.0])
N = np.nan
SERIES = np.array(
    [
        [N, N, 3, 4, N, 6, N, N, N, 10, 11, N],
        [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12],
        [N] * 12,
        [5, N, N, N, N, N, N, N, N, N, N, 7],
        [N, N, N, N, N, N, 2, N, N, N, N, N],
        [N, 8, N, 1, N, N, 4, N, 2, N, 9, N],
    ]
)
METHODS = ["linear", "nearest", "forward", "backward"]


def make(ff, fill=1e20, start=0):
    """
    Two levels, with the series in reverse order on the second.
    With a fill of None, there are NaNs but nothing says that they are missing
    """
    with netCDF4.Dataset(ff, "w") as ds:
        for name, values, units in [
            ("time", DAYS + start, "days since 2000-01-01"),
            ("depth", [0, 10], "m"),
            ("lat", [0, 1], "degrees_north"),
            ("lon", [0, 1, 2], "degrees_east"),
        ]:
            ds.createDimension(name, None if name == "time" else len(values))
            v = ds.createVariable(name, "f8", (name,))
            v.units = units
            v[:] = values
        ds["depth"].positive = "down"
        v = ds.createVariable(
            "sst", "f4", ("time", "depth", "lat", "lon"), fill_value=fill
        )
        data = np.stack([SERIES, SERIES[::-1]]).transpose(2, 0, 1).reshape(12, 2, 2, 3)
        v[:] = data if fill is None else np.where(np.isnan(data), fill, data)
    return str(ff)


def read(ds):
    ds.run()
    # netCDF4 fails if CDO has written GRIB
    with netCDF4.Dataset(ds.current[0]) as x:
        return np.ma.filled(x["sst"][:].astype("float64"), N)


def expected(method, limit, days=DAYS):
    result = []
    for series in SERIES:
        x = pd.Series(series, index=days)
        if method == "forward":
            y = x.ffill(limit=limit)
        elif method == "backward":
            y = x.bfill(limit=limit)
        elif method == "linear":
            # interpolate raises an error for a series that is all missing in some versions
            y = x
            if x.notna().any():
                y = x.interpolate("index", limit=limit, limit_area="inside")
        else:
            y = x.copy()
            valid = np.flatnonzero(x.notna())
            for i in np.flatnonzero(x.isna()):
                before, after = valid[valid < i], valid[valid > i]
                if len(valid) == 0:
                    continue
                # position in the gap, from its start unless nothing is before it
                position = i - before[-1] if len(before) else after[0] - i
                if limit is None or position <= limit:
                    y.iloc[i] = x.iloc[valid[np.argmin(np.abs(days[valid] - days[i]))]]
        result.append(y.values)
    result = np.array(result)
    return np.stack([result, result[::-1]]).transpose(2, 0, 1).reshape(12, 2, 2, 3)


def skip_nan(fill):
    if session_info["cdo"] == "2.4.1" and fill is not None and np.isnan(fill):
        pytest.skip("CDO 2.4.1 does not work with NaN fill values")


class TestFill:
    @pytest.mark.parametrize("fill", [1e20, -999.0, -9e33, 9.969209968386869e36, N, None])
    @pytest.mark.parametrize("limit", [None, 1, 2, 3])
    @pytest.mark.parametrize("method", METHODS)
    def test_values(self, tmp_path, method, limit, fill):
        skip_nan(fill)
        ds = nc.open_data(make(tmp_path / "a.nc", fill), checks=False)
        ds.fill_time(method=method, limit=limit)
        np.testing.assert_allclose(read(ds), expected(method, limit), rtol=1e-6)

    def test_default_is_linear(self, tmp_path):
        ds = nc.open_data(make(tmp_path / "a.nc"), checks=False)
        ds.fill_time()
        assert ds.history == ["cdo -timfillmiss,method=linear"]
        np.testing.assert_allclose(read(ds), expected("linear", None), rtol=1e-6)

    def test_numpy_limit(self, tmp_path):
        ds = nc.open_data(make(tmp_path / "a.nc"), checks=False)
        ds.fill_time("forward", np.int64(2))
        np.testing.assert_allclose(read(ds), expected("forward", 2), rtol=1e-6)

    def test_original_unchanged(self, tmp_path):
        ff = make(tmp_path / "a.nc")
        before = hashlib.md5(open(ff, "rb").read()).hexdigest()
        ds = nc.open_data(ff, checks=False)
        ds.fill_time()
        ds.run()
        assert ds.current[0] != ff
        assert hashlib.md5(open(ff, "rb").read()).hexdigest() == before

    def test_commands_before_and_after(self, tmp_path):
        ds = nc.open_data(make(tmp_path / "a.nc"), checks=False)
        ds.as_missing([10, 12])
        ds.fill_time(method="forward")
        ds.tmax()
        # 10, 11 and 12 are filled with the last value below them
        x = read(ds)
        assert x.shape == (1, 2, 2, 3)
        np.testing.assert_array_equal(x[0, 0].ravel(), [6, 9, N, 7, 2, 9])

    def test_twice(self, tmp_path):
        ds = nc.open_data(make(tmp_path / "a.nc"), checks=False)
        ds.fill_time(method="forward")
        ds.fill_time(method="backward")
        x = read(ds)
        assert np.isnan(x[:, 0, 0, 2]).all()
        assert np.isnan(x).sum() == 24

    @pytest.mark.parametrize("run", [True, False])
    def test_after_merge(self, tmp_path, run):
        files = [make(tmp_path / "a.nc"), make(tmp_path / "b.nc", start=20)]
        ds = nc.open_data(files, checks=False)
        ds.merge("time")
        if run:
            ds.run()
        ds.fill_time(method="forward")
        x = read(ds)
        assert x.shape[0] == 24
        # the first cell is missing at the end of one file and the start of the next
        np.testing.assert_array_equal(x[11:15, 0, 0, 0], [11, 11, 11, 3])


class TestErrors:
    def test_several_files(self, tmp_path):
        files = [make(tmp_path / "a.nc"), make(tmp_path / "b.nc", start=20)]
        ds = nc.open_data(files, checks=False)
        with pytest.raises(ValueError, match="single file"):
            ds.fill_time()
        assert ds.current == files and len(ds.history) == 0
        # nothing should be run
        ds.tmean()
        with pytest.raises(ValueError, match="single file"):
            ds.fill_time()
        assert ds.current == files and len(ds.history) == 1

    @pytest.mark.parametrize(
        "kwargs, error",
        [
            (dict(method="cubic"), ValueError),
            (dict(method=None), ValueError),
            (dict(limit=0), ValueError),
            (dict(limit=-1), ValueError),
            (dict(limit=1.5), TypeError),
            (dict(limit="1"), TypeError),
            (dict(limit=True), TypeError),
        ],
    )
    def test_bad_values(self, tmp_path, kwargs, error):
        ds = nc.open_data(make(tmp_path / "a.nc"), checks=False)
        with pytest.raises(error):
            ds.fill_time(**kwargs)
        assert len(ds.history) == 0

    def test_empty(self):
        with pytest.raises(ValueError, match="empty"):
            nc.open_data().fill_time()

    def test_old_cdo(self, tmp_path, monkeypatch):
        ds = nc.open_data(make(tmp_path / "a.nc"), checks=False)
        monkeypatch.setitem(session_info, "cdo", "2.2.2")
        with pytest.raises(ValueError, match="2.3.0"):
            ds.fill_time()

    def test_nan_with_cdo_241(self, tmp_path, monkeypatch):
        ds = nc.open_data(make(tmp_path / "a.nc", N), checks=False)
        monkeypatch.setitem(session_info, "cdo", "2.4.1")
        with pytest.raises(ValueError, match="2.4.1"):
            ds.fill_time()
