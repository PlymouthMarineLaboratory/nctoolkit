import netCDF4
import numpy as np
import pytest

import nctoolkit as nc


def make_file(path, name, values, packed=False):
    nt, nz, ny, nx = values.shape
    d = netCDF4.Dataset(path, "w")
    for dim, size in [("time", None), ("lev", nz), ("lat", ny), ("lon", nx)]:
        d.createDimension(dim, size)
    for dim, units, x in [
        ("time", "days since 2000-01-01", np.arange(nt)),
        ("lev", "m", np.arange(nz) + 0.5),
        ("lat", "degrees_north", np.arange(ny)),
        ("lon", "degrees_east", np.arange(nx)),
    ]:
        v = d.createVariable(dim, "f8", (dim,))
        v.units = units
        v[:] = x
    d["lev"].positive = "down"
    d["lev"].axis = "Z"
    v = d.createVariable(name, "i2" if packed else "f4", ("time", "lev", "lat", "lon"), fill_value=-9999)
    if packed:
        # 1 cannot be stored with this packing
        v.scale_factor = 0.00001
    v[:] = values
    d.close()


@pytest.mark.parametrize("packed", [False, True])
@pytest.mark.parametrize("depth_range", [None, [0, 2]])
def test_vertical_mean_keeps_zeros(tmp_path, packed, depth_range):
    values = np.ma.masked_all((2, 3, 2, 3))
    # zero in the top layer at the first step only
    values[0, :, 0, 0] = [0, 4, 6]
    values[1, :, 0, 0] = [2, 4, 6]
    # whole column zero at the first step
    values[0, :, 0, 1] = 0
    values[1, :, 0, 1] = 5
    # negative values
    values[:, :, 0, 2] = -3
    # missing bottom layer, with a zero above it
    values[:, 0, 1, 0] = 0
    values[:, 1, 1, 0] = 4
    # no zeros
    values[:, :, 1, 1] = 2
    # values[:, :, 1, 2] is left as land
    if packed:
        values = values / 100

    data, thick = str(tmp_path / "data.nc"), str(tmp_path / "thick.nc")
    make_file(data, "var", values, packed=packed)
    make_file(thick, "e3t", np.ones(values.shape))

    ds = nc.open_data(data, checks=False)
    ds_thick = nc.open_data(thick, checks=False)
    ds.vertical_mean(thickness=ds_thick, depth_range=depth_range, fixed=False)
    ds.run()

    levels = 3 if depth_range is None else 2
    expected = values[:, :levels].mean(axis=1)
    out = np.ma.masked_invalid(ds.to_xarray()["var"].values.squeeze())
    assert (np.ma.getmaskarray(out) == np.ma.getmaskarray(expected)).all()
    assert np.allclose(out.compressed(), expected.compressed(), atol=1e-4)
