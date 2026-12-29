import nctoolkit as nc
import numpy as np
import pandas as pd
import xarray as xr
import os, pytest
import platform
import re


ff = "data/sst.mon.mean.nc"

class TestCrop:
    def test_pub_plot(self):

        # generate a random file name
        out_file = "asdfkjbuwnjlajksdfi.png"

        ds = nc.open_data("data/sst.mon.mean.nc", checks = False)

        with pytest.raises(ValueError):
            ds.pub_plot()


        ds.subset(time = 0)
        ds.pub_plot(out = out_file, land = "grey", smooth = False)

        with pytest.raises(ValueError, match=r"Did you mean"):
            ds.pub_plot(grid_colourrs = "none")

        with pytest.raises(ValueError, match=r"not a valid"):
            ds.pub_plot(invalid = None)

        assert os.path.exists(out_file)
        # get file size
        # this needs to be improved so it figures if the file is similar to the one in the repo
        assert os.path.getsize(out_file) > 140000 and os.path.getsize(out_file) < 150000

        with pytest.raises(ValueError):
            ds.pub_plot(mid_point = -1000)
        with pytest.raises(ValueError):
            ds.pub_plot(mid_point = 1000)


        ds.assign(tos = lambda x: x.sst + 273.15)
        ds.pub_plot(var = "sst", out = out_file, land = "grey", smooth = False)

        assert os.path.exists(out_file)
        # get file size
        # this needs to be improved so it figures if the file is similar to the one in the repo
        assert os.path.getsize(out_file) > 140000 and os.path.getsize(out_file) < 150000

        # value error check

        with pytest.raises(ValueError):
            ds.pub_plot(legend_position = "blah")

        with pytest.raises(ValueError):
            ds.pub_plot(scale = "blah")

        with pytest.raises(ValueError):
            ds.pub_plot(coast = "blah")

        with pytest.raises(TypeError):
            ds.pub_plot(land = 1)

        ds1 = ds.copy()
        ds1.assign(tos = lambda x: x.sst + 273.15)

        with pytest.raises(ValueError):
            ds1.pub_plot()
        with pytest.raises(ValueError):
            ds1 = nc.open_data("data/sst.mon.mean.nc", checks = False)
            ds1.pub_plot()
        
        with pytest.raises(ValueError):
            ds1.pub_plot()


        from difflib import SequenceMatcher

        def similar(a, b):
            return SequenceMatcher(None, a, b).ratio()
        
        with pytest.raises(ValueError):
            ds.pub_plot(all_wrong = False)

        with pytest.raises(ValueError):
            ds.pub_plot(lands = "grey")

        os.remove(out_file)

    def test_pub_plot_options(self):
        import matplotlib.pyplot as plt
        import matplotlib.image as mpimg
        import cartopy.crs as ccrs

        out_file = "pubplot_options_test.png"

        ds = nc.open_data(ff, checks = False)
        ds.subset(time = 0)

        ds.pub_plot(out = out_file, dpi = 50)
        # auto size is 5 inches tall
        assert mpimg.imread(out_file).shape[0] == 5 * 50
        os.remove(out_file)
        plt.close("all")

        ds.pub_plot(coast = None)
        plt.close("all")

        ds_global = nc.open_data("data/sst.mon.ltm.1981-2010.nc", checks = False)
        ds_global.subset(time = 0, variables = "sst")

        ds_global.pub_plot()
        assert isinstance(plt.gcf().axes[0].projection, ccrs.Robinson)
        plt.close("all")

        ds_global.pub_plot(projection = ccrs.PlateCarree())
        assert isinstance(plt.gcf().axes[0].projection, ccrs.PlateCarree)
        plt.close("all")

        ds.pub_plot(legend = "Temp", legend_position = "bottom")
        assert plt.gcf().axes[1].get_xlabel() == "Temp"
        plt.close("all")

        from cartopy.mpl.gridliner import Gridliner

        def n_grid_labels():
            fig = plt.gcf()
            fig.canvas.draw()
            gls = [a for a in fig.axes[0].artists if isinstance(a, Gridliner)]
            return sum(a.get_visible() for gl in gls for a in gl.label_artists)

        ds.pub_plot()
        assert n_grid_labels() > 0
        plt.close("all")

        ds.pub_plot(grid_labels = False)
        assert n_grid_labels() == 0
        plt.close("all")

        # global Robinson maps also label the curved edges
        ds_global.pub_plot(grid_labels = False)
        assert n_grid_labels() == 0
        plt.close("all")

        with pytest.raises(TypeError):
            ds.pub_plot(grid_labels = "no")

    @pytest.mark.skipif(platform.system() == "Darwin", reason="panel_plot tests are not relevant on macOS")
    def test_panel_plot(self):
        import matplotlib.pyplot as plt
        import matplotlib.image as mpimg

        def month(t):
            ds = nc.open_data(ff, checks = False)
            ds.subset(time = t)
            return ds

        panels = {"Jan": month(0), "Feb": month(1), "Mar": month(2)}

        def map_axes():
            return [a for a in plt.gcf().axes if hasattr(a, "projection")]

        def grid_shape(axes):
            gs = axes[0].get_subplotspec().get_gridspec()
            return gs.nrows, gs.ncols

        nc.panel_plot(panels)
        axes = map_axes()
        assert [a.get_title() for a in axes] == ["Jan", "Feb", "Mar"]
        assert grid_shape(axes) == (2, 2)
        # one shared colour bar
        assert len(plt.gcf().axes) == 4

        # every panel shares one colour scale, set from all panels together
        clims = {a.collections[0].get_clim() for a in axes}
        assert len(clims) == 1
        pooled = np.concatenate([
            ds.to_xarray().sst.values.ravel() for ds in panels.values()
        ])
        lo, hi = np.nanmin(pooled), np.nanmax(pooled)
        # the scale spans zero, so it is symmetric around zero
        assert np.isclose(clims.pop()[1], max(abs(lo), abs(hi)))
        plt.close("all")

        nc.panel_plot(panels, nrow = 1)
        assert grid_shape(map_axes()) == (1, 3)
        plt.close("all")

        nc.panel_plot(panels, ncol = 1)
        assert grid_shape(map_axes()) == (3, 1)
        plt.close("all")

        nc.panel_plot(panels, legend_position = "bottom", legend = "SST")
        cbax = [a for a in plt.gcf().axes if not hasattr(a, "projection")][0]
        assert cbax.get_xlabel() == "SST"
        assert cbax.bbox.width > cbax.bbox.height
        plt.close("all")

        out_file = "panel_plot_test.png"
        nc.panel_plot(panels, size = [10, 6], out = out_file, dpi = 50)
        assert mpimg.imread(out_file).shape[0] == 6 * 50
        os.remove(out_file)
        plt.close("all")

        # "~" in out is expanded to the home directory
        import tempfile, shutil
        home = os.path.expanduser("~")
        tmp_dir = tempfile.mkdtemp(dir = home)
        tilde_out = "~/" + os.path.relpath(tmp_dir, home) + "/panels.png"
        nc.panel_plot(panels, out = tilde_out)
        assert os.path.exists(os.path.join(tmp_dir, "panels.png"))
        shutil.rmtree(tmp_dir)
        plt.close("all")

        # one colour bar and colour scale per panel
        unshared = {"Jan": month(0), "Jul": month(6)}
        nc.panel_plot(unshared, shared_colourbar = False)
        axes = map_axes()
        assert len(plt.gcf().axes) == 4
        clims = [a.collections[0].get_clim() for a in axes]
        assert clims[0] != clims[1]
        plt.close("all")

        with pytest.raises(TypeError):
            nc.panel_plot(panels, shared_colourbar = "no")

        # per-panel values with separate colour bars; single values still apply to all
        nc.panel_plot(
            unshared,
            shared_colourbar = False,
            limits = [[0, 10], [5, 20]],
            colours = ["viridis", "plasma"],
            land = "grey",
        )
        ims = [a.collections[0] for a in map_axes()]
        assert [im.get_clim() for im in ims] == [(0, 10), (5, 20)]
        assert [im.get_cmap().name for im in ims] == ["viridis", "plasma"]
        plt.close("all")

        # per-panel var with a shared colour bar
        tos = month(6)
        tos.rename({"sst": "tos"})
        nc.panel_plot({"sst": month(0), "tos": tos}, var = ["sst", "tos"])
        assert len({a.collections[0].get_clim() for a in map_axes()}) == 1
        plt.close("all")

        with pytest.raises(ValueError, match = "but there are 2 panels"):
            nc.panel_plot(unshared, land = ["grey"])
        with pytest.raises(ValueError, match = "single value"):
            nc.panel_plot(unshared, colours = ["viridis", "plasma"])
        with pytest.raises(ValueError, match = "but there are 2 panels"):
            nc.panel_plot(unshared, shared_colourbar = False, limits = [[0, 10]])
        plt.close("all")

        with pytest.raises(TypeError):
            nc.panel_plot([month(0)])
        with pytest.raises(ValueError):
            nc.panel_plot({})
        with pytest.raises(TypeError):
            nc.panel_plot({"a": "not a dataset"})
        with pytest.raises(ValueError, match = "cannot hold"):
            nc.panel_plot(panels, nrow = 1, ncol = 1)
        with pytest.raises(ValueError, match = "time step"):
            nc.panel_plot({"all": nc.open_data(ff, checks = False)})
        plt.close("all")


