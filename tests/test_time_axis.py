import datetime

import netCDF4
import numpy as np
import pandas as pd
import pytest

import nctoolkit as nc

nc.options(lazy=True)


def make(ff, units="days since 1990-01-01", calendar=None, time=True, bounds=False, dtype="f8", start=0):
    with netCDF4.Dataset(ff, "w") as ds:
        for name, n in [("time", None), ("lat", 2), ("lon", 3), ("bnds", 2)]:
            ds.createDimension(name, n)
        for name, values, unit in [
            ("lat", [0, 1], "degrees_north"),
            ("lon", [0, 1, 2], "degrees_east"),
        ]:
            v = ds.createVariable(name, "f8", (name,))
            v.units = unit
            v[:] = values
        if time:
            v = ds.createVariable("time", dtype, ("time",))
            v[:] = np.arange(5) + start
            if units is not None:
                v.units = units
            if calendar is not None:
                v.calendar = calendar
            if bounds:
                v.bounds = "time_bnds"
                b = ds.createVariable("time_bnds", "f8", ("time", "bnds"))
                b[:] = np.c_[np.arange(5), np.arange(5) + 1]
        ds.createVariable("x", "f4", ("time", "lat", "lon"))[:] = np.arange(30).reshape(5, 2, 3)
    return str(ff)


def times(ds):
    """The times, and check the values"""
    ds.run()
    with netCDF4.Dataset(ds.current[0]) as x:
        t = x["time"]
        np.testing.assert_array_equal(x["x"][:], np.arange(30).reshape(5, 2, 3))
        dates = netCDF4.num2date(t[:], t.units, t.calendar)
        return [d.strftime("%Y-%m-%d %H:%M:%S") for d in dates]


@pytest.mark.parametrize(
    "step,freq",
    [
        ("30 seconds", "30s"),
        ("15 minutes", "15min"),
        ("6 hours", "6h"),
        ("1 day", "1D"),
        ("10days", "10D"),
        ("2 weeks", "14D"),
        ("month", "MS"),
        ("3 Months", "3MS"),
        ("1 year", "YS"),
    ],
)
@pytest.mark.parametrize("dtype", ["f8", "i4"])
def test_steps(tmp_path, step, freq, dtype):
    ds = nc.open_data(make(tmp_path / "a.nc", dtype=dtype), checks=False)
    ds.set_time_axis(start="2000-01-01 06:30", step=step)
    expected = pd.date_range("2000-01-01 06:30", periods=5, freq=freq)
    assert times(ds) == list(expected.strftime("%Y-%m-%d %H:%M:%S"))
    # xarray cannot read times stored as months or years
    assert list(pd.to_datetime(ds.to_xarray().time.values)) == list(expected)


@pytest.mark.parametrize(
    "start",
    [
        "2000-01-02 03:04:05",
        "2000/1/2 3:04:05",
        "2000-01-02T03:04:05",
        datetime.datetime(2000, 1, 2, 3, 4, 5),
        pd.Timestamp("2000-01-02 03:04:05"),
    ],
)
def test_start(tmp_path, start):
    ds = nc.open_data(make(tmp_path / "a.nc"), checks=False)
    ds.set_time_axis(start=start, step="1 day")
    assert times(ds)[:2] == ["2000-01-02 03:04:05", "2000-01-03 03:04:05"]


def test_date(tmp_path):
    ds = nc.open_data(make(tmp_path / "a.nc"), checks=False)
    ds.set_time_axis(start=datetime.date(2000, 1, 2), step="1 day")
    assert times(ds)[0] == "2000-01-02 00:00:00"


@pytest.mark.parametrize("args", [{"units": None}, {"time": False}, {"units": "months since 1990-01-01"}])
def test_bad_times(tmp_path, args):
    ds = nc.open_data(make(tmp_path / "a.nc", **args), checks=False)
    ds.set_time_axis(start="2000-01-31", step="1 month")
    assert [x[:10] for x in times(ds)] == [
        "2000-01-31",
        "2000-02-29",
        "2000-03-31",
        "2000-04-30",
        "2000-05-31",
    ]


@pytest.mark.parametrize(
    "calendar,expected",
    [
        ("standard", ["02-28", "02-29", "03-01", "03-02", "03-03"]),
        ("noleap", ["02-28", "03-01", "03-02", "03-03", "03-04"]),
        ("360_day", ["02-28", "02-29", "02-30", "03-01", "03-02"]),
    ],
)
def test_calendars(tmp_path, calendar, expected):
    ff = make(tmp_path / "a.nc", calendar=calendar)
    ds = nc.open_data(ff, checks=False)
    ds.set_time_axis(start="2000-02-28", step="1 day")
    assert [x[5:10] for x in times(ds)] == expected

    # dates that are only in some calendars
    for start, valid in [
        ("2000-02-29", calendar != "noleap"),
        ("2000-02-30", calendar == "360_day"),
        ("2000-01-31", calendar != "360_day"),
    ]:
        ds = nc.open_data(ff, checks=False)
        if valid:
            ds.set_time_axis(start=start, step="1 day")
            assert times(ds)[0][:10] == start
        else:
            with pytest.raises(ValueError, match="calendar"):
                ds.set_time_axis(start=start, step="1 day")


def test_bounds(tmp_path):
    ds = nc.open_data(make(tmp_path / "a.nc", bounds=True), checks=False)
    ds.set_time_axis(start="2000-01-01", step="1 day")
    assert times(ds)[-1] == "2000-01-05 00:00:00"
    with netCDF4.Dataset(ds.current[0]) as x:
        assert "time_bnds" not in x.variables


def test_other_methods(tmp_path):
    ds = nc.open_data(make(tmp_path / "a.nc"), checks=False)
    ds.subset(time=[1, 2, 3])
    ds.set_time_axis(start="2000-11-01", step="1 month")
    ds.subset(year=2001)
    ds.run()
    x = ds.to_xarray()
    assert list(x.time.dt.strftime("%Y-%m-%d").values) == ["2001-01-01"]
    assert x.x.values[0, 0, 0] == 18


def test_multiple_files(tmp_path):
    files = [make(tmp_path / f"{i}.nc", start=5 * i) for i in range(2)]
    ds = nc.open_data(files, checks=False)
    with pytest.raises(ValueError, match="single file"):
        ds.set_time_axis(start="2000-01-01", step="1 day")
    assert ds.history == []

    ds.merge("time")
    ds.set_time_axis(start="2000-01-01", step="1 day")
    ds.run()
    assert len(ds) == 1
    x = ds.to_xarray()
    assert list(x.time.dt.dayofyear.values) == list(range(1, 11))


def test_errors(tmp_path):
    ds = nc.open_data(make(tmp_path / "a.nc"), checks=False)
    good = {"start": "2000-01-01", "step": "1 day"}
    for bad in [
        {"start": None},
        {"step": None},
        {"start": "01/02/2000"},
        {"start": "2000"},
        {"start": "2000-13-01"},
        {"start": "2000-01-01 25:00"},
        {"step": "0 days"},
        {"step": "0.5 hours"},
        {"step": "-1 day"},
        {"step": "1 decade"},
        {"step": "1"},
    ]:
        with pytest.raises(ValueError):
            ds.set_time_axis(**{**good, **bad})
    for bad in [{"start": 2000}, {"step": 1}]:
        with pytest.raises(TypeError):
            ds.set_time_axis(**{**good, **bad})
    with pytest.raises(ValueError, match="empty"):
        nc.open_data().set_time_axis(**good)
