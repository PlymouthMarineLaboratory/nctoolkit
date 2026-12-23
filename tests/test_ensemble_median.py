import netCDF4
import numpy as np
import pytest

import nctoolkit as nc


def make_file(path, values):
    nt, ny, nx = values.shape
    d = netCDF4.Dataset(path, "w")
    for dim, size, units in [("time", None, "days since 2000-01-01"), ("lat", ny, "degrees_north"), ("lon", nx, "degrees_east")]:
        d.createDimension(dim, size)
        v = d.createVariable(dim, "f8", (dim,))
        v.units = units
        v[:] = np.arange(nt if size is None else size)
    v = d.createVariable("var", "f4", ("time", "lat", "lon"), fill_value=-9999)
    v[:] = values
    d.close()


@pytest.mark.parametrize("n_files", [2, 3, 4, 5])
def test_ensemble_median(tmp_path, n_files):
    rng = np.random.default_rng(n_files)
    shape = (n_files, 2, 3, 4)
    values = np.ma.masked_array(rng.normal(size=shape), mask=rng.random(shape) < 0.3)
    # one cell with no missing values, and one that is always missing
    values[:, :, 0, 0] = np.arange(n_files).reshape(-1, 1) ** 2
    values[:, :, 0, 1] = np.ma.masked

    paths = [str(tmp_path / f"file{i}.nc") for i in range(n_files)]
    for path, x in zip(paths, values):
        make_file(path, x)

    ds = nc.open_data(paths, checks=False)
    ds.ensemble_median()
    ds.run()

    expected = np.ma.median(values, axis=0)
    out = np.ma.masked_invalid(ds.to_xarray()["var"].values)
    assert (np.ma.getmaskarray(out) == np.ma.getmaskarray(expected)).all()
    assert np.allclose(out.compressed(), expected.compressed(), atol=1e-6)