class TestAntimeridian:
    def test_split_0_360(self):
        from nctoolkit.static_plot import _split_antimeridian

        lon = np.arange(0.5, 360, 1.0)
        lat = np.arange(-89.5, 90, 1.0)
        values = np.ma.masked_array(np.tile(lon, (lat.size, 1)))
        lon_edges, lat_edges, new_values = _split_antimeridian(lon, lat, values)
        assert lon_edges[0] == -180 and lon_edges[-1] == 180
        assert np.all(np.diff(lon_edges) > 0)
        assert new_values.shape == (lat.size, lon_edges.size - 1)
        assert lat_edges.size == lat.size + 1
        # the cell centred at 180 is split between the two edges of the map
        assert new_values[0, 0] == new_values[0, -1] == 180.5 or new_values[0, 0] == 180.5

    def test_split_cell_on_antimeridian(self):
        from nctoolkit.static_plot import _split_antimeridian

        lon = np.arange(0, 360, 1.0)
        lat = np.arange(-89.5, 90, 1.0)
        values = np.tile(lon, (lat.size, 1))
        lon_edges, _, new_values = _split_antimeridian(lon, lat, values)
        assert new_values.shape[1] == lon.size + 1
        assert new_values[0, 0] == new_values[0, -1] == 180

    def test_no_split_needed(self):
        from nctoolkit.static_plot import _split_antimeridian

        lat = np.arange(-89.5, 90, 1.0)
        # edges at -180 and 180, so no cell crosses the antimeridian
        lon = np.arange(-179.5, 180, 1.0)
        assert _split_antimeridian(lon, lat, np.zeros((lat.size, lon.size))) is None
        # regional grid crossing the antimeridian is left alone
        lon = np.arange(120, 290, 1.0)
        assert _split_antimeridian(lon, lat, np.zeros((lat.size, lon.size))) is None

    def test_missing_values_stay_blank(self, tmp_path):
        import matplotlib.image as mpimg

        lon = np.arange(0.5, 360, 1.0)
        lat = np.arange(-89.5, 90, 1.0)
        data = np.cos(np.radians(lat))[:, None] * np.ones(lon.size)[None, :] * 20
        lon_diff = np.abs((lon + 180) % 360 - 180)
        # a block of missing data, standing in for land, around lon 0, lat 5 to 50
        data[np.ix_((lat > 5) & (lat < 50), lon_diff < 30)] = np.nan
        in_file = str(tmp_path / "global_0_360.nc")
        xr.Dataset(
            {"sst": (("lat", "lon"), data.astype("float32"))},
            coords={"lat": lat, "lon": lon},
        ).to_netcdf(in_file, encoding={"sst": {"_FillValue": np.float32(1e20)}})

        out_file = str(tmp_path / "plot.png")
        ds = nc.open_data(in_file, checks=False)
        ds.pub_plot(out=out_file)
        img = mpimg.imread(out_file)
        h, w = img.shape[:2]
        # the missing block must be left blank rather than coloured
        assert np.allclose(img[int(h * 0.40), int(w * 0.50), :3], 1.0)


