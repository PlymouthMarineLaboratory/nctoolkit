"""
The cells of a grid, as CDO numbers them, for match_points.

Nearest neighbour matching finds the cell nearest each place once, and then cuts
those cells out of the data with CDO's reducegrid, in the same CDO command that
reads the data. Remapping with remapnn instead works its weights out again for
each level that has a land mask of its own, and keeps every set: for eORCA025
that is over 7 GB a day matched.

The nearest cell is found by CDO's remapnn itself, of a field of the cells'
numbers that has no missing values, so a place gets the cell remapnn would give
it, whatever that cell's mask. And remapnn gives a missing value where that
cell is missing, which a cut does too.
"""

import os
import subprocess
from contextlib import contextmanager

import numpy as np
import xarray as xr

from nctoolkit.session import append_safe, remove_safe
from nctoolkit.temp_file import temp_file

# the most values on a line of a file CDO reads (it stops reading a line of millions of them)
PER_LINE = 1000

@contextmanager
def cdo_settings():
    """
    MAX_REMAPS=1 for match_points' CDO commands (set in os.environ, which the CDO
    processes inherit). CDO keeps a set of remapping weights for every mask it meets,
    so for every level of an ocean model's data. Keeping one, for a day of eORCA025
    that is 1.4 GB, not 8 GB, and the values are the same. (The chunk cache CDO reads
    with is set for every command, by nctoolkit.runners.run_shell.)
    """
    old = os.environ.get("MAX_REMAPS")
    os.environ["MAX_REMAPS"] = "1"
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("MAX_REMAPS", None)
        else:
            os.environ["MAX_REMAPS"] = old


class Unsupported(Exception):
    """The cells of the grid cannot be found, so the data is remapped instead"""


def _run(command, stdin=None):
    """Run a CDO command, quietly. Unsupported if it fails"""
    if stdin is None:
        done = subprocess.run(command, shell=True, capture_output=True, text=True)
    else:
        with open(stdin) as f:
            done = subprocess.run(command, shell=True, stdin=f, capture_output=True, text=True)
    if done.returncode != 0:
        raise Unsupported(f"CDO failed: {done.stderr.strip()[-300:]}")
    return done.stdout


def _lines(values, f, fmt=repr):
    """Write values to the open file f, PER_LINE of them a line"""
    for i in range(0, len(values), PER_LINE):
        f.write(" ".join(fmt(x) for x in values[i : i + PER_LINE]) + "\n")


def _degrees(ds, units):
    """The one variable or coordinate of ds in units (degrees_east or degrees_north)"""
    found = [
        ds[x].values
        for x in list(ds.coords) + list(ds.data_vars)
        if ds[x].attrs.get("units") == units
    ]
    if len(found) != 1:
        raise Unsupported(f"no single coordinate in {units}")
    return np.asarray(found[0], dtype="float64").ravel()


def keep(ext):
    """A temporary file, kept safe from nctoolkit's clean up until discard is called"""
    path = temp_file(ext)
    append_safe(path)
    return path


def discard(path):
    """Remove a file made by keep"""
    if path is None:
        return
    remove_safe(path)
    if os.path.exists(path):
        os.remove(path)


def write_points(lon, lat):
    """A CDO grid description of the places lon and lat, as an unstructured grid,
    so that its points are exactly those given and are in their order. Remove it
    with discard"""
    lon = [float(x) for x in lon]
    lat = [float(x) for x in lat]
    path = keep(".txt")
    with open(path, "w") as f:
        f.write(f"gridtype = unstructured\ngridsize = {len(lon)}\n")
        for name, values in (("xvals", lon), ("yvals", lat)):
            f.write(f"{name} =\n")
            _lines(values, f)
    return path


def coordinates(path):
    """lon and lat of the cells of the grid of path, in CDO's order of the cells"""
    cells = temp_file(".nc")
    try:
        _run(f"cdo -s -L -setgridtype,unstructured -select,levidx=1,timestep=1 {path} {cells}")
        with xr.open_dataset(cells, decode_times=False) as ds:
            lon = _degrees(ds, "degrees_east")
            lat = _degrees(ds, "degrees_north")
    finally:
        if os.path.exists(cells):
            os.remove(cells)
    if len(lon) != len(lat) or len(lon) == 0:
        raise Unsupported("the cells' coordinates do not match")
    return lon, lat


