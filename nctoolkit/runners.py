
import copy
import multiprocessing
import os
import re
import shlex
import subprocess
import warnings

import signal

import numpy as np

from nctoolkit.cleanup import cleanup
from nctoolkit.flatten import str_flatten

from nctoolkit.utils import cdo_at_least
from nctoolkit.session import (
    session_info,
    append_safe,
    remove_safe,
    get_protected,
    session_warnings,
    active_cdo,
)
from nctoolkit.temp_file import temp_file
from nctoolkit.fuse import fuse, fuse_supported, fusion_failed

from nctoolkit.show import nc_variables

# how an HDF error came about, by the tool that read the files
HDF_HOW = {
    "CDO": "when running CDO",
    "NCO": "when running NCO",
    "xarray": "when reading with xarray",
}


def hdf_message(tool="CDO"):
    """The error message for an HDF error from tool (see HDF_HOW)"""
    return (
        f"HDF error {HDF_HOW[tool]}. Check if files are corrupt using the is_corrupt "
        "method, and consider running the check method"
    )


HDF_MESSAGE = hdf_message("CDO")


class CorruptFileError(ValueError):
    """
    CDO reported an HDF error, so an input file is probably corrupt

    A ValueError, so code catching ValueError still catches it. run_this drops
    the files of a multi-file dataset that cause it (see unreadable)
    """


def unreadable(ff):
    """
    Can CDO not read all of the data in the file ff? info reads every record, so
    this finds corrupt (compressed) data, not only a corrupt header
    """
    out, result = run_shell(f"cdo -s info {shlex.quote(ff)} > /dev/null")
    return out.returncode != 0


def ignore_warning(x):
    text = re.compile("remap weights from .* not used")
    if len(text.findall(x)) > 0:
        return True
    return False

def ann_anomaly(ff, baseline, metric, window, align, precision, nc_safe):
    """
    Function to calculate the anomaly for a single file

    Returns the new file and the command that created it, or the exception if it failed.
    """
    # throw error if baseline is not valid
    orig_safe = copy.deepcopy(nc_safe)
    target = temp_file("nc")
    nc_safe.append(target)
    try:

        # create the target file
        # generate the cdo command
        if metric == "absolute":
            cdo_command = (
                f"cdo -sub -runmean,{window} -yearmean {ff} -timmean "
                f"-selyear,{baseline[0]}/{baseline[1]} {ff} {target}"
            )
        else:
            cdo_command = (
                f"cdo -div -runmean,{window} -yearmean {ff} -timmean "
                f"-selyear,{baseline[0]}/{baseline[1]} {ff} {target}"
            )

        # run the command and save the temp file

        cdo_command = tidy_command(cdo_command)
        cdo_command = cdo_command.replace(
            "cdo ", f"cdo --timestat_date {align} "
        ).replace("  ", " ")

        target = run_cdo(cdo_command, target, precision=precision)
        if target not in nc_safe:
            nc_safe.append(target)

        return target, cdo_command
    except BaseException as e:
        try:
            nc_safe.remove(target)
        except:
            pass
        return e

def tidy_command(command):
    if session_info["precision"] is not None:
        command = command.replace("cdo ", "cdo -b " + session_info["precision"] + " ")

    command = command.replace("  ", " ")

    if " --sortname " in command:
        command = command.replace(" --sortname ", " ")
        command = command.replace("cdo ", "cdo --sortname ")

    if "reduce_dim" in command:
        command = (
            command.replace("reduce_dim", "").replace(" - ", " ").replace(" -- ", " ")
        )
        command = command.replace("cdo ", "cdo --reduce_dim ")

    command = command.strip()

    # CDO 2.5.0 and later does not need -L
    if session_info["thread_safe"] is False and not cdo_at_least("2.5.0"):
        command = command.replace("-L ", " ").replace("cdo ", "cdo -L ")
    else:
        command = command.replace("-L ", " ")

    return command


