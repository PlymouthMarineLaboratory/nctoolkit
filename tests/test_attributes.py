import hashlib

import netCDF4
import numpy as np
import pytest

import nctoolkit as nc

nc.options(lazy=True)


def make(ff):
    with netCDF4.Dataset(ff, "w") as ds:
        for name, size, units in [
            ("time", None, "days since 2000-01-01"),
            ("lat", 2, "degrees_north"),
            ("lon", 3, "degrees_east"),
        ]:
            ds.createDimension(name, size)
            v = ds.createVariable(name, "f8", (name,))
            v.units = units
            v[:] = np.arange(size or 2)
        for name in ["sst", "sss"]:
            v = ds.createVariable(name, "f4", ("time", "lat", "lon"), fill_value=-999.0)
            v[:] = np.arange(12.0).reshape(2, 2, 3)
            v[0, 0, 0] = np.ma.masked
            v.setncatts(
                dict(units="K", long_name="long", standard_name="std", note="a note")
            )
        ds.setncatts(
            dict(title="T", institution="I", source="S", comment="C", Conventions="CF-1.6")
        )
    return str(ff)


@pytest.fixture
def ff(tmp_path):
    return make(tmp_path / "a.nc")


def read(ds, variable=None, i=0):
    """Attributes of the output"""
    ds.run()
    with netCDF4.Dataset(ds.current[i]) as x:
        x = x if variable is None else x[variable]
        return {key: x.getncattr(key) for key in x.ncattrs()}


def pending(ds):
    return len(ds.history) > len(ds._hold_history)


# value, type stored, whether CDO is used
VALUES = [
    ("simple", str, True),
    ("North Sea SST", str, True),
    ("m s-1", str, True),
    ("https://a.b/c_d", str, True),
    ("Smith, J. (2020), a=b", str, False),
    ("data to merge now, or merge", str, False),
    ("data to merge now", str, False),
    ("the timmean of data", str, False),
    ("a  b", str, False),
    ("say \"hi\", it's", str, False),
    ("it's", str, False),
    ("{curly} [square] $HOME `ls` \\ %s", str, False),
    ("caf\u00e9 \u03c0", str, False),
    ("two\nlines", str, False),
    ("5", str, False),
    ("nan", str, False),
    ("5s", str, False),
    ("", str, False),
    (5, np.int32, True),
    (-5, np.int32, True),
    (5.0, np.float64, True),
    (0.1, np.float64, True),
    (1e20, np.float64, True),
    (-1.5e-7, np.float64, True),
    ([1, 2, 3], np.int32, True),
    ([1.5, 2, 3], np.float64, True),
    ((1, 2.5), np.float64, True),
    (2**40, np.int64, False),
    (np.nan, np.float64, False),
    (np.float32(1.5), np.float32, False),
    (np.array([1, 2], dtype="int16"), np.int16, False),
]


class TestSet:
    @pytest.mark.parametrize("variable", [None, "sst"])
    @pytest.mark.parametrize("value, kind, lazy", VALUES, ids=lambda x: repr(x)[:20])
    def test_values(self, ff, variable, value, kind, lazy):
        ds = nc.open_data(ff, checks=False)
        ds.set_attributes({"first": 1, "foo": value, "last": "z"}, variable=variable)
        assert pending(ds) is lazy
        new = read(ds, variable)
        assert new["first"] == 1 and new["last"] == "z"
        if kind is str:
            assert new["foo"] == value
        else:
            assert np.asarray(new["foo"]).dtype == kind
            np.testing.assert_array_equal(new["foo"], value)

    # the extra text changes whether CDO is used
    @pytest.mark.parametrize("end", ["", ", x"])
    @pytest.mark.parametrize(
        "name", ["title", "institution", "source", "comment", "Conventions", "history"]
    )
    def test_replaces_global(self, ff, name, end):
        ds = nc.open_data(ff, checks=False)
        ds.set_attributes({name: "new" + end})
        new = read(ds)
        assert new[name] == "new" + end
        for key, old in dict(title="T", institution="I", source="S", comment="C").items():
            if key != name:
                assert new[key] == old

    @pytest.mark.parametrize("end", ["", ", x"])
    @pytest.mark.parametrize("name", ["units", "long_name", "standard_name", "note"])
    def test_replaces_one_variable(self, ff, name, end):
        ds = nc.open_data(ff, checks=False)
        ds.set_attributes({name: "new" + end}, variable="sst")
        old = dict(units="K", long_name="long", standard_name="std", note="a note")
        other = read(ds, "sss")
        assert {key: other[key] for key in old} == old
        new = read(ds, "sst")
        assert {key: new[key] for key in old} == {**old, name: "new" + end}

    @pytest.mark.parametrize("end", ["", ", x"])
    def test_data_and_original_unchanged(self, ff, end):
        before = hashlib.md5(open(ff, "rb").read()).hexdigest()
        ds = nc.open_data(ff, checks=False)
        ds.set_attributes({"foo": "a" + end}, variable=["sst", "sss"])
        assert read(ds, "sst")["foo"] == read(ds, "sss")["foo"] == "a" + end
        with netCDF4.Dataset(ds.current[0]) as new, netCDF4.Dataset(ff) as old:
            for name in ["sst", "sss"]:
                assert new[name].dtype == old[name].dtype
                np.testing.assert_array_equal(new[name][:].mask, old[name][:].mask)
                np.testing.assert_array_equal(new[name][:], old[name][:])
        assert ds.current[0] != ff
        assert hashlib.md5(open(ff, "rb").read()).hexdigest() == before

    @pytest.mark.parametrize("end", ["", ", x"])
    def test_several_files(self, ff, tmp_path, end):
        ds = nc.open_data([ff, make(tmp_path / "b.nc")], checks=False)
        ds.set_attributes({"title": "new" + end})
        assert [read(ds, i=i)["title"] for i in range(2)] == ["new" + end] * 2
        assert len(ds) == 2

    @pytest.mark.parametrize("end", ["", ", x"])
    def test_chaining(self, ff, end):
        ds = nc.open_data(ff, checks=False)
        ds.subset(variable="sst")
        ds.rename({"sst": "tos"})
        ds.set_attributes({"note": "new" + end}, variable="tos")
        ds.set_attributes({"title": "one" + end})
        ds.set_attributes({"title": "two" + end})
        ds.tmean()
        assert read(ds, "tos")["note"] == "new" + end
        assert read(ds)["title"] == "two" + end
        assert ds.variables == ["tos"]
        assert len(ds.times) == 1

    def test_space_in_file_name(self, tmp_path):
        ds = nc.open_data(make(tmp_path / "a b.nc"), checks=False)
        ds.set_attributes({"title": "a, b"})
        ds.set_attributes({"comment": "simple"})
        new = read(ds)
        assert new["title"] == "a, b" and new["comment"] == "simple"


