"""
Selections fused into one CDO select, so that CDO reads only what is selected.

In "cdo -seltimestep,1 -selname,x file out", selname reads (and decompresses) x at
every time step of the file, and seltimestep throws all but one away: the outer
operator cannot stop the inner one reading. "cdo -select,name=x,timestep=1 file
out" reads only x at step 1. For a month of daily data that is 30 times less read.

fuse rewrites the selections that come straight after a command's input file into
one select, where that is known to give the same result. run_cdo runs the fused
command, and runs the original instead if select warned or failed, so that errors
(and nctoolkit's handling of them) are those the original gives.

What is known to give the same result (each checked with CDO 2.4.1):

    selname -> name, sellevel -> level, sellevidx -> levidx, selyear -> year,
    selmonth -> month, selday -> day, seltimestep -> timestep,
    seldate,a,b -> startdate=a,enddate=b, select,<keys> -> its keys

which select treats as "and", so they can be in any order, except for:

    timestep with any date key (year, month, day, season, startdate, enddate):
        select does not apply both as "and", and a time step's number depends on
        what was selected before it
    startdate/enddate with another date key: select does not apply both as "and"
    level with levidx: select does not apply both as "and"

and each key at most once.
"""

import os
import re
import shlex

from nctoolkit.session import session_info

# selector operators and the select keys they become
SELECTORS = {
    "selname": "name",
    "sellevel": "level",
    "sellevidx": "levidx",
    "selyear": "year",
    "selmonth": "month",
    "selday": "day",
    "seltimestep": "timestep",
}

DATE_KEYS = {"year", "month", "day", "season"}
RANGE_KEYS = {"startdate", "enddate"}
KEYS = set(SELECTORS.values()) | DATE_KEYS | RANGE_KEYS

# the order of the keys in a fused select
ORDER = ["name", "level", "levidx", "year", "month", "day", "season", "startdate", "enddate", "timestep"]

# a selector token: no quotes, spaces or brackets in its arguments
TOKEN = re.compile(r"^-(sel[a-z]+|select),([^\s'\"\[\]=,][^\s'\"\[\]]*)$")

# anything in a command that means it groups its inputs
MULTI = ["[", "]", "-apply"]


def selection(token):
    """The select keys of a selector token, as {key: values}, or None if it is not one that can be fused"""
    found = TOKEN.match(token)
    if found is None:
        return None
    operator, arguments = found.groups()
    values = arguments.split(",")
    if any(len(x) == 0 for x in values):
        return None

    if operator in SELECTORS:
        if any("=" in x for x in values):
            return None
        return {SELECTORS[operator]: ",".join(values)}

    if operator == "seldate":
        # seldate,a alone selects the date a only, which startdate=a alone does not
        if len(values) != 2 or any("=" in x for x in values):
            return None
        return {"startdate": values[0], "enddate": values[1]}

    if operator == "select":
        keys = {}
        key = None
        for value in values:
            if "=" in value:
                key, value = value.split("=", 1)
                key = key.strip().lower()
                if key not in KEYS or key in keys or len(value) == 0 or "=" in value:
                    return None
                keys[key] = [value]
            else:
                if key is None:
                    return None
                keys[key].append(value)
        if len(keys) == 0:
            return None
        return {kk: ",".join(vv) for kk, vv in keys.items()}

    return None


def compatible(keys):
    """Does a select with these keys give what the selections one after another give?"""
    keys = set(keys)
    if "timestep" in keys and keys & (DATE_KEYS | RANGE_KEYS):
        return False
    if keys & RANGE_KEYS and keys & DATE_KEYS:
        return False
    if "level" in keys and "levidx" in keys:
        return False
    return True


def is_input(token):
    """Is a token of a command an input file?"""
    return not token.startswith("-") and os.path.isfile(token)


def fuse(command):
    """
    The command with the selections straight after its input file fused into one
    select, where that gives the same result; otherwise the command unchanged.

    Only commands with one input file, the second to last word (the last is the
    output), are changed.
    """
    try:
        words = command.split()
        if len(words) < 5 or words[0] != "cdo":
            return command
        infile = words[-2]
        if "://" in infile or not is_input(infile):
            return command

        # the selectors straight before the input file, innermost first
        run = []
        for word in reversed(words[1:-2]):
            if TOKEN.match(word) is None:
                break
            run.append(word)
        if len(run) < 2:
            return command

        # fuse from the innermost outwards, while the result is the same
        keys = {}
        n_fused = 0
        for word in run:
            found = selection(word)
            if found is None or set(found) & set(keys) or not compatible(set(keys) | set(found)):
                break
            keys.update(found)
            n_fused += 1
        if n_fused < 2:
            return command

        # the rest of the command must have no other input file
        n_tail = len(run) + 2
        head, *tail = command.rsplit(None, n_tail)
        if any(x in head for x in MULTI):
            return command
        if any(is_input(x) for x in shlex.split(head)[1:]):
            return command

        fused = "-select," + ",".join(f"{kk}={keys[kk]}" for kk in ORDER if kk in keys)
        unfused = list(reversed(run[n_fused:]))
        return " ".join([head] + unfused + [fused, infile, words[-1]])
    except Exception:
        return command


def fusion_failed(returncode, result):
    """Did a fused command fail, or select warn, so that the original command should be run instead?"""
    if isinstance(result, bytes):
        result = result.decode("utf-8", errors="replace")
    return returncode != 0 or "select (Warning)" in result or "select (Abort)" in result


def fuse_supported():
    """Is the CDO in use one select is known to behave as above in (2.0.0 or later)?"""
    version = session_info.get("cdo")
    try:
        numbers = [int(x) for x in re.findall(r"\d+", str(version))[:3]]
    except Exception:
        return False
    return len(numbers) > 0 and tuple(numbers) >= (2, 0, 0)