def run_nco(command, target, out_file=None, overwrite=False):
    command = command.strip()
    append_safe(target)

    # Make sure it is not attempting to overwrite a protected file
    if out_file is None:
        if command.split()[-1] in get_protected():
            if overwrite is False:
                raise ValueError("Attempting to overwrite an opened file")

    if session_info["temp_dir"] == "/tmp/":
        result = os.statvfs("/tmp/")
        result = result.f_frsize * result.f_bavail

        if result < 1 * 1e9:
            session_info["temp_dir"] == "/var/tmp/"
            if target.startswith("/tmp"):
                new_target = target.replace("/tmp/", "/var/tmp/")
                command = command.replace(target, new_target)
                remove_safe(target)
                target = new_target
                append_safe(target)

    out, result = run_shell(command)

    if "(Abort)" in str(result):
        raise ValueError(
            str(result).replace("b'", "").replace("\\n", "").replace("'", "")
        )

    if "ERROR" in str(result):
        if target.startswith("/tmp/"):
            new_target = target.replace("/tmp/", "/var/tmp/")
            command = command.replace(target, new_target)
            append_safe(new_target)
            remove_safe(target)
            target = new_target

            out, result1 = run_shell(command)
            if "ERROR" in str(result1):
                remove_safe(target)
                message = (
                    str(result1).replace("b'", "").replace("\\n", "").replace("'", "")
                )
                # an HDF error means an input file is probably corrupt
                if "HDF error" in str(result1):
                    raise CorruptFileError(message)
                raise ValueError(message)
            session_info["temp_dir"] = "/var/tmp/"
            if "Warning:" in str(result1):
                warnings.warn(message=f"NCO warning: {str(result1)}")
        elif "HDF error" in str(result):
            remove_safe(target)
            raise CorruptFileError(
                str(result).replace("b'", "").replace("\\n", "").replace("'", "")
            )
    else:
        if "Warning:" in str(result):
            warnings.warn(message=f"NCO warning: {str(result)}")

    if target != "":
        if os.path.exists(target) is False:
            remove_safe(target)
            raise ValueError(f"{command} was not successful. Check output")
    else:
        actual_target = command.split(" ")[-1].strip()
        if os.path.exists(actual_target) is False:
            remove_safe(target)
            raise ValueError(f"{command} was not successful. Check output")

    if target != "":
        session_info["latest_size"] = os.path.getsize(target)

    return target


# CDI gives each 3D variable a chunk cache of 64 MB: chunks smaller than this are
# decompressed once however CDO reads them
CDI_CACHE = 64 * 1024**2
# the most nctoolkit gives the cache of one variable
MOST_CACHE = 2 * 1024**3
# what one record read touches, by (path, modification time, size)
_record_bytes = {}

VERTICAL = {"siglay", "siglev", "depth", "deptht", "depthu", "depthv", "depthw", "lev", "level", "levels", "z", "nz", "plev", "height", "olevel"}


def _vertical(nc, dim):
    """Is the dimension dim of the open netCDF4 Dataset nc a vertical one?"""
    if dim.lower() in VERTICAL:
        return True
    if dim in nc.variables:
        coord = nc.variables[dim]
        attrs = {x: str(coord.getncattr(x)).lower() for x in coord.ncattrs()}
        if attrs.get("axis") == "z" or "positive" in attrs:
            return True
    return False


