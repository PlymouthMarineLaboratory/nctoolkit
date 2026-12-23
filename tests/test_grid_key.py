import netCDF4
import numpy as np
import pandas as pd
import pytest

import nctoolkit as nc
from nctoolkit.grids import grid_key, same_grid


def curvilinear(path, shift=0.0, dtype="f8", value=1.0, name="sst", corner=0.05):
    with netCDF4.Dataset(path, "w") as ds:
        ds.createDimension("y", 3)
        ds.createDimension("x", 4)
        ds.createDimension("nv", 4)
        lon, lat = np.meshgrid(np.arange(4) + 0.1 + shift, np.arange(3) + 50.1)
        for coord, values, units in [
            ("nav_lon", lon, "degrees_east"),
            ("nav_lat", lat, "degrees_north"),
        ]:
            variable = ds.createVariable(coord, dtype, ("y", "x"))
            variable.units = units
            variable.bounds = f"{coord}_bnds"
            variable[:] = values
            bounds = ds.createVariable(f"{coord}_bnds", dtype, ("y", "x", "nv"))
            bounds[:] = values[..., None] + np.array([-1, 1, 1, -1]) * corner
        data = ds.createVariable(name, "f4", ("y", "x"))
        data.coordinates = "nav_lon nav_lat"
        data[:] = value
    return str(path)


def test_same_coordinates_give_same_key(tmp_path):
    a = curvilinear(tmp_path / "a.nc")
    b = curvilinear(tmp_path / "b.nc", value=np.nan, name="sss", dtype="f4")
    assert grid_key(a) == grid_key(b)
    assert same_grid([a, b])


@pytest.mark.parametrize("change", [{"shift": 0.5}, {"corner": 0.1}])
def test_different_coordinates_give_different_keys(tmp_path, change):
    a = curvilinear(tmp_path / "a.nc")
    b = curvilinear(tmp_path / "b.nc", **change)
    assert grid_key(a) != grid_key(b)
    assert not same_grid([a, b])


def test_coordinates_are_hashed_without_cdo(tmp_path, monkeypatch):
    a = curvilinear(tmp_path / "a.nc")
    monkeypatch.setattr("subprocess.run", None)
    assert len(grid_key(a)) == 64


def test_unrecognised_grid_uses_griddes(tmp_path):
    path = str(tmp_path / "generic.nc")
    with netCDF4.Dataset(path, "w") as ds:
        ds.createDimension("a", 3)
        ds.createDimension("b", 4)
        ds.createVariable("sst", "f4", ("a", "b"))[:] = 1
    assert "gridtype" in grid_key(path)


def test_regrid_files_on_different_grids(tmp_path):
    files = [
        curvilinear(tmp_path / "a.nc"),
        curvilinear(tmp_path / "b.nc", shift=1.0, value=2.0),
        curvilinear(tmp_path / "c.nc", value=3.0),
    ]
    ds = nc.open_data(files, checks=False)
    ds.regrid(pd.DataFrame({"lon": [1.1], "lat": [51.1]}), method="nn")
    values = sorted(float(nc.open_data(ff).to_xarray().sst.values.ravel()[0]) for ff in ds)
    assert values == [1.0, 2.0, 3.0]
