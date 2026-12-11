"""
Matching gridded data with points: matchup, the method of Matchpoint.

Each file is read once, in a single CDO command that runs the commands still to be run
on the data, selects the variables and the time steps wanted as the file is read, and
cuts out the cells nearest the points (nearest neighbour, see nctoolkit.mp_cells) or
remaps to the points (any other method). What CDO writes is small, and is split up by
point and date here.
"""

import os
import warnings

import numpy as np
import pandas as pd
import xarray as xr
from tqdm import tqdm

from nctoolkit.api import open_data, open_thredds
from nctoolkit.mp_adders import clone, innermost, pending
from nctoolkit.mp_cells import Grid, Unsupported, cdo_settings, discard, write_points
from nctoolkit.temp_file import temp_file

TIME = ["year", "month", "day"]


def tqdm_2(x, quiet=False):
    if quiet is False:
        return tqdm(x)
    else:
        return x


def interpolate(depths, values, wanted, max_extrap=5):
    """
    The values at the depths wanted, a row for each. depths and values are
    (rows, levels): each row the depths of its column's levels and its values there.

    As scipy's interp1d with match_points' extrapolation gave them: linear between
    the levels (missing if either level is), the value at the shallowest or deepest
    level within max_extrap of it, and missing further away.
    """
    depths = np.asarray(depths, dtype="float64")
    values = np.asarray(values, dtype="float64")
    wanted = np.asarray(wanted, dtype="float64")
    n_rows, n_levels = depths.shape
    if n_rows == 0:
        return np.zeros(0)
    # sorted as interp1d sorts them (missing depths last)
    order = np.argsort(depths, axis=1, kind="mergesort")
    x = np.take_along_axis(depths, order, axis=1)
    y = np.take_along_axis(values, order, axis=1)
    rows = np.arange(n_rows)
    first = x[:, 0]
    last = x[:, -1]

    if n_levels > 1:
        # interp1d's search: the first level at or below each depth, kept inside the levels
        hi = np.clip((x < wanted[:, None]).sum(axis=1), 1, n_levels - 1)
        lo = hi - 1
        x_lo, x_hi = x[rows, lo], x[rows, hi]
        y_lo, y_hi = y[rows, lo], y[rows, hi]
        with np.errstate(invalid="ignore", divide="ignore"):
            slope = (y_hi - y_lo) / (x_hi - x_lo)
            found = slope * (wanted - x_lo) + y_lo
    else:
        found = np.where(wanted == first, y[:, 0], np.nan)

    with np.errstate(invalid="ignore"):
        below = (wanted > last) & (wanted <= last + max_extrap)
        far_below = wanted > last + max_extrap
        above = (wanted >= first - max_extrap) & (wanted < first)
        far_above = wanted < first - max_extrap
    out = found.copy()
    out = np.where(far_above, np.nan, out)
    out = np.where(above, y[:, 0], out)
    out = np.where(far_below, np.nan, out)
    out = np.where(below, y[:, -1], out)
    return out


def _is_time(coord):
    values = np.asarray(coord.values)
    if np.issubdtype(values.dtype, np.datetime64):
        return True
    return values.dtype == object and len(values) > 0 and hasattr(values.ravel()[0], "year")


def _ymd(values):
    """year, month and day of datetime64 or cftime values"""
    values = np.asarray(values)
    if np.issubdtype(values.dtype, np.datetime64):
        times = pd.DatetimeIndex(values)
        return np.asarray(times.year), np.asarray(times.month), np.asarray(times.day)
    return (
        np.array([x.year for x in values]),
        np.array([x.month for x in values]),
        np.array([x.day for x in values]),
    )


def _open(path):
    """path in xarray, loaded, with its times decoded: by CDO if xarray cannot"""
    import subprocess
    from datetime import datetime

    try:
        with xr.open_dataset(path) as ds:
            return ds.load()
    except ValueError:
        pass
    with xr.open_dataset(path, decode_times=False) as ds:
        ds = ds.load()
    stamps = subprocess.run(
        f"cdo -s showtimestamp {path}", shell=True, capture_output=True, text=True
    ).stdout.split()
    if len(stamps) == 0:
        return ds
    times = [datetime.strptime(x.replace("T", " "), "%Y-%m-%d %H:%M:%S") for x in stamps]
    for name in ds.coords:
        if name in ds.dims and "since" in str(ds[name].attrs.get("units", "")) and ds.sizes[name] == len(times):
            ds = ds.assign_coords({name: times})
    return ds