def _chunk_profile(path):
    """
    (largest, held) for the netCDF file path: the bytes of the chunks CDO
    decompresses to read one record (a level of a time step of a variable), for the
    variable for which that is most, and summed over its variables, for those whose
    chunks hold more than one record; (0, 0) if there are none (or path is not netCDF).

    CDO reads a record at a time. A chunk holding many records (a whole 3D field, or
    many time steps) is decompressed again for each of them unless the chunk cache
    holds it: for eORCA025 output, 75 times a time step. Each variable has a cache of
    its own, and what it holds stays until the file is closed.
    """
    try:
        stat = os.stat(path)
    except OSError:
        return (0, 0)
    key = (path, stat.st_mtime, stat.st_size)
    if key in _record_bytes:
        return _record_bytes[key]
    largest = 0
    held = 0
    try:
        from netCDF4 import Dataset

        with Dataset(path) as nc:
            for var in nc.variables.values():
                try:
                    chunks = var.chunking()
                    if not isinstance(chunks, list) or var.ndim < 2:
                        continue
                    # the horizontal dimensions are the last two, or the last one
                    # for a mesh (e.g. FVCOM's node), whose second to last is vertical or time
                    n_horizontal = 2
                    before = var.dimensions[-2]
                    if _vertical(nc, before) or "time" in before.lower() or nc.dimensions[before].isunlimited():
                        n_horizontal = 1
                    records = int(np.prod(chunks[:-n_horizontal], dtype="int64"))
                    if records <= 1:
                        continue
                    horizontal = 1
                    for size, chunk in zip(var.shape[-n_horizontal:], chunks[-n_horizontal:]):
                        horizontal *= -(-size // chunk) * chunk
                    found = records * horizontal * var.dtype.itemsize
                    largest = max(largest, found)
                    held += found
                except Exception:
                    continue
    except Exception:
        largest, held = 0, 0
    _record_bytes[key] = (largest, held)
    return (largest, held)


def record_bytes(path):
    """The most bytes of chunks CDO decompresses to read one record of a variable of path (see _chunk_profile)"""
    return _chunk_profile(path)[0]


def _memory():
    """Bytes of physical memory, or None if unknown"""
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        return None


def _concurrent():
    """
    How many CDO commands nctoolkit may be running at once: the cores option in a
    worker of the pool run_this uses for the files of a multi-file dataset, otherwise
    1 (nctoolkit runs a command at a time in the main process).
    """
    import multiprocessing

    cores = session_info.get("cores", 1)
    cores = max(1, cores if isinstance(cores, int) else 1)
    try:
        in_worker = multiprocessing.parent_process() is not None
    except AttributeError:
        in_worker = multiprocessing.current_process().name != "MainProcess"
    return cores if in_worker else 1


def cdo_environment(command, outputs=1):
    """
    The environment to run the CDO command in: None (as nctoolkit's own), or with
    CDI_CHUNK_CACHE big enough for the chunks of its input files, where they are
    bigger than CDI's own cache. It is set only if what the caches of all of the
    command's input files could hold together fits in an eighth of the memory
    (shared between the commands that may run at once, see _concurrent). A
    CDI_CHUNK_CACHE set already is left as it is.

    The input files are the existing files among the words of the command but the
    last outputs of them (its output files: none for the likes of showlevel).
    """
    if "CDI_CHUNK_CACHE" in os.environ:
        return None
    try:
        try:
            words = shlex.split(command)
        except ValueError:
            words = command.split()
        inputs = [x for x in words[1 : len(words) - outputs] if not x.startswith("-") and os.path.isfile(x)]
        memory = _memory()
        budget = MOST_CACHE * 2 if memory is None else memory // 8
        budget = budget // _concurrent()
        # the headers are read one by one, stopping once over the budget
        big = []
        for path in dict.fromkeys(inputs):
            profile = _chunk_profile(path)
            if profile[0] > CDI_CACHE:
                big.append(profile)
                if sum(x[1] for x in big) > budget:
                    return None
        if len(big) == 0:
            return None
        needed = max(x[0] for x in big) + 1024**2
        if needed > MOST_CACHE:
            return None
        return dict(os.environ, CDI_CHUNK_CACHE=str(needed))
    except Exception:
        return None


# operators that are noticeably faster with several OpenMP threads
THREADED = re.compile(
    r"(?<=\s)-?(?:(?:gen|remap)(?:con|con2|laf|nn)|setmisstodis|gridboxmean|runmean|enspctl),"
)


def add_threads(command):
    """
    The command with -P added, if the user has set several cores and the command
    can use them. Not in a worker process, as those already share the cores
    """
    cores = session_info["cores"]
    if (
        cores > 1
        and command.startswith("cdo ")
        and " -P " not in command
        and multiprocessing.current_process().name == "MainProcess"
        and THREADED.search(command)
    ):
        return command.replace("cdo ", f"cdo -P {cores} ", 1)
    return command


def run_shell(command, extra_env=None):
    """
    Run a cdo command in its own process group and return (process, output)

    The process group is registered in session.active_cdo while it runs. If
    anything interrupts the wait (KeyboardInterrupt, an exception, or the
    SIGTERM handler via clean_all) the whole group is killed, so cdo can't
    keep running - and keep writing a temp file - after nctoolkit has stopped.
    """
    env = cdo_environment(command)
    if extra_env is not None:
        env = dict(os.environ if env is None else env, **extra_env)
    out = subprocess.Popen(
        add_threads(command),
        shell=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        env=env,
    )
    active_cdo.add(out)
    try:
        result, ignore = out.communicate()
    except BaseException:
        try:
            os.killpg(out.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
        out.wait()
        raise
    finally:
        active_cdo.discard(out)
    return out, result


def run_cdo(command=None, target=None, out_file=None, overwrite=False, precision=None):
    warned = False


    if not isinstance(precision, str):
        raise TypeError("Precision must be str")

    if precision not in ["I8", "I16", "I32", "F32", "F64", "default"]:
        raise ValueError(f"Precision - {precision} - is not valid")

    if precision in ["I8", "I16", "I32", "F32", "F64"]:
        if " -b " not in command:
            command = command.replace("cdo ", f"cdo -b {precision} ")

    # make sure the output file does not exist

    command = tidy_command(command)

    if target is None:
        raise TypeError("Target must be specified")

    start_target = target

    if out_file is None:
        if os.path.exists(command.split()[-1]):
            if overwrite is False:
                raise ValueError("Attempting to overwrite file")

    if session_info["temp_dir"] == "/tmp/":
        result = os.statvfs("/tmp/")
        result = result.f_frsize * result.f_bavail

        if result < 1 * 1e9:
            session_info["temp_dir"] == "/var/tmp/"
            if target.startswith("/tmp"):
                new_target = target.replace("/tmp/", "/var/tmp/")
                command = command.replace(target, new_target)
                target = target.replace("/tmp/", "/var/tmp/")

    if command.startswith("cdo ") is False:
        raise ValueError("The command does not start with cdo!")

    append_safe(target)

    # selections straight after the input file are fused into one select, so that
    # only what is selected is read. If select warns or fails, the command as it
    # was is run instead, so that what goes wrong is reported as it always was
    fused = command
    if session_info.get("fuse_select", True) and fuse_supported():
        fused = fuse(command)
    if fused != command:
        out, result = run_shell(fused)
        if fusion_failed(out.returncode, result):
            if os.path.exists(target):
                os.remove(target)
            out, result = run_shell(command)
        else:
            command = fused
    else:
        out, result = run_shell(command)

    # without the zstd filter CDO only logs an error, and writes uncompressed data
    if b"cdf_def_var_filter" in result:
        remove_safe(target)
        if os.path.exists(target):
            os.remove(target)
        raise ValueError(
            "CDO could not compress the file. Is its zstd filter installed? "
            "Set HDF5_PLUGIN_PATH, or use zip compression instead."
        )

    # CDO 2.6.5 cannot write a history attribute that is too long (roughly over
    # 32 KB, e.g. when merging hundreds of files). It fails with a nonsensical
    # allocation size, so retry without a history update.
    if "resizeBuf" in result.decode("utf-8") and "--no_history" not in command:
        if os.path.exists(target) and out_file is None:
            os.remove(target)
        remove_safe(target)

        new_target = temp_file("nc")
        append_safe(new_target)
        command = command.replace(target, new_target).replace(
            "cdo ", "cdo --no_history ", 1
        )
        target = new_target

        out, result = run_shell(command)

    # If it is a generic grid, it's better to not throw the CDO error which might be confusing.
    if "generic" in result.decode("utf-8").lower():
        if "unsupported" in result.decode("utf-8").lower():
            raise ValueError(
                "Dataset contains generic grids. Please fix to lonlat or curvilinear"
            )

    # this will potentially fail because of floating point precision. A quick fix to see if that is the case....
    if "Use the CDO option -b F32" in (
        result.decode("utf-8")
    ) or "not represent" in result.decode("utf-8"):
        print("Switching to 32 bit precision!")
        command_chunks = command.split(" ")

        i = 0
        change = None
        for cc in command_chunks:
            i += 1
            if "-b" == cc.strip():
                change = i
        if change is not None:
            command_chunks[change] = "32"
            command = str_flatten(command_chunks, " ")
        else:
            command = command.replace("cdo ", "cdo -b 32 ")

        if os.path.exists(target):
            if out_file is None:
                os.remove(target)
                remove_safe(target)

        new_target = temp_file("nc")
        append_safe(new_target)
        command = command.replace(target, new_target)
        target = new_target

        out, result = run_shell(command)

    if "Use the CDO option -b F32" in (result.decode("utf-8")):
        command_chunks = command.split(" ")

        i = 0
        change = None
        for cc in command_chunks:
            i += 1
            if "-b" == cc.strip():
                change = i
        if change is not None:
            command_chunks[change] = "F32"
            command = str_flatten(command_chunks, " ")
        else:
            command = command.replace("cdo ", "cdo -b F64 ")
        command

        out, result = run_shell(command)

    if out_file is not None:
        if "HDF5 library version mismatched error" in str(result):
            remove_safe(target)
            remove_safe(start_target)
            raise ValueError(
                "The HDF5 header files used to compile this application do not match "
                "the version used by the HDF5 library to which this application is "
                "linked. This is likely because of a conda problem."
            )

        if (
            str(result).startswith("b'Error")
            or ("HDF error" in str(result))
            or (out.returncode != 0)
        ):
            remove_safe(target)
            remove_safe(start_target)
            if "HDF error" in str(result):
                raise CorruptFileError(HDF_MESSAGE)
            raise ValueError(HDF_MESSAGE)
        else:
            return out_file

    # an HDF error means an input file is probably corrupt. CDO may have written part
    # of the output, so it is no longer safe and cleanup will remove it
    if "HDF error" in str(result):
        remove_safe(target)
        remove_safe(start_target)
        raise CorruptFileError(HDF_MESSAGE)

    if ("sellonlat" in command) and ("std::bad_alloc" in str(result)):
        remove_safe(target)
        remove_safe(start_target)
        raise ValueError(
            "Is the horizontal grid very large? Consider setting cdo=False in crop!"
        )

    if "cdf_put" in str(result):
        error = str(result).replace("b'", "").replace("\\n", "").replace("'", "")
        if "Numeric conversion not representable" in error:
            error = f"Processing error in CDO. Please check your dataset data types and run check on the dataset: {error}."
            raise ValueError(error)

    if "(Abort)" in str(result):
        remove_safe(target)
        remove_safe(start_target)
        error = str(result).replace("b'", "").replace("\\n", "").replace("'", "")

        text = re.compile(r"Level [0-9]* not found")
        errors = text.findall(error)
        if len(errors) > 0:
            error = errors[0]
            error = [str(int(x) + 1) for x in re.findall(r"\d+", error)]
            raise ValueError(f"None of the vertical levels supplied are available!")

        text = re.compile(r"Date between .* not found")
        errors = text.findall(error)
        if len(errors) > 0:
            error = errors[0]
            raise ValueError(
                f"Please check dates supplied to nctoolkit".replace("  ", " ")
            )

        if "gridcell_areas" in error:
            if "Cell corner coordinates missing!" in error:
                raise ValueError(
                    "CDO was uanable to calculate cell areas because cell corner coordinates are missing"
                )

        if "genbil" in error:
            if "support unstructured source grids" in error:
                raise ValueError(
                    "Unable to regrid an unstructured grid. Considering using nearest neighbour!"
                )

        if "Unsupported grid" in error:
            if "unstructured" in error.lower():
                raise ValueError("This method does not supported unstructured grids!")

        if "Too many different grids" in error:
            raise ValueError(
                "Error in internal CDO processing. Too many different grids for method. Consider subsetting to specific variables!"
            )

        text = re.compile(r"Variable >.*< not found!")
        errors = text.findall(error)
        if len(errors) > 0:
            error = errors[0]
            raise ValueError(
                f"None of the variables were found. Please check variables supplied to nctoolkit"
            )

        text = re.compile(r" Variable name .* not found!")
        errors = text.findall(error)
        if len(errors) > 0:
            error = errors[0].strip()
            raise ValueError(f"{error}! Please check variables supplied to nctoolkit")

        text = re.compile(r"File has less then [0-9]* timesteps!")
        errors = text.findall(error)
        if len(errors) > 0:
            error = errors[0]
            raise ValueError(
                f"{error}! Please check time steps supplied to nctoolkit methods"
            )

        text = re.compile(r"Grid size of the input parameter .* do not match!")
        errors = text.findall(error)
        if len(errors) > 0:
            error = errors[0]
            raise ValueError(
                f"Grid sizes are not consistent. Please check grids in datasets used in operation!"
            )

        text = re.compile(r"Season .* not found")
        errors = text.findall(error)
        if len(errors) > 0:
            error = errors[0]
            error = error.split(">")[1].split("<")[0]
            raise ValueError(
                f"The following seasons were not available: {error}. Please check season supplied to nctoolkit methods!"
            )

        text = re.compile(r"Month [0-9]* not found")
        errors = text.findall(error)
        if len(errors) > 0:
            error = errors[0]
            warnings.warn(
                f"None of the months supplied are in one of the dataset files. Please check months supplied to nctoolkit methods, if necessary!"
            )
            return None

        text = re.compile(r"month [0-9]* not found")
        errors = text.findall(error)
        if len(errors) > 0:
            error = errors[0]
            raise ValueError(
                f"None of the months supplied are in the dataset. Please check months supplied to nctoolkit methods!"
            )

        text = re.compile(r"Year [0-9]* not found")
        errors = text.findall(error)
        if len(errors) > 0:
            error = errors[0]
            raise ValueError(
                f"None of the years are available. Please check years supplied to nctoolkit methods!"
            )

        text = re.compile(r"Day [0-9]* not found")
        errors = text.findall(error)
        if len(errors) > 0:
            error = errors[0]
            raise ValueError(
                f"None of the days supplied are available. Please check days supplied to nctoolkit methods!"
            )

        text = re.compile(r"Timestep [0-9]* not found")
        errors = text.findall(error)
        if len(errors) > 0:
            error = errors[0]
            error = [str(int(x) - 1) for x in re.findall(r"\d+", error)]
            error = ",".join(error)
            error = "The following timesteps do not exist: " + error
            raise ValueError(
                f"{error}! Please check time steps supplied to nctoolkit methods"
            )

        raise ValueError(
            str(result).replace("b'", "").replace("\\n", "").replace("'", "")
        )

    if "HDF5 library version mismatched error" in str(result):
        raise ValueError(
            "The HDF5 header files used to compile this application do not match "
            "the version used by the HDF5 library to which this application is "
            "linked. This is likely because of a conda problem."
        )

    if (
        (str(result).startswith("b'Error"))
        or ("HDF error" in str(result))
        or (out.returncode != 0)
    ):
        if target.startswith("/tmp/"):
            new_target = target.replace("/tmp/", "/var/tmp/")
            command = command.replace(target, new_target)
            target = new_target
            append_safe(target)

            out, result1 = run_shell(command)
            if (
                (str(result1).startswith("b'Error"))
                or ("HDF error" in str(result1))
                or (out.returncode != 0)
            ):
                if "Too many open files" in str(result1):
                    remove_safe(target)
                    remove_safe(start_target)
                    raise ValueError(
                        "There are too many open files in CDO. Check the files "
                        "your OS allows to be open simultaneously in the Bourne "
                        "shell with 'ulimit -n'"
                    )
                else:
                    remove_safe(target)
                    remove_safe(start_target)

                    if (
                        "Error (cdf_put_vara_double): NetCDF: Numeric conversion not representable"
                        in str(result)
                    ):
                        raise ValueError(
                            "CDO error: Error (cdf_put_vara_double): NetCDF: Numeric conversion not representable. Tip: Consider changing numerical precision using set_precision or check if missing values are incorrectly set to large actual values!"
                        )

                    raise ValueError(
                        str(result1)
                        .replace("b'", "")
                        .replace("\\n", "")
                        .replace("'", "")
                    )

    if os.path.exists(target) is False:
        remove_safe(target)
        remove_safe(target)
        raise ValueError(f"{command} was not successful. Check output")

    session_info["latest_size"] = os.path.getsize(target)

    sel_year = []
    sel_day = []
    sel_month = []
    sel_level = []
    sel_timestep = []
    sel_hour = []
    sel_var = []

    drop_warnings = []


    with warnings.catch_warnings(record=True) as w:

        for x in result.decode("utf-8").lower().split("\n"):
            warned = False
            ignore = False

            text = re.compile("delete \(warning\): month >[0-9]*< not found!")
            errors = text.findall(x)
            if len(errors) > 0:
                for y in errors:
                    for z in re.findall(r"\d+", y):
                        drop_warnings.append(z)
                        ignore = True

            if "selyear" in x:
                text = re.compile("selyear \\(warning\\): year [0-9]* not found")
                all_text = text.findall(x)
                if len(all_text) > 0:
                    for tt in all_text:
                        sel_year.append(int(re.findall(r"\d+", all_text[0])[0]))
                    ignore = True

            if "selhour" in x:
                text = re.compile("selhour \\(warning\\): hour [0-9]* not found")
                all_text = text.findall(x)
                if len(all_text) > 0:
                    for tt in all_text:
                        sel_hour.append(int(re.findall(r"\d+", all_text[0])[0]))
                    ignore = True

            if "selday" in x:
                text = re.compile("selday \\(warning\\): day [0-9]* not found")
                all_text = text.findall(x)
                if len(all_text) > 0:
                    for tt in all_text:
                        sel_day.append(int(re.findall(r"\d+", all_text[0])[0]))
                    ignore = True

            if "seltimestep" in x:
                text = re.compile(
                    "seltimestep \\(warning\\): timesteps [0-9]*-[0-9]* not found"
                )
                all_text = text.findall(x.replace("  ", " "))
                if len(all_text) > 0:
                    for tt in all_text:
                        tt_range = range(
                            int(re.findall(r"\d+", all_text[0])[0]) - 1,
                            int(re.findall(r"\d+", all_text[0])[1]),
                        )
                        tt_range = list(tt_range)
                        sel_timestep += tt_range
                    ignore = True

            if "sellevel" in x:
                text = re.compile("sellevel \\(warning\\): level [0-9]* not found")
                all_text = text.findall(x)
                if len(all_text) > 0:
                    for tt in all_text:
                        sel_level.append(int(re.findall(r"\d+", all_text[0])[0]))
                    ignore = True
            if "grid latitudes differ" in x:
                warnings.warn(
                    message="Grid latitudes differ in operation. Check if this is acceptable!"
                )
                ignore = True

            if "grid longitudes differ" in x:
                warnings.warn(
                    message="Grid longitudes differ in operation. Check if this is acceptable!"
                )
                ignore = True

            if "found more than one time variable, skipped variable" in x:
                message = x.split("found more than one time variable, skipped variable ")[
                    1
                ].replace("!", "")
                warnings.warn(
                    message=f"CDO found more than one time variable. Only one is allowed. {message} was skipped"
                )
                ignore = True

            if "Using constant grid cell area weights!" in x:
                warnings.warn(
                    message="Using constant grid cell area weights! If you need weighted cell areas, please fix the dataset grid!"
                )
                ignore = True

            if "selmonth" in x:
                text = re.compile("selmonth \\(warning\\): month [0-9]* not found")
                all_text = text.findall(x)
                if len(all_text) > 0:
                    for tt in all_text:
                        sel_month.append(int(re.findall(r"\d+", all_text[0])[0]))
                    ignore = True
            if "warning" in x:
                text = re.compile("variable name .* not found")
                if len(text.findall(x)) > 0:
                    for y in text.findall(x):
                        sel_var.append(y.split("variable name ")[1].split(" ")[0])
                    ignore = True

            if not ignore:
                if "warning" in x and "vertmean" in x:
                    if "layer bounds not available, using constant vertical weights" in x:
                        warnings.warn(
                            "Layer bounds not available in netCDF file, using constant vertical weights for vertical mean"
                        )
                        warned = True

                if "warning" in x:
                    if (
                        "Grid cell bounds not available, using constant grid cell area weights"
                        in x
                    ):
                        warnings.warn(
                            "CDO warning: Grid cell bounds not available, using constant grid cell area weights for operation"
                        )
                        warned = True

                if "warning" in x:
                    if (
                        "Computation of grid cell area weights failed, grid cell center and bounds coordinates missing"
                        in x
                    ):
                        warnings.warn(
                            "CDO warning: Computation of grid cell area weights failed, grid cell center and bounds coordinates missing from netCDF"
                        )
                        warned = True
                if "warning" in x:
                    if (
                        "fldmean (warning): grid cell bounds not available, using constant grid cell area weights"
                        in x
                    ):
                        warnings.warn(
                            "Grid cell bounds are not available. Constant grid cell weights are used for spatial mean!"
                        )
                        warned = True
                if "warning" in x:
                    text = re.compile(
                        "unknown units \[.*\] supplied for grid cell corner .*; proceeding assuming .*!"
                    )
                    text_find = text.findall(x)
                    if len(text_find) > 0:
                        message = text_find[0]
                        message = "Warning for grid area calculations: " + message
                        warnings.warn(message)
                        warned = True

                    text = re.compile("delete \(warning\): timestep .* not found")
                    text_find = text.findall(x)
                    if len(text_find) > 0:
                        message = text_find[0]
                        message = "Warning: attempting to drop non-existent timesteps!"
                        warnings.warn(message)
                        warned = True

                ## Unsupported array structure message
                if "unsupported" in x and "skipped variable" in x:
                    text = re.compile("skipped variable .*!")
                    bad_var = text.findall(x)[0].split(" ")[2].replace("!", "")
                    message = f"This variable's structure is not supported by CDO: {bad_var}. Full CDO warning: {x}"
                    warnings.warn(message)
                    warned = True

                if "warning" in x:
                    if "day 29feb not found" in x:
                        warnings.warn("No leap years found in data!")
                        warned = True

                text = re.compile(
                    "grids have different types! first grid: .*; second grid: .*"
                )
                checks = text.findall(x)
                if len(checks) > 0:
                    i_out = checks[0].replace("grids have", "Grids have")
                    warnings.warn(i_out)
                    warned = True

                if "warning" in x:
                    if "input parameters have different levels!" in x:
                        warnings.warn("Input parameters have different levels!")
                        warned = True

                if not warned:
                    if "arning" in x:
                        warnings.warn(f"CDO warning: {x}")
        if len(drop_warnings) > 0:
            message = ",".join(drop_warnings)
            message = f"The following months do not exist in the dataset: {message}"
            warnings.warn(message)

        if len(sel_timestep) > 0:
            len_sel = len(sel_timestep)
            # first, figure out if this is a timestep range
            if set(range(min(sel_timestep), max(sel_timestep) + 1)) == set(sel_timestep):
                sel_timestep = [x for x in sel_timestep]
                if len(sel_timestep) > 1:
                    sel_timestep = str(min(sel_timestep)) + "-" + str(max(sel_timestep))
                else:
                    sel_timestep = str(sel_timestep[0])
            else:
                sel_timestep = ",".join([str(x) for x in sel_timestep])
            if len_sel > 1:
                message = f"{len_sel} timesteps were missing in the dataset: {sel_timestep}"
            else:
                message = (
                    f"The following timestep was missing in the dataset: {sel_timestep}"
                )
            warnings.warn(message=message)

        if len(sel_level) > 0:
            len_sel = len(sel_level)
            # first, figure out if this is a level range
            if set(range(min(sel_level), max(sel_level) + 1)) == set(sel_level):
                if len(sel_level) > 1:
                    sel_level = str(min(sel_level)) + "-" + str(max(sel_level))
                else:
                    sel_level = str(sel_level[0])
            else:
                sel_level = ",".join([str(x) for x in sel_level])
            if len_sel > 1:
                message = f"{len_sel} levels were missing in the dataset: {sel_level}"
            else:
                message = f"The following level was missing in the dataset: {sel_level}"
            warnings.warn(message=message)

        if len(sel_day) > 0:
            len_sel = len(sel_day)
            # first, figure out if this is a day range
            if set(range(min(sel_day), max(sel_day) + 1)) == set(sel_day):
                if len(sel_day) > 1:
                    sel_day = str(min(sel_day)) + "-" + str(max(sel_day))
                else:
                    sel_day = str(sel_day[0])
            else:
                sel_day = ",".join([str(x) for x in sel_day])
            if len_sel > 1:
                message = f"{len_sel} days were missing in the dataset: {sel_day}"
            else:
                message = f"The following day was missing in the dataset: {sel_day}"
            warnings.warn(message=message)

        if len(sel_hour) > 0:
            len_sel = len(sel_hour)
            # first, figure out if this is a hour range
            if set(range(min(sel_hour), max(sel_hour) + 1)) == set(sel_hour):
                if len(sel_hour) > 1:
                    sel_hour = str(min(sel_hour)) + "-" + str(max(sel_hour))
                else:
                    sel_hour = str(sel_hour[0])
            else:
                sel_hour = ",".join([str(x) for x in sel_hour])
            if len_sel > 1:
                message = f"{len_sel} hours were missing in the dataset: {sel_hour}"
            else:
                message = f"The following hour was missing in the dataset: {sel_hour}"
            warnings.warn(message=message)
        if len(sel_var) > 0:
            sel_var = ",".join(sel_var)
            message = f"The following variables were missing in the dataset: {sel_var}"
            warnings.warn(message)

        if len(sel_year) > 0:
            len_sel = len(sel_year)
            # first, figure out if this is a year range
            if set(range(min(sel_year), max(sel_year) + 1)) == set(sel_year):
                if len(sel_year) > 1:
                    sel_year = str(min(sel_year)) + "-" + str(max(sel_year))
                else:
                    sel_year = str(sel_year[0])
            else:
                sel_year = ",".join([str(x) for x in sel_year])
            if len_sel > 1:
                message = f"{len_sel} years were missing in the dataset: {sel_year}"
            else:
                message = f"The following year was missing in the dataset: {sel_year}"
            warnings.warn(message=message)

        if len(sel_month) > 0:
            len_sel = len(sel_month)
            # first, figure out if this is a month range
            if set(range(min(sel_month), max(sel_month) + 1)) == set(sel_month):
                if len(sel_month) > 1:
                    sel_month = str(min(sel_month)) + "-" + str(max(sel_month))
                else:
                    sel_month = str(sel_month[0])
            else:
                sel_month = ",".join([str(x) for x in sel_month])
            if len_sel > 1:
                message = f"{len_sel} months were missing in the dataset: {sel_month}"
            else:
                message = f"The following month was missing in the dataset: {sel_month}"
            warnings.warn(message=message)
        #remap weights from /tmp/nctoolkit_rwi_brtnahgznctoolkittmpqwadyf2y.nc not used, lonlat (984x582) grid with mask (407783) not found!
        # detect regex pattern, based on above
        
    for ww in w:
        item = (ww.category, str(ww.message))
        if item not in session_warnings:
            if ignore_warning(item[1]) is False:
                session_warnings.append(item)

    return target
