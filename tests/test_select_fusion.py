"""
Selections fused into one CDO select (nctoolkit.fuse), and the chunk cache CDO
reads with (nctoolkit.runners.cdo_environment).

Fusing must never change a result or an error: every case is run with fusion on and
off, and the two must agree exactly.
"""
import re
import shutil
import warnings

import multiprocessing as mp

import numpy as np
import pandas as pd
import pytest
import xarray as xr

import nctoolkit as nc
import nctoolkit.runners as runners
from nctoolkit.fuse import fuse, fusion_failed, selection, compatible
from nctoolkit.session import session_info

pytestmark = pytest.mark.skipif(shutil.which("cdo") is None, reason="cdo not available")

DEPTHS = [0.5, 5.0, 10.25, 50.0, 100.0]


def make(path, start="2000-02-15", n=36, freq="MS", chunks="whole", two_axes=False, notime=False, seed=0):
    """A small model-like file: a and b on 5 depths, c at the surface, monthly"""
    rng = np.random.default_rng(seed)
    times = pd.date_range(start, periods=n, freq=freq) + pd.Timedelta(days=14)
    lat = np.linspace(50, 59, 10)
    lon = np.linspace(-5, 6, 12)
    a = rng.normal(size=(n, 5, 10, 12)).astype("f4")
    a[:, 3:, :2, :2] = np.nan
    data = {
        "a": (("time", "depth", "lat", "lon"), a),
        "b": (("time", "depth", "lat", "lon"), rng.normal(size=(n, 5, 10, 12)).astype("f4")),
        "c": (("time", "lat", "lon"), rng.normal(size=(n, 10, 12)).astype("f4")),
    }
    coords = {"time": times, "depth": DEPTHS, "lat": lat, "lon": lon}
    if two_axes:
        data["w"] = (("time", "depthw", "lat", "lon"), rng.normal(size=(n, 3, 10, 12)).astype("f4"))
        coords["depthw"] = [0.0, 7.5, 60.0]
    ds = xr.Dataset(data, coords=coords)
    ds.lon.attrs.update(units="degrees_east", standard_name="longitude")
    ds.lat.attrs.update(units="degrees_north", standard_name="latitude")
    for zz in ["depth", "depthw"]:
        if zz in ds:
            ds[zz].attrs.update(units="m", positive="down", axis="Z")
    if notime:
        ds = ds.isel(time=0).drop_vars("time")
    encoding = {}
    for vv in ds.data_vars:
        shape = ds[vv].shape
        if chunks == "whole":
            # a whole 3D field to a chunk, as NEMO writes
            ch = tuple([1] + list(shape[1:])) if not notime else shape
        elif chunks == "level":
            ch = tuple([1] * (len(shape) - 2) + list(shape[-2:]))
        else:
            ch = None
        encoding[vv] = {"zlib": True, "_FillValue": 1e20}
        if ch is not None:
            encoding[vv]["chunksizes"] = ch
    ds.to_netcdf(path, encoding=encoding)
    return str(path)


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    d = tmp_path_factory.mktemp("fusion")
    return {
        "monthly": make(d / "monthly.nc"),
        "later": make(d / "later.nc", start="2003-02-15", seed=1),
        "spring": make(d / "spring.nc", start="2004-01-15", n=3, seed=2),
        "notime": make(d / "notime.nc", notime=True),
        "two_axes": make(d / "two_axes.nc", two_axes=True),
        "daily": make(d / "daily.nc", start="2001-01-01", n=60, freq="D", seed=3),
    }


@pytest.fixture(autouse=True)
def default_options():
    yield
    nc.options(fuse_select=True)
    nc.options(cores=1)


@pytest.fixture
def commands(monkeypatch):
    """The CDO commands run (in this process)"""
    found = []
    original = runners.run_shell

    def record(command):
        found.append(command)
        return original(command)

    monkeypatch.setattr(runners, "run_shell", record)
    return found


# --------------------------------------------------------------------------- A: the rewrite

