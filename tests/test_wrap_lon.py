import netCDF4
import numpy as np
import pytest

import nctoolkit as nc

nc.options(lazy=True)

RANGES = {"0-360": (0, 360), "-180-180": (-180, 180)}


def make(ff, *lons, dtype="f8", bounds=False, extra=False, lat=(-90, 0, 90)):
    """A file with one grid per set of longitudes. The values give the position of each cell"""
    with netCDF4.Dataset(ff, "w") as ds:
        ds.createDimension("time", None)
        ds.createDimension("bnds", 2)
        v = ds.createVariable("time", "f8", ("time",))
        v.units = "days since 2000-01-01"
        v[:] = [0, 1]
        for i, lon in enumerate(lons):
            s = "" if i == 0 else str(i + 1)
            lon = np.asarray(lon, dtype=dtype)
            lats = np.asarray(lat, dtype=dtype)
            for name, values, units in [
                ("lat" + s, lats, "degrees_north"),
                ("lon" + s, lon, "degrees_east"),
            ]:
                ds.createDimension(name, len(values))
                v = ds.createVariable(name, dtype, (name,))
                v.units = units
                v[:] = values
            if bounds:
                v.bounds = "lon_bnds" + s
                v.actual_range = np.array([lon.min(), lon.max()], dtype=dtype)
                half = (lon[1] - lon[0]) / 2
                b = ds.createVariable("lon_bnds" + s, "f8", ("lon" + s, "bnds"))
                b[:] = np.c_[lon - half, lon + half]
            v = ds.createVariable("x" + s, "f4", ("time", "lat" + s, "lon" + s), fill_value=1e20)
            v[:] = (
                np.array([0, 10000])[:, None, None]
                + np.arange(len(lats))[None, :, None] * 1000
                + np.round(lon % 360, 2)[None, None, :]
            )
        if extra:
            ds.createVariable("ts", "f4", ("time",))[:] = [5, 6]
    return str(ff)


def check(ds, to, n, suffix=""):
    """Check every value is still at its true position, and return the longitudes"""
    ds.run()
    with netCDF4.Dataset(ds.current[0]) as x:
        lon = np.atleast_1d(np.ma.filled(x["lon" + suffix][:]))
        # CDO writes latitudes once if they are the same in each grid
        lat = x["x" + suffix].dimensions[1]
        lat = np.atleast_1d(x[lat][:])
        values = np.ma.filled(x["x" + suffix][:], np.nan).reshape(2, len(lat), -1)
        bounds = x["lon_bnds"][:] if "lon_bnds" in x.variables else None
    low, high = RANGES[to]
    assert len(lon) == n
    assert lon.min() >= low - 1e-4 and lon.max() <= high + 1e-4
    assert (np.diff(lon) > 0).all()
    expected = (
        np.array([0, 10000])[:, None, None]
        + np.arange(len(lat))[None, :, None] * 1000
        + (lon % 360)[None, None, :]
    )
    off = (values - expected + 180) % 360 - 180
    assert np.abs(off).max() < 0.02
    # time steps and latitudes are not mixed up
    assert np.abs(values - expected).max() < 361
    if bounds is not None:
        np.testing.assert_allclose(bounds.mean(axis=1), lon, atol=1e-3)
    return lon


GRIDS = {
    "global": np.arange(-180, 180, 30),
    "global_half": np.arange(0.5, 360, 1),
    "odd": np.arange(7) * 360 / 7,
    "offset": np.arange(20.5, 380, 1),
    "negative": np.arange(-279.5, 80, 1),
    "across_0": np.arange(-10, 11, 5),
    "across_360": np.arange(350, 371, 5),
    "across_180": np.arange(170, 191, 5),
    "across_-180": np.arange(-190, -169, 5),
    "west": np.arange(-30, -9, 5),
    "west_360": np.arange(200, 221, 5),
    "east": np.arange(10, 31, 5),
    "half": np.arange(0, 181, 20),
    "half_west": np.arange(-180, 1, 20),
}


@pytest.mark.parametrize("to", RANGES)
@pytest.mark.parametrize("dtype", ["f4", "f8"])
@pytest.mark.parametrize("grid", GRIDS)
def test_grids(tmp_path, grid, dtype, to):
    lon = GRIDS[grid]
    ds = nc.open_data(make(tmp_path / "a.nc", lon, dtype=dtype, bounds=True), checks=False)
    ds.wrap_lon(to)
    check(ds, to, len(lon))


@pytest.mark.parametrize("to", RANGES)
def test_round_trip(tmp_path, to):
    other = [x for x in RANGES if x != to][0]
    start = np.arange(RANGES[to][0], RANGES[to][1], 30)
    ds = nc.open_data(make(tmp_path / "a.nc", start), checks=False)
    ds.wrap_lon(other)
    ds.wrap_lon(to)
    np.testing.assert_allclose(check(ds, to, 12), start)


