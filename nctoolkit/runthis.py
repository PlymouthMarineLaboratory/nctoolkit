import copy
import os
import re
import subprocess
import warnings
from unittest.mock import patch

import signal

from nctoolkit.cleanup import cleanup
from nctoolkit.flatten import str_flatten
from nctoolkit.grids import netcdf_names
from nctoolkit.utils import cdo_at_least
from nctoolkit.session import (
    session_info,
    append_safe,
    remove_safe,
    get_protected,
    replay_warnings,
    mp,
)
from nctoolkit.temp_file import temp_file

from nctoolkit.show import nc_variables
from nctoolkit.runners import (
    run_cdo,
    tidy_command,
    run_nco,
    CorruptFileError,
    unreadable,
    hdf_message,
    HDF_HOW,
)


def ignore_warning(x):
    """
    Parameters
    -------------
    x: str
        Warning message

        Returns
        -------------
        True if the warning should be ignored
        False if the warning should not be ignored
    """
    if "None of the points are contained" in x:
        return True
    if "0 as the fill value" in x:
        return True
    if "found more than one time variabl" in x:
        return True
    if "coordinates variable time" in x and "be assigned" in x:
        return True
    return False

def tidy_name_1(x, lower = False):
    """
    A function to create a better name for tables etc.

    """

    if "flux" in x.lower():
        if lower:
            return "air-sea CO2 flux"
        else:
            return "Air-sea CO2 flux"

    if "pco2" in x.lower():
        return "pCO2"
    if "sst" in x.lower():
        return "SST"
    if "nitrate" in x.lower():
        if lower:
            return "nitrate"
        else:
            return "Nitrate"
    if "poc" in x.lower():
        return "POC"
    if x.lower() == "doc":
        return "DOC" 
    if x.lower() == "ph":
        return "pH"
    if lower:
        return x.lower()
    else:
        return x.title()
# vectorize the function
def tidy_name(x, lower = False):
    if isinstance(x, str):
        x = [x]
    out = [tidy_name_1(xx, lower = lower) for xx in x]
        # sort
    out = sorted(out)
    out = list_to_string(out)
    return out


def tidy_warnings(w):
    # A function to tidy up the warnings
    out_warnings = []
    for x in w:
        x_message = str(x.message)
        bad = True
        bad = ignore_warning(x_message) is False
        if bad:
            out_warnings.append(x_message)
    for ww in out_warnings:
        warnings.warn(ww)



def file_size(file_path):
    """
    A function to return file size
    """
    if os.path.isfile(file_path):
        file_info = os.stat(file_path)
        return file_info.st_size


class _RunAgain(Exception):
    """
    Raised in run_this once corrupt files are dropped from the dataset, to run the
    command again (outside its try, so a failure then resets the dataset only once)
    """


# Corrupt files in multi-file datasets. A command that fails with an HDF error
# (CorruptFileError) because a file of the dataset cannot be read does not stop the
# processing: the file is dropped from the dataset, with a warning naming it.
# Methods running a command on each file use run_file and then drop_corrupt;
# methods running one command on every file use drop_unreadable.


def is_corrupt_member(self, ff):
    """
    A command for the file ff of the dataset failed with an HDF error. Is ff a file
    of a multi-file dataset that cannot be read, and so to be dropped? If not, the
    error is to be raised: the dataset has only one file, or the error is not ff's
    fault (e.g. it comes from another file used in the command)
    """
    return len(self) > 1 and unreadable(ff)


def run_file(self, ff, command, target, corrupt, nco=False):
    """
    Run the CDO (or NCO, if nco) command for the file ff of the dataset, writing to
    target. Returns the output file, or None if ff cannot be read, which is then
    appended to corrupt (to be passed to drop_corrupt once all files have run)
    """
    try:
        if nco:
            return run_nco(command, target)
        return run_cdo(command, target, precision=self._precision)
    except CorruptFileError:
        if not is_corrupt_member(self, ff):
            raise
        corrupt.append(ff)
        return None