class TestDelete:
    @pytest.mark.parametrize(
        "names",
        ["title", "institution", "source", "comment", "nothing", ["title", "comment"]],
    )
    def test_global(self, ff, names):
        ds = nc.open_data(ff, checks=False)
        ds.delete_attributes(names)
        new = read(ds)
        names = [names] if isinstance(names, str) else names
        for name in ["title", "institution", "source", "comment"]:
            assert (name in new) is (name not in names)

    def test_history(self, ff):
        ds = nc.open_data(ff, checks=False)
        ds.tmean()
        ds.run()
        assert "history" in read(ds)
        ds.delete_attributes(["history", "comment"])
        new = read(ds)
        assert "history" not in new and "comment" not in new and new["title"] == "T"

    @pytest.mark.parametrize(
        "name", ["units", "long_name", "standard_name", "note", "nothing"]
    )
    def test_variable(self, ff, name):
        ds = nc.open_data(ff, checks=False)
        ds.delete_attributes(name, variable="sst")
        names = {"units", "long_name", "standard_name", "note"}
        assert names & set(read(ds, "sst")) == names - {name}
        assert names <= set(read(ds, "sss"))


class TestErrors:
    @pytest.mark.parametrize(
        "args, error",
        [
            ((None,), TypeError),
            (("title",), TypeError),
            (({},), ValueError),
            (({"a": None},), TypeError),
            (({"a": True},), TypeError),
            (({"a": [1, True]},), TypeError),
            (({"a": ["x", "y"]},), TypeError),
            (({"a": []},), TypeError),
            (({"a": [[1, 2], [3, 4]]},), TypeError),
            (({1: "x"},), TypeError),
            (({"": "x"},), ValueError),
            (({"a/b": "x"},), ValueError),
            (({"a": "x"}, "nothing"), ValueError),
            (({"a": "x, y"}, "nothing"), ValueError),
            (({"a": "x"}, "lon"), ValueError),
            (({"a": "x"}, 1), TypeError),
            (({"a": "x"}, []), ValueError),
            (({"_FillValue": 5}, "sst"), ValueError),
            (({"missing_value": 5}, "sst"), ValueError),
            (({"scale_factor": 5}, "sst"), ValueError),
        ],
    )
    def test_set(self, ff, args, error):
        ds = nc.open_data(ff, checks=False)
        with pytest.raises(error):
            ds.set_attributes(*args)
        assert ds.current == [ff] and len(ds.history) == 0

    @pytest.mark.parametrize(
        "args, error",
        [
            ((None,), TypeError),
            (([],), ValueError),
            (([1],), TypeError),
            (("_FillValue", "sst"), ValueError),
            (("note", "nothing"), ValueError),
        ],
    )
    def test_delete(self, ff, args, error):
        ds = nc.open_data(ff, checks=False)
        with pytest.raises(error):
            ds.delete_attributes(*args)

    def test_not_netcdf(self, tmp_path):
        ff = tmp_path / "a.nc"
        ds = nc.open_data(make(ff), checks=False)
        ff.write_text("not a netCDF file")
        with pytest.raises(ValueError, match="only be changed in netCDF"):
            ds.set_attributes({"title": "a, b"})
