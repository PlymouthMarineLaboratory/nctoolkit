"""
is_corrupt: damaged files must be found, and healthy files never reported
"""

import glob
import multiprocessing
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

import netCDF4
import numpy as np
import pytest

import nctoolkit as nc
from nctoolkit import corruption
from nctoolkit.session import active_cdo, session_info

nc.options(lazy=True)

ZLIB = "data/ensemble/year1950.nc"
CLASSIC = "data/hourly/01/swr_1997_01_26.nc"


def status(ff, cores=1):
    return corruption.check_files([str(ff)], cores)[0][0]


def damage(source, target, change):
    with open(source, "rb") as fh:
        content = bytearray(fh.read())
    changed = change(content)
    if changed is not None:
        content = changed
    with open(target, "wb") as fh:
        fh.write(content)
    return str(target)


def block(content):
    middle = len(content) // 2
    content[middle : middle + 4096] = b"\xff" * 4096


def bit(content):
    content[len(content) // 2] ^= 1


def dataset(ff):
    return nc.open_data(ff, checks=False)


@pytest.fixture
def two_cores():
    nc.options(cores=2)
    yield
    session_info["cores"] = 1


# ------------------------------------------------------------------ damaged files


@pytest.mark.parametrize("cores", [1, 2])
@pytest.mark.parametrize(
    "source, change",
    [
        (ZLIB, block),
        (ZLIB, bit),
        (ZLIB, lambda x: x[:-1]),
        (ZLIB, lambda x: x[: len(x) // 2]),
        (ZLIB, lambda x: b"\xff" * 4096 + x[4096:]),
        (ZLIB, lambda x: b""),
        (ZLIB, lambda x: b"not a netCDF file"),
        (CLASSIC, lambda x: x[:-4]),
        (CLASSIC, lambda x: x[: len(x) // 2]),
        (CLASSIC, lambda x: x[:50]),
        (CLASSIC, lambda x: x[:8] + b"\xff" * 40 + x[48:]),
    ],
)
def test_damaged(tmp_path, source, change, cores):
    assert status(damage(source, tmp_path / "bad.nc", change), cores) == "corrupt"


def test_damaged_index(tmp_path):
    # an entry in the index of the chunks, which netCDF4 may read as missing data
    found = 0
    for i in range(24, 200, 8):

        def change(content):
            content[content.index(b"TREE") + i] ^= 0x55

        found += status(damage("data/2003.nc", tmp_path / "bad.nc", change)) == "corrupt"
    assert found > 0


def write(ff, compression="zlib", group=False, dtype="f4"):
    with netCDF4.Dataset(ff, "w") as ds:
        where = ds.createGroup("inner") if group else ds
        where.createDimension("x", 40000)
        var = where.createVariable(
            "a", dtype, ("x",), compression=compression, chunksizes=(10000,)
        )
        var[:] = np.random.default_rng(1).integers(0, 90, 40000)
    return str(ff)


def test_damage_in_group(tmp_path):
    good = write(tmp_path / "good.nc", group=True)
    assert status(good) == "ok"
    bad = damage(good, tmp_path / "bad.nc", block)
    result = corruption.check_files([bad])[0]
    assert result[0] == "corrupt" and "/inner/a" in result[1]


def test_every_corrupt_file_named(tmp_path, capsys, two_cores):
    files = []
    for i, ff in enumerate(sorted(glob.glob("data/ensemble/*.nc"))[:4]):
        new = tmp_path / f"{i}.nc"
        files.append(damage(ff, new, block if i in (1, 3) else lambda x: None))
    ds = dataset(files)
    capsys.readouterr()
    assert ds.is_corrupt() is True
    lines = capsys.readouterr().out.strip().splitlines()
    assert [x.split(" appears to be corrupt: ")[0] for x in lines] == files[1::2]
    assert ds.current == files


# ------------------------------------------------------------------ healthy files


def test_sample_files():
    files = glob.glob("data/**/*.nc", recursive=True)
    bad = [x for x in zip(files, corruption.check_files(files, 2)) if x[1][0] != "ok"]
    assert bad == []


@pytest.mark.parametrize("name", ["with space.nc", "error.nc", "it's.nc", 'a"b$c;d.nc'])
def test_awkward_names(tmp_path, name):
    shutil.copy(ZLIB, tmp_path / name)
    assert status(tmp_path / name) == "ok"
    damage(ZLIB, tmp_path / name, block)
    assert status(tmp_path / name) == "corrupt"


@pytest.mark.parametrize(
    "kind", ["NETCDF4", "NETCDF4_CLASSIC", "NETCDF3_CLASSIC", "NETCDF3_64BIT_OFFSET", "NETCDF3_64BIT_DATA"]
)
@pytest.mark.parametrize("records", [0, 1, 3])
@pytest.mark.parametrize("variables", [1, 2])
def test_formats(tmp_path, kind, records, variables):
    # one record variable of an odd size is a special case, as it is not padded
    ff = tmp_path / "a.nc"
    with netCDF4.Dataset(ff, "w", format=kind) as ds:
        ds.createDimension("time", None)
        ds.createDimension("x", 3)
        ds.title = "abcde"
        for i in range(variables):
            var = ds.createVariable(f"v{i}", "i1", ("time", "x"))
            if records:
                var[:] = np.ones((records, 3))
    assert status(ff) == "ok"


def test_unusual_contents(tmp_path):
    ff = tmp_path / "a.nc"
    with netCDF4.Dataset(ff, "w") as ds:
        for name, n in [("x", 5), ("y", 2), ("big", 10**6), ("t", None)]:
            ds.createDimension(name, n)
        ds.createVariable("error_flag", "S1", ("x",))[:] = np.array(list("error"), "S1")
        ds.createVariable("words", str, ("x",))[0] = "error"
        ds.createVariable("scalar", "f8")[...] = 1
        ds.createVariable("empty", "f4", ("t", "x"))
        # has the name of a dimension it does not use, so is stored with another name
        ds.createVariable("y", "f4", ("x",), compression="zlib")[:] = 1
        # most chunks are never written
        sparse = ds.createVariable("sparse", "f4", ("big",), compression="zlib", chunksizes=(1000,))
        sparse[5000] = 1
        ds.createVariable("sums", "f4", ("x",), fletcher32=True)[:] = 1
        ds.createVariable("both", "f4", ("x",), fletcher32=True, compression="zlib")[:] = 1
        ds.createVariable("plain", "f4", ("x",), chunksizes=(2,))[:] = 1
        kind = ds.createCompoundType(np.dtype([("a", "f4"), ("b", "i4")]), "pair")
        ds.createVariable("pairs", kind, ("x",))
        ragged = ds.createVLType("i4", "ragged")
        ds.createVariable("rows", ragged, ("x",))[0] = np.arange(3, dtype="i4")
    assert corruption.check_files([str(ff)]) == [["ok", ""]]


def test_grib(tmp_path):
    ff = str(tmp_path / "a.grb")
    subprocess.run(["cdo", "-f", "grb", "topo,r36x18", ff], check=True, capture_output=True)
    assert status(ff) == "ok"
    assert status(damage(ff, tmp_path / "b.grb", lambda x: x[: len(x) // 2])) == "corrupt"


# ------------------------------------------------------------------ cannot be checked


def test_missing_file(tmp_path):
    ff = str(tmp_path / "a.nc")
    shutil.copy(ZLIB, ff)
    ds = dataset(ff)
    os.remove(ff)
    with pytest.raises(FileNotFoundError):
        ds.is_corrupt()


def test_unchecked_is_a_warning(tmp_path):
    ff = str(tmp_path / "a.nc")
    shutil.copy(ZLIB, ff)
    ds = dataset(ff)
    os.chmod(ff, 0)
    if os.access(ff, os.R_OK):
        pytest.skip("running as root")
    with pytest.warns(UserWarning, match="Unable to check"):
        assert ds.is_corrupt() is False


def test_missing_filter():
    with pytest.raises(corruption.Unchecked):
        corruption.judge(RuntimeError("NetCDF: Filter error: undefined filter encountered"), "x")


def test_file_being_written(tmp_path):
    ff = str(tmp_path / "a.nc")
    with netCDF4.Dataset(ff, "w") as ds:
        ds.createDimension("x", 10)
        ds.createVariable("a", "f4", ("x",))[:] = 1
        # some builds of HDF5 do not lock files, and it can then be read once synced
        ds.sync()
        assert status(ff) in ("unchecked", "ok")
    assert status(ff) == "ok"


def test_url():
    assert corruption.check_files(["http://localhost:9/a.nc"])[0][0] == "unchecked"


# ------------------------------------------------------------------ behaviour


def test_pending_commands_stay_pending():
    ds = dataset(ZLIB)
    ds.tmean()
    before = (list(ds.current), list(ds.history))
    files = len(nc.session_files())
    assert ds.is_corrupt() is False
    assert (list(ds.current), list(ds.history)) == before
    assert ds.current == [ZLIB]
    assert len(nc.session_files()) == files
    ds.run()
    assert ds.is_corrupt() is False


def test_in_pool_worker():
    with multiprocessing.get_context("fork").Pool(1) as pool:
        assert pool.apply_async(status, [ZLIB]).get(timeout=60) == "ok"


def inject(monkeypatch, code):
    """Run code in the separate process on reaching the file bad.nc"""
    extra = f"""
real = space["check"]
def check(ff):
    if ff.endswith("bad.nc"):
        import os, signal, sys
        {code}
    return real(ff)
space["check"] = check
space["CPU_LIMIT"] = 1
"""
    main = 'space["main"]()'
    assert main in corruption.CHILD
    monkeypatch.setattr(corruption, "CHILD", corruption.CHILD.replace(main, extra + main))


@pytest.mark.parametrize(
    "code, expected",
    [
        ("while True: pass", "corrupt"),
        ("os.kill(os.getpid(), signal.SIGSEGV)", "corrupt"),
        ("os.kill(os.getpid(), signal.SIGKILL)", "unchecked"),
        # an error that is not the file's fault: CDO is used, and finds it healthy
        ("raise ImportError", "ok"),
    ],
)
def test_process_ends_early(tmp_path, monkeypatch, code, expected):
    files = []
    for name in ["a.nc", "bad.nc", "c.nc"]:
        shutil.copy(ZLIB, tmp_path / name)
        files.append(str(tmp_path / name))
    damage(ZLIB, tmp_path / "d.nc", block)
    files.append(str(tmp_path / "d.nc"))
    inject(monkeypatch, code)
    found = [x[0] for x in corruption.check_files(files)]
    assert found == ["ok", expected, "ok", "corrupt"]


def test_interrupt_ends_process(tmp_path, monkeypatch):
    shutil.copy(ZLIB, tmp_path / "bad.nc")
    inject(monkeypatch, "import time; time.sleep(60)")
    procs = []

    def interrupt():
        while not active_cdo:
            time.sleep(0.01)
        procs.extend(active_cdo)
        time.sleep(0.5)
        signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)

    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    thread = threading.Thread(target=interrupt)
    try:
        thread.start()
        start = time.time()
        with pytest.raises(KeyboardInterrupt):
            corruption.check_files([str(tmp_path / "bad.nc")])
        assert time.time() - start < 20
    finally:
        thread.join()
        signal.signal(signal.SIGINT, before)
    assert procs[0].poll() is not None
    assert not active_cdo


def test_without_python(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "executable", "")
    assert status(ZLIB) == "ok"
    assert status(damage(ZLIB, tmp_path / "bad.nc", block)) == "corrupt"


@pytest.mark.parametrize("how", ["no library", "no iter"])
def test_fallbacks(tmp_path, monkeypatch, how):
    # read with netCDF4, or look chunks up one at a time, if HDF5 is older
    real = corruption.hdf5

    def replacement():
        if how == "no library":
            raise corruption.NoFastPath("test")
        lib = real()
        if how == "no iter":
            lib.iter = None
        return lib

    monkeypatch.setattr(corruption, "hdf5", replacement)
    assert corruption.check(ZLIB) is None
    for change in (block, bit):
        with pytest.raises(corruption.Corrupt):
            corruption.check(damage(ZLIB, tmp_path / "bad.nc", change))


def test_fast_path_is_used():
    # the fallback hides a problem with calling HDF5, so make sure it works here
    lib = corruption.hdf5()
    assert lib.version >= (1, 10, 5)


def test_large_chunk(tmp_path, monkeypatch):
    monkeypatch.setattr(corruption, "SLAB", 1000)
    good = write(tmp_path / "good.nc")
    assert corruption.check(good) is None
    with pytest.raises(corruption.Corrupt):
        corruption.check(damage(good, tmp_path / "bad.nc", block))