def _variable(path):
    """The first variable of path, as CDO sees it"""
    import subprocess

    return subprocess.run(f"cdo -s showname {path}", shell=True, capture_output=True, text=True).stdout.split()[0]


def _dims(ds, variables):
    """The cell, time and level dimensions of variables in ds"""
    cell = ds[variables[0]].dims[-1]
    time = None
    for name in variables:
        for dd in ds[name].dims:
            if dd in ds.coords and _is_time(ds[dd]):
                time = dd
    levels = []
    for name in variables:
        for dd in ds[name].dims:
            if dd not in [cell, time] and dd not in levels:
                levels.append(dd)
    return cell, time, levels


def _frame(path, variables):
    """
    The values in path (what was cut out or remapped) as a frame: a row for each
    column (col, the cell's or place's number in path), time step and level,
    with the levels (dimensions of more than one level) and dates as columns
    """
    ds = _open(path)
    variables = [x for x in variables if x in ds.data_vars]
    if len(variables) == 0:
        raise ValueError("None of the variables are in the data")
    cell, time, levels = _dims(ds, variables)
    sub = ds[variables]
    sub = sub.assign_coords({cell: np.arange(sub.sizes[cell])})
    levels = [x for x in levels if sub.sizes[x] > 1]
    frame = sub.to_dataframe().reset_index()
    keep = ([time] if time is not None else []) + levels + [cell] + variables
    frame = frame.loc[:, keep].drop_duplicates()
    frame = frame.rename(columns={cell: "col"})
    if time is not None:
        frame["year"], frame["month"], frame["day"] = _ymd(frame[time].values)
        frame = frame.rename(columns={time: "_time"})
    return frame, levels


def _arrays(path, variables):
    """
    The values in path as {variable: (times, levels, columns)}, in float64, the
    time steps as a frame (step, year, month, day, _time) and the values of the
    levels (or None)
    """
    ds = _open(path)
    variables = [x for x in variables if x in ds.data_vars]
    if len(variables) == 0:
        raise ValueError("None of the variables are in the data")
    cell, time, levels = _dims(ds, variables)
    level = None
    if len(levels) > 0:
        # the level of the variables with the most
        level = max(levels, key=lambda x: ds.sizes[x])
    n_levels = 1 if level is None else ds.sizes[level]
    values = {}
    for name in variables:
        da = ds[name]
        if time is not None and time not in da.dims:
            da = da.expand_dims({time: ds.sizes[time]})
        if time is None:
            da = da.expand_dims({"_time": 1})
        other = [x for x in da.dims if x not in [time, "_time", cell]]
        if len(other) == 0:
            da = da.expand_dims({"_level": 1})
            other = ["_level"]
        if len(other) > 1:
            raise ValueError(f"{name} has more than one vertical dimension")
        da = da.transpose(time if time is not None else "_time", other[0], cell)
        array = da.values.astype("float64")
        if array.shape[1] != n_levels:
            if array.shape[1] == 1:
                # a variable without levels has its value at every depth
                array = np.repeat(array, n_levels, axis=1)
            else:
                raise ValueError(f"{name} does not have the levels of the other variables")
        values[name] = array
    if time is not None:
        years, months, days = _ymd(ds[time].values)
        steps = pd.DataFrame(
            {"step": np.arange(ds.sizes[time]), "year": years, "month": months, "day": days, "_time": ds[time].values}
        )
    else:
        steps = pd.DataFrame({"step": [0]})
    level_values = None
    if level is not None and level in ds.coords:
        level_values = np.asarray(ds[level].values, dtype="float64")
    return values, steps, level_values


def _steps(steps):
    """A CDO list of time steps, with runs as first/last"""
    steps = sorted(set(int(x) for x in steps))
    out = []
    start = prev = steps[0]
    for ss in steps[1:] + [None]:
        if ss is not None and ss == prev + 1:
            prev = ss
            continue
        out.append(str(start) if start == prev else f"{start}/{prev}")
        if ss is not None:
            start = prev = ss
    return ",".join(out)


