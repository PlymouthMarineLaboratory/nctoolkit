import builtins
import copy
import math
import numbers
import os
import re
import types

import nctoolkit.api as api
from nctoolkit.assign import translation
from nctoolkit.cleanup import cleanup
from nctoolkit.fvcom import is_fvcom
from nctoolkit.runthis import drop_corrupt, run_file
from nctoolkit.session import remove_safe, session_info
from nctoolkit.show import nc_times, nc_variables
from nctoolkit.temp_file import temp_file
from nctoolkit.utils import version_below

# CDO does not write variables with names starting with an underscore
CONDITION = "_nctoolkit_where"
MASK = "nctoolkit_where_mask"

TIME_FUNCTIONS = ["timestep", "year", "month", "day", "hour", "minute", "second"]
# these describe the grid of a variable, so CDO needs the variable itself
GRID_FUNCTIONS = [
    "cell_area",
    "level",
    "lon",
    "lat",
    "longitude",
    "latitude",
    "thickness",
]
FUNCTIONS = sorted(
    set(translation) | set(GRID_FUNCTIONS) | {"ln", "abs", "min", "max", "sqrt", "exp"}
)


def number(x):
    """Write a number so that CDO can read it"""
    x = x.item() if hasattr(x, "item") else x
    if not isinstance(x, numbers.Real):
        raise TypeError(f"where: {x} is not numeric")
    if not math.isfinite(x):
        raise ValueError(f"where: {x} is not a finite number")
    x = int(x) if isinstance(x, (bool, int)) else float(x)
    return f"({x!r})" if x < 0 else repr(x)


class Term:
    """
    Part of a condition. This stands in for a dataset variable when the user's
    function is called, and records the operations on it as a CDO expression.
    """

    # makes numpy numbers leave the operation to this class
    __array_ufunc__ = None
    __hash__ = None

    def __init__(self, text, variables=(), is_variable=False):
        self.text = text
        # the variables that give this term its vertical levels
        self.variables = frozenset(variables)
        self.is_variable = is_variable

    def _join(self, other, symbol, flip=False):
        if isinstance(other, Term):
            text, variables = other.text, other.variables
        else:
            text, variables = number(other), frozenset()
        left, right = (text, self.text) if flip else (self.text, text)
        return Term(f"({left}{symbol}{right})", self.variables | variables)

    def __bool__(self):
        raise ValueError(
            "where: Use & and | instead of 'and' and 'or', ~ instead of 'not', and "
            "write 1 < x.var < 2 as (x.var > 1) & (x.var < 2)"
        )

    def __invert__(self):
        return Term(f"(!{self.text})", self.variables)

    def __neg__(self):
        return self._join(-1, "*")

    def __pos__(self):
        return self

    def __abs__(self):
        return Term(f"abs({self.text})", self.variables)


def _add_operator(name, symbol, reflected=None):
    setattr(Term, f"__{name}__", lambda self, x: self._join(x, symbol))
    if reflected:
        setattr(Term, f"__{reflected}__", lambda self, x: self._join(x, symbol, True))


for _args in [
    ("lt", "<"),
    ("le", "<="),
    ("gt", ">"),
    ("ge", ">="),
    ("eq", "=="),
    ("ne", "!="),
    ("add", "+", "radd"),
    ("sub", "-", "rsub"),
    ("mul", "*", "rmul"),
    ("truediv", "/", "rtruediv"),
    ("pow", "^", "rpow"),
    ("and", "&&", "rand"),
    ("or", "||", "ror"),
]:
    _add_operator(*_args)


class Variables:
    """What the user's function is given: x.sst or x["sst"] is a variable"""

    def __init__(self, names):
        self._names = names

    def __getitem__(self, name):
        if name not in self._names:
            raise ValueError(
                f"where: {name} is not a variable in the dataset. "
                f"Variables available: {', '.join(self._names)}"
            )
        return Term(name, [name], is_variable=True)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return self[name]


