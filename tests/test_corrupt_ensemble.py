"""
Corrupt files in multi-file datasets: a file CDO cannot read (HDF error) is dropped
from the dataset with a warning naming it, and the rest are processed as usual.
"""

import gc
import glob
import os
import shutil
import subprocess
import threading
import time
import warnings

import numpy as np
import pytest
import xarray as xr

import nctoolkit as nc
from nctoolkit.session import session_info

nc.options(lazy=True)

ENSEMBLE = sorted(glob.glob("data/ensemble/*.nc"))[:4]


def corrupt(path):
    """Overwrite a block in the middle of the compressed data of path"""
    size = os.path.getsize(path)
    with open(path, "r+b") as fh:
        fh.seek(size // 2)
        fh.write(b"\xff" * 4096)
    # make sure the file really is one CDO cannot read
    out = subprocess.run(
        f"cdo -s info {path}", shell=True, capture_output=True, text=True
    )
    assert out.returncode != 0
    assert "HDF error" in out.stderr + out.stdout


def build(directory, bad):
    """Copy the four ensemble files to directory, corrupting those at positions bad"""
    files = []
    for i, ff in enumerate(ENSEMBLE):
        new = str(directory / os.path.basename(ff))
        shutil.copy(ff, new)
        if i in bad:
            corrupt(new)
        files.append(new)
    return files


@pytest.fixture(scope="module")
def one_bad(tmp_path_factory):
    """(all files, good files, corrupt files): the second of four files is corrupt"""
    files = build(tmp_path_factory.mktemp("one_bad"), [1])
    return files, [files[0], files[2], files[3]], [files[1]]


@pytest.fixture(scope="module")
def two_bad(tmp_path_factory):
    files = build(tmp_path_factory.mktemp("two_bad"), [1, 3])
    return files, [files[0], files[2]], [files[1], files[3]]


@pytest.fixture(scope="module")
def tas_bad(tmp_path_factory):
    """Four copies of a 10-year file (for the anomaly methods), the third corrupt"""
    directory = tmp_path_factory.mktemp("tas_bad")
    files = []
    for i in range(4):
        new = str(directory / f"tas{i}.nc")
        shutil.copy("data/ukesm_tas.nc", new)
        if i == 2:
            corrupt(new)
        files.append(new)
    return files, [files[0], files[1], files[3]], [files[2]]


@pytest.fixture(scope="module")
def all_bad(tmp_path_factory):
    files = build(tmp_path_factory.mktemp("all_bad"), [0, 1, 2, 3])
    return files


def corrupt_warnings(record):
    return [str(x.message) for x in record if "appear to be corrupt" in str(x.message)]


def run_recording(ds):
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        ds.run()
    return corrupt_warnings(record)


def values(ds):
    """The values of every variable of every file of ds"""
    out = []
    for ff in ds:
        with xr.open_dataset(ff, decode_times=False) as x:
            for var in sorted(x.data_vars):
                out.append(x[var].values)
    return out


def assert_same(ds, good):
    assert len(ds) == len(good)
    for a, b in zip(values(ds), values(good)):
        np.testing.assert_array_equal(a, b)


@pytest.fixture(autouse=True)
def restore_options():
    yield
    nc.options(cores=1, lazy=True)


class TestPerFile:
    def test_drops_corrupt_file(self, one_bad):
        files, good_files, bad = one_bad
        ds = nc.open_data(files, checks=False)
        ds.tmean()
        found = run_recording(ds)

        assert len(ds) == 3
        assert len(found) == 1
        assert bad[0] in found[0]
        assert "3 of 4 files remain" in found[0]
        for ff in good_files:
            assert os.path.basename(ff) not in found[0]

        good = nc.open_data(good_files, checks=False)
        good.tmean()
        good.run()
        assert_same(ds, good)

    def test_lazy_chain(self, one_bad):
        files, good_files, bad = one_bad
        ds = nc.open_data(files, checks=False)
        ds.subset(variables="sst", months=range(1, 13))
        ds.tmean()
        ds.spatial_mean()
        found = run_recording(ds)
        assert len(found) == 1 and bad[0] in found[0]

        good = nc.open_data(good_files, checks=False)
        good.subset(variables="sst", months=range(1, 13))
        good.tmean()
        good.spatial_mean()
        good.run()
        assert_same(ds, good)

    def test_corruption_not_read_keeps_file(self, one_bad):
        # the corrupt block is in a later time step than January and February, so
        # CDO never reads it, the command succeeds and the file is kept
        files, good_files, bad = one_bad
        ds = nc.open_data(files, checks=False)
        ds.subset(months=[1, 2])
        ds.tmean()
        assert run_recording(ds) == []
        assert len(ds) == 4

    def test_history_has_no_command_for_dropped_file(self, one_bad):
        files, good_files, bad = one_bad
        ds = nc.open_data(files, checks=False)
        ds.tmean()
        run_recording(ds)
        assert len(ds.history) == 3
        assert not any(bad[0] in x for x in ds.history)
        for ff in good_files:
            assert any(ff in x for x in ds.history)

    def test_not_lazy(self, one_bad):
        files, good_files, bad = one_bad
        nc.options(lazy=False)
        ds = nc.open_data(files, checks=False)
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            ds.tmean()
        found = corrupt_warnings(record)
        assert len(found) == 1 and bad[0] in found[0]
        assert len(ds) == 3

    def test_two_corrupt_files_one_warning(self, two_bad):
        files, good_files, bad = two_bad
        ds = nc.open_data(files, checks=False)
        ds.tmean()
        found = run_recording(ds)

        assert len(ds) == 2
        assert len(found) == 1
        assert bad[0] in found[0] and bad[1] in found[0]
        assert "2 of 4 files remain" in found[0]

        good = nc.open_data(good_files, checks=False)
        good.tmean()
        good.run()
        assert_same(ds, good)

    def test_parallel(self, one_bad):
        files, good_files, bad = one_bad
        nc.options(cores=2)
        ds = nc.open_data(files, checks=False)
        ds.tmean()
        found = run_recording(ds)
        assert len(found) == 1 and bad[0] in found[0]
        nc.options(cores=1)

        good = nc.open_data(good_files, checks=False)
        good.tmean()
        good.run()
        assert_same(ds, good)

    def test_dropped_file_stays_dropped_after_reset(self, one_bad):
        files, good_files, bad = one_bad
        ds = nc.open_data(files, checks=False)
        ds.tmean()
        run_recording(ds)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ds.reset()
        assert ds.current == good_files

    def test_later_run_does_not_warn_again(self, one_bad):
        files, good_files, bad = one_bad
        ds = nc.open_data(files, checks=False)
        ds.tmean()
        run_recording(ds)
        ds.spatial_mean()
        assert run_recording(ds) == []
        assert len(ds) == 3


    @pytest.mark.parametrize("cores", [1, 2])
    def test_warning_comes_after_progress_bar(self, one_bad, monkeypatch, cores):
        import tqdm

        events = []

        class Recording(tqdm.tqdm):
            def close(self):
                if not self.disable and "bar closed" not in events:
                    events.append("bar closed")
                super().close()

        warn = warnings.warn

        def recording_warn(message, *args, **kwargs):
            events.append(str(message))
            warn(message, *args, **kwargs)

        monkeypatch.setattr(tqdm, "tqdm", Recording)
        monkeypatch.setattr(warnings, "warn", recording_warn)
        files, good_files, bad = one_bad
        previous = session_info["progress"]
        nc.options(progress="on", cores=cores)
        try:
            ds = nc.open_data(files, checks=False)
            ds.tmean()
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                ds.run()
        finally:
            nc.options(progress=previous)
        found = [i for i, x in enumerate(events) if "appear to be corrupt" in x]
        assert len(found) == 1
        assert "bar closed" in events
        assert events.index("bar closed") < found[0]


class TestMerging:
    def test_ensemble_mean_on_raw_files(self, one_bad):
        files, good_files, bad = one_bad
        ds = nc.open_data(files, checks=False)
        ds.ensemble_mean()
        found = run_recording(ds)
        assert len(found) == 1 and bad[0] in found[0]
        assert len(ds) == 1

        good = nc.open_data(good_files, checks=False)
        good.ensemble_mean()
        good.run()
        assert_same(ds, good)

    def test_ensemble_mean_after_per_file_method(self, one_bad):
        # the corrupt file is dropped when tmean is run, before the ensemble mean
        files, good_files, bad = one_bad
        ds = nc.open_data(files, checks=False)
        ds.tmean()
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            ds.ensemble_mean()
            ds.run()
        found = corrupt_warnings(record)
        assert len(found) == 1 and bad[0] in found[0]

        good = nc.open_data(good_files, checks=False)
        good.tmean()
        good.ensemble_mean()
        good.run()
        assert_same(ds, good)

    def test_ensemble_max_two_corrupt(self, two_bad):
        files, good_files, bad = two_bad
        ds = nc.open_data(files, checks=False)
        ds.ensemble_max()
        found = run_recording(ds)
        assert len(found) == 1
        assert bad[0] in found[0] and bad[1] in found[0]

        good = nc.open_data(good_files, checks=False)
        good.ensemble_max()
        good.run()
        assert_same(ds, good)

    def test_mergetime(self, one_bad):
        files, good_files, bad = one_bad
        ds = nc.open_data(files, checks=False)
        ds.merge("time")
        found = run_recording(ds)
        assert len(found) == 1 and bad[0] in found[0]
        assert len(ds) == 1

        good = nc.open_data(good_files, checks=False)
        good.merge("time")
        good.run()
        assert len(ds.times) == len(good.times) == 36
        assert_same(ds, good)

    def test_merge_leaves_one_file(self, tmp_path):
        # two files, one corrupt: what is left is a single file
        files = build(tmp_path, [1])[:2]
        ds = nc.open_data(files, checks=False)
        ds.ensemble_mean()
        found = run_recording(ds)
        assert len(found) == 1 and files[1] in found[0]
        assert "1 of 2 files remain" in found[0]

        good = nc.open_data(files[0], checks=False)
        good.ensemble_mean()
        good.run()
        assert_same(ds, good)


class TestErrors:
    def test_every_file_corrupt(self, all_bad):
        ds = nc.open_data(all_bad, checks=False)
        ds.tmean()
        with pytest.raises(ValueError, match="HDF error") as excinfo:
            ds.run()
        message = str(excinfo.value)
        del excinfo
        assert "Every file in the dataset appears to be corrupt" in message
        assert ds.current == all_bad

    def test_every_file_corrupt_merge(self, all_bad):
        ds = nc.open_data(all_bad, checks=False)
        ds.ensemble_mean()
        with pytest.raises(ValueError, match="Every file in the dataset"):
            ds.run()
        assert ds.current == all_bad

    def test_single_corrupt_file(self, one_bad):
        files, good_files, bad = one_bad
        ds = nc.open_data(bad[0], checks=False)
        ds.tmean()
        with pytest.raises(ValueError, match="HDF error when running CDO"):
            ds.run()
        assert ds.current == bad

    def test_corrupt_second_dataset_drops_nothing(self, one_bad):
        # every member fails, but because of the file added, so none is dropped
        files, good_files, bad = one_bad
        ds = nc.open_data(good_files, checks=False)
        ds.add(bad[0])
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            with pytest.raises(ValueError, match="HDF error"):
                ds.run()
        assert corrupt_warnings(record) == []
        assert ds.current == good_files

    def test_other_errors_unchanged(self, one_bad):
        files, good_files, bad = one_bad
        ds = nc.open_data(files, checks=False)
        ds.subset(variables="not_a_variable")
        with pytest.raises(ValueError):
            ds.run()
        assert ds.current == files


# methods that run commands themselves rather than through run_this, and how users
# get data out: each must drop the corrupt file too
GOOD_FILE = sorted(glob.glob("data/ensemble/*.nc"))[10]
OTHER_METHODS = {
    "tpercentile": lambda ds: ds.tpercentile(p=50),
    "tmedian": lambda ds: ds.tmedian(),
    "cor_space": lambda ds: ds.cor_space("sst", "sst"),
    "cor_time": lambda ds: ds.cor_time("sst", "sst"),
    "phenology_peak": lambda ds: ds.phenology(var="sst", metric="peak"),
    "phenology_middle": lambda ds: ds.phenology(var="sst", metric="middle"),
    "cell_area": lambda ds: ds.cell_area(),
    "spatial_sum_by_area": lambda ds: ds.spatial_sum(by_area=True),
    "eq": lambda ds: ds.eq(GOOD_FILE),
    "ne": lambda ds: ds.ne(GOOD_FILE),
    "ge": lambda ds: ds.ge(GOOD_FILE),
    "gt": lambda ds: ds.gt(GOOD_FILE),
    "le": lambda ds: ds.le(GOOD_FILE),
    "lt": lambda ds: ds.lt(GOOD_FILE),
    "nco_command": lambda ds: ds.nco_command("ncks -v sst"),
    "nco_command_ensemble": lambda ds: ds.nco_command("ncea -y avg", ensemble=True),
    "as_double": lambda ds: ds.as_double("sst"),
    "strip_variables": lambda ds: ds.strip_variables("sst"),
    "crop_nco": lambda ds: ds.crop(lon=[-20, 20], lat=[40, 60], nco=True),
    "ensemble_mean_nco": lambda ds: ds.ensemble_mean(nco=True),
    "ensemble_max_nco_ignore_time": lambda ds: ds.ensemble_max(
        nco=True, ignore_time=True
    ),
}


def apply(files, method, lazy=True):
    """Open files, apply method and run it, giving (dataset, corrupt warnings)"""
    nc.options(lazy=lazy)
    ds = nc.open_data(files, checks=False)
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        method(ds)
        ds.run()
    return ds, corrupt_warnings(record)


class TestOtherMethods:
    @pytest.mark.parametrize("name", list(OTHER_METHODS))
    def test_drops_corrupt_file(self, one_bad, name):
        files, good_files, bad = one_bad
        ds, found = apply(files, OTHER_METHODS[name])
        assert len(found) == 1 and bad[0] in found[0]
        good, _ = apply(good_files, OTHER_METHODS[name])
        assert_same(ds, good)

    @pytest.mark.parametrize(
        "name", ["tpercentile", "cell_area", "eq", "nco_command", "crop_nco"]
    )
    def test_two_corrupt_files(self, two_bad, name):
        files, good_files, bad = two_bad
        ds, found = apply(files, OTHER_METHODS[name])
        assert len(found) == 1 and bad[0] in found[0] and bad[1] in found[0]
        good, _ = apply(good_files, OTHER_METHODS[name])
        assert_same(ds, good)

    @pytest.mark.parametrize(
        "method",
        [
            lambda ds: ds.annual_anomaly(baseline=[1960, 1961]),
            lambda ds: ds.monthly_anomaly(baseline=[1960, 1961]),
        ],
        ids=["annual_anomaly", "monthly_anomaly"],
    )
    def test_anomalies(self, tas_bad, method):
        files, good_files, bad = tas_bad
        ds, found = apply(files, method)
        assert len(found) == 1 and bad[0] in found[0]
        good, _ = apply(good_files, method)
        assert_same(ds, good)

    def test_add_not_lazy(self, one_bad):
        files, good_files, bad = one_bad
        method = lambda ds: ds.add(GOOD_FILE)
        ds, found = apply(files, method, lazy=False)
        assert len(found) == 1 and bad[0] in found[0]
        good, _ = apply(good_files, method, lazy=False)
        assert_same(ds, good)

    def test_nco_command_parallel(self, one_bad):
        files, good_files, bad = one_bad
        nc.options(cores=2)
        ds, found = apply(files, OTHER_METHODS["nco_command"])
        assert len(found) == 1 and bad[0] in found[0]
        nc.options(cores=1)
        good, _ = apply(good_files, OTHER_METHODS["nco_command"])
        assert_same(ds, good)

    def test_nco_warning_names_nco(self, one_bad):
        files, good_files, bad = one_bad
        ds, found = apply(files, OTHER_METHODS["nco_command"])
        assert "HDF error when running NCO" in found[0]

    def test_to_dataframe(self, one_bad):
        files, good_files, bad = one_bad
        ds = nc.open_data(files, checks=False)
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            df = ds.to_dataframe()
        found = corrupt_warnings(record)
        assert len(found) == 1 and bad[0] in found[0]
        assert "HDF error when reading with xarray" in found[0]
        assert ds.current == good_files
        assert df.equals(nc.open_data(good_files, checks=False).to_dataframe())

    def test_to_dataframe_waits_for_reads(self, one_bad, monkeypatch):
        # HDF5 is not thread-safe: looking for the corrupt file while xarray's other
        # threads were still reading crashed Python
        from xarray.backends.netCDF4_ import NetCDF4ArrayWrapper

        from nctoolkit import toxarray

        files, good_files, bad = one_bad
        lock = threading.Lock()
        reading = []
        at_check = []
        read = NetCDF4ArrayWrapper._getitem
        drop = toxarray.drop_unreadable

        def slow_read(self, key):
            with lock:
                reading.append(1)
            try:
                result = read(self, key)
                # only the reads that work are slow, so the error comes first
                if threading.current_thread() is not threading.main_thread():
                    time.sleep(0.5)
                return result
            finally:
                with lock:
                    reading.pop()

        def check(self, tool):
            at_check.append(len(reading))
            return drop(self, tool)

        monkeypatch.setattr(NetCDF4ArrayWrapper, "_getitem", slow_read)
        monkeypatch.setattr(toxarray, "drop_unreadable", check)
        ds = nc.open_data(files, checks=False)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ds.to_dataframe()
        assert at_check == [0]
        assert ds.current == good_files

    @pytest.mark.parametrize(
        "name", ["tpercentile", "nco_command", "ensemble_mean_nco", "crop_nco"]
    )
    def test_every_file_corrupt(self, all_bad, name):
        ds = nc.open_data(all_bad, checks=False)
        with pytest.raises(ValueError, match="Every file in the dataset"):
            OTHER_METHODS[name](ds)
            ds.run()

    @pytest.mark.parametrize("name", ["tpercentile", "nco_command", "cell_area"])
    def test_single_corrupt_file(self, one_bad, name):
        files, good_files, bad = one_bad
        ds = nc.open_data(bad[0], checks=False)
        with pytest.raises(ValueError, match="HDF error"):
            OTHER_METHODS[name](ds)
            ds.run()

    def test_to_dataframe_single_corrupt_file(self, one_bad):
        files, good_files, bad = one_bad
        ds = nc.open_data(bad[0], checks=False)
        with pytest.raises(Exception, match="HDF error"):
            ds.to_dataframe()

    def test_corrupt_comparison_file_drops_nothing(self, one_bad):
        # every member fails, but because of the file compared with
        files, good_files, bad = one_bad
        ds = nc.open_data(good_files, checks=False)
        with warnings.catch_warnings(record=True) as record:
            warnings.simplefilter("always")
            with pytest.raises(ValueError, match="HDF error"):
                ds.eq(bad[0])
        assert corrupt_warnings(record) == []
        assert ds.current == good_files


class TestCleanup:
    def test_no_temp_files_left(self, one_bad):
        files, good_files, bad = one_bad
        gc.collect()
        ds = nc.open_data(files, checks=False)
        ds.tmean()
        run_recording(ds)
        gc.collect()
        assert sorted(nc.session_files()) == sorted(ds.current)

        ds = nc.open_data(files, checks=False)
        ds.ensemble_mean()
        run_recording(ds)
        gc.collect()
        assert sorted(nc.session_files()) == sorted(ds.current)

    def test_clean_ensemble_does_not_warn(self):
        ds = nc.open_data(ENSEMBLE, checks=False)
        ds.tmean()
        assert run_recording(ds) == []
        assert len(ds) == 4