def _inside(template, method, locs):
    """Which places are on the grid, found by remapping a field without missing values"""
    import subprocess

    places = write_points(locs.lon, locs.lat)
    out = temp_file(".nc")
    try:
        variable = _variable(template)
        command = (
            f"cdo -s -L -remap{method},{places} -setmisstoc,1 "
            f"-select,name={variable},levidx=1,timestep=1 {template} {out}"
        )
        done = subprocess.run(command, shell=True, capture_output=True, text=True)
        if not os.path.exists(out):
            raise ValueError(f"Unable to match the points with the grid: {done.stderr.strip()[-500:]}")
        with xr.open_dataset(out, decode_times=False) as ds:
            values = ds[variable].values.ravel()
    finally:
        discard(places)
        if os.path.exists(out):
            os.remove(out)
    return np.isfinite(values)


def matchup(self, tmean=False, regrid="bil", max_extrap=5, quiet = False):
    """
    matchup: Matchup gridded model and point observational data

    Parameters
    -------------
    tmean: bool
        Set to True or False. Defaults to False. This will calculate a temporal mean for the dataset at the
        resolution given in the point dataset. So, for example, if the point data is monthly, but the dataset
        is daily, it will calculate an appropritate monthly mean.
    regrid: str
        Regridding method. Defaults to "bil". Options available are those in nctoolkit regrid method.
        "nn" for nearest neighbour, which uses the value of the nearest cell (missing if that cell is missing).
    max_extrap: float
        Maximum distance for vertical extrapolation of values
    quiet: bool
        Set to True to suppress progress bars and any messages

    With depths, each point is matched with the first time step of its date in the data.

    """

    if max_extrap < 0:
        raise ValueError("max_extrap must be positive")

    self.max_extrap = max_extrap

    if isinstance(regrid, str):
        if "nearest" in regrid or "neighbour" in regrid:
            regrid = "nn"
    if regrid not in ["bil", "nn", "bic", "dis", "con", "con2", "laf"]:
        raise ValueError("remapping method is invalid. Please check")

    if self.depths is not None:
        if "depth" not in self.points.columns:
            if quiet is False:
                print("Depths were supplied, but are not in df")
            self.depths = None

    on = None

    new_on = [x for x in self.points.columns if x in ["day", "month", "year"]]

    if len(new_on) > 0:
        on = new_on

    if on is None:
        tmean = False

    points = self.points.copy()

    template = self._template.current[0]

    # the places, and whether each is on the grid
    locs = points.loc[:, ["lon", "lat"]].drop_duplicates().reset_index(drop=True)

    grid = None
    places = None
    try:
        if regrid == "nn":
            try:
                grid = Grid(template)
                cells = grid.nearest(locs.lon.values, locs.lat.values)
            except Unsupported:
                if grid is not None:
                    grid.close()
                grid = None
        if grid is not None:
            inside = cells >= 0
        else:
            with cdo_settings():
                inside = _inside(template, regrid, locs)

        n_start = len(points)

        locs = locs.loc[inside, :].reset_index(drop=True)
        if grid is not None:
            locs["cell"] = cells[inside]

        points = points.merge(locs.loc[:, ["lon", "lat"]])

        if len(points) == 0:
            warnings.warn("None of the points are contained within the dataset grid")
            return None

        if len(points) < n_start:
            n_remove = n_start - len(points)
            if quiet is False:
                print(
                    f"{n_remove} points are outside the dataset grid, and were therefore removed."
                )

        # how the data is cut out, or remapped, and the column of each place in what that gives
        locs["loc"] = np.arange(len(locs))
        if grid is not None:
            cut_cells = np.unique(locs.cell.values)
            mask = grid.mask(cut_cells)
            cut = f"-reducegrid,{mask},nobounds"
            locs["col"] = np.searchsorted(cut_cells, locs.cell.values)
        else:
            places = write_points(locs.lon.values, locs.lat.values)
            cut = f"-remap{regrid},{places}"
            locs["col"] = locs["loc"]

        if self.points_temporal is False:
            if self.temporal:
                if on is None:
                    on = ["all"]
                    if quiet is False:
                        print("Points will be matched for all time steps")

        if on is None:
            if self.temporal is True:
                raise ValueError("You have not provided an on argument")

        if tmean:
            if on == ["day"]:
                on = ["day", "month"]
                if "month" not in points.columns:
                    on.remove("month")
            if not isinstance(on, list):
                raise ValueError("on must be a list")
            for x in on:
                if x not in ["day", "month", "year", "all"]:
                    raise ValueError(f"{x} is not a valid")
            for x in ["day", "month", "year"]:
                if x not in on:
                    if x in points.columns:
                        points = points.drop(columns=x)

        variables = self.variables
        if variables is None:
            variables = [x for x in self.data_variables]

        # depths of each place's levels: (levels, places)
        depth_by_loc = None
        if self.depths is not None and not isinstance(self.depths, list):
            depth_by_loc = _depths_at(self, grid, cut, locs, regrid)

        units = _units(self, on, tmean, points)
        if len(units) == 0:
            raise ValueError("There are no matching times")

        if quiet is False:
            print("Matching up the points with the data")

        df_merged = []
        for unit in tqdm_2(units, quiet):
            ds, unit_points, keys = unit
            ds.cdo_command(cut)
            with cdo_settings():
                ds.run()
            if self.depths is None:
                df_merged.append(_match_levels(self, ds.current[0], variables, unit_points, keys, locs, on, tmean))
            else:
                df_merged.append(
                    _match_depths(self, ds.current[0], variables, unit_points, keys, locs, on, tmean, depth_by_loc)
                )
            del ds
    finally:
        if grid is not None:
            grid.close()
        discard(places)

    df_merged = [x for x in df_merged if len(x) > 0]
    if len(df_merged) == 0:
        raise ValueError("No data matches were found")

    df_merged = pd.concat(df_merged)
    if self.depths is not None and "_time" in df_merged.columns:
        # a date in more than one file is matched with its first time step
        df_merged = (
            df_merged.sort_values("_time", kind="mergesort")
            .drop_duplicates([x for x in df_merged.columns if x in list(points.columns) + TIME + ["_row"]])
        )
    df_merged = df_merged.drop(columns=[x for x in ["_time", "_row"] if x in df_merged.columns])
    df_merged = df_merged.drop_duplicates().reset_index(drop=True)

    self.values = df_merged


