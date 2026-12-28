import hashlib

import netCDF4
import numpy as np
import pytest
import xarray as xr

import nctoolkit as nc

nc.options(lazy=True)

# uneven time steps
DAYS = np.array([0, 1, 2, 5, 6, 9.0])


def make(ff, fill=1e20, start=0, days=DAYS):
    """
    Two variables with gaps, one with depths.
    With a fill of None, there are NaNs but nothing says that they are missing
    """
    rng = np.random.default_rng(int(start))
    with netCDF4.Dataset(ff, "w") as ds:
        for name, values, units in [
            ("time", days + start, "days since 2000-01-01"),
            ("depth", [0, 10], "m"),
            ("lat", [0, 1, 2], "degrees_north"),
            ("lon", [0, 1, 2, 3], "degrees_east"),
        ]:
            ds.createDimension(name, None if name == "time" else len(values))
            v = ds.createVariable(name, "f8", (name,))
            v.units = units
            v[:] = values
        ds["depth"].positive = "down"
        for name, dims in [
            ("sst", ("time", "lat", "lon")),
            ("temp", ("time", "depth", "lat", "lon")),
        ]:
            v = ds.createVariable(name, "f4", dims, fill_value=fill)
            v.units = "degC"
            shape = (len(days),) + tuple(len(ds.dimensions[x]) for x in dims[1:])
            data = rng.normal(10, 5, shape)
            data[rng.random(shape) < 0.2] = np.nan
            v[:] = data if fill is None else np.where(np.isnan(data), fill, data)
    return str(ff)


def load(ff):
    # the engine makes this fail if CDO has written GRIB
    with xr.open_dataset(ff, engine="netcdf4") as ds:
        return ds.load()


def same(new, old):
    np.testing.assert_array_equal(new.time.values, old.time.values)
    for name in ["sst", "temp"]:
        assert new[name].dims == old[name].dims
        assert new[name].attrs["units"] == "degC"
        np.testing.assert_allclose(new[name].values, old[name].values, atol=1e-5)


class TestDiff:
    @pytest.mark.parametrize("fill", [1e20, -999.0, np.nan, None])
    def test_matches_xarray(self, tmp_path, fill):
        ff = make(tmp_path / "a.nc", fill)
        ds = nc.open_data(ff, checks=False)
        ds.tdiff()
        assert ds.history == ["cdo -deltat"]
        ds.run()
        new, old = load(ds.current[0]), load(ff)
        assert old.sst.isnull().any()
        assert new.sizes["time"] == len(DAYS) - 1
        same(new, old.diff("time"))

    def test_original_unchanged(self, tmp_path):
        ff = make(tmp_path / "a.nc")
        before = hashlib.md5(open(ff, "rb").read()).hexdigest()
        ds = nc.open_data(ff, checks=False)
        ds.tdiff()
        ds.run()
        assert ds.current[0] != ff
        assert hashlib.md5(open(ff, "rb").read()).hexdigest() == before

    def test_commands_before_and_after(self, tmp_path):
        ff = make(tmp_path / "a.nc")
        ds = nc.open_data(ff, checks=False)
        ds.subset(time=[0, 1, 2, 3])
        ds.multiply(2)
        ds.tdiff()
        ds.add(1)
        assert len(ds.history) == 1
        ds.run()
        same(load(ds.current[0]), (load(ff).isel(time=slice(0, 4)) * 2).diff("time") + 1)

    def test_twice(self, tmp_path):
        ff = make(tmp_path / "a.nc")
        ds = nc.open_data(ff, checks=False)
        ds.tdiff()
        ds.tdiff()
        ds.run()
        same(load(ds.current[0]), load(ff).diff("time", n=2))

    @pytest.mark.parametrize("run", [True, False])
    def test_after_merge(self, tmp_path, run):
        files = [make(tmp_path / "a.nc"), make(tmp_path / "b.nc", start=20)]
        ds = nc.open_data(files, checks=False)
        ds.merge("time")
        if run:
            ds.run()
        ds.tdiff()
        ds.run()
        assert len(ds) == 1
        old = xr.concat([load(ff) for ff in files], "time")
        new = load(ds.current[0])
        # this includes the difference between the files
        assert new.sizes["time"] == 2 * len(DAYS) - 1
        same(new, old.diff("time"))


class TestErrors:
    def test_several_files(self, tmp_path):
        files = [make(tmp_path / "a.nc"), make(tmp_path / "b.nc", start=20)]
        ds = nc.open_data(files, checks=False)
        with pytest.raises(ValueError, match="single file"):
            ds.tdiff()
        assert ds.current == files and len(ds.history) == 0
        # nothing should be run
        ds.multiply(2)
        history = list(ds.history)
        with pytest.raises(ValueError, match="single file"):
            ds.tdiff()
        assert ds.current == files and ds.history == history

    def test_one_time_step(self, tmp_path):
        ds = nc.open_data(make(tmp_path / "a.nc", days=DAYS[:1]), checks=False)
        with pytest.raises(ValueError, match="2 time steps"):
            ds.tdiff()

    def test_empty(self):
        with pytest.raises(ValueError, match="empty"):
            nc.open_data().tdiff()
