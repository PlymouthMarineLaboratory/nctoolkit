import shutil

import pytest

import nctoolkit as nc
from nctoolkit.runthis import run_this
from nctoolkit.session import get_safe, session_info

ff = "data/sst.mon.mean.nc"


@pytest.fixture(autouse=True)
def lazy():
    old = session_info["lazy"]
    nc.options(lazy=True)
    yield
    session_info["lazy"] = old


def test_reset_clears_zip_and_format():
    ds = nc.open_data(ff, checks=False)
    ds.zip()
    ds.format("nc4")
    with pytest.warns(UserWarning, match="reset"):
        ds.reset()
    assert ds._zip is False
    assert ds._format is None
    # nothing is left to run, so the dataset still uses the original file
    ds.run()
    assert ds.current == [ff]


def test_reset_releases_safe_files():
    ds = nc.open_data(ff, checks=False)
    other = nc.open_data(ff, checks=False)
    other.tmean()
    other.run()
    held = other.current[0]
    before = list(get_safe()).count(held)

    ds.subtract(other)
    assert held in ds._safe
    assert list(get_safe()).count(held) > before

    with pytest.warns(UserWarning, match="reset"):
        ds.reset()
    assert ds._safe == []
    # released by ds, but still held by the dataset that owns it
    assert list(get_safe()).count(held) == before
    assert before > 0


def test_command_count_cleared_after_merge(tmp_path):
    copy = str(tmp_path / "copy.nc")
    shutil.copyfile(ff, copy)
    ds = nc.open_data([ff, copy], checks=False)
    # as run() does; otherwise the command is only queued
    ds._execute = True
    run_this("cdo -ensmean", ds, output="one")
    assert len(ds.current) == 1
    assert ds._ncommands == 0