FUSED = [
    # (operators before the file, what they become)
    ("-seltimestep,1 -selname,a", "-select,name=a,timestep=1"),
    ("-selname,a -seltimestep,1", "-select,name=a,timestep=1"),
    ("-seltimestep,2/5 -selname,a", "-select,name=a,timestep=2/5"),
    ("-seltimestep,1/12/3 -selname,a", "-select,name=a,timestep=1/12/3"),
    ("-seltimestep,5,2,9 -selname,a", "-select,name=a,timestep=5,2,9"),
    ("-seltimestep,2,2,3 -selname,a", "-select,name=a,timestep=2,2,3"),
    ("-seltimestep,-1 -selname,a", "-select,name=a,timestep=-1"),
    ("-seltimestep,3 -selname,a,c", "-select,name=a,c,timestep=3"),
    ("-seltimestep,4 -sellevidx,1", "-select,levidx=1,timestep=4"),
    ("-seltimestep,4 -sellevel,10.25 -selname,a", "-select,name=a,level=10.25,timestep=4"),
    ("-selyear,2001 -selname,b", "-select,name=b,year=2001"),
    ("-selyear,2001/2002 -selname,b", "-select,name=b,year=2001/2002"),
    ("-selyear,2000,2002 -selname,b", "-select,name=b,year=2000,2002"),
    ("-selmonth,1,2,12 -selname,a", "-select,name=a,month=1,2,12"),
    ("-selmonth,3/5 -selname,a", "-select,name=a,month=3/5"),
    ("-selday,15 -selname,a", "-select,name=a,day=15"),
    ("-selmonth,6 -selyear,2001", "-select,year=2001,month=6"),
    ("-selyear,2001 -selmonth,6", "-select,year=2001,month=6"),
    ("-selday,15 -selmonth,6", "-select,month=6,day=15"),
    ("-selmonth,3 -selyear,2002 -sellevel,10.25 -selname,a", "-select,name=a,level=10.25,year=2002,month=3"),
    ("-selname,a -sellevel,10.25 -selyear,2002 -selmonth,3", "-select,name=a,level=10.25,year=2002,month=3"),
    ("-seldate,2000-06-01,2001-03-31 -selname,a", "-select,name=a,startdate=2000-06-01,enddate=2001-03-31"),
    ("-seldate,2000-06-01T00:00:00,2001-03-15T00:00:00 -selname,a",
     "-select,name=a,startdate=2000-06-01T00:00:00,enddate=2001-03-15T00:00:00"),
    ("-select,season=DJF -selname,a", "-select,name=a,season=DJF"),
    ("-selname,a -select,season=JJA", "-select,name=a,season=JJA"),
    ("-select,season=JJA -selyear,2001", "-select,year=2001,season=JJA"),
    ("-sellevel,10.25,100 -selname,a", "-select,name=a,level=10.25,100"),
    ("-sellevidx,2,4 -selname,a", "-select,name=a,levidx=2,4"),
    ("-selname,c,a -seltimestep,1", "-select,name=c,a,timestep=1"),
    ("-select,name=a -select,year=2001", "-select,name=a,year=2001"),
]

# fused only in part: the outer ones stay as they are
PARTLY = [
    ("-seltimestep,1 -selyear,2001 -selname,a", "-seltimestep,1 -select,name=a,year=2001"),
    ("-selmonth,7 -seldate,2000-06-01,2001-12-31 -selname,a", "-selmonth,7 -select,name=a,startdate=2000-06-01,enddate=2001-12-31"),
    ("-sellevidx,1 -sellevel,10.25 -selname,a", "-sellevidx,1 -select,name=a,level=10.25"),
    ("-selname,a -selname,a,b -seltimestep,1", "-selname,a -select,name=a,b,timestep=1"),
    ("-tmean -seltimestep,1/5 -selname,a", "-tmean -select,name=a,timestep=1/5"),
    ("-setctomiss,0 -selyear,2001 -selname,a", "-setctomiss,0 -select,name=a,year=2001"),
]