def nemo_file(path, lon, lat, fill=0.0, **attributes):
    """A file with SST on a curvilinear grid, with coordinates named as NEMO names them"""
    from netCDF4 import Dataset

    with Dataset(path, "w") as f:
        f.createDimension("time_counter", None)
        f.createDimension("y", lon.shape[0])
        f.createDimension("x", lon.shape[1])
        t = f.createVariable("time_counter", "f8", ("time_counter",))
        t.units = "days since 2000-01-01"
        t.standard_name = "time"
        t[:] = [0]
        for name, values, units in [
            ("nav_lon", lon, "degrees_east"),
            ("nav_lat", lat, "degrees_north"),
        ]:
            x = f.createVariable(name, "f4", ("y", "x"), fill_value=fill)
            x.units = units
            x.setncatts(attributes.get(name, {}))
            x.set_auto_maskandscale(False)
            x[:] = values
        x = f.createVariable("sst", "f4", ("time_counter", "y", "x"), fill_value=1e20)
        x.coordinates = "nav_lat nav_lon"
        x.units = "degC"
        x[:] = 20 + np.cos(np.radians(lat))[None]
    return str(path)


class TestCoordinates:
    # the seam of ORCA grids is at 73E, in the Indian Ocean
    lon, lat = np.meshgrid(
        (np.arange(72.5, 432, 4) + 180) % 360 - 180, np.arange(-84, 85, 4.0)
    )

    def test_valid_range_of_one_tile(self, tmp_path):
        import matplotlib.pyplot as plt
        import cartopy.crs as ccrs
        from nctoolkit.static_plot import _find_coords

        # rebuilt NEMO files can have the valid range of the first processor only
        ff = nemo_file(
            tmp_path / "tile.nc",
            self.lon,
            self.lat,
            nav_lon={"valid_min": np.float32(72.5), "valid_max": np.float32(117.5)},
            nav_lat={"valid_min": np.float32(-84), "valid_max": np.float32(-72)},
        )
        grid = _find_coords(ff, "sst")
        assert np.ma.getmaskarray(grid["lon"]).sum() == 0
        assert np.ma.getmaskarray(grid["lat"]).sum() == 0
        assert np.allclose(grid["lon"], self.lon) and np.allclose(grid["lat"], self.lat)

        nc.open_data(ff, checks=False).pub_plot()
        ax = plt.gcf().axes[0]
        assert isinstance(ax.projection, ccrs.Robinson)
        # only cells crossing the edge of the map are not drawn
        values = ax.collections[0].get_array()
        assert values.count() > 0.95 * values.size
        plt.close("all")

    def test_fill_value_that_is_a_coordinate(self, tmp_path):
        from nctoolkit.static_plot import _find_coords

        # latitude 0 is the equator, not a missing value
        assert (self.lat == 0).any()
        grid = _find_coords(nemo_file(tmp_path / "eq.nc", self.lon, self.lat), "sst")
        assert np.ma.getmaskarray(grid["lat"]).sum() == 0

        # 1D longitudes starting at 0
        ff = str(tmp_path / "regular.nc")
        xr.Dataset(
            {"sst": (("lat", "lon"), np.ones((5, 8)))},
            coords={"lat": np.arange(-2, 3.0), "lon": np.arange(8.0)},
        ).to_netcdf(ff, encoding={c: {"_FillValue": 0.0} for c in ["lon", "lat"]})
        grid = _find_coords(ff, "sst")
        assert grid["kind"] == "regular"
        assert np.ma.getmaskarray(grid["lon"]).sum() == 0
        assert np.ma.getmaskarray(grid["lat"]).sum() == 0

    @pytest.mark.parametrize("fill", [0.0, -1.0, 1e20])
    def test_missing_coordinates_stay_missing(self, tmp_path, fill):
        from nctoolkit.static_plot import _find_coords

        land = np.zeros(self.lon.shape, dtype=bool)
        land[10:12, 5:9] = True
        lon = np.where(land, fill, self.lon)
        lat = np.where(land, fill, self.lat)
        grid = _find_coords(nemo_file(tmp_path / "land.nc", lon, lat, fill=fill), "sst")
        assert (np.ma.getmaskarray(grid["lon"]) == land).all()
        assert (np.ma.getmaskarray(grid["lat"]) == land).all()

    def test_scaled_coordinates(self, tmp_path):
        from netCDF4 import Dataset
        from nctoolkit.static_plot import _read_coord

        with Dataset(tmp_path / "packed.nc", "w") as f:
            f.createDimension("x", 4)
            x = f.createVariable("lon", "i2", ("x",), fill_value=-999)
            x.scale_factor = 0.01
            x.add_offset = 100.0
            x[:] = np.ma.masked_array([100, 101, 102, 103], [False, True, False, False])
            values, missing = _read_coord(x)
            assert x.mask
        assert list(missing) == [False, True, False, False]
        assert np.allclose(values[~missing], [100, 102, 103])

    def test_cells_next_to_missing_coordinates(self):
        from nctoolkit.static_plot import _cell_corners, _fill_positions

        # a skewed grid, with a block of points without coordinates
        j, i = np.indices((12, 15)).astype(float)
        x = 10 * i + 2 * j
        y = 8 * j - i
        bad = np.zeros(x.shape, dtype=bool)
        bad[4:8, 5:10] = True
        bad[0, 0] = True
        new_x, new_y = _fill_positions(
            np.where(bad, 0.0, x), np.where(bad, 0.0, y), bad
        )
        for true, new in [(x, new_x), (y, new_y)]:
            assert np.array_equal(new[~bad], true[~bad])
            wrong = ~np.isclose(_cell_corners(new), _cell_corners(true))
            cells = wrong[:-1, :-1] | wrong[1:, :-1] | wrong[:-1, 1:] | wrong[1:, 1:]
            # the outline of every usable cell is unchanged
            assert not (cells & ~bad).any()


