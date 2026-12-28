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
        ds.pub_plot(out = out_file, land = "grey")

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
        ds.pub_plot(var = "sst", out = out_file, land = "grey")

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