UNCHANGED = [
    "-selname,a",  # one selector: nothing to gain
    "-seltimestep,1 -selyear,2001",  # a step's number depends on the selection inside it
    "-selyear,2001 -seltimestep,1/14",  # select does not apply timestep and year as "and"
    "-selmonth,6 -seltimestep,1/5",
    "-selday,15 -seltimestep,1/5",
    "-select,season=DJF -seltimestep,1/5",
    "-seltimestep,1 -seldate,2000-06-01,2001-03-31",
    "-seltimestep,1 -seltimestep,2/5",  # a key twice
    "-selname,a -selname,a,b",
    "-selyear,2001 -selyear,2001,2002",
    "-sellevidx,1 -sellevel,10.25,50",  # select does not apply level and levidx as "and"
    "-selmonth,7 -seldate,2000-06-01,2001-12-31",  # nor startdate/enddate and month
    "-selyear,2001 -seldate,2000-06-01,2001-12-31",
    "-seldate,2002-01-01 -selname,a",  # seldate of one date is not startdate alone
    "-seldate,2002-01-01,2002-02-01,2002-03-01 -selname,a",
    "-seltimestep,1 -setctomiss,0 -selname,a",  # not next to each other
    "-seltimestep,1 -selname,a -setctomiss,0",  # not next to the file
    "-selhour,3 -selname,a",  # selhour is not fused
    "-select,param=1 -selname,a",  # a key select has that is not fused
    "-selname,a -select,param=1",
    "-select,name=a,timestep=1 -selyear,2000",
    "-selname,'a*' -seltimestep,1",  # quoted arguments
    "-seltimestep,1 -selname,'a*'",
    "-seltimestep, -selname,a",  # empty arguments
    "-seltimestep,1,,2 -selname,a",
    "-selname,a= -seltimestep,1",
    "-select,=a -seltimestep,1",
    "-select,a,name=b -seltimestep,1",  # a value with no key
    "-select,name=a,name=b -seltimestep,1",  # a key twice in one select
]


def cmd(ops, infile, prefix="cdo -L"):
    return f"{prefix} {ops} {infile} /tmp/out_of_test.nc"


@pytest.mark.parametrize("ops,expected", FUSED + PARTLY)
def test_fuse_rewrites(files, ops, expected):
    f = files["monthly"]
    assert fuse(cmd(ops, f)) == cmd(expected, f)


@pytest.mark.parametrize("ops", UNCHANGED)
def test_fuse_leaves_alone(files, ops):
    f = files["monthly"]
    assert fuse(cmd(ops, f)) == cmd(ops, f)


@pytest.mark.parametrize("ops", [x[0] for x in FUSED + PARTLY] + UNCHANGED)
def test_fuse_twice_is_fuse_once(files, ops):
    once = fuse(cmd(ops, files["monthly"]))
    assert fuse(once) == once


@pytest.mark.parametrize(
    "prefix",
    [
        "cdo",
        "cdo -L",
        "cdo -L -z zip copy",
        "cdo -b F32 -L",
        "cdo --sortname -L",
        "cdo --reduce_dim -L",
        "cdo -L -f nc4 -z zip",
        "cdo -L -aexpr,'x = a * 2, y=a+1'",
        "cdo -L -expr,'b=a' -tmean",
        "cdo -L -settaxis,2000-01-01,00:00:00,1mon",
    ],
)
def test_fuse_keeps_the_rest_of_the_command(files, prefix):
    f = files["monthly"]
    assert fuse(cmd("-seltimestep,1 -selname,a", f, prefix)) == cmd("-select,name=a,timestep=1", f, prefix)


def test_fuse_only_with_one_input(files):
    f, g = files["monthly"], files["later"]
    ops = "-seltimestep,1 -selname,a"
    for command in [
        f"cdo -L -sub {ops} {f} {ops} {g} /tmp/out.nc",
        f"cdo -L -ifthen {g} {ops} {f} /tmp/out.nc",
        f"cdo -L -mergetime [ {ops} {f} {ops} {g} ] /tmp/out.nc",
        f"cdo -L -mergetime [ {ops} {f} ] /tmp/out.nc",
        f'cdo -L -mergetime -apply,"{ops}" {f} {g} /tmp/out.nc',
        f"cdo -L -mergetime {f} {ops} {g} /tmp/out.nc",
    ]:
        assert fuse(command) == command


