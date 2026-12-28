import copy
import os
import re
import shlex
import shutil

import netCDF4
import numpy as np

from nctoolkit.cleanup import cleanup
from nctoolkit.session import append_safe, remove_safe, session_info
from nctoolkit.show import nc_variables
from nctoolkit.temp_file import temp_file

# Attributes that CDO writes itself, that describe the grid, or that have a special
# meaning in setattribute. These are always changed using netCDF4
NOT_CDO = {
    "FILE",
    "CDI",
    "CDO",
    "Conventions",
    "history",
    "coordinates",
    "grid_mapping",
    "cell_measures",
}

# Attributes that CDO can set, but silently fails to remove. For standard_name, this
# is only the case before version 2.6
NOT_DELETED = {"institution", "source", "standard_name"}

# Attributes of variables that change how the values are read
REFUSED = {
    "_FillValue": "Please use set_fill",
    "missing_value": "Please use set_fill",
    "scale_factor": "It would change the values of the variable",
    "add_offset": "It would change the values of the variable",
}


def as_attribute(name, value):
    """Check the value of an attribute. Text is returned as it is, and numbers as a numpy array"""
    if isinstance(value, str):
        return value

    array = np.asarray(value)
    if array.dtype.kind not in "iuf" or array.ndim > 1 or array.size == 0:
        raise TypeError(
            f"{name} must be text, a number or a list of numbers, not {value!r}"
        )
    # True would otherwise become 1 in a list
    if isinstance(value, (list, tuple)) and any(
        isinstance(x, (bool, np.bool_)) for x in value
    ):
        raise TypeError(f"{name} must only contain numbers")

    # Python integers are stored as 32 bit, as CDO does, where they fit
    is_numpy = isinstance(value, (np.ndarray, np.generic))
    if array.dtype.kind == "i" and not is_numpy and np.all(np.abs(array) < 2**31):
        array = array.astype("int32")
    return array


def cdo_value(value):
    """Write a value for setattribute. Returns None if CDO might not store it exactly"""
    if isinstance(value, str):
        # CDO splits text at commas, and stores text that looks like a number as one
        if re.fullmatch(r"[A-Za-z][\w./:%^+-]*( [\w./:%^+][\w./:%^+-]*)*", value, re.A):
            try:
                float(value)
            except ValueError:
                return value
        return None

    if value.dtype == "int32" or (
        value.dtype == "float64" and np.all(np.isfinite(value))
    ):
        return ",".join(repr(x) for x in np.atleast_1d(value).tolist())
    return None


def cdo_argument(attributes, variables):
    """The argument for setattribute, or None if CDO might not do this exactly"""
    terms = []
    for variable in variables or [""]:
        if variable and re.fullmatch(r"\w+", variable, re.A) is None:
            return None
        for name, value in attributes.items():
            if name in NOT_CDO or re.fullmatch(r"[A-Za-z_]\w*", name, re.A) is None:
                return None
            if value is None:
                if name in NOT_DELETED:
                    return None
                value = ""
            else:
                value = cdo_value(value)
                if value is None:
                    return None
            terms.append(f"{variable}@{name}={value}" if variable else f"{name}={value}")

    argument = ",".join(terms)
    # cdo_command would treat these words as part of the command
    words = [x.split(",")[0] for x in argument.split(" ")[1:]]
    if any(x in session_info["cdo_methods"] or x in ["cdo", "merge"] for x in words):
        return None
    return argument


def edit_file(ff, target, attributes, variables):
    """Copy a file to target, and change the attributes in the copy"""
    shutil.copyfile(ff, target)
    try:
        ds = netCDF4.Dataset(target, "r+")
    except OSError as error:
        raise ValueError(
            f"{ff} could not be edited. These attributes can only be changed in netCDF files"
        ) from error
    with ds:
        for item in [ds.variables[x] for x in variables] or [ds]:
            for name, value in attributes.items():
                if value is not None:
                    item.setncattr(name, value)
                elif name in item.ncattrs():
                    item.delncattr(name)