def _units(self, on, tmean, points):
    """
    What is read: a list of (dataset, points, keys). Each dataset is the data of one
    file, with its time steps wanted selected as it is read and the top level, missing
    values and time means as asked for; or, for time means, the files of each period.
    points are those matched with it, and keys the date columns they are matched on.
    """
    units = []
    nan = self.data_nan
    multi_level = len(self.levels) > 1

    def finish(ds):
        if self.top and multi_level:
            ds.cdo_command("topvalue")
        return ds

    if self.temporal is False:
        ds = clone(self.data)
        if self.variables is not None:
            ds.cdo_command(f"-selname,{','.join(self.variables)}")
        finish(ds)
        if nan is not None:
            ds.as_missing(nan)
        return [(ds, points, [])]

    if tmean is False:
        keys = [] if on == ["all"] else [x for x in TIME if x in on]
        if len(keys) > 0:
            wanted = self.data_times.merge(points.loc[:, keys].drop_duplicates())
        else:
            wanted = self.data_times
        for ff in self.data:
            steps = wanted.loc[wanted.path == ff, "step"]
            if len(steps) == 0:
                continue
            n_steps = int((self.data_times.path == ff).sum())
            ds = clone(self.data, [ff])
            select = []
            if self.variables is not None and not pending(ds):
                select.append(f"name={','.join(self.variables)}")
            if len(set(steps)) < n_steps:
                select.append(f"timestep={_steps(steps)}")
            if len(select) > 0:
                innermost(ds, "-select," + ",".join(select))
            if self.variables is not None and pending(ds) and not any(x.startswith("name=") for x in select):
                ds.cdo_command(f"-selname,{','.join(self.variables)}")
            finish(ds)
            if nan is not None:
                ds.as_missing(nan)
            units.append((ds, points, keys))
        return units

    # time means: the files of each period are merged and averaged, as before
    data = self.data
    data_times = self.data_times
    if pending(data):
        before = list(data.current)
        data = clone(data)
        with cdo_settings():
            data.run()
        renamed = dict(zip(before, data.current))
        data_times = data_times.assign(path=[renamed[x] for x in data_times.path])

    if self.points_temporal:
        df_times = data_times.loc[:, on].merge(points.loc[:, on])
    else:
        df_times = data_times
    df_times = df_times.loc[:, [x for x in on if x in df_times.columns]].drop_duplicates()
    df_times = df_times.sort_values(by=[x for x in TIME if x in df_times.columns]).reset_index(drop=True)

    for i in range(len(df_times)):
        i_df = df_times.iloc[i : (i + 1), :].reset_index(drop=True)
        files = sorted(set(data_times.merge(i_df).path))
        if self.thredds:
            ds = open_thredds(files, checks=False)
        else:
            ds = open_data(files, checks=False)
        ds._execute = False
        if self.variables is not None:
            ds.subset(variables=self.variables)
        finish(ds)
        for key in ["day", "month", "year"]:
            if key in on:
                ds.subset(**{key: int(i_df[key].values[0])})
        if self.points_temporal and len(ds) > 1:
            ds.merge("time")
        ds.tmean(on)
        if nan is not None:
            ds.as_missing(nan)
        if self.points_temporal:
            unit_points = points.merge(i_df)
        else:
            unit_points = points
        units.append((ds, unit_points, list(on)))
    return units