def make_function(name, fallback):
    """
    Make the function that name refers to in a condition. fallback is what the name
    means outside of nctoolkit, which is used if there are no dataset variables.
    """

    def function(*args):
        terms = [x for x in args if isinstance(x, Term)]
        if name in TIME_FUNCTIONS:
            if len(args) > 1 or len(terms) != len(args):
                raise ValueError(
                    f"where: {name} takes nothing, or a dataset variable, as its argument"
                )
            # only old versions of CDO take the variable
            arg = ""
            if version_below(session_info["cdo"], "2.1.0"):
                if len(args) == 0:
                    raise ValueError(
                        f"where: {name} needs a dataset variable with this version of CDO"
                    )
                arg = args[0].text
            text = f"{translation[name]}({arg})"
            return Term(f"({text}-1)" if name == "timestep" else text)

        if len(terms) == 0:
            if callable(fallback):
                return fallback(*args)
            raise ValueError(f"where: {name} needs a dataset variable as its argument")

        if name in GRID_FUNCTIONS and (len(args) != 1 or not args[0].is_variable):
            raise ValueError(f"where: {name} takes a single dataset variable")

        if name == "thickness":
            old = version_below(session_info["cdo"], "2.1.0")
            cdo_name = "cdeltaz" if old else "cthickness"
        else:
            cdo_name = translation.get(name, name)
        text = ",".join(x.text if isinstance(x, Term) else number(x) for x in args)
        variables = frozenset().union(*[x.variables for x in terms])
        if name.startswith("vertical_"):
            variables = frozenset()
        return Term(f"{cdo_name}({text})", variables)

    return function


def evaluate(condition, names):
    """Call the user's function, and return the condition as a Term"""
    if isinstance(condition, types.FunctionType):
        # make functions such as spatial_mean available, without hiding anything
        # with the same name that the user has defined
        scope = dict(condition.__globals__)
        for name in FUNCTIONS:
            current = scope.get(name, getattr(builtins, name, None))
            if name in scope and (
                not callable(current) or isinstance(current, types.FunctionType)
            ):
                continue
            scope[name] = make_function(name, current)
        function = types.FunctionType(
            condition.__code__,
            scope,
            condition.__name__,
            condition.__defaults__,
            condition.__closure__,
        )
        function.__kwdefaults__ = condition.__kwdefaults__
    else:
        function = condition

    result = function(Variables(names))
    if not isinstance(result, Term):
        raise ValueError("where: The condition does not use any dataset variables")
    return result


def variable_levels(ds):
    """The number of vertical levels of each variable"""
    contents = ds.contents
    return contents.groupby("variable").nlevels.max().astype("int").to_dict()


def check_levels(condition_levels, targets, levels):
    """
    CDO does not raise an error if a condition that varies vertically is used for a
    variable that does not. It leaves the variable as it was and adds another one.
    """
    if condition_levels <= 1:
        return None
    bad = [x for x in targets if levels.get(x, 1) != condition_levels]
    if len(bad) > 0:
        raise ValueError(
            f"where: The condition has {condition_levels} vertical levels, but these "
            f"variables do not: {', '.join(bad)}. Select the variables you need using "
            "subset, or remove the levels from the condition, e.g. using vertical_mean"
        )


def replace_with(x, other):
    """CDO expression for other. Cells that were already missing must stay missing"""
    return f"(isMissval({x})?{x}:{number(other)})"


def expression(condition, targets, other):
    """The CDO expression that applies a condition to each of the variables"""
    # the condition is worked out first, as it might use a variable that is changed
    parts = [f"{CONDITION}={condition}"]
    for x in targets:
        replacement = f"missval({x})" if other is None else replace_with(x, other)
        # CDO gives the result the fill value of the condition, but labels it with
        # that of the variable. Adding zero, taken from the variable, to the start of
        # the condition makes them the same.
        parts.append(f"{x}=((isMissval({x})*0)+{CONDITION})?{x}:{replacement}")
    return f"-aexpr,'{';'.join(parts)}'"


def check_names(names):
    bad = [x for x in names if re.fullmatch(r"[A-Za-z_]\w*", x) is None]
    if len(bad) > 0:
        raise ValueError(
            f"where: CDO cannot use these variable names in expressions: {', '.join(bad)}. "
            "Please rename them first"
        )