class Grid:
    """
    The cells of the grid of template (a file of one level and one time step of
    the data) as CDO numbers them. close() removes the files made.
    """

    def __init__(self, template):
        self._files = []
        try:
            grids = _run(f"cdo -s ngrids {template}").split()
            if len(grids) != 1 or grids[0] != "1":
                raise Unsupported("the data has more than one horizontal grid")
            variable = _run(f"cdo -s showname {template}").split()[0]
            self.template = self._file(".nc")
            _run(f"cdo -s -L -select,name={variable},levidx=1,timestep=1 {template} {self.template}")
            self.lon, self.lat = coordinates(self.template)
        except Exception:
            self.close()
            raise

    def _file(self, ext):
        path = keep(ext)
        self._files.append(path)
        return path

    def _field(self, values):
        """A file of the grid holding values, one a cell in CDO's order, in float64"""
        text = self._file(".txt")
        with open(text, "w") as f:
            _lines(values, f, fmt=str)
        path = self._file(".nc")
        _run(f"cdo -s -f nc -b F64 input,{self.template} {path}", stdin=text)
        return path

    def nearest(self, lon, lat):
        """
        The index, from 0, of the cell nearest each lon and lat, as CDO's remapnn
        chooses it, or -1 where remapnn gives none.
        """
        lon = np.asarray(lon, dtype="float64")
        lat = np.asarray(lat, dtype="float64")
        numbers = self._field(np.arange(len(self.lon)))
        places = write_points(lon, lat)
        found = temp_file(".nc")
        try:
            _run(f"cdo -s -b F64 -remapnn,{places} {numbers} {found}")
            with xr.open_dataset(found, decode_times=False) as ds:
                values = ds[list(ds.data_vars)[0]].values.ravel()
        finally:
            discard(places)
            if os.path.exists(found):
                os.remove(found)
        if len(values) != len(lon):
            raise Unsupported("remapnn did not give a cell for each place")
        cells = np.full(len(values), -1, dtype="int64")
        ok = np.isfinite(values)
        cells[ok] = np.rint(values[ok]).astype("int64")
        if ((cells[ok] < 0) | (cells[ok] >= len(self.lon))).any():
            raise Unsupported("remapnn gave cells that are not in the grid")
        return cells

    def mask(self, cells):
        """
        A file of the grid that is 1 at cells (indices from 0) and 0 elsewhere,
        for reducegrid, which keeps the cells in the order of their indices.
        The cells it keeps are checked to be those asked for.
        """
        values = np.zeros(len(self.lon), dtype=np.int8)
        values[cells] = 1
        path = self._field(values)
        kept = temp_file(".nc")
        try:
            _run(f"cdo -s -L -reducegrid,{path},nobounds {self.template} {kept}")
            with xr.open_dataset(kept, decode_times=False) as ds:
                lon = _degrees(ds, "degrees_east")
                lat = _degrees(ds, "degrees_north")
        finally:
            if os.path.exists(kept):
                os.remove(kept)
        chosen = np.unique(cells)
        if not (
            len(lon) == len(chosen)
            and np.allclose(lon, self.lon[chosen], atol=1e-6)
            and np.allclose(lat, self.lat[chosen], atol=1e-6)
        ):
            raise Unsupported("reducegrid did not keep the cells asked for")
        return path

    def same_grid(self, path):
        """Is the grid of path that of this grid?"""
        try:
            lon, lat = coordinates(path)
        except Unsupported:
            return False
        return (
            len(lon) == len(self.lon)
            and np.allclose(lon, self.lon, atol=1e-6)
            and np.allclose(lat, self.lat, atol=1e-6)
        )

    def close(self):
        for ff in self._files:
            discard(ff)
        self._files = []