def _depths_at(self, grid, cut, locs, regrid):
    """The depths of the levels at each place, (levels, places), from the first time step of the depths"""
    depths = clone(self.depths)
    places = None
    try:
        if grid is not None and grid.same_grid(depths.current[0]):
            depths.cdo_command(cut)
            cols = locs.col.values
        else:
            places = write_points(locs.lon.values, locs.lat.values)
            depths.cdo_command(f"-remap{regrid},{places}")
            cols = locs["loc"].values
        with cdo_settings():
            depths.run()
    finally:
        discard(places)
    name = _variable(depths.current[0])
    values, steps, levels = _arrays(depths.current[0], [name])
    found = values[name][0]
    return found[:, cols]


def _match_levels(self, path, variables, points, keys, locs, on, tmean):
    """Matches without depths: the values at each level, for each place and date"""
    frame, levels = _frame(path, variables)
    frame = frame.merge(locs.loc[:, ["lon", "lat", "col"]], on="col").drop(columns="col")
    # the places and dates wanted
    if tmean:
        frame = frame.merge(points.loc[:, ["lon", "lat"]].drop_duplicates())
    elif len(keys) > 0:
        frame = frame.merge(points.loc[:, ["lon", "lat"] + keys].drop_duplicates())
    else:
        frame = frame.merge(points.loc[:, ["lon", "lat"]].drop_duplicates())
    found = [x for x in variables if x in frame.columns]
    columns = ["lon", "lat"] + levels + found + [x for x in TIME if x in frame.columns]
    return frame.loc[:, columns]


def _match_depths(self, path, variables, points, keys, locs, on, tmean, depth_by_loc):
    """Matches with depths: the values interpolated to the depth of each point, for each date"""
    values, steps, level_values = _arrays(path, variables)
    n_levels = values[list(values)[0]].shape[1]

    rows = points.reset_index(drop=True)
    rows = rows.assign(_row=np.arange(len(rows)))
    rows = rows.merge(locs.loc[:, ["lon", "lat", "loc", "col"]], on=["lon", "lat"])

    if "_time" in steps.columns:
        # each point and date is matched with the date's first time step
        first = steps.sort_values("_time", kind="mergesort").drop_duplicates(TIME)
        if tmean:
            rows = rows.assign(step=0, _time=steps._time.values[0])
        elif len(keys) > 0:
            rows = rows.merge(first, on=keys)
        else:
            rows = rows.merge(first, how="cross")
    else:
        rows = rows.assign(step=0)

    if len(rows) == 0:
        return rows

    if isinstance(self.depths, list):
        if getattr(self, "_depths_from_levels", False) and level_values is not None:
            profile = level_values
        else:
            profile = np.asarray(self.depths, dtype="float64")
        if len(profile) != n_levels:
            raise ValueError(f"The data has {n_levels} levels, but {len(profile)} depths were given")
        depths = np.repeat(profile[None, :], len(rows), axis=0)
    else:
        if depth_by_loc.shape[0] != n_levels:
            raise ValueError(f"The data has {n_levels} levels, but the depths have {depth_by_loc.shape[0]}")
        depths = depth_by_loc[:, rows["loc"].values].T

    step = rows.step.values.astype(int)
    col = rows.col.values.astype(int)
    out = rows.drop(columns=[x for x in ["loc", "col", "step"] if x in rows.columns])
    for name in variables:
        if name in values:
            out[name] = interpolate(depths, values[name][step, :, col], rows.depth.values, self.max_extrap)
    return out
