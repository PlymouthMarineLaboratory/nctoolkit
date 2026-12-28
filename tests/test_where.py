import os

import numpy as np
import pytest
import xarray as xr

import nctoolkit as nc

nc.options(lazy=True)

TIMES = np.arange("2001-01-01", "2001-01-07", dtype="datetime64[D]").astype("M8[ns]")
LIMIT = 9.0


def coords():
    return {
        "lon": ("lon", np.arange(-150.0, 180, 60), {"units": "degrees_east"}),
        "lat": ("lat", np.arange(-60.0, 61, 30), {"units": "degrees_north"}),
    }


@pytest.fixture(params=[1e20, np.nan], ids=["fill", "nan_fill"])
def files(tmp_path, request):
    """A dataset with gaps, one with levels, and masks"""
    rng = np.random.default_rng(1)

    def save(ds, name):
        encoding = {x: {"_FillValue": np.float32(request.param)} for x in ds.data_vars}
        ds.to_netcdf(tmp_path / name, encoding=encoding)
        return str(tmp_path / name)

    def field(*shape):
        x = rng.normal(10, 5, shape).astype("f4")
        x[rng.random(shape) < 0.2] = np.nan
        return x

    dims = ("time", "lat", "lon")
    flat = xr.Dataset(
        {
            "sst": (dims, field(6, 5, 6), {"units": "degC", "long_name": "Temperature"}),
            "chl": (dims, field(6, 5, 6)),
        },
        coords={"time": TIMES, **coords()},
    )
    depth = ("depth", [0.0, 10.0, 50.0], {"units": "m", "positive": "down", "axis": "Z"})
    deep = xr.Dataset(
        {
            "temp": (("time", "depth", "lat", "lon"), field(6, 3, 5, 6)),
            "surf": (dims, field(6, 5, 6)),
        },
        coords={"time": TIMES, "depth": depth, **coords()},
    )
    mask = xr.Dataset(
        {"mask": (dims, rng.integers(0, 2, (6, 5, 6)).astype("f4"))},
        coords={"time": TIMES, **coords()},
    )
    mask.mask[:, 0, 0] = np.nan
    static = mask.isel(time=0, drop=True)
    return {
        "flat": save(flat, "flat.nc"),
        "deep": save(deep, "deep.nc"),
        "mask": save(mask, "mask.nc"),
        "static": save(static, "static.nc"),
        "two": save(mask.isel(time=[0, 1]), "two.nc"),
        "dir": tmp_path,
    }


def load(ff):
    with xr.open_dataset(ff) as ds:
        return ds.load()


def expected(x, condition, other=None, known=None):
    """xarray's where, apart from missing values staying missing"""
    if other is None:
        return x.where(condition)
    result = x.where(condition, other).where(x.notnull())
    return result if known is None else result.where(known)


def check(ds, answers):
    ds.run()
    result = load(ds.current[0])
    assert set(ds.variables) == set(answers)
    for name, answer in answers.items():
        answer = answer.transpose(*result[name].dims)
        np.testing.assert_allclose(result[name].values, answer.values, rtol=1e-5)


@pytest.mark.parametrize("other", [None, 0, -1.5])
def test_condition(files, other):
    x = load(files["flat"])
    ds = nc.open_data(files["flat"], checks=False)
    ds.where(lambda x: x.sst > 10, other=other)
    known = x.sst.notnull()
    check(ds, {v: expected(x[v], x.sst > 10, other, known) for v in ["sst", "chl"]})


def test_condition_uses_original_values(files):
    # sst is set to 0, which would meet the condition if it were worked out again
    x = load(files["flat"])
    ds = nc.open_data(files["flat"], checks=False)
    ds.where(lambda x: (x.sst < 10) & (x.sst != 0), other=5)
    keep = (x.sst < 10) & (x.sst != 0)
    known = x.sst.notnull()
    check(ds, {v: expected(x[v], keep, 5, known) for v in ["sst", "chl"]})


def test_missing_stays_missing(files):
    # the condition is never missing here
    x = load(files["flat"])
    ds = nc.open_data(files["flat"], checks=False)
    ds.where(lambda x: lat(x.sst) > 0, other=0)
    check(ds, {v: expected(x[v], x.lat > 0, 0) for v in ["sst", "chl"]})
    assert int(load(ds.current[0]).sst.isnull().sum()) == int(x.sst.isnull().sum())


