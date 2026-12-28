import os

import netCDF4
import numpy as np
import pytest

import nctoolkit as nc
import nctoolkit.chunks

nc.options(lazy=True)

SIZES = {"time": 24, "depth": 6, "lat": 20, "lon": 30, "lat2": 5, "lon2": 10, "bnds": 2}


def make(ff, start=0, nt=24):
    """Variables with different dimensions, one of which is packed"""
    rng = np.random.default_rng(start)
    with netCDF4.Dataset(ff, "w") as ds:
        for name, n in SIZES.items():
            ds.createDimension(name, None if name == "time" else n)
        ds.title = "Température, test"
        for name, values, units in [
            ("time", np.arange(nt) + start, "days since 2000-01-01"),
            ("depth", np.arange(6) * 10, "m"),
            ("lat", np.linspace(-80, 80, 20), "degrees_north"),
            ("lon", np.arange(30) * 12, "degrees_east"),
            ("lat2", np.linspace(-80, 80, 5), "degrees_north"),
            ("lon2", np.arange(10) * 36, "degrees_east"),
        ]:
            v = ds.createVariable(name, "f8", (name,))
            v.units = units
            v[:] = values
        ds["depth"].positive = "down"
        ds["time"].bounds = "time_bnds"
        v = ds.createVariable("time_bnds", "f8", ("time", "bnds"))
        v[:] = np.c_[np.arange(nt), np.arange(nt) + 1] + start
        for name, dims in {
            "deep": ("time", "depth", "lat", "lon"),
            "sst": ("time", "lat", "lon"),
            "other": ("time", "lat2", "lon2"),
            "mask": ("lat", "lon"),
        }.items():
            v = ds.createVariable(name, "f4", dims, fill_value=1e20)
            v.long_name = name
            x = rng.random([nt if d == "time" else SIZES[d] for d in dims])
            v[:] = np.where(x < 0.1, 1e20, x)
        v = ds.createVariable("packed", "i2", ("time", "lat", "lon"), fill_value=-999)
        v.scale_factor, v.add_offset = 0.01, 10.0
        v[:] = np.ma.masked_less(rng.random((nt, 20, 30)), 0.1)
    return str(ff)


@pytest.fixture
def ff(tmp_path):
    return make(tmp_path / "in.nc")


def chunks_of(ff):
    with netCDF4.Dataset(ff) as ds:
        assert ds.data_model == "NETCDF4"
        return {k: v.chunking() for k, v in ds.variables.items()}


def same(ff, expected):
    """Compare files, apart from their chunks and compression"""
    with netCDF4.Dataset(ff) as a, netCDF4.Dataset(expected) as b:
        for x in [a, b]:
            x.set_auto_maskandscale(False)
        assert set(a.variables) == set(b.variables)
        assert {k: (len(v), v.isunlimited()) for k, v in a.dimensions.items()} == {
            k: (len(v), v.isunlimited()) for k, v in b.dimensions.items()
        }
        assert a.title == b.title
        for name in b.variables:
            assert a[name].dimensions == b[name].dimensions
            assert a[name].dtype == b[name].dtype
            np.testing.assert_array_equal(a[name][:], b[name][:])
            assert set(a[name].ncattrs()) == set(b[name].ncattrs())
            for key in b[name].ncattrs():
                assert np.all(a[name].getncattr(key) == b[name].getncattr(key))


@pytest.mark.parametrize("block", [1, 5000, 256 * 1024**2])
@pytest.mark.parametrize(
    "chunks",
    [
        {"time": 5, "depth": 4, "lat": 7, "lon": 11},
        {"time": -1, "lat": 1, "lon": 1},
        {"time": 100, "depth": np.int64(1)},
        {"lat2": 2},
    ],
)
def test_same_as_without_chunks(ff, tmp_path, monkeypatch, chunks, block):
    monkeypatch.setattr(nctoolkit.chunks, "BLOCK", block)
    plain, out = str(tmp_path / "plain.nc"), str(tmp_path / "out.nc")
    nc.open_data(ff, checks=False).to_nc(plain)
    nc.open_data(ff, checks=False).to_nc(out, chunks=chunks)
    same(out, plain)


def test_sizes(ff, tmp_path):
    out = str(tmp_path / "out.nc")
    nc.open_data(ff, checks=False).to_nc(out, chunks={"time": 12, "lat": 10, "lon": 15})
    x = chunks_of(out)
    assert x["deep"] == [12, 6, 10, 15]
    assert x["sst"] == x["packed"] == [12, 10, 15]
    assert x["other"] == [12, 5, 10]
    assert x["mask"] == [10, 15]
    assert x["time_bnds"] == [12, 2]
    # coordinates are left alone
    assert x["time"] != [12] and x["lat"] != [10]

    # time is 1 by default. Sizes are never above the length of a dimension
    out = str(tmp_path / "out2.nc")
    nc.open_data(ff, checks=False).to_nc(out, chunks={"depth": 1, "lat": 500})
    x = chunks_of(out)
    assert x["deep"] == [1, 1, 20, 30]
    assert x["sst"] == [1, 20, 30]

    out = str(tmp_path / "out3.nc")
    nc.open_data(ff, checks=False).to_nc(out, chunks={"time": -1, "lon": 1})
    assert chunks_of(out)["deep"] == [24, 6, 20, 1]


