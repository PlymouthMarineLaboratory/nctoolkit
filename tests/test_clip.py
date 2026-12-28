import numpy as np
import pytest
import xarray as xr

import nctoolkit as nc

nc.options(lazy=True)


def load(ff):
    with xr.open_dataset(ff) as ds:
        return ds.load()


@pytest.fixture(
    params=[(1e20, 1e20), (np.nan, np.nan), (1e20, np.nan), (-9e33, -999)], ids=str
)
def ff(tmp_path, request):
    """Two variables with gaps, one with depths, and with these fill values"""
    rng = np.random.default_rng(1)

    def field(*shape):
        x = rng.normal(0, 10, shape).astype("f4")
        x[rng.random(shape) < 0.2] = np.nan
        return x

    ds = xr.Dataset(
        {
            "surf": (("time", "lat", "lon"), field(4, 5, 6), {"units": "degC"}),
            "temp": (("time", "depth", "lat", "lon"), field(4, 3, 5, 6)),
        },
        coords={
            "time": np.arange("2001-01-01", "2001-01-05", dtype="M8[D]").astype("M8[ns]"),
            "depth": ("depth", [0.0, 10.0, 50.0], {"units": "m", "axis": "Z"}),
            "lat": ("lat", np.arange(-60.0, 61, 30), {"units": "degrees_north"}),
            "lon": ("lon", np.arange(-150.0, 180, 60), {"units": "degrees_east"}),
        },
    )
    encoding = {
        x: {"_FillValue": np.float32(y)} for x, y in zip(["surf", "temp"], request.param)
    }
    ds.to_netcdf(tmp_path / "data.nc", encoding=encoding)
    return str(tmp_path / "data.nc")


@pytest.mark.parametrize(
    "limits",
    [
        {"min": -5, "max": 5.5},
        {"min": 0},
        {"max": np.float32(-2.5)},
        {"min": 1e-5, "max": 1e-5},
    ],
    ids=str,
)
def test_clip(ff, limits):
    x = load(ff)
    ds = nc.open_data(ff, checks=False)
    ds.clip(**limits)
    ds.run()
    result = load(ds.current[0])
    assert set(ds.variables) == {"surf", "temp"}
    for v in ["surf", "temp"]:
        np.testing.assert_allclose(
            result[v].values, x[v].clip(**limits).values, rtol=1e-5
        )
        assert result[v].dtype == "float32"
    assert result.surf.attrs["units"] == "degC"


def test_chaining_and_ensembles(ff, tmp_path):
    x = load(ff)
    other = str(tmp_path / "other.nc")
    (x * 2).to_netcdf(other)
    ds = nc.open_data([ff, other], checks=False)
    ds.clip(0, 5)
    ds.multiply(2)
    ds.run()
    assert len(ds) == 2
    for out, y in zip(ds, [x, x * 2]):
        np.testing.assert_allclose(
            load(out).temp.values, y.temp.clip(0, 5).values * 2, rtol=1e-5
        )


def test_errors(ff, tmp_path):
    ds = nc.open_data(ff, checks=False)
    with pytest.raises(ValueError, match="min, max or both"):
        ds.clip()
    with pytest.raises(ValueError, match="greater than"):
        ds.clip(5, 1)
    with pytest.raises(ValueError, match="finite"):
        ds.clip(min=np.nan)
    with pytest.raises(TypeError, match="not numeric"):
        ds.clip(max="5")
    # clip used to select a lon/lat box
    with pytest.raises(TypeError):
        ds.clip(lon=[0, 10])
    with pytest.raises(TypeError, match="not numeric"):
        ds.clip([0, 10], [0, 10])
    with pytest.raises(ValueError, match="empty"):
        nc.open_data(checks=False).clip(0)
    assert ds.current == [ff]

    other = str(tmp_path / "other.nc")
    load(ff)[["surf"]].to_netcdf(other)
    ds = nc.open_data([ff, other], checks=False)
    with pytest.raises(ValueError, match="same variables"):
        ds.clip(0)
