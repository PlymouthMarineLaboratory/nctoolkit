import nctoolkit as nc
import subprocess

nc.options(lazy=True)
import numpy as np
import pandas as pd
import xarray as xr
import os, pytest

def cdo_version():
    cdo_check = subprocess.run(
        "cdo --version", shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    cdo_check = str(cdo_check.stderr).replace("\\n", "")
    cdo_check = cdo_check.replace("b'", "").strip()
    return cdo_check.split("(")[0].strip().split(" ")[-1]

class TestEnsemble:
    def test_empty(self):
        n = len(nc.session_files())
        assert n == 0

    def test_ens_mean(self):
        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=False)
        data.ensemble_mean(nco=True)
        data.spatial_mean()
        x = data.to_dataframe().sst.values[0].astype("float")

        assert x == 17.996946334838867

        n = len(nc.session_files())
        assert n == 1

    def test_ens_max(self):
        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=  False   )
        data.ensemble_max(nco=True)
        data.spatial_mean()
        x = data.to_dataframe().sst.values[0].astype("float")

        assert x == 19.205900192260742
        n = len(nc.session_files())
        assert n == 1

        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False  )
        data.ensemble_max(nco=True, ignore_time=True)
        data.spatial_mean()
        x = data.to_dataframe().sst.values[0].astype("float")

        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False )
        data.merge("time")
        data.tmax()
        data.spatial_mean()
        y = data.to_dataframe().sst.values[0].astype("float")

        assert x == y

        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False  )
        data.ensemble_max(nco=False, ignore_time=True)
        data.spatial_mean()
        x = data.to_dataframe().sst.values[0].astype("float")

        assert x == y

        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=    False )
        data.ensemble_max(nco=True)
        data.spatial_mean()
        x = data.to_dataframe().sst.values[0].astype("float")

        assert x == 19.205900192260742
        n = len(nc.session_files())
        assert n == 1

        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=    False )
        data.ensemble_max(nco=False)
        data.spatial_mean()
        x = data.to_dataframe().sst.values[0].astype("float")

        assert x == 19.205900192260742

    def test_ens_min(self):
        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False  ) 
        data.ensemble_min()
        data.spatial_mean()
        x = data.to_dataframe().sst.values[0].astype("float")

        assert x == 16.958738327026367
        n = len(nc.session_files())
        assert n == 1

        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False  ) 
        data.ensemble_min(nco=True)
        data.spatial_mean()
        y = data.to_dataframe().sst.values[0].astype("float")

        assert x == y

    def test_ignore_time(self):
        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False  )
        data.ensemble_mean(ignore_time=True)
        data.spatial_mean()
        x = data.to_dataframe().sst.values[0].astype("float")

        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False  )
        data.merge("time")
        data.tmean()
        data.spatial_mean()
        y = data.to_dataframe().sst.values[0].astype("float")

        assert x == y
        n = len(nc.session_files())
        assert n == 1

        data = nc.open_data("data/sst.mon.mean.nc", checks=   False  )
        data.tmin()
        data.spatial_mean()
        x = data.to_dataframe().sst.values[0].astype("float")

        data = nc.open_data("data/sst.mon.mean.nc", checks=   False  )
        data.split("year")
        data.ensemble_min(ignore_time=True)
        data.spatial_mean()
        y = data.to_dataframe().sst.values[0].astype("float")

        assert x == y

    def test_ignore_time_2(self):
        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False  )
        data.ensemble_mean(ignore_time=True)
        data.spatial_mean()
        x = data.to_dataframe().sst.values[0].astype("float")

        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False  )
        data.merge("time")
        data.tmean()
        data.spatial_mean()
        y = data.to_dataframe().sst.values[0].astype("float")

        assert x == y

        n = len(nc.session_files())

        data = nc.open_data("data/sst.mon.mean.nc", checks=   False  )
        data.ensemble_mean(ignore_time=True)
        data.spatial_mean()
        x = data.to_dataframe().sst.values[0].astype("float")
        data = nc.open_data("data/sst.mon.mean.nc", checks=  False  )
        data.tmean()
        data.spatial_mean()
        y = data.to_dataframe().sst.values[0].astype("float")

        assert x == y

        data = nc.open_data("data/sst.mon.mean.nc", checks=  False  )
        data.ensemble_mean(ignore_time=True, nco=True)
        data.spatial_mean()
        x = data.to_dataframe().sst.values[0].astype("float")
        data = nc.open_data("data/sst.mon.mean.nc", checks= False  )    
        data.tmean()
        data.spatial_mean()
        y = data.to_dataframe().sst.values[0].astype("float")

        assert x == y

        assert n == 1

    def test_ens_range(self):
        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False)
        data.ensemble_range()
        data.spatial_mean()
        x = data.to_dataframe().sst.values[0].astype("float")

        assert x == 2.2471628189086914
        n = len(nc.session_files())
        assert n == 1

    def test_ens_percent(self):
        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False)
        data.ensemble_percentile(40)
        data.spatial_mean()
        x = data.to_dataframe().sst.values[0].astype("float")

        assert x == 17.851171493530273
        n = len(nc.session_files())
        assert n == 1

        # test ensemble_median

        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False)
        data.ensemble_median()
        x = data.to_xarray().sst.values

        values = []
        for ff in nc.create_ensemble("data/ensemble"):
            with xr.open_dataset(ff) as d:
                values.append(d.sst.values)
        y = np.ma.median(np.ma.masked_invalid(values), axis=0).filled(np.nan)

        assert np.allclose(x, y, atol=1e-4, equal_nan=True)

        data = nc.open_data("data/sst.mon.mean.nc")
        data.ensemble_median()
        data.run()
        assert len(data.history) == 0






        n = len(nc.session_files())
        assert n == 0



    def test_ens_percent_error(self):
        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False)
        with pytest.raises(TypeError):
            data.ensemble_percentile("a")
        n = len(nc.session_files())
        assert n == 0

    def test_ens_percent_error1(self):
        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False)
        with pytest.raises(ValueError):
            data.ensemble_percentile(129)
        n = len(nc.session_files())
        assert n == 0

    def test_ens_warn(self):
        data = nc.open_data(nc.create_ensemble("data/ensemble")[0], checks=   False)
        with pytest.warns(UserWarning):
            data.ensemble_percentile(40)
        with pytest.warns(UserWarning):
            data = nc.open_data(nc.create_ensemble("data/ensemble")[0], checks=   False)
            data.ensemble_stdev()

        with pytest.warns(UserWarning):
            data = nc.open_data(nc.create_ensemble("data/ensemble")[0], checks=   False)
            data.ensemble_sum()

        with pytest.warns(UserWarning):
            data = nc.open_data(nc.create_ensemble("data/ensemble")[0], checks=  False)
            data.ensemble_var()


        data = nc.open_data(nc.create_ensemble("data/ensemble")[0], checks=  False)
        with pytest.warns(UserWarning):
            data.ensemble_max()

        data = nc.open_data(nc.create_ensemble("data/ensemble")[0], checks= False)
        with pytest.warns(UserWarning):
            data.ensemble_min()

        n = len(nc.session_files())
        if cdo_version() == "1.9.3":
            assert n == 1
        else:
            assert n == 0

        data = nc.open_data(nc.create_ensemble("data/ensemble")[0], checks= False)
        with pytest.warns(UserWarning):
            data.ensemble_mean()
        data.run()
        n = len(nc.session_files())
        assert n == 1

        data = nc.open_data(nc.create_ensemble("data/ensemble")[0], checks= False)
        with pytest.warns(UserWarning):
            data.ensemble_range()
        data.run()
        n = len(nc.session_files())
        assert n == 1

        data = nc.open_data(nc.create_ensemble("data/ensemble")[0], checks= False)
        with pytest.warns(UserWarning):
            data.ensemble_range()
        data.run()
        n = len(nc.session_files())
        assert n == 1

    def test_ens_pnone(self):
        data = nc.open_data(nc.create_ensemble("data/ensemble"), checks=   False)
        with pytest.raises(ValueError):
            data.ensemble_percentile()


        ds = nc.open_data("data/sst.mon.mean.nc", checks=   False)
        ds.split("yearmonth")
        ds.ensemble_stdev()
        ds.run()
        ds.spatial_mean()
        x = ds.to_xarray().sst.values[0]

        ds = nc.open_data("data/sst.mon.mean.nc", checks = False)
        ds.tstdev()
        ds.spatial_mean()
        y = ds.to_xarray().sst.values[0]

        assert x == y




        ds = nc.open_data("data/sst.mon.mean.nc", checks=   False)
        ds.split("yearmonth")
        ds.ensemble_var()
        ds.run()
        ds.spatial_mean()
        x = ds.to_xarray().sst.values[0]

        ds = nc.open_data("data/sst.mon.mean.nc", checks=   False)
        ds.tvar()
        ds.spatial_mean()
        y = ds.to_xarray().sst.values[0]

        assert x == y



        ds = nc.open_data("data/sst.mon.mean.nc", checks=   False)
        ds.split("yearmonth")
        ds.ensemble_sum()
        ds.run()
        ds.spatial_mean()
        x = ds.to_xarray().sst.values[0]

        ds = nc.open_data("data/sst.mon.mean.nc", checks=   False)
        ds.tsum()
        ds.spatial_mean()
        y = ds.to_xarray().sst.values[0]

        assert x == y