@pytest.mark.parametrize("zip,level", [(True, 1), (False, 0), (4, 4), ("zip_6", 6)])
def test_zip(ff, tmp_path, zip, level):
    out = str(tmp_path / "out.nc")
    nc.open_data(ff, checks=False).to_nc(out, zip=zip, chunks={"time": 12})
    with netCDF4.Dataset(out) as x:
        assert x["sst"].filters()["zlib"] == bool(level)
        assert x["sst"].filters()["complevel"] == level


def test_zstd(ff, tmp_path):
    out = str(tmp_path / "out.nc")
    with netCDF4.Dataset(str(tmp_path / "x.nc"), "w") as x:
        available = x.has_zstd_filter()
    ds = nc.open_data(ff, checks=False)
    if available:
        ds.to_nc(out, zip="zstd_5", chunks={"time": 12})
        with netCDF4.Dataset(out) as x:
            assert x["sst"].filters()["zstd"]
            assert x["sst"].filters()["complevel"] == 5
    else:
        with pytest.raises(ValueError, match="zstd"):
            ds.to_nc(out, zip="zstd_5", chunks={"time": 12})
        assert not os.path.exists(out)


def test_pending_commands(ff, tmp_path):
    plain, out = str(tmp_path / "plain.nc"), str(tmp_path / "out.nc")
    for path, args in [(plain, {}), (out, {"chunks": {"time": 4, "lat": 5}})]:
        ds = nc.open_data(ff, checks=False)
        ds.subset(variables="sst")
        ds.multiply(2)
        ds.to_nc(path, **args)
        assert ds.current == [path]
        # the dataset can still be used
        ds.tmean()
        ds.run()
    same(out, plain)
    assert chunks_of(out)["sst"] == [4, 5, 30]


def test_subset(ff, tmp_path):
    out = str(tmp_path / "out.nc")
    ds = nc.open_data(ff, checks=False)
    ds.to_nc(out, chunks={"time": -1}, variables="sst", time=range(0, 6))
    assert chunks_of(out)["sst"] == [6, 20, 30]
    assert ds.current == [ff]
    assert len(ds.times) == 24


def test_merge(tmp_path):
    files = [make(tmp_path / f"{i}.nc", start=i * 24) for i in range(2)]
    plain, out = str(tmp_path / "plain.nc"), str(tmp_path / "out.nc")
    with pytest.raises(ValueError):
        nc.open_data(files, checks=False).to_nc(out, chunks={"time": 48})
    for path, args in [(plain, {}), (out, {"chunks": {"time": -1}})]:
        ds = nc.open_data(files, checks=False)
        ds.merge("time")
        ds.to_nc(path, **args)
    same(out, plain)
    assert chunks_of(out)["sst"] == [48, 20, 30]


def test_overwrite(ff):
    ds = nc.open_data(ff, checks=False)
    with pytest.raises(ValueError, match="overwrite"):
        ds.to_nc(ff, chunks={"time": 12})
    ds.to_nc(ff, chunks={"time": 12}, overwrite=True)
    assert chunks_of(ff)["sst"] == [12, 20, 30]


def test_errors(ff, tmp_path, monkeypatch):
    out = str(tmp_path / "out.nc")
    ds = nc.open_data(ff, checks=False)
    for bad in [12, "time", ["time"], {"time": 1.5}, {"time": True}, {"time": "auto"}, {1: 1}]:
        with pytest.raises(TypeError):
            ds.to_nc(out, chunks=bad)
    for bad in [{}, {"time": 0}, {"time": -2}]:
        with pytest.raises(ValueError):
            ds.to_nc(out, chunks=bad)
    with pytest.raises(ValueError, match=r"level not in .*depth \(6\)"):
        ds.to_nc(out, chunks={"level": 1})
    monkeypatch.setattr(nctoolkit.chunks, "MAX_CHUNK", 1000)
    with pytest.raises(ValueError, match="4 GB"):
        ds.to_nc(out, chunks={"time": 12})
    monkeypatch.undo()

    # nothing is left behind, and the dataset can still be saved
    assert os.listdir(tmp_path) == ["in.nc"]
    ds.to_nc(out, chunks={"time": 12})
    assert chunks_of(out)["sst"] == [12, 20, 30]

    ds = nc.open_data(ff, checks=False)
    ds.format("nc2")
    with pytest.raises(ValueError, match="chunks"):
        ds.to_nc(str(tmp_path / "out2.nc"), chunks={"time": 12})


def test_after_zip(ff, tmp_path):
    out = str(tmp_path / "out.nc")
    ds = nc.open_data(ff, checks=False)
    ds.zip()
    ds.to_nc(out, zip=False, chunks={"time": 12})
    with netCDF4.Dataset(out) as x:
        assert x["sst"].filters()["zlib"]


def test_relative_path(ff, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    nc.open_data(ff, checks=False).to_nc("out.nc", chunks={"time": 12})
    assert chunks_of("out.nc")["sst"] == [12, 20, 30]
