import shutil

import numpy as np
import pytest
import xarray as xr

import nctoolkit as nc
from fvcom_helpers import fvcom_file

nc.options(lazy=True)

REGULAR = "data/sst.mon.mean.nc"
CURVILINEAR = "data/foo.nc"


def load(ff):
    with xr.open_dataset(ff, decode_times=False) as ds:
        return ds.load()


def horizontal(ds):
    """Names of the data on the grid, and of its x and y dimensions"""
    name = [x for x in ds.data_vars if ds[x].ndim >= 3 and "bnds" not in x][0]
    return name, ds[name].dims[-1], ds[name].dims[-2]


def same(ds, ff, x=slice(None), y=slice(None), time=slice(None)):
    """Is ds the same as the box selected by xarray?"""
    ds.run()
    new, old = load(ds.current[0]), load(ff)
    name, x_dim, y_dim = horizontal(old)
    old = old.isel({x_dim: x, y_dim: y})
    old_values, new_values = old[name], new[name]
    if "time" in old_values.dims:
        old_values = old_values.isel(time=time)
    old_values = old_values.values
    assert old_values.size > 0
    np.testing.assert_allclose(
        new_values.values.reshape(old_values.shape), old_values, rtol=1e-6
    )
    for coord in old.coords:
        if set(old[coord].dims) & {x_dim, y_dim}:
            np.testing.assert_allclose(
                new[coord].values.ravel(), old[coord].values.ravel(), rtol=1e-6
            )


@pytest.fixture
def grids(tmp_path):
    """Make a file with variables on the grids given, as {name: (dims, shape)}"""

    def make(**variables):
        ds = xr.Dataset(
            {
                key: (dims, np.arange(float(np.prod(shape))).reshape(shape))
                for key, (dims, shape) in variables.items()
            }
        )
        for dim in ds.sizes:
            for start, units in [("lon", "degrees_east"), ("lat", "degrees_north")]:
                if dim.startswith(start):
                    ds[dim] = (dim, np.arange(float(ds.sizes[dim])), {"units": units})
        ff = str(tmp_path / "grids.nc")
        ds.to_netcdf(ff)
        return ff

    return make


class TestSelect:
    @pytest.mark.parametrize("ff", [REGULAR, CURVILINEAR])
    @pytest.mark.parametrize(
        "kwargs, x, y",
        [
            (dict(x=[2, 10], y=[3, 5]), slice(2, 11), slice(3, 6)),
            (dict(y=[3, 5], x=[2, 10]), slice(2, 11), slice(3, 6)),
            (dict(X=(2, 10)), slice(2, 11), slice(None)),
            (dict(y=[0, 5]), slice(None), slice(0, 6)),
            (dict(x=range(0, 10)), slice(0, 10), slice(None)),
            (dict(x=4, y=np.int64(7)), slice(4, 5), slice(7, 8)),
            (dict(x=0, y=0), slice(0, 1), slice(0, 1)),
            (dict(x=[-10, -1], y=-1), slice(-10, None), slice(-1, None)),
            (dict(x=[5, -3]), slice(5, -2), slice(None)),
        ],
    )
    def test_matches_xarray(self, ff, kwargs, x, y):
        ds = nc.open_data(ff, checks=False)
        ds.subset(time=0)
        ds.subset(**kwargs)
        same(ds, ff, x, y, slice(0, 1))

    def test_last_cells(self):
        ds = nc.open_data(REGULAR, checks=False)
        ds.subset(time=0, x=[0, 99], y=[0, 29])
        same(ds, REGULAR, time=slice(0, 1))

    def test_is_one_lazy_command(self):
        ds = nc.open_data(REGULAR, checks=False)
        ds.subset(x=[0, 1], y=[0, 2])
        assert len(ds.history) == 1
        assert "-selindexbox,1,2,1,3" in ds.history[0]
        assert ds.current[0].endswith(REGULAR)

    @pytest.mark.parametrize("first", ["x", "years"])
    def test_with_years_and_times(self, first):
        kwargs = dict(x=[2, 4], years=1970, time=0)
        if first == "years":
            kwargs = dict(years=1970, time=0, x=[2, 4])
        ds = nc.open_data(REGULAR, checks=False)
        ds.subset(**kwargs)
        ds.run()
        other = nc.open_data(REGULAR, checks=False)
        other.subset(years=1970)
        other.subset(time=0)
        other.run()
        old = load(other.current[0]).sst.isel(lon=slice(2, 5))
        np.testing.assert_array_equal(load(ds.current[0]).sst.values, old.values)

    def test_uses_the_grid_after_waiting_commands(self):
        ds = nc.open_data(REGULAR, checks=False)
        ds.subset(time=0)
        ds.subset(x=[10, 19])
        ds.subset(x=[5, 9])
        same(ds, REGULAR, slice(15, 20), time=slice(0, 1))

        ds = nc.open_data(REGULAR, checks=False)
        ds.subset(time=0)
        ds.subset(x=[10, 19])
        with pytest.raises(ValueError, match="10 cells"):
            ds.subset(x=[5, 10])

    def test_several_files(self):
        files = ["data/2003.nc", "data/2004.nc"]
        ds = nc.open_data(files, checks=False)
        ds.subset(x=[1, 3], y=[2, 5])
        ds.run()
        assert len(ds) == 2
        for new, old in zip(ds.current, files):
            new, old = load(new), load(old)
            name, x_dim, y_dim = horizontal(old)
            old = old.isel({x_dim: slice(1, 4), y_dim: slice(2, 6)})
            np.testing.assert_allclose(new[name].values, old[name].values, rtol=1e-6)

    def test_file_name_with_a_space(self, tmp_path):
        ff = str(tmp_path / "a file.nc")
        shutil.copy(CURVILINEAR, ff)
        ds = nc.open_data(ff, checks=False)
        ds.subset(x=[1, 3], y=[2, 5])
        same(ds, ff, slice(1, 4), slice(2, 6))

    def test_grid_without_coordinates(self, grids):
        ff = grids(a=(("y", "x"), (10, 20)))
        ds = nc.open_data(ff, checks=False)
        ds.subset(x=[1, 3], y=[2, 5])
        ds.run()
        np.testing.assert_array_equal(
            load(ds.current[0]).a.values, load(ff).a.values[2:6, 1:4]
        )