def where_mask(self, mask, other):
    """Apply a mask in another file to every file in the dataset"""
    if is_fvcom(self):
        raise TypeError(
            "where: Masks from another dataset do not work with FVCOM data. Please use "
            "a function as the condition"
        )

    if isinstance(mask, api.DataSet):
        mask.run()
        if len(mask) != 1:
            raise ValueError("where: The mask must be a single file dataset")
        mask_file = mask[0]
    else:
        mask_file = mask
        if os.path.exists(mask_file) is False:
            raise ValueError(f"where: {mask_file} does not exist!")
        mask = api.open_data(mask_file, checks=False)

    if len(nc_variables(mask_file)) != 1:
        raise ValueError("where: The mask must have a single variable")

    n_times = len(nc_times(mask_file))
    mask_levels = max(variable_levels(mask).values())
    levels = variable_levels(self)

    new_files = []
    new_commands = []
    corrupt = []
    for ff in self:
        targets = nc_variables(ff)
        check_levels(mask_levels, targets, levels)
        target = temp_file("nc")

        if n_times <= 1:
            # ifthen gives the wrong answer for NaN fill values in CDO 2.4.1.
            # ifthenelse does not.
            if other is None:
                replacement = f"-setctomiss,0 -mulc,0 {ff}"
            else:
                check_names(targets)
                terms = ";".join(f"{x}={replace_with(x, other)}" for x in targets)
                replacement = f"-expr,'{terms}' {ff}"
            command = f"cdo -ifthenelse {mask_file} {ff} {replacement} {target}"
        else:
            # CDO's ifthen operators only use the first time step of a mask with one
            # level if the data has more than one field in each time step
            if len(nc_times(ff)) != n_times:
                raise ValueError(
                    f"where: The mask has {n_times} time steps, but {ff} has "
                    f"{len(nc_times(ff))}. The mask needs one time step or the same number"
                )
            check_names(targets)
            command = (
                f"cdo -delname,{MASK} {expression(f'({MASK}!=0)', targets, other)} "
                f"-merge {ff} -setname,{MASK} {mask_file} {target}"
            )

        target = run_file(self, ff, command, target, corrupt)
        if target is None:
            continue
        new_files.append(target)
        new_commands.append(command)
    drop_corrupt(self, corrupt)

    self.history += new_commands
    self._hold_history = copy.deepcopy(self.history)
    self.current = new_files
    for ff in new_files:
        remove_safe(ff)
    cleanup()


def where(self, condition=None, other=None):
    """
    where: Keep the values that meet a condition

    All variables are changed. Values that do not meet the condition are set to missing,
    or to other if it is supplied. Values that were already missing stay missing, as do
    values where the condition itself is missing.

    Parameters
    -------------
    condition: function, dataset or str
        A lambda function that gives the condition, which works in a similar way to assign.
        For example, lambda x: x.sst > 10. Use &, | and ~ for and, or and not.
        Functions available in assign, such as spatial_mean, can be used.
        Alternatively, a mask can be supplied as a single variable dataset or the path to
        a file. Values are kept where the mask is not zero. The mask must have the same grid
        as the dataset, and either one time step or the same number as the dataset.
    other: int or float
        Value to use where the condition is not met. Defaults to missing.

    Examples
    -------------
    If you wanted to only keep temperatures above 10, you would do this:

    >>> ds.where(lambda x: x.sst > 10)

    If you wanted to set temperatures that are not above 10 to zero:

    >>> ds.where(lambda x: x.sst > 10, other=0)

    If you wanted to only keep temperatures between 5 and 15:

    >>> ds.where(lambda x: (x.sst > 5) & (x.sst < 15))

    If you wanted to only keep the northern hemisphere:

    >>> ds.where(lambda x: lat(x.sst) > 0)

    If you wanted to only keep the locations that are not zero in a mask file:

    >>> ds.where("mask.nc")

    """
    if len(self) == 0:
        raise ValueError("Failure due to empty dataset!")

    if other is not None:
        number(other)

    if isinstance(condition, (api.DataSet, str)):
        self.run()
        return where_mask(self, condition, other)

    if not callable(condition):
        raise TypeError(
            "where: Please supply a function, e.g. lambda x: x.sst > 10, a dataset or a file path"
        )

    # the names of the variables are needed
    names = self.variables
    term = evaluate(condition, names)

    if any(set(nc_variables(ff)) != set(names) for ff in self):
        raise ValueError("where: Every file in the dataset must have the same variables")

    # FVCOM layer thicknesses are only there to weight the vertical methods
    thickness = getattr(self, "fvcom_thickness", None)
    targets = [x for x in names if x != thickness]
    check_names(targets)

    levels = variable_levels(self)
    term_levels = max([levels.get(x, 1) for x in term.variables], default=1)
    check_levels(term_levels, targets, levels)

    self.cdo_command(expression(term.text, targets, other), ensemble=False)