class TestMapEdge:
    """Cells crossing the edge of a global map, i.e. 180 degrees from its centre"""

    def draw(self, kind, proj, land=False, **kwargs):
        """
        Draw a global 4 degree grid with SST = 20 + sin(lon). Returns the axes, the
        collection of the main mesh, and a function giving the colour at a lon/lat
        """
        import matplotlib.pyplot as plt
        import cartopy.crs as ccrs
        from nctoolkit.static_plot import _curvilinear_mesh, _unstructured_cells

        # centres are off 180, so that cells cross it unevenly
        lon, lat = np.meshgrid(np.arange(73, 433, 4.0), np.arange(-88, 89, 4.0))
        lon = (lon + 180) % 360 - 180
        values = np.ma.masked_array(20 + np.sin(np.radians(lon)))
        if land:
            values[np.abs(np.abs(lon) - 180) < 12] = np.ma.masked
        fig = plt.figure(figsize=[10, 5], dpi=100)
        ax = fig.add_axes([0, 0, 1, 1], projection=proj)
        ax.set_global()
        ax.spines["geo"].set_visible(False)
        kwargs = {"cmap": "viridis", "vmin": 19, "vmax": 21, **kwargs}
        if kind == "curvilinear":
            coords = [np.ma.masked_array(x) for x in [lon, lat]]
            im = _curvilinear_mesh(ax, proj, *coords, values, **kwargs)
        else:
            lon_bnds = lon.ravel()[:, None] + np.array([-2, 2, 2, -2])
            lat_bnds = lat.ravel()[:, None] + np.array([-2, -2, 2, 2])
            im = _unstructured_cells(
                ax, proj, lon.ravel(), lat.ravel(), lon_bnds, lat_bnds,
                values.ravel(), **kwargs
            )
        ax.set_global()
        fig.canvas.draw()
        image = np.asarray(fig.canvas.buffer_rgba())[..., :3] / 255

        def colour(x, y):
            xy = proj.transform_point(x, y, ccrs.PlateCarree())
            i, j = ax.transData.transform(xy)
            return image[image.shape[0] - 1 - int(j), int(i)]

        return ax, im, colour

    @pytest.mark.parametrize("kind", ["curvilinear", "unstructured"])
    @pytest.mark.parametrize("name, centre", [
        ("Robinson", 0), ("Robinson", 150), ("PlateCarree", 0), ("PlateCarree", 180),
    ])
    def test_edge_is_filled(self, kind, name, centre):
        import matplotlib.pyplot as plt
        import cartopy.crs as ccrs

        proj = getattr(ccrs, name)(central_longitude=centre)
        ax, im, colour = self.draw(kind, proj)
        for lat in range(-80, 81, 10):
            # both sides of the edge, and well inside the map
            for lon in [centre + 178.8, centre - 178.8, centre + 174, centre + 5]:
                expected = im.cmap(im.norm(20 + np.sin(np.radians(lon))))[:3]
                # neighbouring cells differ by up to 0.07 degrees
                assert np.abs(colour(lon, lat) - expected).max() < 0.08, (lon, lat)
        plt.close("all")

    @pytest.mark.parametrize("kind", ["curvilinear", "unstructured"])
    def test_land_at_the_edge_stays_blank(self, kind):
        import matplotlib.pyplot as plt
        import cartopy.crs as ccrs

        _, _, colour = self.draw(kind, ccrs.Robinson(), land=True)
        for lat in range(-80, 81, 10):
            for lon in [178.8, -178.8, 172, -172]:
                assert np.allclose(colour(lon, lat), 1), (lon, lat)
        plt.close("all")

    @pytest.mark.parametrize("kind", ["curvilinear", "unstructured"])
    def test_no_cell_is_smeared(self, kind):
        import matplotlib.pyplot as plt
        import cartopy.crs as ccrs

        for proj in [ccrs.Robinson(), ccrs.Orthographic(-150, 20)]:
            ax, _, _ = self.draw(kind, proj)
            width = proj.x_limits[1] - proj.x_limits[0]
            for cells in ax.collections[1:]:
                for path in cells.get_paths():
                    x, y = path.vertices.T
                    if proj.transform_point(0, 80, ccrs.PlateCarree())[1] > np.abs(y).max():
                        assert np.ptp(x) < 0.1 * width
            plt.close("all")

    @pytest.mark.parametrize("kind", ["curvilinear", "unstructured"])
    def test_edge_shares_colours(self, kind):
        import matplotlib.pyplot as plt
        import cartopy.crs as ccrs

        ax, im, _ = self.draw(kind, ccrs.Robinson())
        assert ax.collections[0] is im
        assert len(ax.collections) == 2
        im.set_clim(0, 40)
        assert ax.collections[1].get_clim() == (0, 40)
        plt.close("all")