def drop_corrupt(self, corrupt, tool="CDO"):
    """
    A command was run on each file of the dataset, and the files in corrupt could
    not be read by tool (see HDF_HOW). Raise an error if that is every file.
    Otherwise remove them from the dataset's starting files, so that reset does not
    bring them back, and warn which files they were. The caller sets the dataset's
    files to the outputs for the others.
    """
    if len(corrupt) == 0:
        return None
    n_before = len(self)
    if len(corrupt) == n_before:
        raise CorruptFileError(
            f"{hdf_message(tool)}. Every file in the dataset appears to be corrupt: "
            f"{', '.join(corrupt)}"
        )
    self._start = [x for x in self._start if x not in corrupt]
    warnings.warn(
        f"The following files appear to be corrupt (HDF error {HDF_HOW[tool]}) and "
        f"were removed from the dataset: {', '.join(corrupt)}. "
        f"{n_before - len(corrupt)} of {n_before} files remain. Check files using "
        "the is_corrupt method."
    )


def drop_unreadable(self, tool="CDO"):
    """
    A command reading every file of the dataset failed with an HDF error. Find the
    files that cannot be read and drop them from the dataset (see drop_corrupt), so
    that the command can be run again on the others. Returns False, and changes
    nothing, if none can be dropped: the error is then to be raised.
    """
    if len(self) < 2:
        return False
    files = list(self.current)
    bad = [ff for ff in files if unreadable(ff)]
    if len(bad) == 0:
        return False
    drop_corrupt(self, bad, tool)
    self.current = [ff for ff in files if ff not in bad]
    return True


# pool = mp.get_context('fork').Pool(1)


def warn_dropped(files, merged):
    """
    Warn about variables that were left out of a merge, as they are not in all files
    """
    # reading the names with netCDF4 is cheap, so CDO is only asked if it must be
    try:
        names = set()
        for ff in files:
            names |= set(netcdf_names(ff))
        if names <= set(netcdf_names(merged)):
            return None
    except OSError:
        pass

    names = set()
    for ff in files:
        names |= set(nc_variables(ff))
    removed = sorted(names - set(nc_variables(merged)))
    if removed:
        warnings.warn(
            "The following variables are not in all files, so were ignored when "
            f"merging: {','.join(removed)}"
        )


