import re
from dateutil.parser import parse
import xarray as xr

from nctoolkit.metadata import cdo_metadata


def nc_times(ff):
    """
    Function to return times available in a netCDF file
    """

    cdo_result = cdo_metadata("showtimestamp", ff)
    cdo_result = [
        x
        for x in " ".join(
            [
                x
                for x in cdo_result.stdout.decode("utf-8").split("\n")
                if "cdo" not in x and len(x) > 0
            ]
        )
        .replace("  ", " ")
        .split(" ")
        if len(x) > 0
    ]

    try:
        cdo_result = [parse(x) for x in cdo_result]
        return cdo_result
    except:
        try:
            with xr.open_dataset(ff) as ds:
                times = list(ds.time.values)
            return times
        except:
            return cdo_result


def nc_format(ff):
    """
    Function to return the format of a netCDF file
    """

    cdo_result = cdo_metadata("showformat", ff)
    return [
        x
        for x in cdo_result.stdout.decode("utf-8").split("\n")
        if "cdo" not in x and len(x) > 0
    ]


def nc_levels(ff):
    """
    Function to get the depths available in a netCDF file
    """

    cdo_result = cdo_metadata("showlevel", ff)
    return list(
        set(
            [
                float(x)
                for x in " ".join(
                    [
                        x
                        for x in cdo_result.stdout.decode("utf-8").split("\n")
                        if "cdo" not in x
                    ]
                ).split(" ")
                if len(x) > 0
            ]
        )
    )


def nc_years(ff):
    """
    Function to get the years available in a netCDF file
    """

    cdo_result = cdo_metadata("showyear", ff)
    return list(
        set(
            [
                int(x)
                for x in " ".join(
                    [
                        x
                        for x in cdo_result.stdout.decode("utf-8").split("\n")
                        if "cdo" not in x
                    ]
                ).split(" ")
                if len(x) > 0
            ]
        )
    )


def nc_dtypes(ff):
    """
    Function to get the CDO data types, e.g. F32 or I16, of the variables in a netCDF file
    """

    cdo_result = cdo_metadata("sinfon", ff)

    # variable lines look like: "     1 : unknown  unknown  v instant  4  1  30  1  F32  : t"
    return [
        m.group(1)
        for m in (
            re.match(r"^\s*\d+ : .*\s([A-Z]\d+)\s+: \S+\s*$", x)
            for x in cdo_result.stdout.decode("utf-8").split("\n")
        )
        if m is not None
    ]


def nc_variables(ff):
    """
    Function to get the variables available in a netCDF file
    """

    cdo_result = cdo_metadata("showname", ff)

    new = " ".join(
        [
            x
            for x in [
                x
                for x in cdo_result.stdout.decode("utf-8").split("\n")
                if "cdo" not in x and len(x) > 0
            ]
            if len(x) > 0
        ]
    )
    return [x for x in new.split(" ") if len(x) > 0]
    # return [
    #    x
    #    for x in [
    #        x
    #        for x in cdo_result.stdout.decode("utf-8").split("\n")
    #        if "cdo" not in x and len(x) > 0
    #    ][0].split(" ")
    #    if len(x) > 0
    # ]


def nc_months(ff):
    """
    Function to get the months available in a netCDF file
    """

    cdo_result = cdo_metadata("showmon", ff)

    return list(
        set(
            [
                int(x)
                for x in " ".join(
                    [
                        x
                        for x in cdo_result.stdout.decode("utf-8").split("\n")
                        if "cdo" not in x
                    ]
                ).split(" ")
                if len(x) > 0
            ]
        )
    )