def test_expressions(files):
    x = load(files["flat"])
    low = 5
    limits = {"high": np.float64(15)}
    cases = [
        (
            lambda x: (x.sst > low) & (x["sst"] < limits["high"]),
            (x.sst > 5) & (x.sst < 15),
        ),
        (lambda x: ~(x.sst > LIMIT), x.sst <= 9),
        (lambda x: np.float64(10) < x.sst, x.sst > 10),
        (lambda x: abs(x.sst - 10) ** 2 / 2 <= max(3, 4), abs(x.sst - 10) ** 2 / 2 <= 4),
        (lambda x: -x.sst < -1e1, x.sst > 10),
        (lambda x: max(x.sst, 12) == 12, x.sst <= 12),
        (lambda x: timestep() < 2, x.sst.time < TIMES[2]),
        (lambda x: timestep(x.sst) < 2, x.sst.time < TIMES[2]),
        (lambda x: day() == 3, x.sst.time == TIMES[2]),
        (
            lambda x: (
                (x.sst > 14)
                | (x.sst < 6)
            ),
            (x.sst > 14) | (x.sst < 6),
        ),
    ]
    for function, keep in cases:
        ds = nc.open_data(files["flat"], checks=False)
        ds.subset(variables="sst")
        ds.where(function)
        check(ds, {"sst": x.sst.where(keep)})


def bad_statistics(files):
    """CDO 2.4.1 works out statistics wrongly if the fill value is NaN"""
    fill = load(files["flat"]).sst.encoding["_FillValue"]
    return np.isnan(fill) and nc.utils.cdo_version() == "2.4.1"


def test_statistics(files):
    if bad_statistics(files):
        pytest.skip("CDO 2.4.1 does not handle NaN fill values")
    x = load(files["flat"])
    ds = nc.open_data(files["flat"], checks=False)
    ds.where(lambda x: x.sst > zonal_mean(x.sst))
    check(ds, {v: x[v].where(x.sst > x.sst.mean("lon")) for v in ["sst", "chl"]})

    x = load(files["deep"])
    ds = nc.open_data(files["deep"], checks=False)
    ds.where(lambda x: vertical_max(x.temp) > 12)
    check(ds, {v: x[v].where(x.temp.max("depth") > 12) for v in ["temp", "surf"]})


@pytest.mark.parametrize("other", [None, 4])
@pytest.mark.parametrize("fills", [(1e20, np.nan), (np.nan, 1e20), (-9e33, -999)])
def test_mixed_fill_values(files, fills, other):
    x = load(files["flat"])
    ff = str(files["dir"] / "mixed.nc")
    encoding = {v: {"_FillValue": np.float32(f)} for v, f in zip(["sst", "chl"], fills)}
    x.drop_encoding().to_netcdf(ff, encoding=encoding)

    cases = [
        (lambda x: x.sst > 10, x.sst > 10, x.sst.notnull()),
        (
            lambda x: (x.chl > 8) & (x.sst > 8),
            (x.chl > 8) & (x.sst > 8),
            x.chl.notnull() & x.sst.notnull(),
        ),
        (lambda x: timestep() > 2, x.time > TIMES[2], None),
        (files["mask"], load(files["mask"]).mask == 1, load(files["mask"]).mask.notnull()),
    ]
    for condition, keep, known in cases:
        ds = nc.open_data(ff, checks=False)
        ds.where(condition, other=other)
        check(ds, {v: expected(x[v], keep, other, known) for v in ["sst", "chl"]})


def test_user_names_are_not_hidden(files):
    lat = 10
    x = load(files["flat"])
    ds = nc.open_data(files["flat"], checks=False)
    ds.where(lambda x: x.sst > lat)
    check(ds, {v: x[v].where(x.sst > 10) for v in ["sst", "chl"]})


