from nctoolkit.show import nc_variables
from nctoolkit.where import check_names, number


def clip(self, min=None, max=None):
    """
    clip: Limit values to a range

    Values below min are set to min, and values above max are set to max. This is
    carried out for all variables. Missing values stay missing.

    To select a longitude and latitude box, use crop.

    Parameters
    -------------
    min: int or float
        Lowest value allowed. There is no lower limit if this is not supplied.
    max: int or float
        Highest value allowed. There is no upper limit if this is not supplied.

    Examples
    -------------
    If you wanted to limit values to between 0 and 30, you would do this:

    >>> ds.clip(min=0, max=30)

    If you wanted to set negative values to zero:

    >>> ds.clip(min=0)

    """
    if len(self) == 0:
        raise ValueError("Failure due to empty dataset!")

    if min is None and max is None:
        raise ValueError("clip: Please supply min, max or both")

    # number also checks that the limits are valid
    lower = None if min is None else number(min)
    upper = None if max is None else number(max)
    if lower is not None and upper is not None and min > max:
        raise ValueError(f"clip: min ({min}) is greater than max ({max})")

    # the names of the variables are needed
    names = self.variables
    if any(set(nc_variables(ff)) != set(names) for ff in self):
        raise ValueError("clip: Every file in the dataset must have the same variables")

    # FVCOM layer thicknesses are only there to weight the vertical methods
    thickness = getattr(self, "fvcom_thickness", None)
    targets = [x for x in names if x != thickness]
    check_names(targets)

    # CDO's minc and maxc change missing values in some versions, e.g. 2.4.0
    terms = []
    for x in targets:
        term = x
        if lower is not None:
            term = f"max({term},{lower})"
        if upper is not None:
            term = f"min({term},{upper})"
        terms.append(f"{x}={term}")

    self.cdo_command(f"-aexpr,'{';'.join(terms)}'", ensemble=False)
