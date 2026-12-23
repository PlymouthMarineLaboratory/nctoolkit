"""
Run the CDO commands that describe a file, remembering what they printed

Each of these commands starts a CDO process, and the same few are asked of the
same file again and again. The output is kept in memory only: nothing is
written to disk, and no file is added to the safe list, so remembering a temp
file's metadata does not stop it being deleted.
"""

import os
import subprocess
import time

from nctoolkit.session import session_info

# outputs kept, and the longest one worth keeping (in bytes)
MAX_ENTRIES = 512
MAX_OUTPUT = 1_000_000

# File systems can record times as coarsely as this many seconds, so a file
# changed more recently could change again without its time changing
SETTLE_TIME = 2

# (operator, absolute path) -> (signature of the file, completed process)
_cache = dict()


def _signature(ff):
    """
    What identifies the present contents of a file. None if ff is not a file,
    e.g. a url.
    """
    try:
        info = os.stat(ff)
    except (OSError, ValueError):
        return None
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _settled(ff, signature):
    """
    Whether a later change to the file is sure to change its signature

    nctoolkit writes its own temp files once, so they can be remembered at
    once. A temp file that is a link stands for a file of the user's.
    """
    if session_info["stamp"] in os.path.basename(ff) and not os.path.islink(ff):
        return True
    return time.time() - max(signature[3:]) / 1e9 > SETTLE_TIME


def cdo_metadata(operator, ff):
    """
    Run "cdo operator ff", or return the result of the last run if the file has
    not changed since

    Parameters
    -------------
    operator: str
        CDO operator that prints information about one file, e.g. "showname"
    ff: str
        File path

    Returns
    -------------
    subprocess.CompletedProcess, with stdout and stderr as bytes
    """
    signature = _signature(ff)
    key = (operator, os.path.abspath(ff))

    if signature is not None:
        known = _cache.get(key)
        if known is not None and known[0] == signature:
            return known[1]

    result = subprocess.run(
        f"cdo {operator} {ff}",
        shell=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    _cache.pop(key, None)

    # do not remember failures, or a file that changed while CDO was reading it
    if (
        signature is not None
        and result.returncode == 0
        and len(result.stdout) + len(result.stderr) <= MAX_OUTPUT
        and _signature(ff) == signature
        and _settled(ff, signature)
    ):
        while len(_cache) >= MAX_ENTRIES:
            _cache.pop(next(iter(_cache)), None)
        _cache[key] = (signature, result)

    return result
