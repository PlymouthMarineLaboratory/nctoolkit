import gc
import os
import shutil
import subprocess

import netCDF4
import pytest

import nctoolkit as nc
from nctoolkit import metadata
from nctoolkit.metadata import cdo_metadata
from nctoolkit.session import session_files, session_info
from nctoolkit.show import nc_levels, nc_times, nc_variables, nc_years

SST = "data/sst.mon.mean.nc"


def write(path, name="sst", age=100):
    """A small file, last changed age seconds ago"""
    with netCDF4.Dataset(path, "w") as ds:
        ds.createDimension("lon", 2)
        ds.createDimension("lat", 2)
        for coord, units in [("lon", "degrees_east"), ("lat", "degrees_north")]:
            variable = ds.createVariable(coord, "f8", (coord,))
            variable.units = units
            variable[:] = [1, 2]
        ds.createVariable(name, "f4", ("lat", "lon"))[:] = 1
    then = os.stat(path).st_mtime - age
    os.utime(path, (then, then))
    return str(path)


@pytest.fixture(autouse=True)
def settled(monkeypatch):
    """Start empty, and do not make each test wait for its files to settle"""
    metadata._cache.clear()
    monkeypatch.setattr(metadata, "SETTLE_TIME", -1)
    yield
    metadata._cache.clear()


@pytest.fixture
def calls(monkeypatch):
    """The CDO commands run for metadata"""
    commands = []
    run = subprocess.run

    def counted(command, *args, **kwargs):
        commands.append(command)
        return run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counted)
    return commands


def test_repeats_do_not_run_cdo(calls):
    first = [f(SST) for f in (nc_variables, nc_times, nc_years, nc_levels)]
    assert len(calls) == 4
    assert [f(SST) for f in (nc_variables, nc_times, nc_years, nc_levels)] == first
    assert len(calls) == 4


def test_open_runs_cdo_once(calls):
    ds = nc.open_data(SST)
    ds.contents
    assert calls == [f"cdo sinfon {SST}"]


def test_changed_file_is_read_again(tmp_path):
    ff = write(tmp_path / "a.nc", "aaa")
    size = os.path.getsize(ff)
    assert nc_variables(ff) == ["aaa"]
    # same size, and the same modification time
    before = os.stat(ff)
    write(ff, "bbb")
    os.utime(ff, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert os.path.getsize(ff) == size
    assert nc_variables(ff) == ["bbb"]


def test_replaced_file_is_read_again(tmp_path):
    ff = write(tmp_path / "a.nc", "aaa")
    other = write(tmp_path / "b.nc", "bbb")
    assert nc_variables(ff) == ["aaa"]
    os.replace(other, ff)
    assert nc_variables(ff) == ["bbb"]


def test_same_relative_path_in_another_folder(tmp_path, monkeypatch):
    for name in ["one", "two"]:
        os.mkdir(tmp_path / name)
        write(tmp_path / name / "a.nc", name)
    monkeypatch.chdir(tmp_path / "one")
    assert nc_variables("a.nc") == ["one"]
    monkeypatch.chdir(tmp_path / "two")
    assert nc_variables("a.nc") == ["two"]


def test_link_follows_its_target(tmp_path):
    target = write(tmp_path / "a.nc", "aaa")
    link = nc.temp_file.temp_file("nc")
    os.symlink(target, link)
    try:
        assert nc_variables(link) == ["aaa"]
        write(target, "bbb")
        assert nc_variables(link) == ["bbb"]
    finally:
        os.remove(link)


def test_recently_changed_files(tmp_path, monkeypatch):
    # only a temp file of nctoolkit's own can be remembered straight away
    monkeypatch.setattr(metadata, "SETTLE_TIME", 1000)
    nc_variables(write(tmp_path / "a.nc", age=0))
    assert len(metadata._cache) == 0

    temp = nc.temp_file.temp_file("nc")
    shutil.copy(SST, temp)
    try:
        nc_variables(temp)
        assert len(metadata._cache) == 1
    finally:
        os.remove(temp)


def test_failures_are_not_remembered(tmp_path):
    bad = tmp_path / "bad.nc"
    bad.write_text("junk")
    assert cdo_metadata("showname", str(bad)).returncode != 0
    assert cdo_metadata("showname", str(tmp_path / "missing.nc")).returncode != 0
    assert len(metadata._cache) == 0
    with pytest.raises(ValueError, match="^Open failed on"):
        nc.open_data(str(bad))


def test_changing_a_result_does_not_change_the_cache():
    nc_variables(SST).append("junk")
    assert nc_variables(SST) == ["sst"]


def test_size_limits(monkeypatch):
    monkeypatch.setattr(metadata, "MAX_ENTRIES", 2)
    for f in (nc_variables, nc_times, nc_years):
        f(SST)
    assert [key[0] for key in metadata._cache] == ["showtimestamp", "showyear"]
    monkeypatch.setattr(metadata, "MAX_OUTPUT", 1)
    metadata._cache.clear()
    nc_variables(SST)
    assert len(metadata._cache) == 0


def test_no_temp_files_left():
    def ours():
        return {
            f
            for folder in {"/tmp", "/var/tmp", session_info["temp_dir"]}
            for f in os.listdir(folder)
            if session_info["stamp"] in f
        }

    def read(ds):
        ds.variables, ds.times, ds.years, ds.months
        ds.levels, ds.ncformat, ds.contents

    nc.cleanup()
    start = ours()

    # reading metadata creates nothing
    ds = nc.open_data(SST)
    read(ds)
    assert ours() == start

    # a temp file goes when it is replaced, even if its metadata is remembered
    ds.subset(time=0)
    ds.run()
    old = ds.current[0]
    read(ds)
    assert any(key[1] == os.path.abspath(old) for key in metadata._cache)
    ds.add(1)
    ds.run()
    read(ds)
    assert not os.path.exists(old)

    # and when its dataset does
    del ds
    gc.collect()
    nc.cleanup()
    assert ours() == start