def test_fuse_only_files_that_are_there(files):
    for infile in ["/no/such/file.nc", "https://example.com/thredds/dodsC/x.nc", "-", "out"]:
        command = cmd("-seltimestep,1 -selname,a", infile)
        assert fuse(command) == command
    for command in ["", "cdo", "ncks -v a in.nc out.nc", f"cdf -seltimestep,1 -selname,a {files['monthly']} out.nc",
                    "cdo -seltimestep,1 'unbalanced"]:
        assert fuse(command) == command


def test_selection_keys():
    assert selection("-selname,a,b") == {"name": "a,b"}
    assert selection("-seldate,2000-01-01,2000-12-31") == {"startdate": "2000-01-01", "enddate": "2000-12-31"}
    assert selection("-select,name=a,b,season=DJF") == {"name": "a,b", "season": "DJF"}
    assert selection("-select,Name=a") == {"name": "a"}
    for token in ["-selname", "-selname,", "-selhour,1", "-setctomiss,0", "-select,param=1", "-select,a",
                  "-seldate,2000-01-01", "selname,a", "-select,name=a,name=b", "-sellevel,'1'"]:
        assert selection(token) is None
    assert compatible({"name", "level", "timestep"})
    assert compatible({"year", "month", "day", "season", "name"})
    assert not compatible({"timestep", "year"})
    assert not compatible({"timestep", "startdate", "enddate"})
    assert not compatible({"startdate", "enddate", "month"})
    assert not compatible({"level", "levidx"})


def test_fusion_failed():
    assert not fusion_failed(0, b"")
    assert not fusion_failed(0, b"cdi  warning (cdfInqContents): Coordinates variable time_centered can't be assigned!")
    assert fusion_failed(1, b"")
    assert fusion_failed(0, b"cdo    select (Warning): Level >7< not found!")
    assert fusion_failed(0, "cdo(1) select (Warning): Month >6< not found!")
    assert fusion_failed(1, b"cdo    select (Abort): No timesteps selected!")


# --------------------------------------------------------------------------- B: the same results

SELECTOR = re.compile(r"^-(sel[a-z]+|select),")


def n_selectors(commands):
    """How many selection operators the commands have"""
    return sum(1 for x in commands for word in x.split() if SELECTOR.match(word))


def result(build, fused, files):
    """The output of build(files) as xarray Datasets, and its history, with fusion on or off"""
    nc.options(fuse_select=fused)
    ds = build(files)
    ds.run()
    out = [xr.open_dataset(x, decode_times=False).load() for x in ds.current]
    return out, list(ds.history), ds


def assert_same(left, right):
    assert len(left) == len(right)
    for x, y in zip(left, right):
        assert list(x.data_vars) == list(y.data_vars)
        assert dict(x.sizes) == dict(y.sizes)
        for vv in x.data_vars:
            np.testing.assert_array_equal(x[vv].values, y[vv].values)
        for cc in x.coords:
            np.testing.assert_array_equal(x[cc].values, y[cc].values)
        for vv in x.variables:
            for key in ["units", "calendar", "long_name", "standard_name", "_FillValue", "missing_value"]:
                assert x[vv].attrs.get(key) == y[vv].attrs.get(key)


def sub(ds, **kwargs):
    """ds subset by each of kwargs in turn"""
    for key, value in kwargs.items():
        ds.subset(**{key: value})
    return ds


def with_command(path, command, **kwargs):
    ds = nc.open_data(path)
    ds.cdo_command(command)
    return sub(ds, **kwargs)


def then(build, method, **kwargs):
    def go(f):
        ds = build(f)
        getattr(ds, method)(**kwargs)
        return ds

    return go


def monthly(f, **kwargs):
    return sub(nc.open_data(f["monthly"]), **kwargs)