def coarse_file(path, values, lon=None, lat=None):
    """A file with values on a regular regional grid, 1 degree apart by default"""
    lon = np.arange(values.shape[1]) - 20.0 if lon is None else lon
    lat = np.arange(values.shape[0]) + 40.0 if lat is None else lat
    ds = xr.Dataset({"x": (("lat", "lon"), values)}, coords={"lat": lat, "lon": lon})
    ds["lon"].attrs["units"] = "degrees_east"
    ds["lat"].attrs["units"] = "degrees_north"
    ds.to_netcdf(path)
    return str(path)


class TestSouthernRegions:
    """The default projection of regional maps has to show the southern hemisphere"""

    def draw(self, tmp_path, lat, curvilinear=False, **kwargs):
        """The projection, and the share of the map that is coloured in"""
        import matplotlib.pyplot as plt

        lon = np.arange(-70, -50, 1.0)
        if curvilinear:
            ff = nemo_file(tmp_path / "x.nc", *np.meshgrid(lon, lat))
        else:
            ff = coarse_file(tmp_path / "x.nc", np.outer(np.abs(lat), -lon), lon, lat)
        nc.open_data(ff, checks=False).pub_plot(**kwargs)
        fig = plt.gcf()
        fig.canvas.draw()
        image = np.asarray(fig.canvas.buffer_rgba())[..., :3].astype(int)
        x0, y0, x1, y1 = [int(z) for z in fig.axes[0].bbox.extents]
        height = image.shape[0]
        colour = np.ptp(image[height - y1 : height - y0, x0:x1], axis=2) > 12
        proj = fig.axes[0].projection
        plt.close("all")
        return proj, colour.mean()

    @pytest.mark.parametrize("curvilinear", [False, True])
    @pytest.mark.parametrize("south, north", [(-75, -55), (-45, -31), (-25, -5)])
    def test_not_blank(self, tmp_path, south, north, curvilinear):
        lat = np.arange(south, north, 1.0)
        kwargs = {"curvilinear": curvilinear, "coast": None, "land": None}
        proj, coloured = self.draw(tmp_path, lat, **kwargs)
        assert coloured > 0.5
        # it is a mirror image of the map of the same region in the north
        north_proj, north_coloured = self.draw(tmp_path, -lat[::-1], **kwargs)
        assert abs(coloured - north_coloured) < 0.02
        assert type(proj) is type(north_proj)
        assert [proj.proj4_params[k] for k in ["lat_1", "lat_2"]] == [-33, -45]

    def test_extent(self, tmp_path):
        lat = np.arange(-75, -55, 1.0)
        _, coloured = self.draw(tmp_path, lat, extent=[-65, -55, -70, -60])
        assert coloured > 0.8

    def test_northern_regions_are_unchanged(self, tmp_path):
        import cartopy.crs as ccrs

        proj, _ = self.draw(tmp_path, np.arange(40, 60, 1.0))
        assert proj == ccrs.LambertConformal(
            central_longitude=proj.proj4_params["lon_0"],
            central_latitude=proj.proj4_params["lat_0"],
        )