def test_shift_metadata(tmp_path):
    ff = make(tmp_path / "a.nc", np.arange(200, 221, 5), bounds=True)
    ds = nc.open_data(ff, checks=False)
    ds.wrap_lon("-180-180")
    np.testing.assert_allclose(check(ds, "-180-180", 5), np.arange(-160, -139, 5))
    with netCDF4.Dataset(ds.current[0]) as x:
        assert x["lon"].actual_range.tolist() == [-160, -140]
        assert x["lon_bnds"][0].tolist() == [-162.5, -157.5]
    # the original is not changed
    with netCDF4.Dataset(ff) as x:
        assert x["lon"][0] == 200


@pytest.mark.parametrize(
    "lon,to", [(np.arange(0, 361, 30), "-180-180"), (np.arange(-180, 181, 30), "0-360")]
)
def test_repeated_column(tmp_path, lon, to):
    files = [make(tmp_path / f"{i}.nc", lon) for i in range(2)]
    ds = nc.open_data(files, checks=False)
    ds.wrap_lon(to)
    check(ds, to, 12)
    assert len(ds) == 2

    # not removed when nothing needs to change
    other = [x for x in RANGES if x != to][0]
    ds = nc.open_data(files[0], checks=False)
    ds.wrap_lon(other)
    assert ds.history == []
    check(ds, other, 13)

    # cannot be done when only some of the grids repeat
    ds = nc.open_data([files[0], make(tmp_path / "b.nc", lon[:-1])], checks=False)
    with pytest.raises(ValueError, match="repeat"):
        ds.wrap_lon(to)
    ds = nc.open_data(make(tmp_path / "c.nc", lon, np.arange(0, 21, 10)), checks=False)
    with pytest.raises(ValueError, match="repeat"):
        ds.wrap_lon(to)


def test_several_grids(tmp_path):
    ff = make(tmp_path / "a.nc", np.arange(0, 360, 30), np.arange(200, 221, 5), extra=True)
    ds = nc.open_data(ff, checks=False)
    ds.wrap_lon("-180-180")
    check(ds, "-180-180", 12)
    check(ds, "-180-180", 5, suffix="2")
    with netCDF4.Dataset(ds.current[0]) as x:
        assert x["ts"][:].tolist() == [5, 6]


def test_rounded_poles(tmp_path):
    ff = make(tmp_path / "a.nc", np.arange(0, 360, 30), lat=(90.00001, 0, -90.00001))
    ds = nc.open_data(ff, checks=False)
    ds.wrap_lon("-180-180")
    check(ds, "-180-180", 12)
    with netCDF4.Dataset(ds.current[0]) as x:
        assert len(x["lat"]) == 3


def test_different_files(tmp_path):
    lons = [np.arange(0, 360, 30), np.arange(200, 221, 5), np.arange(0, 21, 5)]
    ds = nc.open_data([make(tmp_path / f"{i}.nc", x) for i, x in enumerate(lons)], checks=False)
    ds.wrap_lon("-180-180")
    ds.run()
    for ff, lon in zip(ds.current, lons):
        check(nc.open_data(ff, checks=False), "-180-180", len(lon))


def test_after_and_before_other_methods(tmp_path):
    ds = nc.open_data(make(tmp_path / "a.nc", np.arange(0, 360, 30)), checks=False)
    ds.subset(lon=[-60, 60])
    ds.wrap_lon("0-360")
    ds.subset(time=1)
    ds.run()
    with netCDF4.Dataset(ds.current[0]) as x:
        assert x["lon"][:].tolist() == [0, 30, 60, 300, 330]
        assert x["x"][0, 0].tolist() == [10000, 10030, 10060, 10300, 10330]


def test_real_data():
    ds = nc.open_data("data/sst.mon.mean.nc", checks=False)
    ds.subset(time=0)
    ds.run()
    new = ds.copy()
    new.wrap_lon("-180-180")
    a, b = ds.to_xarray(), new.to_xarray()
    a = a.assign_coords(lon=(a.lon + 180) % 360 - 180).sortby("lon")
    np.testing.assert_allclose(b.lon, a.lon)
    np.testing.assert_array_equal(b.sst.values, a.sst.values)


def test_curvilinear(tmp_path):
    ff = str(tmp_path / "a.nc")
    with netCDF4.Dataset(ff, "w") as x:
        x.createDimension("y", 3)
        x.createDimension("x", 4)
        lon, lat = np.meshgrid([200, 210, 220, 230.0], [0, 10, 20.0])
        for name, values, units in [("lon", lon, "degrees_east"), ("lat", lat, "degrees_north")]:
            v = x.createVariable(name, "f8", ("y", "x"))
            v.units = units
            v[:] = values
        v = x.createVariable("sst", "f4", ("y", "x"))
        v.coordinates = "lon lat"
        v[:] = lon
    ds = nc.open_data(ff, checks=False)
    with pytest.raises(TypeError, match="curvilinear"):
        ds.wrap_lon("0-360")


def test_errors(tmp_path):
    ds = nc.open_data(make(tmp_path / "a.nc", np.arange(0, 360, 30)), checks=False)
    with pytest.raises(TypeError):
        ds.wrap_lon()
    with pytest.raises(TypeError):
        ds.wrap_lon(360)
    with pytest.raises(ValueError):
        ds.wrap_lon("0-180")
    with pytest.raises(ValueError):
        nc.DataSet().wrap_lon("0-360")
