import warnings

import netCDF4
import numpy as np
import pandas as pd
import pytest

import nctoolkit as nc
from nctoolkit import runners
from nctoolkit.grids import mask_changes_with_level
from nctoolkit.session import session_info


def make(path, variables=("x",), start=0, levels=3, depth_mask=True, seed=0):
    rng = np.random.default_rng(seed)
    with netCDF4.Dataset(path, "w") as ds:
        ds.createDimension("time", None)
        ds.createDimension("lev", levels)
        ds.createDimension("lat", 20)
        ds.createDimension("lon", 30)
        time = ds.createVariable("time", "f8", ("time",))
        time.units = "days since 2000-01-01"
        time[:] = [start, start + 1]
        lev = ds.createVariable("lev", "f8", ("lev",))
        lev.axis = "Z"
        lev.units = "m"
        lev[:] = np.arange(levels) * 10 + 5
        lat = ds.createVariable("lat", "f8", ("lat",))
        lat.units = "degrees_north"
        lat[:] = np.linspace(-60, 60, 20)
        lon = ds.createVariable("lon", "f8", ("lon",))
        lon.units = "degrees_east"
        lon[:] = np.linspace(0, 348, 30)
        for name in variables:
            variable = ds.createVariable(
                name, "f4", ("time", "lev", "lat", "lon"), fill_value=-999.0
            )
            values = np.ma.array(rng.random((2, levels, 20, 30)) * 10)
            for k in range(levels):
                values[:, k, :, : 3 + 4 * k * depth_mask] = np.ma.masked
            variable[:] = values
    return str(path)


def target_grid():
    lon, lat = np.meshgrid([0, 12, 24], [0, 6, 12])
    return pd.DataFrame({"lon": lon.ravel(), "lat": lat.ravel()})


def values(ff, name="x"):
    with netCDF4.Dataset(ff) as ds:
        return np.ma.filled(ds[name][:], np.nan)


@pytest.fixture
def four_cores():
    nc.options(cores=4)
    yield
    session_info["cores"] = 1


@pytest.mark.parametrize(
    "zip, options",
    [(True, "-z zip_1"), (5, "-z zip_5"), ("zip_9", "-z zip_9"), (False, None)],
)
def test_to_nc_compression(tmp_path, zip, options):
    ds = nc.open_data(make(tmp_path / "a.nc"), checks=False)
    ds.to_nc(str(tmp_path / "out.nc"), zip=zip)
    if options is None:
        assert "-z " not in ds.history[-1]
    else:
        assert options in ds.history[-1]


@pytest.mark.parametrize("zip", [0.5, 10, "zip_0", "gzip"])
def test_to_nc_bad_compression(tmp_path, zip):
    ds = nc.open_data(make(tmp_path / "a.nc"), checks=False)
    with pytest.raises(ValueError):
        ds.to_nc(str(tmp_path / "out.nc"), zip=zip)


def test_threads_only_where_they_help(four_cores):
    assert runners.add_threads("cdo -gencon,grid in out").startswith("cdo -P 4 ")
    assert runners.add_threads("cdo -L -runmean,3 in out").startswith("cdo -P 4 -L")
    for command in ["cdo -timmean in out", "cdo -remapbil,grid in out", "ncks in out"]:
        assert runners.add_threads(command) == command


def test_no_threads_by_default():
    assert runners.add_threads("cdo -gencon,grid in out") == "cdo -gencon,grid in out"


@pytest.mark.parametrize("method", ["con", "laf"])
def test_weights_for_every_level(tmp_path, method):
    files = [make(tmp_path / f"{i}.nc", start=2 * i, seed=i) for i in range(2)]
    grid = target_grid()

    together = nc.open_data(files, checks=False)
    together.regrid(grid, method=method)
    for ff, out in zip(files, together):
        alone = nc.open_data(ff, checks=False)
        alone.regrid(grid, method=method)
        np.testing.assert_allclose(values(out), values(alone.current[0]), rtol=1e-5)


def test_recycled_weights_for_every_level(tmp_path):
    grid = str(tmp_path / "grid.nc")
    with netCDF4.Dataset(grid, "w") as ds:
        for name, units, points in [
            ("lat", "degrees_north", [0, 6, 12]),
            ("lon", "degrees_east", [0, 12, 24]),
        ]:
            ds.createDimension(name, 3)
            variable = ds.createVariable(name, "f8", (name,))
            variable.units = units
            variable[:] = points
        ds.createVariable("z", "f4", ("lat", "lon"))[:] = 0

    first = nc.open_data(make(tmp_path / "a.nc"), checks=False)
    first.regrid(grid, method="con", recycle=True)
    assert "?" in first._weights
    second = nc.open_data(make(tmp_path / "b.nc", seed=1), checks=False)
    second.regrid(first)
    second.run()
    assert values(second.current[0]).shape == (2, 3, 3, 3)


def test_mask_changes_with_level(tmp_path):
    assert mask_changes_with_level(make(tmp_path / "a.nc"))
    assert not mask_changes_with_level(make(tmp_path / "b.nc", depth_mask=False))


def test_merge_drops_variables_not_in_all_files(tmp_path):
    files = [
        make(tmp_path / "a.nc", ("x",)),
        make(tmp_path / "b.nc", ("x", "y"), start=2),
    ]
    ds = nc.open_data(files, checks=False)
    with pytest.warns(UserWarning, match="ignored when merging: y"):
        ds.merge("time", check=False)
        ds.run()
    assert ds.variables == ["x"]
    assert len(ds.times) == 4


def test_merge_does_not_warn_when_variables_match(tmp_path):
    files = [make(tmp_path / "a.nc"), make(tmp_path / "b.nc", start=2)]
    ds = nc.open_data(files, checks=False)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        ds.merge("time", check=False)
        ds.run()
    assert not [x for x in caught if "ignored" in str(x.message)]


@pytest.mark.parametrize("copies", [1, 2])
def test_spatial_sum_by_area(tmp_path, copies):
    files = [make(tmp_path / f"{i}.nc", levels=1) for i in range(copies)]
    ds = nc.open_data(files, checks=False)
    ds.spatial_sum(by_area=True)
    ds.run()

    area = nc.open_data(files[0], checks=False)
    area.cell_area(join=False)
    area.run()
    cells = values(area.current[0], "cell_area")
    expected = np.nansum(values(files[0]) * cells, axis=(-2, -1))
    np.testing.assert_allclose(values(ds.current[0]).squeeze(), expected.squeeze(), rtol=1e-5)
