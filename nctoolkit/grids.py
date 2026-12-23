"""
Cheap comparison of horizontal grids.

The text from "cdo griddes" prints every coordinate and cell corner, which takes
seconds per file on large curvilinear grids. Here the coordinate arrays are read
directly and hashed instead. Whenever the grid cannot be identified with
confidence, the griddes text is still used.
"""

import hashlib
import subprocess

import netCDF4
import numpy as np

_x_units = ["degrees_east", "degree_east", "degrees_e", "degree_e"]
_y_units = ["degrees_north", "degree_north", "degrees_n", "degree_n"]
_x_standard = ["longitude", "grid_longitude", "projection_x_coordinate"]
_y_standard = ["latitude", "grid_latitude", "projection_y_coordinate"]
_x_names = ["lon", "longitude", "nav_lon", "rlon", "x"]
_y_names = ["lat", "latitude", "nav_lat", "rlat", "y"]

_coordinate_attributes = ["units", "standard_name", "long_name", "axis"]


def _axis(name, variable):
    """
    Is a variable a horizontal x or y coordinate? Returns "x", "y" or None
    """
    attributes = {
        key: str(variable.getncattr(key)).lower() for key in variable.ncattrs()
    }
    units = attributes.get("units")
    standard = attributes.get("standard_name")
    axis = attributes.get("axis")

    if units in _x_units or standard in _x_standard or axis == "x":
        return "x"
    if units in _y_units or standard in _y_standard or axis == "y":
        return "y"
    if name.lower() in _x_names:
        return "x"
    if name.lower() in _y_names:
        return "y"
    return None


def _update(digest, name, variable, attributes):
    digest.update(repr((name, variable.dimensions, variable.shape)).encode())
    for key in attributes:
        if key in variable.ncattrs():
            digest.update(repr((key, str(variable.getncattr(key)))).encode())


def _update_values(digest, variable):
    # single precision, so that the same grid stored as float or double matches
    values = np.ma.filled(np.ma.asarray(variable[:], dtype="float32"), np.nan)
    # adding zero turns -0.0 into 0.0
    digest.update(np.ascontiguousarray(values + np.float32(0)).tobytes())


def _coordinate_hash(ds):
    """
    Hash of the horizontal grid in an open netCDF4 dataset, or None if unsure
    """
    if ds.groups:
        return None

    variables = ds.variables
    coordinates = dict()
    for name, variable in variables.items():
        axis = _axis(name, variable)
        if axis is not None and variable.ndim > 0:
            coordinates[name] = axis

    bounds = set()
    mappings = set()
    others = set()
    for name, variable in variables.items():
        attributes = variable.ncattrs()
        for key in ["bounds", "climatology"]:
            if key in attributes:
                bounds.add(variable.getncattr(key))
        if "grid_mapping" in attributes:
            mappings.add(variable.getncattr("grid_mapping").split(":")[0])
        # reduced grids are described by more than their coordinates
        if "CDI_grid_type" in attributes:
            if "reduced" in str(variable.getncattr("CDI_grid_type")):
                return None
        if name not in ds.dimensions:
            others.add(name)

    data_variables = others - bounds - mappings - set(coordinates)
    if not data_variables:
        return None

    x_dims = set()
    y_dims = set()
    for name, axis in coordinates.items():
        dims = x_dims if axis == "x" else y_dims
        dims.update(variables[name].dimensions)

    if not x_dims or not y_dims:
        return None

    # every data variable must be on the horizontal grid found
    horizontal = x_dims | y_dims
    for name in data_variables:
        dims = variables[name].dimensions
        # unstructured grids have x and y coordinates along one shared dimension
        unstructured = len(dims) > 0 and dims[-1] in x_dims & y_dims
        needed = dims[-1:] if unstructured else dims[-2:]
        if not dims or not set(needed) <= horizontal:
            return None

    digest = hashlib.sha256()

    for name in sorted(coordinates):
        variable = variables[name]
        _update(digest, name, variable, _coordinate_attributes)
        _update_values(digest, variable)
        if "bounds" in variable.ncattrs():
            bound = variable.getncattr("bounds")
            if bound not in variables:
                return None
            _update(digest, bound, variables[bound], [])
            _update_values(digest, variables[bound])

    for name in sorted(mappings):
        if name not in variables:
            return None
        _update(digest, name, variables[name], sorted(variables[name].ncattrs()))

    return digest.hexdigest()


def grid_key(ff):
    """
    A key which is the same for files with the same horizontal grid

    Parameters
    -------------
    ff : str
        Path to the file
    """
    try:
        with netCDF4.Dataset(ff) as ds:
            key = _coordinate_hash(ds)
    except Exception:
        # for example, GRIB files
        key = None

    if key is not None:
        return key

    return str(
        subprocess.run(
            f"cdo griddes {ff}",
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ).stdout
    )


def netcdf_names(ff):
    """
    Names of all the variables in a netCDF file
    """
    with netCDF4.Dataset(ff) as ds:
        return list(ds.variables)


def mask_changes_with_level(ff):
    """
    Do the missing values of the first variable with levels differ between levels?
    Only the first time step is looked at. False if unsure
    """
    try:
        with netCDF4.Dataset(ff) as ds:
            for name, variable in ds.variables.items():
                if name in ds.dimensions or variable.ndim < 3:
                    continue
                if variable.ndim == 4:
                    values = variable[0]
                else:
                    first = ds.variables.get(variable.dimensions[0])
                    if first is None or not (
                        {"positive", "axis"} & set(first.ncattrs())
                    ):
                        continue
                    if str(getattr(first, "axis", "Z")).upper() != "Z":
                        continue
                    values = variable[:]
                mask = np.ma.getmaskarray(np.ma.masked_invalid(values))
                return bool((mask != mask[0]).any())
    except Exception:
        return False
    return False


def same_grid(files):
    """
    Do all of the files have the same horizontal grid?
    """
    keys = [grid_key(ff) for ff in files]
    if len(set(keys)) == 1:
        return True

    # A hashed key and a griddes key cannot be compared, and files can describe
    # one grid in different ways. CDO has the final say before anything fails.
    texts = set()
    for ff in files:
        texts.add(
            subprocess.run(
                f"cdo griddes {ff}",
                shell=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ).stdout
        )
    return len(texts) == 1