def run_this(os_command, self, output="one", out_file=None, suppress=False):
    from tqdm import tqdm

    if len(self) == 0:
        raise ValueError("Failure do to empty dataset!")

    self._ncommands += 1

    # the command as given, to run it again if corrupt files are dropped
    orig_command = os_command

    cores = session_info["cores"]
    pool = None

    # if len(self) == 1:
    #     if cores > 1:
    #         os_command = os_command.replace("cdo ", f"cdo -P {cores} ")

    if len(self) == 1:
        output = "ensemble"

    if self._execute is False:
        if len(self._hold_history) == len(self.history):
            self.history.append(os_command)
        else:
            self.history[-1] = os_command + " " + self.history[-1].replace("cdo ", " ")
            self.history[-1] = self.history[-1].replace("  ", " ")
    try:
        if self._execute:
            if ((output == "ensemble") and (len(self) > 1)) or (
                (output == "ensemble") and (len(self) == 1)
            ):
                new_history = copy.deepcopy(self._hold_history)

                if len(self) == 1:
                    cores = 1
                file_list = self.current

                if len(self.history) > len(self._hold_history):
                    os_command = f'{os_command} {self.history[-1].replace("cdo ", " ")}'
                    os_command = os_command.replace("  ", " ")

                if cores > 1:
                    pool = mp.get_context('fork').Pool(cores)

                    target_list = []
                    results = dict()
                else:
                    target_list = []

                # files CDO could not read (HDF error), and the command for each file
                corrupt = []
                commands = dict()

                progress_bar = False
                pbar = None

                if self._thredds is False:
                    if self.size["Number of files in ensemble"] >= 12:
                        if self.size["Ensemble size"].split(" ")[1] == "GB":
                            if float(self.size["Ensemble size"].split(" ")[0]) > 12:
                                progress_bar = True

                if session_info["progress"] == "off":
                    progress_bar = False

                if session_info["progress"] == "on" and len(self) > 1:
                    progress_bar = True

                if cores == 1:
                    if progress_bar:
                        if session_info["progress"] == "on":
                            if not suppress:
                                print("Processing ensemble! In progress:")
                        else:
                            if not suppress:
                                print("Processing large ensemble! In progress")
                        if not suppress:
                            pbar = tqdm(total=len(file_list), position=0, leave=True)

                for ff in file_list:
                    ff_command = os_command

                    ff_command = f"{ff_command} {ff} "
                    if "infile09178" in ff_command:
                        ff_command = " ".join(ff_command.split(" ")[:-2])
                        ff_command = ff_command.replace("infile09178", ff)

                    target = temp_file("nc")

                    if out_file is not None:
                        target = out_file

                    ff_command = f"{ff_command} {target}"
                    ff_command = ff_command.replace("  ", " ")
                    if " --sortname " in os_command:
                        os_command = os_command.replace(" --sortname ", " ")
                        os_command = os_command.replace("cdo  ", "cdo --sortname ")

                    if "reduce_dim" in ff_command:
                        ff_command = (
                            ff_command.replace("reduce_dim", "")
                            .replace(" - ", " ")
                            .replace(" -- ", " ")
                        )
                        ff_command = ff_command.replace("cdo ", "cdo --reduce_dim ")

                    ff_command = tidy_command(ff_command)

                    zip_copy = False
                    if self._zip and self._ncommands == 1:
                        zip_copy = True

                    format_it = False
                    if self._format is not None:
                        format_it = True
                        if self._ncommands == 1:
                            ff_command = ff_command.replace(
                                "cdo ", f"cdo -f {self._format} copy "
                            )
                        else:
                            ff_command = ff_command.replace(
                                "cdo ", f"cdo -f {self._format} "
                            )
                    ff_command = ff_command.replace(
                        "cdo ", f"cdo {self._align} "
                    ).replace("  ", " ")

                    if self._zip and zip_copy and format_it is False:
                        ff_command = ff_command.replace("cdo ", "cdo -z zip copy ")
                        # find any -b F32 type commands and move them to before the -z zip copy
                        # use regex for this
                        match = re.search(r"-b\s+\w+", ff_command)
                        if match:
                            bit_command = match.group(0)
                            ff_command = ff_command.replace(bit_command, "")
                            ff_command = ff_command.replace(
                                "cdo -z zip copy ", f"cdo {bit_command} -z zip copy "
                            )
                    else:
                        if self._zip:
                            ff_command = ff_command.replace("cdo ", "cdo -z zip ")

                    #if session_info["cores"] > 1:
                    #    if len(self) == 1:
                    #        ff_command = ff_command.replace("cdo ", f"cdo -P {session_info['cores']} ")
                    new_history.append(ff_command)
                    commands[ff] = ff_command

                    #warnings.simplefilter("ignore")

                    #with patch('sys.warnoptions', []):


                    if cores > 1:
                        temp = pool.apply_async(
                            run_cdo,
                            [ff_command, target, out_file, False, self._precision],
                        )

                        results[ff] = temp
                    else:
                        try:
                            target = run_cdo(
                                ff_command, target, out_file, precision=self._precision
                            )
                            target_list.append(target)
                        except CorruptFileError:
                            # drop the file only if it is the file that cannot be
                            # read, not e.g. another dataset used in the command
                            if not is_corrupt_member(self, ff):
                                raise
                            corrupt.append(ff)
                            new_history.remove(ff_command)
                        if progress_bar:
                           if not suppress:
                               pbar.update(1)

                # finish the progress bar, so that warnings come after it
                if pbar is not None:
                    pbar.close()

                if cores > 1:
                    #with patch('sys.warnoptions', []):
                    #with warnings.catch_warnings(record=True) as w:
                    if progress_bar:
                        if session_info["progress"] == "on":
                            if not suppress:
                                print("Processing ensemble. In progress:")
                    else:
                        if not suppress:
                            print("Processing a large ensemble. In progress:")
                    if not suppress:
                        pbar = tqdm(total=len(file_list), position=0, leave=True)
                    for k, v in results.items():
                        try:
                            target_list.append(v.get())
                        except CorruptFileError:
                            if not is_corrupt_member(self, k):
                                raise
                            corrupt.append(k)
                            new_history.remove(commands[k])
                        if progress_bar:
                            if not suppress:
                                pbar.update(1)
                    if pbar is not None:
                        pbar.close()
                    pool.close()
                    pool.join()
                    pool = None
                    replay_warnings()

                drop_corrupt(self, corrupt)

                self.history = copy.deepcopy(new_history)
                self.current = copy.deepcopy(target_list)
                self.current = [x for x in self.current if x is not None]

                if cores == 1 or session_info["parallel"]:
                    for ff in target_list:
                        remove_safe(ff)

                self.disk_clean()

                cleanup()

                self._hold_history = copy.deepcopy(self.history)

                self._zip = False

                self._ncommands = 0

                self._format = None

                replay_warnings()

                return None


            if ((output == "one") and (len(self) > 1)) or self._zip is False:
                new_history = copy.deepcopy(self._hold_history)

                if len(self.history) > len(self._hold_history):
                    os_command = f'{os_command} {self.history[-1].replace("cdo ", " ")}'
                    os_command = os_command.replace("  ", " ")

                # ensure there is sufficient space in /tmp if it is to be used
                all_sizes = 0

                for ff in self:
                    if file_size(ff) is not None:
                        all_sizes += file_size(ff)

                if session_info["temp_dir"] == "/tmp/":
                    result = os.statvfs("/tmp/")
                    result = result.f_frsize * result.f_bavail

                    if result < (2 * all_sizes):
                        session_info["temp_dir"] = "/var/tmp/"

                target = temp_file("nc")

                if out_file is not None:
                    target = out_file

                os_command = (
                    os_command + " [ " + str_flatten(self.current, " ") + " ] " + target
                )

                zip_copy = False
                if self._zip and self._ncommands == 1:
                    zip_copy = True

                format_it = False

                if self._format is not None:
                    format_it = True
                    if self._ncommands == 1:
                        os_command = os_command.replace(
                            "cdo ", f"cdo -f {self._format} copy "
                        )
                    else:
                        os_command = os_command.replace(
                            "cdo ", f"cdo -f {self._format} "
                        )

                if self._zip and zip_copy and format_it is False:
                    os_command = os_command.replace("cdo ", "cdo -z zip copy ")
                else:
                    if self._zip:
                        os_command = os_command.replace("cdo ", "cdo -z zip ")

                if "infile09178" in os_command:
                    os_command = os_command.replace(ff, "")
                    os_command = os_command.replace("infile09178", ff)

                os_command = tidy_command(os_command)

                os_command = os_command.replace("cdo ", f"cdo {self._align} ").replace(
                    "  ", " "
                )

                try:
                    if "-mergetime " in os_command and cdo_at_least("2.4.1"):
                        # merge the variables in every file, in one step
                        os_command = os_command.replace(
                            "-mergetime ", "-mergetime,names=intersect "
                        )
                        target = run_cdo(
                            os_command, target, out_file, precision=self._precision
                        )
                        warn_dropped(self.current, target)
                    elif "mergetime" in os_command:
                        try:
                            target = run_cdo(
                                os_command, target, out_file, precision=self._precision
                            )
                        except CorruptFileError:
                            raise
                        except:
                            var_list = []
                            var_com = []

                            for ff in self:
                                var_list += nc_variables(ff)
                                var_com.append(nc_variables(ff))
                            new_list = []

                            for var in set(var_list):
                                if len(var_com) == len([x for x in var_com if var in x]):
                                    new_list.append(var)
                            if True:
                                f_list = ",".join(new_list)
                                os_command = os_command.replace(
                                    "-mergetime ", f'-mergetime -apply,"-selname,{f_list}" '
                                )

                                removed = ",".join(
                                    [x for x in set(var_list) if x not in new_list]
                                )
                                if len([x for x in set(var_list) if x not in new_list]) > 0:
                                    warnings.warn(
                                        f"The following variables are not in all files, so were ignored when merging: {removed}"
                                    )
                            
                                target = run_cdo(
                                    os_command, target, out_file, precision=self._precision
                                )
                    else:
                        target = run_cdo(
                            os_command, target, out_file, precision=self._precision
                        )
                except CorruptFileError:
                    # one command reads every file, so drop the files that cannot be
                    # read and run the command again on the rest
                    if not drop_unreadable(self):
                        raise
                    raise _RunAgain()
                replay_warnings()

                remove_safe(target)

                self.current = target

                self.history = new_history
                self.history.append(os_command)

                self.disk_clean()

                cleanup()

                self._hold_history = copy.deepcopy(self.history)

                self._zip = False
                self._ncommands = 0

                self._format = None
    except _RunAgain:
        self._ncommands -= 1
        return run_this(
            orig_command, self, output=output, out_file=out_file, suppress=suppress
        )
    except Exception as e:
        if pool is not None:
            pool.terminate()
            pool.join()
            pool = None
        self.reset()
        raise ValueError(e)
    finally:
        # anything not handled above (e.g. KeyboardInterrupt) must not leave
        # the pool to the garbage collector
        if pool is not None:
            pool.terminate()
            pool.join()