CASES = {
    # name: (build, is anything fused?)
    "variables then time": (lambda f: monthly(f, variables="a", time=0), True),
    "time then variables": (lambda f: monthly(f, time=[0, 5, 11], variables=["a", "c"]), True),
    "variables then years": (lambda f: monthly(f, variables="b", years=2001), True),
    "years then variables": (lambda f: monthly(f, years=[2000, 2002], variables="a"), True),
    "year range": (lambda f: monthly(f, variables="a", years=range(2001, 2003)), True),
    "months": (lambda f: monthly(f, variables="a", months=[1, 2, 12]), True),
    "date range": (lambda f: monthly(f, variables="a", range=["01/06/2000", "31/03/2001"]), True),
    "season": (lambda f: monthly(f, variables="a", season="DJF"), True),
    "season then years": (lambda f: monthly(f, season="JJA", years=2001), True),
    "three": (lambda f: monthly(f, variables="a", years=2001, months=6), True),
    "days": (lambda f: sub(nc.open_data(f["daily"]), variables="b", days=[1, 15]), True),
    "days and months": (lambda f: sub(nc.open_data(f["daily"]), months=2, days=[1, 15]), True),
    "unsorted steps": (lambda f: monthly(f, variables="a", time=[5, 2, 9]), True),
    "repeated steps": (lambda f: monthly(f, variables="a", time=[2, 2, 3]), True),
    "last step": (lambda f: monthly(f, variables="a", time=35), True),
    "step range": (lambda f: monthly(f, variables="c", time=range(3, 20)), True),
    "variable order": (lambda f: monthly(f, variables=["c", "a"], time=1), True),
    "2D and 3D": (lambda f: monthly(f, variables=["a", "c"], years=2002), True),
    "level index and step": (lambda f: with_command(f["monthly"], "-sellevidx,2", time=3), True),
    "levels and step": (lambda f: with_command(f["monthly"], "-sellevel,5,50", time=3), True),
    "two axes level index": (lambda f: with_command(f["two_axes"], "-sellevidx,1", time=2), True),
    "two vertical axes": (lambda f: sub(nc.open_data(f["two_axes"]), variables=["a", "w"], time=1), True),
    "no time axis": (lambda f: sub(nc.open_data(f["notime"]), variables="a", time=0), True),
    "manual chain": (lambda f: with_command(f["monthly"], "-seltimestep,2 -selname,b"), True),
    "manual select": (lambda f: with_command(f["monthly"], "-select,season=MAM", variables="b"), True),
    "then a time mean": (then(lambda f: monthly(f, variables="a", years=2001), "tmean"), True),
    "then a spatial mean": (then(lambda f: monthly(f, variables="b", months=[3, 4]), "spatial_mean"), True),
    "multi-file": (lambda f: sub(nc.open_data([f["monthly"], f["later"]]), variables="a", time=1), True),
    "multi-file months": (lambda f: sub(nc.open_data([f["monthly"], f["later"]]), variables="c", months=[6, 7]), True),
    # not fused: what is selected would change
    "steps outside years": (lambda f: monthly(f, years=2001, time=0), False),
    "years outside steps": (lambda f: monthly(f, time=list(range(14)), years=2001), False),
    "steps outside a season": (lambda f: monthly(f, season="DJF", time=[0, 1]), False),
    "steps outside dates": (lambda f: monthly(f, range=["01/06/2000", "31/03/2001"], time=0), False),
    # a missing value setting between the selections
    "missing values between": (
        lambda f: sub(then(lambda g: monthly(g, variables="a"), "as_missing", value=0)(f), time=0),
        False,
    ),
}


@pytest.mark.parametrize("name", list(CASES))
def test_same_result(files, commands, name):
    build, should_fuse = CASES[name]
    off, history_off, _ = result(build, False, files)
    ran_off = list(commands)
    on, history_on, _ = result(build, True, files)
    ran_on = commands[len(ran_off):]
    assert_same(off, on)
    # the history is the commands as they were written, not as they were run
    temp = re.compile(r"\S*nctoolkit\S*tmp\w+(\.\w+)?")
    assert [temp.sub("TEMP", x) for x in history_off] == [temp.sub("TEMP", x) for x in history_on]
    assert not any("-select,name=" in x for x in history_on if "-select,name=" not in str(history_off))
    if should_fuse:
        assert n_selectors(ran_on) < n_selectors(ran_off), f"nothing was fused: {ran_on}"
    else:
        assert n_selectors(ran_on) == n_selectors(ran_off), f"something was fused: {ran_on}"