class TestMapOptions:
    """The area shown, the size of the figure and the grid lines"""

    @pytest.fixture
    def world(self, tmp_path):
        """A coarse grid that goes around the globe, but does not reach the poles"""
        lon, lat = np.arange(5, 360, 10.0), np.arange(-75, 76, 10.0)
        values = np.cos(np.radians(lat))[:, None] + np.sin(np.radians(lon)) + 5
        return coarse_file(tmp_path / "world.nc", values, lon, lat)

    @pytest.mark.parametrize(
        "name, centre, extent, expected",
        [
            # west, east, south and north edges, on both sides of the antimeridian
            ("PlateCarree", 0, [-60, 60, -30, 30], [-60, 60, -30, 30]),
            ("PlateCarree", 0, [-180, 180, 50, 90], [-180, 180, 50, 90]),
            ("PlateCarree", 0, [0, 360, -60, 60], [-180, 180, -60, 60]),
            ("PlateCarree", 180, [170, -170, -45, -30], [-10, 10, -45, -30]),
            ("PlateCarree", 180, [120, 290, -30, 30], [-60, 110, -30, 30]),
            ("PlateCarree", 180, [100, 180, -50, 0], [-80, 0, -50, 0]),
            ("PlateCarree", 180, [-90, 0, 10, 50], [90, 180, 10, 50]),
            ("PlateCarree", 180, [-180, 180, -90, 90], [-180, 180, -90, 90]),
        ],
    )
    def test_extent(self, name, centre, extent, expected):
        import cartopy.crs as ccrs
        import matplotlib.pyplot as plt
        from nctoolkit.static_plot import _set_extent

        proj = getattr(ccrs, name)(central_longitude=centre)
        ax = plt.figure().add_subplot(projection=proj)
        _set_extent(ax, extent)
        assert np.allclose([*ax.get_xlim(), *ax.get_ylim()], expected, atol=1e-4)
        plt.close("all")

    @pytest.mark.parametrize("extent", [[-180, 180, 50, 90], [0, 360, 50, 90]])
    def test_extent_around_the_pole(self, extent):
        import cartopy.crs as ccrs
        import matplotlib.pyplot as plt
        from nctoolkit.static_plot import _set_extent

        proj = ccrs.NorthPolarStereo()
        ax = plt.figure().add_subplot(projection=proj)
        _set_extent(ax, extent)
        r = proj.transform_point(90, 50, ccrs.PlateCarree())[0]
        assert np.allclose([*ax.get_xlim(), *ax.get_ylim()], [-r, r, -r, r], rtol=1e-3)
        # an area that the projection cannot show
        ax = plt.figure().add_subplot(projection=ccrs.Orthographic(0, 90))
        with pytest.raises(ValueError, match="cannot be shown"):
            _set_extent(ax, [-180, 180, -80, -40])
        plt.close("all")

    @pytest.mark.parametrize("centre", [0, 180])
    def test_extent_of_the_whole_globe(self, centre):
        import cartopy.crs as ccrs
        import matplotlib.pyplot as plt
        from nctoolkit.static_plot import _set_extent

        for proj in [ccrs.Robinson(centre), ccrs.Mollweide(centre), ccrs.Orthographic(centre)]:
            for extent in [[-180, 180, -90, 90], [0, 360, -90, 90]]:
                ax = plt.figure().add_subplot(projection=proj)
                _set_extent(ax, extent)
                limits = [*proj.x_limits, *proj.y_limits]
                size = proj.x_limits[1]
                assert np.allclose([*ax.get_xlim(), *ax.get_ylim()], limits, atol=0.01 * size)
                plt.close("all")

    def test_extent_of_plots(self, world):
        import cartopy.crs as ccrs
        import matplotlib.pyplot as plt

        extent = [-60, 60, -30, 30]
        kwargs = dict(projection=ccrs.PlateCarree(), extent=extent)
        nc.open_data(world, checks=False).pub_plot(**kwargs)
        ax = plt.gcf().axes[0]
        assert np.allclose([*ax.get_xlim(), *ax.get_ylim()], extent)
        plt.close("all")

    def test_size_of_wide_maps(self, world):
        import cartopy.crs as ccrs
        import matplotlib.pyplot as plt

        # the shortest way between the edges of the map is only 10 degrees
        nc.open_data(world, checks=False).pub_plot(projection=ccrs.Mollweide())
        width, height = plt.gcf().get_size_inches()
        assert 1.5 < width / height < 3
        plt.close("all")

    @pytest.mark.parametrize("smooth", [True, False])
    def test_grid(self, tmp_path, smooth):
        import matplotlib.pyplot as plt

        j, i = np.indices((12, 18))
        ff = coarse_file(tmp_path / "x.nc", 10 + np.sin(i / 3.0) + 0.1 * j)
        kwargs = {"coast": None} if smooth else {"coast": None, "smooth": False}
        images, labels = {}, {}
        for name, options in {
            "lines": {},
            "none": {"grid": False},
            "red": {"grid": False, "grid_colour": "red"},
        }.items():
            nc.open_data(ff, checks=False).pub_plot(**options, **kwargs)
            fig = plt.gcf()
            fig.canvas.draw()
            images[name] = np.asarray(fig.canvas.buffer_rgba()).astype(int)
            gridliner = fig.axes[0]._gridliners[0] if hasattr(fig.axes[0], "_gridliners") else [
                x for x in fig.axes[0].artists if type(x).__name__ == "Gridliner"
            ][0]
            labels[name] = [x.get_text() for x in gridliner.label_artists if x.get_visible()]
            plt.close("all")
        # the lines are gone, whatever their colour, and the labels stay
        assert (images["lines"] != images["none"]).any()
        assert np.array_equal(images["none"], images["red"])
        assert len(labels["none"]) > 3 and labels["none"] == labels["lines"]