def test_metadata_and_chaining(files):
    x = load(files["flat"])
    ds = nc.open_data(files["flat"], checks=False)
    ds.where(lambda x: x.sst > 10)
    ds.tmax()
    ds.run()
    assert len(ds.history) == 1
    result = load(ds.current[0]).sst
    assert result.attrs["units"] == "degC"
    assert result.attrs["long_name"] == "Temperature"
    assert result.dtype == "float32"
    np.testing.assert_allclose(
        result.squeeze().values, x.sst.where(x.sst > 10).max("time").values, rtol=1e-5
    )


def test_ensemble(files):
    x = load(files["flat"])
    other = str(files["dir"] / "flat2.nc")
    (x + 2).to_netcdf(other)
    ds = nc.open_data([files["flat"], other], checks=False)
    ds.where(lambda x: x.sst > 10)
    ds.run()
    assert len(ds) == 2
    for ff, y in zip(ds, [x, x + 2]):
        np.testing.assert_allclose(load(ff).chl, y.chl.where(y.sst > 10), rtol=1e-5)

    ds = nc.open_data([files["flat"], files["deep"]], checks=False)
    with pytest.raises(ValueError, match="same variables"):
        ds.where(lambda x: x.sst > 10)


def test_levels(files):
    x = load(files["deep"])
    ds = nc.open_data(files["deep"], checks=False)
    ds.where(lambda x: x.surf > 10)
    check(ds, {v: x[v].where(x.surf > 10) for v in ["temp", "surf"]})

    # CDO would silently leave surf alone, and create surf_2
    ds = nc.open_data(files["deep"], checks=False)
    with pytest.raises(ValueError, match="vertical levels"):
        ds.where(lambda x: x.temp > 10)
    ds.subset(variables="temp")
    ds.where(lambda x: level(x.temp) < 20)
    check(ds, {"temp": x.temp.where(x.depth < 20)})


@pytest.mark.parametrize("other", [None, 3])
@pytest.mark.parametrize("mask", ["mask", "static"])
@pytest.mark.parametrize("data", ["flat", "deep"])
def test_mask(files, data, mask, other):
    x = load(files[data])
    m = load(files[mask]).mask
    # as a path, and as a dataset, which should not change
    masks = [files[mask], nc.open_data(files[mask], checks=False)]
    for mm in masks:
        ds = nc.open_data(files[data], checks=False)
        ds.where(mm, other=other)
        check(ds, {v: expected(x[v], m == 1, other, m.notnull()) for v in x.data_vars})
    assert masks[1].current == [files[mask]]


def test_mask_errors(files):
    ds = nc.open_data(files["flat"], checks=False)
    with pytest.raises(ValueError, match="time steps"):
        ds.where(files["two"])
    with pytest.raises(ValueError, match="single variable"):
        ds.where(files["flat"])
    with pytest.raises(ValueError, match="does not exist"):
        ds.where("not_a_file.nc")
    with pytest.raises(ValueError, match="single file"):
        ds.where(nc.open_data([files["mask"], files["two"]], checks=False))


def test_errors(files):
    ds = nc.open_data(files["flat"], checks=False)
    for bad in [None, 5]:
        with pytest.raises(TypeError):
            ds.where(bad)
    with pytest.raises(ValueError, match="not a variable"):
        ds.where(lambda x: x.salinity > 1)
    with pytest.raises(ValueError, match="instead of 'and'"):
        ds.where(lambda x: x.sst > 1 and x.sst < 5)
    with pytest.raises(ValueError, match="instead of 'and'"):
        ds.where(lambda x: 1 < x.sst < 5)
    with pytest.raises(ValueError, match="does not use any"):
        ds.where(lambda x: True)
    with pytest.raises(TypeError, match="not numeric"):
        ds.where(lambda x: x.sst > "a")
    with pytest.raises(TypeError, match="not numeric"):
        ds.where(lambda x: x.sst > 1, other="a")
    with pytest.raises(ValueError, match="finite"):
        ds.where(lambda x: x.sst > 1, other=np.nan)
    with pytest.raises(ValueError, match="single dataset variable"):
        ds.where(lambda x: lat(x.sst + 1) > 1)
    with pytest.raises(ValueError, match="empty"):
        nc.open_data(checks=False).where(lambda x: x.sst > 1)
    # nothing should have changed
    assert ds.current == [files["flat"]]
