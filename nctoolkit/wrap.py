import shutil

import netCDF4
import numpy as np

from nctoolkit.attributes import edit_copies
from nctoolkit.fvcom import not_for_fvcom
from nctoolkit.metadata import cdo_metadata

RANGES = {"0-360": (0, 360), "-180-180": (-180, 180)}

# longitudes can be slightly out of range because of rounding, e.g. 360.00003
TOLERANCE = 1e-4

# attributes that hold longitudes
LON_ATTRIBUTES = ["actual_range", "valid_range", "valid_min", "valid_max"]


def lon_names(ff):
    """The names of the longitude variables of the regular grids in a file"""
    names = []
    grid = None
    for line in cdo_metadata("griddes", ff).stdout.decode("utf-8").split("\n"):
        key, _, value = [x.strip() for x in line.partition("=")]
        if key == "gridtype":
            grid = value
            # variables without a horizontal grid are generic
            if grid not in ["lonlat", "gaussian", "generic"]:
                raise TypeError(
                    f"wrap_lon does not work with {grid} grids. Please consider using to_latlon to convert to a regular grid."
                )
        if key == "xname" and grid in ["lonlat", "gaussian"]:
            names.append(value.strip('"'))
    if len(names) == 0:
        raise ValueError(f"No longitudes were found in {ff}")
    return list(dict.fromkeys(names))


def lon_changes(ff, low, high):
    """
    What needs to be done to the longitudes of a file. Returns:
    1) a dictionary with what to add to each longitude variable, when this is the same for the whole grid
    2) for each grid that has to be split, whether its last column repeats the first
    """
    shifts = {}
    repeats = []
    try:
        ds = netCDF4.Dataset(ff)
    except OSError as error:
        raise ValueError(f"{ff} could not be read. wrap_lon only works with netCDF files") from error
    with ds:
        ds.set_auto_mask(False)
        for name in lon_names(ff):
            lon = np.atleast_1d(ds[name][:]).astype("float64")
            shift = [
                x
                for x in [0, 360, -360, 720, -720]
                if lon.min() + x >= low - TOLERANCE and lon.max() + x <= high + TOLERANCE
            ]
            if len(shift) == 0:
                span = abs(lon[-1] - lon[0])
                repeats.append(bool(abs(span - 360) < 0.01 * span / (len(lon) - 1)))
            elif shift[0] != 0:
                shifts[name] = shift[0]
    return shifts, repeats


def shift_lon(ff, target, shifts):
    """Copy a file to target, and add a constant to its longitudes"""
    shutil.copyfile(ff, target)
    if len(shifts) == 0:
        return None
    with netCDF4.Dataset(target, "r+") as ds:
        ds.set_auto_mask(False)
        for name, shift in shifts.items():
            lon = ds[name]
            lon[:] = lon[:] + shift
            for key in LON_ATTRIBUTES:
                if key in lon.ncattrs():
                    value = lon.getncattr(key)
                    if not isinstance(value, str):
                        lon.setncattr(key, value + np.asarray(shift, dtype=np.asarray(value).dtype))
            bounds = getattr(lon, "bounds", None)
            if bounds in ds.variables:
                ds[bounds][:] = ds[bounds][:] + shift


@not_for_fvcom("it needs a regular lon/lat grid")
def wrap_lon(self, to):
    """
    wrap_lon: Switch longitudes between 0 to 360 and -180 to 180

    The grid cells are reordered where needed, so that longitudes stay in order. Values do not change.
    This only works with regular lon/lat grids.

    Parameters
    -------------
    to : str
        The longitude range to use. Either "0-360" or "-180-180".

    Notes
    -------------
    Nothing is changed if the longitudes are already in the range.

    If a global grid repeats its first column at the end, e.g. it has both 0 and 360, the repeated column
    is removed when cells are reordered. Otherwise there would be two columns with the same longitude.

    A regional grid that crosses the edge of the new range will be split between its two ends. For example,
    longitudes of -10 to 10 become 0 to 10 and 350 to 360 when using "0-360".

    Examples
    -------------
    If you wanted longitudes to go from 0 to 360, you would do this:

    >>> ds.wrap_lon("0-360")

    If you wanted them to go from -180 to 180:

    >>> ds.wrap_lon("-180-180")

    """
    if not isinstance(to, str):
        raise TypeError('to must be a str: "0-360" or "-180-180"')
    if to not in RANGES:
        raise ValueError(f'{to} is not a valid longitude range. Use "0-360" or "-180-180"')

    if len(self) == 0:
        raise ValueError("Failure due to empty dataset!")

    # the longitudes are only known once earlier commands have been run
    self.run()

    low, high = RANGES[to]
    changes = {ff: lon_changes(ff, low, high) for ff in self}
    grids = [len(lon_names(ff)) for ff in self]
    repeats = [x for _, repeated in changes.values() for x in repeated]

    if any(repeats) and (not all(repeats) or len(repeats) != len(self) or max(grids) > 1):
        raise ValueError(
            "Some, but not all, of the grids repeat their first column at the end. "
            "Please remove the repeated column first, e.g. using subset(x=[...])"
        )

    # sellonlatbox does nothing when the whole grid needs the same shift
    if any(len(shifts) > 0 for shifts, _ in changes.values()):
        edit_copies(
            self,
            lambda ff, target: shift_lon(ff, target, changes[ff][0]),
            f"netCDF4: changed longitudes to {to}",
        )

    if len(repeats) > 0:
        if any(repeats):
            self.cdo_command("-selindexbox,1,-2,1,-1", ensemble=False)
        # latitudes can be slightly beyond the poles because of rounding, and CDO would remove them
        self.cdo_command(f"-sellonlatbox,{low},{high},-91,91", ensemble=False)