def test_same_result_in_parallel(files):
    build = lambda f: sub(nc.open_data([f["monthly"], f["later"], f["spring"]]), variables="b", time=0)
    nc.options(cores=2)
    off, _, _ = result(build, False, files)
    on, _, ds = result(build, True, files)
    assert_same(off, on)
    # the files say what was run
    assert all("select,name=b,timestep=1" in xr.open_dataset(x).attrs.get("history", "") for x in ds.current)


def test_metadata_the_same(files):
    found = []
    for fused in [False, True]:
        nc.options(fuse_select=fused)
        ds = monthly(files, variables=["a", "c"], years=2001, months=[1, 2, 3])
        found.append((ds.variables, ds.levels, list(ds.times), ds.contents.to_dict()))
    assert found[0] == found[1]
    assert found[0][0] == ["a", "c"]
    assert len(found[0][2]) == 3


# --------------------------------------------------------------------------- C: the same errors


def outcome(build, fused, files):
    """What build gives, with fusion on or off: ("ok", values) or ("error", its type and message), and warnings"""
    nc.options(fuse_select=fused)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            ds = build(files)
            ds.run()
            values = [xr.open_dataset(x, decode_times=False).load() for x in ds.current]
            found = ("ok", values)
        except Exception as e:
            found = ("error", type(e).__name__, str(e))
    messages = sorted(set(str(w.message) for w in caught if "nctoolkit" in str(w.filename) or "months" in str(w.message)))
    return found, messages


ERRORS = {
    "variable not there": lambda f: sub(nc.open_data(f["monthly"], checks=False), variables="zz", time=0),
    "step past the end": lambda f: sub(nc.open_data(f["monthly"]), variables="a", time=40),
    "steps partly past the end": lambda f: sub(nc.open_data(f["monthly"]), variables="a", time=[1, 40]),
    "year not there": lambda f: sub(nc.open_data(f["monthly"]), variables="a", years=1990),
    "years partly there": lambda f: sub(nc.open_data(f["monthly"]), variables="a", years=[2001, 1990]),
    "month in no file": lambda f: sub(nc.open_data([f["spring"]]), variables="a", months=6),
    "month in one file only": lambda f: sub(nc.open_data([f["monthly"], f["spring"]]), variables="a", months=6),
    "day not there": lambda f: sub(nc.open_data(f["monthly"]), variables="a", days=3),
    "dates not there": lambda f: sub(nc.open_data(f["monthly"]), variables="a", range=["01/01/1990", "31/12/1990"]),
    "level not there": lambda f: with_command(f["monthly"], "-sellevel,7", variables="a"),
    "levels partly there": lambda f: with_command(f["monthly"], "-sellevel,10.25,7", variables="a"),
    "level of a 2D variable": lambda f: with_command(f["monthly"], "-sellevel,10.25", variables="c"),
    "level index past the end": lambda f: with_command(f["monthly"], "-sellevidx,9", variables="a"),
    "season not there": lambda f: sub(nc.open_data(f["spring"]), variables="a", season="JJA"),
}


@pytest.mark.parametrize("name", list(ERRORS))
def test_same_error(files, name):
    off = outcome(ERRORS[name], False, files)
    on = outcome(ERRORS[name], True, files)
    assert off[0][0] == on[0][0]
    if off[0][0] == "error":
        assert off[0][1:] == on[0][1:]
    else:
        assert_same(off[0][1], on[0][1])
    assert off[1] == on[1]


def test_errors_leave_no_files(files):
    nc.options(fuse_select=True)
    before = set(nc.session_files())
    for name in ["step past the end", "level of a 2D variable", "steps partly past the end"]:
        with pytest.raises(Exception):
            ERRORS[name](files).run()
    assert set(nc.session_files()) <= before


# --------------------------------------------------------------------------- D: the chunk cache