class TestErrors:
    @pytest.mark.parametrize(
        "kwargs, error",
        [
            (dict(x=[1, 2, 3]), ValueError),
            (dict(x=[1]), ValueError),
            (dict(x=range(0, 10, 2)), ValueError),
            (dict(x=range(0)), ValueError),
            (dict(x=[0, 1.5]), TypeError),
            (dict(x=[0, True]), TypeError),
            (dict(x="1"), TypeError),
            (dict(x=None), ValueError),
            (dict(x=[5, 2]), ValueError),
            (dict(x=[-1, 2]), ValueError),
            (dict(x=[0, 100]), ValueError),
            (dict(x=[-101, 5]), ValueError),
            (dict(y=30), ValueError),
            (dict(x=[0, 5], lon=[-10, 10]), ValueError),
            (dict(lat=[40, 50], y=[0, 5]), ValueError),
        ],
    )
    def test_bad_values(self, kwargs, error):
        ds = nc.open_data(REGULAR, checks=False)
        with pytest.raises(error):
            ds.subset(**kwargs)
        assert len(ds.history) == 0

    def test_box_must_fit_every_grid(self, grids):
        ff = grids(a=(("lat", "lon"), (10, 20)), u=(("lat", "lon_u"), (10, 21)))
        ds = nc.open_data(ff, checks=False)
        with pytest.raises(ValueError, match="20 cells"):
            ds.subset(x=[0, 20])
        ds.subset(x=[0, 19])
        ds.run()
        new = load(ds.current[0])
        assert new.a.shape == (10, 20)
        assert new.u.shape == (10, 20)

    def test_variable_without_rows_and_columns(self, grids):
        ff = grids(a=(("lat", "lon"), (10, 20)), p=(("station",), (7,)))
        ds = nc.open_data(ff, checks=False)
        with pytest.raises(ValueError, match="rows and columns"):
            ds.subset(x=[0, 3])
        ds.subset(variable="a")
        ds.subset(x=[0, 3])
        ds.run()
        assert load(ds.current[0]).a.shape == (10, 4)

    def test_fvcom(self, tmp_path):
        ff = str(tmp_path / "fvcom.nc")
        fvcom_file(ff)
        ds = nc.open_fvcom(ff, ["temp"])
        with pytest.raises(TypeError, match="FVCOM"):
            ds.subset(x=[0, 3])
