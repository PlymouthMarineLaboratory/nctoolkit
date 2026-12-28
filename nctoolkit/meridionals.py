from nctoolkit.utils import is_curvilinear
from nctoolkit.fvcom import not_for_fvcom


def merstat(self, stat="mean"):
    """Method to calculate the meridional statistic from a netCDF file"""
    for ff in self:
        if is_curvilinear(ff):
            raise TypeError(f"meridional_{stat} cannot be calculated for this grid type. Please consider using to_latlon to convert to a regular grid.")
    cdo_command = f"-mer{stat}"

    self.cdo_command(cdo_command, ensemble=False)


@not_for_fvcom("it needs a regular lon/lat grid")
def meridional_mean(self):
    """
    meridional_mean: Calculate the meridional mean for each year/month combination in files.

    This applies to each file in an ensemble.

    Examples
    ------------
    If you want to calculate the meridional mean for a dataset, do the following:

    >>> ds.meridional_mean()
    """
    merstat(self, stat="mean")


@not_for_fvcom("it needs a regular lon/lat grid")
def meridional_min(self):
    """
    meridional_min: Calculate the meridional minimum for each year/month combination in files.

    This applies to each file in an ensemble.

    Examples
    ------------
    If you want to calculate the meridional minimum for a dataset, do the following:

    >>> ds.meridional_min()
    """
    merstat(self, stat="min")


@not_for_fvcom("it needs a regular lon/lat grid")
def meridional_max(self):
    """
    meridional_max: Calculate the meridional maximum for each year/month combination in files.

    This applies to each file in an ensemble.

    Examples
    ------------
    If you want to calculate the meridional maximum for a dataset, do the following:

    >>> ds.meridional_max()

    """
    merstat(self, stat="max")


@not_for_fvcom("it needs a regular lon/lat grid")
def meridional_range(self):
    """
    meridional_range: Calculate the meridional range for each year/month combination in files.

    This applies to each file in an ensemble.

    Examples
    ------------
    If you want to calculate the meridional range for a dataset, do the following:

    >>> ds.meridional_range()
    """
    merstat(self, stat="range")