def chunked(path, shape, chunks, dims=("time", "depth", "lat", "lon"), dtype="f4", fmt="NETCDF4", vertical=None):
    ds = xr.Dataset({"v": (dims, np.zeros(shape, dtype))})
    if vertical is not None:
        ds[vertical] = (vertical, np.arange(shape[dims.index(vertical)], dtype="f4"), {"positive": "down"})
    encoding = {"v": {"contiguous": True}} if chunks == "contiguous" else {"v": {"chunksizes": chunks, "zlib": True}}
    if fmt != "NETCDF4":
        encoding = {}
    ds.to_netcdf(path, format=fmt, encoding=encoding)
    return str(path)


def test_record_bytes(tmp_path):
    shape = (6, 5, 10, 12)
    assert runners.record_bytes(chunked(tmp_path / "whole.nc", shape, (1, 5, 10, 12))) == 5 * 10 * 12 * 4
    assert runners.record_bytes(chunked(tmp_path / "level.nc", shape, (1, 1, 10, 12))) == 0
    assert runners.record_bytes(chunked(tmp_path / "contiguous.nc", shape, "contiguous")) == 0
    assert runners.record_bytes(chunked(tmp_path / "classic.nc", shape, None, fmt="NETCDF3_64BIT")) == 0
    assert runners.record_bytes(chunked(tmp_path / "times.nc", shape, (6, 5, 10, 12))) == 6 * 5 * 10 * 12 * 4
    # tiles: a record touches every tile, whole
    assert runners.record_bytes(chunked(tmp_path / "tiles.nc", shape, (1, 5, 4, 5))) == 5 * 12 * 15 * 4
    assert runners.record_bytes(chunked(tmp_path / "double.nc", shape, (2, 5, 10, 12), dtype="f8")) == 2 * 5 * 10 * 12 * 8
    # 2D: one record a chunk unless the chunk spans time
    assert runners.record_bytes(chunked(tmp_path / "surface.nc", (6, 10, 12), (1, 10, 12), dims=("time", "lat", "lon"))) == 0
    assert runners.record_bytes(chunked(tmp_path / "surface_times.nc", (6, 10, 12), (3, 10, 12), dims=("time", "lat", "lon"))) == 3 * 10 * 12 * 4
    # a mesh: (time, siglay, node), whose horizontal is node alone
    mesh = chunked(tmp_path / "mesh.nc", (6, 5, 50), (1, 5, 50), dims=("time", "siglay", "node"))
    assert runners.record_bytes(mesh) == 5 * 50 * 4
    mesh_z = chunked(tmp_path / "mesh_z.nc", (6, 5, 50), (1, 5, 50), dims=("time", "layer", "node"), vertical="layer")
    assert runners.record_bytes(mesh_z) == 5 * 50 * 4
    # not netCDF, or not there
    text = tmp_path / "text.nc"
    text.write_text("not netCDF")
    assert runners.record_bytes(str(text)) == 0
    assert runners.record_bytes(str(tmp_path / "none.nc")) == 0