def edit_copies(self, edit, message):
    """Replace each file with a changed copy. edit is a function of the file and the path of its copy"""
    targets = []
    try:
        for ff in self:
            targets.append(temp_file("nc"))
            append_safe(targets[-1])
            edit(ff, targets[-1])
    except Exception:
        for target in targets:
            remove_safe(target)
            if os.path.exists(target):
                os.remove(target)
        raise

    self.history.append(message)
    self._hold_history = copy.deepcopy(self.history)

    self.current = targets
    for target in targets:
        remove_safe(target)

    cleanup()
    self.disk_clean()


def check_variables(self, variables):
    for ff in self:
        missing = [x for x in variables if x not in nc_variables(ff)]
        if len(missing) > 0:
            raise ValueError(f"{', '.join(missing)} not available in {ff}")


def change_attributes(self, attributes, variable):
    """Change attributes. Those with a value of None are removed"""
    if len(self) == 0:
        raise ValueError("Failure due to empty dataset!")

    variables = [] if variable is None else variable
    if isinstance(variables, str):
        variables = [variables]
    if not isinstance(variables, (list, tuple)) or not all(
        isinstance(x, str) for x in variables
    ):
        raise TypeError("variable must be a str or a list of str")
    if variable is not None and len(variables) == 0:
        raise ValueError("Please supply at least one variable")

    for name in attributes:
        if not isinstance(name, str):
            raise TypeError(f"{name} is not a str")
        if re.fullmatch(r"\w([^\x00-\x1f/\x7f]*[^\x00-\x20/\x7f])?", name) is None:
            raise ValueError(f"{name!r} is not a valid attribute name")
        if len(variables) > 0 and name in REFUSED:
            raise ValueError(f"{name} cannot be changed by this method. {REFUSED[name]}")

    argument = cdo_argument(attributes, variables)
    if argument is None:
        self.run()

    # the variables are not known for certain when commands are still to be run
    if len(self.history) == len(self._hold_history):
        check_variables(self, variables)

    if argument is not None:
        self.cdo_command(f"-setattribute,{shlex.quote(argument)}", ensemble=False)
        return None

    edit_copies(
        self,
        lambda ff, target: edit_file(ff, target, attributes, variables),
        f"netCDF4: changed attributes {', '.join(attributes)} of {', '.join(variables) or 'the file'}",
    )


def set_attributes(self, attributes=None, variable=None):
    """
    set_attributes: Set global attributes, or the attributes of variables

    Attributes that already exist are replaced. All others are kept.

    Parameters
    -------------
    attributes : dict
        A dictionary where the key-value pairs are the names of the attributes and their values.
        Values can be text, numbers or lists of numbers.
    variable : str or list
        Variable(s) to set the attributes of. Global attributes are set if this is not supplied.

    Notes
    -------------
    CDO sets the attributes where it can store them exactly. In other cases, such as text with
    commas, the dataset is run and each file is copied. CDO updates the history attribute
    each time it is used, so methods used afterwards can change it.

    Examples
    -------------
    If you wanted to set the title and institution of a dataset, you would do this:

    >>> ds.set_attributes({"title": "North Sea SST", "institution": "PML"})

    If you wanted to set the standard name of a variable called sst:

    >>> ds.set_attributes({"standard_name": "sea_surface_temperature"}, variable="sst")

    """
    if not isinstance(attributes, dict):
        raise TypeError("Please supply a dictionary of attributes")
    if len(attributes) == 0:
        raise ValueError("Please supply at least one attribute")

    change_attributes(
        self, {key: as_attribute(key, x) for key, x in attributes.items()}, variable
    )


def delete_attributes(self, attributes=None, variable=None):
    """
    delete_attributes: Remove global attributes, or the attributes of variables

    Attributes that do not exist are ignored.

    Parameters
    -------------
    attributes : str or list
        Attribute(s) to remove.
    variable : str or list
        Variable(s) to remove the attributes from. Global attributes are removed if this is not supplied.

    Examples
    -------------
    If you wanted to remove the comment of a dataset, you would do this:

    >>> ds.delete_attributes("comment")

    If you wanted to remove two attributes of a variable called sst:

    >>> ds.delete_attributes(["valid_min", "valid_max"], variable="sst")

    """
    if isinstance(attributes, str):
        attributes = [attributes]
    if not isinstance(attributes, (list, tuple)):
        raise TypeError("Please supply an attribute or a list of attributes")
    if len(attributes) == 0:
        raise ValueError("Please supply at least one attribute")

    change_attributes(self, {key: None for key in attributes}, variable)
