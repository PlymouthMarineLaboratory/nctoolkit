import numbers

import netCDF4
import numpy as np

from nctoolkit.session import session_info
from nctoolkit.utils import version_below


def fill_na(self, n=1):
    """
    fill_na: Fill missing values with a distance-weighted average. This carries out infilling for each time step and vertical level.

    Filling only uses horizontal neighbours, not vertical.

    Parameters
    -------------
    n: int
        Number of nearest neighbours to use. Defaults to 1. To

    Examples
    -------------
    Fill missing values with a distance-weighted average using 5 nearest neighbours:
        >>> ds.fill_na(n=5)




    """

    cdo_command = f"-setmisstodis,{n}"

    self.cdo_command(command=cdo_command, ensemble=False)


def nan_use(ff):
    """
    How NaN is used in a file. Returns two booleans:
    1) is it the fill value of any variable, and
    2) is it in the data of any variable without a fill value. CDO does not know these are missing
    """
    declared = False
    undeclared = False
    with netCDF4.Dataset(ff) as ds:
        ds.set_auto_mask(False)
        for name, variable in ds.variables.items():
            if name in ds.dimensions or variable.dtype not in ["float32", "float64"]:
                continue
            fills = [
                variable.getncattr(x)
                for x in ["_FillValue", "missing_value"]
                if x in variable.ncattrs()
            ]
            if len(fills) > 0:
                if any(np.isnan(np.asarray(x, dtype=float)).any() for x in fills):
                    declared = True
            elif variable.ndim > 0 and not undeclared:
                undeclared = any(
                    np.isnan(variable[i]).any() for i in range(variable.shape[0])
                )
    return declared, undeclared


def fill_time(self, method="linear", limit=None):
    """
    fill_time: Fill missing values using other time steps. This is done separately for each grid cell and vertical level.

    This only works on single file datasets. Cells that are always missing will stay missing.

    Parameters
    -------------
    method : str
        How to fill the gaps. One of:
        "linear": interpolate between the valid values before and after the gap, using the time between them.
        Gaps at the start and end of the time series are not filled.
        "nearest": use the closest valid value in time.
        "forward": use the last valid value before the gap.
        "backward": use the first valid value after the gap.
        Defaults to "linear".
    limit : int
        Maximum number of time steps to fill in each gap. Longer gaps are partly filled.
        There is no limit by default.

    Examples
    -------------
    Fill gaps in time using linear interpolation:
        >>> ds.fill_time()

    Fill gaps in time with the last valid value, for a maximum of 3 time steps:
        >>> ds.fill_time(method="forward", limit=3)

    """
    methods = ["linear", "nearest", "forward", "backward"]
    if method not in methods:
        raise ValueError(f"{method} is not a valid method. Use one of: {', '.join(methods)}")

    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, numbers.Integral):
            raise TypeError("limit must be an int")
        if limit < 1:
            raise ValueError("limit must be 1 or more")

    if len(self) == 0:
        raise ValueError("Failure due to empty dataset!")

    multi_file = (
        "fill_time only works on single file datasets, as gaps can continue from one file to the next. "
        'If the files have different times, use ds.merge("time") first'
    )
    # there will only be one file if a merge is still to be run
    if len(self) > 1 and not self._merged:
        raise ValueError(multi_file)

    if version_below(session_info["cdo"], "2.3.0"):
        raise ValueError("fill_time requires CDO version 2.3.0 or above")

    # CDO writes GRIB, not netCDF, when timfillmiss is chained to an earlier command
    self.run()

    if len(self) > 1:
        raise ValueError(multi_file)

    declared, undeclared = nan_use(self[0])
    if session_info["cdo"] == "2.4.1" and declared:
        raise ValueError(
            "CDO version 2.4.1 does not fill gaps correctly when missing values are NaN. Please use another version of CDO"
        )

    # this must be run first too
    if undeclared:
        self.cdo_command("-setctomiss,nan", ensemble=False)
        self.run()

    command = f"-timfillmiss,method={method}"
    if limit is not None:
        command += f",limit={int(limit)}"

    self.cdo_command(command, ensemble=False)
