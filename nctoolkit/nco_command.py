import copy
import warnings

from nctoolkit.cleanup import cleanup
from nctoolkit.flatten import str_flatten
from nctoolkit.runthis import (
    run_nco,
    run_file,
    drop_corrupt,
    drop_unreadable,
    is_corrupt_member,
)
from nctoolkit.runners import CorruptFileError
from nctoolkit.temp_file import temp_file
from nctoolkit.session import (
    remove_safe,
    session_info,
    append_safe,
    get_safe,
    fork_pool,
)


def nco_command(self, command=None, ensemble=False):
    """
    Apply an nco command

    Parameters
    -------------
    command : string
        nco command to call. This must be of a form such that
        "nco {command} infile outfile" will run.
    ensemble : boolean
        Set to True if you want the command to take all of the files as input.
        This is useful for ensemble methods.

    Examples
    -------------
    Select a variable from a file
    >>> ds.nco_command("ncks -v tas")
    """

    self.run()

    if len(self) == 1:
        ensemble = False

    cores = session_info["cores"]


    # First, check that the command is valid
    if command is None:
        raise ValueError("Please supply a command")

    if not isinstance(command, str):
        raise TypeError("Command supplied is not a str")

    if (
        command.startswith("ncea ")
        or command.startswith("ncwa ")
        or command.startswith("ncra ")
        or command.startswith("ncap ")
        or command.startswith("ncap2 ")
        or command.startswith("ncks ")
        or command.startswith("ncrename ")
        or command.startswith("ncatted")
    ) is False:
        raise ValueError("This is not a valid NCO command")
    new_files = []
    new_commands = []

    target_list = []
    corrupt = []

    if (ensemble is False) or (len(self) == 1):
        if cores > 1:
            targets = []
            try:
                with fork_pool(cores) as pool:
                    results = []
                    for ff in self:
                        target = temp_file(".nc")

                        append_safe(target)
                        targets.append(target)

                        the_command = f"{command} {ff} {target}"
                        the_command = the_command.replace("  ", " ")

                        results.append(
                            pool.apply_async(run_nco, [the_command, target])
                        )
                        new_commands.append(the_command)

                    for ff, target, the_command, v in zip(
                        self, list(targets), list(new_commands), results
                    ):
                        try:
                            target_list.append(v.get())
                        except CorruptFileError:
                            if not is_corrupt_member(self, ff):
                                raise
                            corrupt.append(ff)
                            remove_safe(target)
                            new_commands.remove(the_command)
            except BaseException:
                for target in targets:
                    remove_safe(target)
                raise

        else:
            for ff in self:
                target = temp_file(".nc")
                append_safe(target)

                the_command = f"{command} {ff} {target}"
                the_command = the_command.replace("  ", " ")

                try:
                    result = run_file(self, ff, the_command, target, corrupt, nco=True)
                except BaseException:
                    # target is no longer needed, nor is anything named after it,
                    # such as the temp files NCO leaves when it fails
                    remove_safe(target)
                    raise
                if result is None:
                    remove_safe(target)
                    continue
                target = result

                new_files.append(target)
                new_commands.append(the_command)

    else:
        target = temp_file(".nc")
        append_safe(target)

        files = str_flatten(self.current, " ")

        the_command = f"{command} {files} {target}"
        the_command = the_command.replace("  ", " ")

        # if this fails because files cannot be read, drop them and run it again
        try:
            target = run_nco(the_command, target=target)
        except CorruptFileError:
            remove_safe(target)
            if not drop_unreadable(self, "NCO"):
                raise
            return nco_command(self, command, ensemble=ensemble)

        new_files.append(target)
        new_commands.append(the_command)

    drop_corrupt(self, corrupt, "NCO")

    if cores == 1 or ensemble:
        self.current = new_files

        while True:
            removed = 0
            for ff in new_files:
                if len([x for x in get_safe() if x == ff]) > 1:
                    remove_safe(ff)
                    removed += 1
            if removed == 0:
                break

        for cc in new_commands:
            self.history.append(cc)
        # self.history.append(command)
        self._hold_history = copy.deepcopy(self.history)

    if cores > 1 and ensemble is False:
        self.current = copy.deepcopy(target_list)
        for cc in new_commands:
            self.history.append(cc)
        self._hold_history = copy.deepcopy(self.history)

        while True:
            removed = 0
            for ff in target_list:
                if len([x for x in get_safe() if x == ff]) > 1:
                    remove_safe(ff)
                    removed += 1
            if removed == 0:
                break

    self.disk_clean()
    cleanup()