def test_cdo_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("CDI_CHUNK_CACHE", raising=False)
    whole = chunked(tmp_path / "whole.nc", (6, 5, 10, 12), (1, 5, 10, 12))
    level = chunked(tmp_path / "level.nc", (6, 5, 10, 12), (1, 1, 10, 12))
    needed = 5 * 10 * 12 * 4
    command = f"cdo -L -select,name=v,timestep=1 {whole} {tmp_path / 'out.nc'}"
    # bigger than CDI's own cache only
    assert runners.cdo_environment(command) is None
    monkeypatch.setattr(runners, "CDI_CACHE", 1000)
    env = runners.cdo_environment(command)
    assert env["CDI_CHUNK_CACHE"] == str(needed + 1024**2)
    assert runners.cdo_environment(f"cdo -L -tmean {level} {tmp_path / 'out.nc'}") is None
    # the output is not an input
    assert runners.cdo_environment(f"cdo -L -tmean {level} {whole}") is None
    # unless there is no output
    assert runners.cdo_environment(f"cdo -s showlevel -select,timestep=1 {whole}") is None
    assert runners.cdo_environment(f"cdo -s showlevel -select,timestep=1 {whole}", outputs=0) is not None
    # a variable's cache at most MOST_CACHE
    monkeypatch.setattr(runners, "MOST_CACHE", needed)
    assert runners.cdo_environment(command) is None
    monkeypatch.setattr(runners, "MOST_CACHE", 2 * 1024**3)
    # what all the caches could hold within an eighth of the memory, shared between
    # the commands run at once: those of the pool's workers, not of the main process
    monkeypatch.setattr(runners, "_memory", lambda: 8 * needed)
    assert runners.cdo_environment(command) is not None
    nc.options(cores=2)
    assert runners._concurrent() == 1
    assert runners.cdo_environment(command) is not None
    with mp.get_context("fork").Pool(1) as pool:
        assert pool.apply(runners._concurrent) == 2
        assert pool.apply(runners.cdo_environment, [command]) is None
    nc.options(cores=1)
    with mp.get_context("fork").Pool(1) as pool:
        assert pool.apply(runners.cdo_environment, [command]) is not None
    # and between the files read at once
    other = chunked(tmp_path / "other.nc", (6, 5, 10, 12), (1, 5, 10, 12))
    assert runners.cdo_environment(f"cdo -L -mergetime {whole} {other} {tmp_path / 'out.nc'}") is None
    monkeypatch.setattr(runners, "_memory", lambda: 16 * needed)
    assert runners.cdo_environment(f"cdo -L -mergetime {whole} {other} {tmp_path / 'out.nc'}") is not None
    # and between the variables of a file
    two = tmp_path / "two.nc"
    xr.Dataset({vv: (("time", "depth", "lat", "lon"), np.zeros((6, 5, 10, 12), "f4")) for vv in ["v", "w"]}).to_netcdf(
        two, encoding={vv: {"chunksizes": (1, 5, 10, 12), "zlib": True} for vv in ["v", "w"]})
    monkeypatch.setattr(runners, "_memory", lambda: 8 * needed)
    assert runners.cdo_environment(f"cdo -L -tmean {two} {tmp_path / 'out.nc'}") is None
    monkeypatch.setattr(runners, "_memory", lambda: 16 * needed)
    assert runners.cdo_environment(f"cdo -L -tmean {two} {tmp_path / 'out.nc'}") is not None
    # a cache set already is left as it is
    monkeypatch.setenv("CDI_CHUNK_CACHE", "12345")
    assert runners.cdo_environment(command) is None


def test_chunk_cache_same_result(files, monkeypatch):
    monkeypatch.delenv("CDI_CHUNK_CACHE", raising=False)
    build = lambda f: sub(nc.open_data(f["monthly"]), variables=["a", "b"], years=2001)
    without, _, _ = result(build, True, files)
    monkeypatch.setattr(runners, "CDI_CACHE", 100)
    assert runners.cdo_environment(f"cdo -L -tmean {files['monthly']} /tmp/x.nc") is not None
    cached, _, _ = result(build, True, files)
    assert_same(without, cached)


def test_chunk_cache_same_result_in_parallel(files, monkeypatch):
    # the pool's workers are forked, so they see the patched CDI_CACHE: each sets the cache
    monkeypatch.delenv("CDI_CHUNK_CACHE", raising=False)
    build = lambda f: sub(nc.open_data([f["monthly"], f["later"], f["spring"]]), variables=["a", "c"], time=[0, 1])
    nc.options(cores=2)
    without, _, _ = result(build, False, files)
    monkeypatch.setattr(runners, "CDI_CACHE", 100)
    with mp.get_context("fork").Pool(1) as pool:
        assert pool.apply(runners.cdo_environment, [f"cdo -L -tmean {files['monthly']} /tmp/x.nc"]) is not None
    cached, _, _ = result(build, True, files)
    assert_same(without, cached)


# --------------------------------------------------------------------------- E: the option


def test_option():
    with pytest.raises(TypeError):
        nc.options(fuse_select="yes")
    nc.options(fuse_select=False)
    assert session_info["fuse_select"] is False
    nc.options(fuse_select=True)
    assert session_info["fuse_select"] is True
