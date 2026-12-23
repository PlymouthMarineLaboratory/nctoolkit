import os
import shutil
from types import SimpleNamespace

import pytest

import nctoolkit as nc
from nctoolkit import runners
from nctoolkit.session import session_info
from nctoolkit.temp_file import temp_file

ff = "data/sst.mon.mean.nc"


@pytest.fixture
def free_space(monkeypatch):
    """Set the free space reported for every file system, and restore the session after"""
    keys = ["temp_dir", "user_dir", "size", "latest_size", "lazy"]
    old = {key: session_info[key] for key in keys}
    session_info["temp_dir"] = "/tmp/"
    session_info["user_dir"] = False

    def set_space(n_bytes):
        monkeypatch.setattr(
            os, "statvfs", lambda path: SimpleNamespace(f_frsize=1, f_bavail=int(n_bytes))
        )

    yield set_space
    monkeypatch.undo()
    session_info.update(old)
    nc.cleanup()


# 0.8 GB is too little for run_cdo and run_nco, but enough for temp_file, so
# only the switch in the function being tested can change the directory


def test_run_cdo_switches(free_space):
    free_space(0.8e9)
    target = temp_file("nc")
    assert target.startswith("/tmp/")
    result = runners.run_cdo(f"cdo -timmean {ff} {target}", target, precision="default")
    assert result.startswith("/var/tmp/")
    assert session_info["temp_dir"] == "/var/tmp/"
    assert temp_file("nc").startswith("/var/tmp/")
    runners.remove_safe(result)
    os.remove(result)


def test_run_nco_switches(free_space, monkeypatch):
    free_space(0.8e9)
    target = temp_file("nc")

    def fake_shell(command):
        with open(command.split()[-1], "w") as f:
            f.write("x")
        return SimpleNamespace(returncode=0), b""

    monkeypatch.setattr(runners, "run_shell", fake_shell)
    result = runners.run_nco(f"ncks {ff} {target}", target)
    assert result.startswith("/var/tmp/")
    assert session_info["temp_dir"] == "/var/tmp/"
    runners.remove_safe(result)
    os.remove(result)


@pytest.mark.parametrize("user_dir", [False, True])
def test_merge_switch(free_space, monkeypatch, tmp_path, user_dir):
    nc.options(lazy=True)
    copy = str(tmp_path / "copy.nc")
    shutil.copyfile(ff, copy)
    ds = nc.open_data([ff, copy], checks=False)
    ds.ensemble_mean()
    if user_dir:
        nc.options(temp_dir=str(tmp_path))

    # enough space for every check except the one on the size of the inputs
    free_space(2e9)
    from nctoolkit import runthis

    monkeypatch.setattr(runthis, "file_size", lambda x: 2e9)
    ds.run()

    # a directory chosen by the user is never replaced
    expected = str(tmp_path) if user_dir else "/var/tmp/"
    assert ds.current[0].startswith(expected)
    del ds