class TestSmooth:
    """Blending of colours between the centres of large cells"""

    def field(self, ny=12, nx=18):
        j, i = np.indices((ny, nx))
        return np.ma.masked_array(10 + np.sin(i / 3.0) * np.cos(j / 4.0) + 0.1 * j)

    @pytest.mark.parametrize("n", [3, 5, 9])
    @pytest.mark.parametrize("log", [False, True])
    def test_values(self, n, log):
        from nctoolkit.static_plot import _smooth_values

        values = self.field()
        values[3:6, 4:9] = np.ma.masked
        values[9, 12] = np.ma.masked
        new = _smooth_values(values, n, log=log)
        assert new.shape == (values.shape[0] * n, values.shape[1] * n)
        # exact at the centre of each cell, which has data if the cell does
        centre = new[n // 2 :: n, n // 2 :: n]
        assert (np.ma.getmaskarray(centre) == np.ma.getmaskarray(values)).all()
        assert np.ma.allclose(centre, values)
        assert new.min() >= values.min() and new.max() <= values.max()
        # neighbouring cells are closer to each other than in the original grid
        assert np.abs(np.diff(new, axis=1)).max() < np.abs(np.diff(values, axis=1)).max()

    def test_values_are_linear(self):
        from nctoolkit.static_plot import _smooth_values

        values = np.ma.masked_array(np.tile(np.arange(1.0, 9), (6, 1)))
        new = _smooth_values(values, 5)
        assert np.allclose(new[0, 2:-2], np.linspace(1, 8, 36))

    def test_edge_of_data(self):
        from nctoolkit.static_plot import _smooth_values

        n = 9
        values = self.field(12, 12)
        # land with a straight edge, and a single cell of data within it
        values[:, 6:] = np.ma.masked
        values[4, 9] = 10.0
        show = ~np.ma.getmaskarray(_smooth_values(values, n))
        # a straight edge stays where it is, midway between the cell centres
        assert show[:, : 6 * n].all() and not show[:, 6 * n : 8 * n].any()
        # single cells stay whole
        assert show[4 * n : 5 * n, 9 * n : 10 * n].all()
        assert show[:, 6 * n :].sum() == n * n

        # a stair step loses its corners, and fills the ones between them
        values = self.field(12, 12)
        j, i = np.indices(values.shape)
        values[i > j] = np.ma.masked
        show = ~np.ma.getmaskarray(_smooth_values(values, n))
        assert not show[5 * n, 6 * n - 1] and show[6 * n - 2, 6 * n]
        blocks = np.repeat(np.repeat(~np.ma.getmaskarray(values), n, 0), n, 1)
        assert abs(show.mean() - blocks.mean()) < 0.01

    def test_missing_values_do_not_spread(self):
        from nctoolkit.static_plot import _smooth_values

        values = self.field()
        values.data[2:5, 2:5] = -1e20
        values[2:5, 2:5] = np.ma.masked
        values.data[8, 8] = np.nan
        new = _smooth_values(values, 5)
        assert np.isfinite(new.compressed()).all()
        assert new.min() > 5

    def test_zeros(self):
        from nctoolkit.static_plot import _smooth_values, _zeros_are_land

        # zeros on land next to large values: no blending between them
        values = self.field()
        values[:, 10:] = 0
        assert _zeros_are_land(values.data, np.ones(values.shape, dtype=bool))
        new = _smooth_values(values, 5)
        assert ((new == 0) | (new > 5)).all()
        assert (new[:, 50:] == 0).all() and (new[:, :50] > 5).all()

        # real zeros, which the values fall to gradually, are blended as usual
        values = np.ma.masked_array(np.maximum(self.field() - 10, 0))
        values[:, 10:] = 0
        values = np.ma.masked_array(np.clip(10 - np.indices((12, 18))[1], 0, None) * 1.0)
        assert not _zeros_are_land(values.data, np.ones(values.shape, dtype=bool))
        new = _smooth_values(values, 5)
        assert ((new > 0) & (new < 1)).any()

    @pytest.mark.parametrize("repeated", [0, 1, 2])
    def test_seam(self, repeated):
        from nctoolkit.static_plot import _columns_overlap, _smooth_curvilinear

        # a global grid with its seam at 73E, and repeated columns, as in NEMO files
        lon, lat = np.meshgrid(75.0 + 4 * np.arange(90 + repeated), np.arange(-80, 81, 4.0))
        lon = (lon + 180) % 360 - 180
        x, y = np.radians(lon), np.radians(lat)
        xyz = np.stack([np.cos(y) * np.cos(x), np.cos(y) * np.sin(x), np.sin(y)])
        bad = np.zeros(lon.shape, dtype=bool)
        assert _columns_overlap(xyz, bad) == repeated
        assert _columns_overlap(xyz[:, :, :60], bad[:, :60]) is None

        values = np.ma.masked_array(np.sin(x) + 3)
        coords = [np.ma.masked_array(z) for z in [lon, lat]]
        new_lon, new_lat, new = _smooth_curvilinear(*coords, values, 3)
        # also right at the seam, and where longitudes jump from 180 to -180
        assert np.abs(new - (np.sin(np.radians(new_lon)) + 3)).max() < 0.002
        assert np.allclose(new_lat[1::3, 1::3], lat, atol=1e-6)
        assert np.allclose(np.cos(np.radians(new_lon[1::3, 1::3] - lon)), 1)

    def test_missing_coordinates(self):
        from nctoolkit.static_plot import _smooth_curvilinear

        lon, lat = np.meshgrid(np.arange(20.0), np.arange(30, 45.0))
        bad = np.zeros(lon.shape, dtype=bool)
        bad[5:9, 6:12] = True
        coords = [np.ma.masked_array(np.where(bad, -1, z), bad) for z in [lon, lat]]
        new_lon, new_lat, new = _smooth_curvilinear(*coords, self.field(15, 20), 5)
        i = (np.arange(100) + 0.5) / 5 - 0.5
        j = (np.arange(75) + 0.5) / 5 - 0.5 + 30
        show = ~np.ma.getmaskarray(new)
        assert show.sum() < 0.95 * show.size
        # positions next to missing ones are not pulled towards them
        assert np.abs(new_lon - i)[show].max() < 0.01
        assert np.abs(new_lat - j[:, None])[show].max() < 0.01

    def test_wrong_coordinates(self):
        from nctoolkit.static_plot import _smooth_curvilinear, _stray_coords

        # one cell in the wrong place, as in the last row of some ORCA2 files
        lon, lat = np.meshgrid(np.arange(20.0), np.arange(30, 45.0))
        lat[14, 12] = 70
        coords = [np.ma.masked_array(z) for z in [lon, lat]]
        new_lon, new_lat, new = _smooth_curvilinear(*coords, self.field(15, 20), 5)
        show = ~np.ma.getmaskarray(new)
        centre = show[2::5, 2::5]
        assert not centre[14, 12] and centre.sum() == centre.size - 1
        # the cells around it are not stretched towards it
        assert new_lat[show].max() < 45

        # a jump between two parts of a grid, or between rows, is not an error
        def stray(lon, lat):
            x, y = np.radians(lon), np.radians(lat)
            xyz = np.stack([np.cos(y) * np.cos(x), np.cos(y) * np.sin(x), np.sin(y)])
            return _stray_coords(xyz, np.zeros(lon.shape, dtype=bool)).sum()

        lat[14, 12] = 44
        assert stray(lon, lat) == 0
        assert stray(np.where(lon > 9, lon + 100, lon), lat) == 0
        assert stray(lon, np.where(lat > 40, lat + 20, lat)) == 0

    def test_regular_grid_with_poles(self):
        from nctoolkit.static_plot import _smooth_regular, _split_antimeridian

        lon = np.arange(0, 360, 5.0)
        lat = np.arange(90, -91, -5.0)
        values = np.ma.masked_array(np.cos(np.radians(lon)) + lat[:, None] / 90 + 5)
        new_lon, new_lat, new = _smooth_regular(lon, lat, values, 3)
        assert new.shape == (new_lat.size, new_lon.size)
        assert np.abs(new_lat).max() < 90
        assert np.isclose(np.ptp(new_lon) + new_lon[1] - new_lon[0], 360)
        expected = np.cos(np.radians(new_lon)) + new_lat[:, None] / 90 + 5
        assert np.abs(new - expected).max() < 0.02
        # the smaller cells can still be split at the edge of the map
        lon_edges, _, _ = _split_antimeridian(new_lon, new_lat, new)
        assert lon_edges[0] == -180 and lon_edges[-1] == 180

    def cells(self, ff, lines=True, **kwargs):
        """Number of cells drawn, the picture, colour limits and position of the map"""
        import matplotlib.pyplot as plt

        nc.open_data(ff, checks=False).pub_plot(**kwargs)
        fig = plt.gcf()
        if not lines:
            for artist in fig.axes[0].artists:
                artist.xlines = artist.ylines = False
        fig.canvas.draw()
        image = np.asarray(fig.canvas.buffer_rgba())[..., :3].astype(int)
        im = fig.axes[0].collections[0]
        out = np.size(im.get_array()), image, im.get_clim(), fig.axes[0].get_position().bounds
        plt.close("all")
        return out

    def test_pub_plot(self, tmp_path):
        values = self.field().data
        ff = coarse_file(tmp_path / "coarse.nc", values)
        flat, before, limits, position = self.cells(ff, smooth=False)
        smooth, after, new_limits, new_position = self.cells(ff)
        assert flat == values.size
        assert smooth > 9 * flat
        assert np.allclose(limits, new_limits) and np.allclose(limits, [values.min(), values.max()])
        assert np.allclose(position, new_position, atol=0.002)
        # no pixel is next to one of a clearly different colour
        options = dict(coast=None, lines=False, limits=[8, 13])
        jumps = []
        for x in [self.cells(ff, smooth=s, **options)[1] for s in [False, True]]:
            x = x[x.shape[0] // 3 : x.shape[0] // 2, x.shape[1] // 3 : x.shape[1] // 2]
            jumps.append(np.abs(np.diff(x, axis=1)).max())
        assert jumps[1] < 0.5 * jumps[0]
        with pytest.raises(TypeError):
            nc.open_data(ff, checks=False).pub_plot(smooth="yes")

    def test_extent(self, tmp_path):
        # only the cells in view are split
        values = self.field(100, 120).data
        lat = np.linspace(41, 60, 100)
        ff = coarse_file(tmp_path / "x.nc", values, np.linspace(-30, 10, 120), lat)
        n = self.cells(ff, extent=[-12, -8, 48, 50])[0]
        assert values.size < n < 200 * values.size
        _, before, _, _ = self.cells(ff, extent=[-12, -8, 48, 50], smooth=False)
        _, after, _, _ = self.cells(ff, extent=[-12, -8, 48, 50])
        # the whole view is still filled, with similar colours
        assert before.shape == after.shape
        assert np.abs(before - after).mean() < 6

    def test_unchanged_grids(self, tmp_path):
        # cells smaller than a pixel
        fine = np.random.default_rng(1).random((600, 900))
        lon, lat = np.linspace(-20, 10, 900), np.linspace(40, 60, 600)
        ff = coarse_file(tmp_path / "fine.nc", fine, lon, lat)
        n, image, _, _ = self.cells(ff)
        assert n == fine.size
        assert np.array_equal(image, self.cells(ff, smooth=False)[1])
        # integers, a mask stored as floats, and classes
        j, i = np.indices((12, 18))
        for k, values in enumerate([(i * j).astype("int32"), (i > j) * 1.0, (i // 4) * 1.0]):
            ff = coarse_file(tmp_path / f"{k}.nc", values)
            assert self.cells(ff)[0] == values.size

    def test_log_scale(self, tmp_path):
        j, i = np.indices((12, 18))
        values = 10 ** (i / 4.0 + j / 50.0)
        ff = coarse_file(tmp_path / "log.nc", values)
        n, _, limits, _ = self.cells(ff, norm="log")
        assert n > values.size
        assert np.allclose(limits, [values.min(), values.max()])

    @pytest.mark.parametrize("extension", ["pdf", "svg"])
    def test_vector_formats(self, tmp_path, extension):
        import matplotlib.pyplot as plt

        ff = coarse_file(tmp_path / "coarse.nc", self.field().data)
        out = str(tmp_path / f"map.{extension}")
        nc.open_data(ff, checks=False).pub_plot(out=out, coast=None)
        assert plt.gcf().axes[0].collections[0].get_rasterized()
        # an image, and not one shape per cell
        assert os.path.getsize(out) < 3e6
        content = open(out, "rb").read()
        assert (b"/Image" if extension == "pdf" else b"data:image/png") in content
        # the image has at least 300 dots per inch
        nc.open_data(ff, checks=False).pub_plot(out=out, coast=None, dpi=50)
        assert abs(os.path.getsize(out) - len(content)) < 0.2 * len(content)
        plt.close("all")
