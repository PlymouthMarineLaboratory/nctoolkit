import os
import copy
import re

from nctoolkit.chunks import check_chunks, write_chunked
from nctoolkit.cleanup import cleanup
from nctoolkit.runthis import run_this, run_cdo
from nctoolkit.session import remove_safe


def _compression(zip):
    """
    The CDO options for the compression asked for in to_nc
    """
    if zip is True:
        return "-z zip_1"
    if not zip:
        return ""
    if isinstance(zip, int) and 1 <= zip <= 9:
        return f"-z zip_{zip}"
    if isinstance(zip, str):
        if re.fullmatch("zip_[1-9]", zip):
            return f"-z {zip}"
        if re.fullmatch("zstd(_([1-9]|1[0-9]))?", zip):
            level = zip if "_" in zip else "zstd_3"
            return f"-z {level} --shuffle"
    raise ValueError(f"zip={zip!r} is not valid")


def to_nc(self, out, zip=True, overwrite=False, chunks=None, **kwargs):
    """
    to_nc: Save a dataset to a named file.

    This will only work with single file datasets.

    Parameters
    -------------
    out : str
        Output file name.
    zip : boolean, int or str
        True (the default) compresses the file with zip level 1, which is much faster
        than higher levels and gives files only a little bigger. False does not
        compress. An integer from 1 to 9 sets the zip level. "zstd" (or "zstd_1" to
        "zstd_19") uses Zstandard compression, which is faster again, but the file can
        only be read where the zstd HDF5 filter is installed.
    overwrite : boolean
        If out file exists, do you want to overwrite it? Default is False.
    chunks : dict
        Chunk sizes to use in the file. The keys are the names of dimensions, and the values are the
        number of cells in each chunk, or -1 for the whole dimension. For dimensions not supplied,
        chunks have one time step and are not split in any other way. Not set by default, which lets CDO
        choose. This needs space for an uncompressed copy of the data in the temporary directory.
    **kwargs : kwargs
        Optional arguments to be sent to subset.

    Examples
    ------------
    If you want to export a dataset to a netCDF file, do the following:

        >>> ds.to_nc("out.nc")

    By default this file will be zipped. If you do not want it zipped, do this:

        >>> ds.to_nc("out.nc", zip = False)

    By default this cannot overwrite files. If the output file exists, do the following:

        >>> ds.to_nc("out.nc", overwrite = True)

    If you only want to export a subset of the data, you can use optional arguments that will be sent to subset.
    For example, if you only wanted the year 2000, you would do this:

        >>> ds.to_nc("out.nc", year = 2000)

    Files are read fastest when their chunks match how they are read. If you want to extract time series from
    a file, you could store all time steps together, in chunks of 20 by 20 grid cells:

        >>> ds.to_nc("out.nc", chunks = {"time": -1, "lat": 20, "lon": 20})

    """

    # out may have ~ in it, which may need fixing

    out = os.path.expanduser(out)

    compression = _compression(zip)

    if chunks is not None:
        check_chunks(chunks)
        if self._format in ["nc", "nc1", "nc2", "nc5"]:
            raise ValueError(f'Files with the format "{self._format}" do not have chunks. Please use "nc4"')

    if len(self) == 0:
        raise ValueError("You cannot save an empty dataset!")

    if os.path.basename(out) != out:
        out_dir = os.path.dirname(out)
        if os.path.exists(out_dir) is False:
            raise ValueError(f"{out_dir} does not exist!")

    # Figure out if it is possible to write the file, i.e. if a dataset is still an
    # ensemble, you cannot write.
    ff = copy.deepcopy(self.current)
    write = False

    if len(self) == 1:
        write = True

    if self._merged:
        write = True

    if write is False:
        raise ValueError("You cannot save multiple files! Please use a method such as merge to create one file.")

    if (os.path.exists(out)) and (overwrite is True):
        if len(self) > 1:
            self.run()

    # Check if outfile exists and overwrite is set to False
    # This should maybe be a warning, not an error
    if (os.path.exists(out)) and (overwrite is False):
        raise ValueError("The out file exists and overwrite is set to false")

    if chunks is not None:
        ds = self
        if len(kwargs) > 0:
            ds = self.copy()
            ds.subset(**kwargs)

        # Uncompressed data without chunks can be read quickly in any order
        zip = zip or ds._zip
        ds._zip = False
        ds._format = "nc5"
        ds.run()

        write_chunked(ds.current[0], out, chunks, zip)
        ds.history.append(f"netCDF4: saved with chunks of {chunks}")
        ds._hold_history = copy.deepcopy(ds.history)
        ds.current = out
        remove_safe(out)

    elif len(kwargs) > 0:
        self1 = self.copy()

        self1.subset(**kwargs)

        self1.run()
        ff = copy.deepcopy(self1.current)

        if zip:
            cdo_command = f"cdo {compression} copy {ff[0]} {out}"
            run_cdo(
                cdo_command,
                target=out,
                overwrite=overwrite,
                precision=self._precision,
            )

            self1.history.append(cdo_command)
            self1._hold_history = copy.deepcopy(self1.history)
            self1.current = out
            remove_safe(out)

        else:
            cdo_command = f"cdo copy {ff[0]} {out}"
            run_cdo(
                cdo_command,
                target=out,
                overwrite=overwrite,
                precision=self1._precision,
            )
            self1.history.append(cdo_command)
            self1._hold_history = copy.deepcopy(self1.history)

            self1.current = out
            remove_safe(out)

        if os.path.exists(out) is False:
            raise ValueError("File zipping was not successful")
    else:
        ff = copy.deepcopy(self.current)

        if len(self.history) == len(self._hold_history):
            if zip:
                cdo_command = f"cdo {compression} copy {ff[0]} {out}"
                run_cdo(
                    cdo_command,
                    target=out,
                    overwrite=overwrite,
                    precision=self._precision,
                )
                self.history.append(cdo_command)
                self._hold_history = copy.deepcopy(self.history)
                self.current = out
                remove_safe(out)

            else:
                cdo_command = f"cdo copy {ff[0]} {out}"
                run_cdo(
                    cdo_command,
                    target=out,
                    overwrite=overwrite,
                    precision=self._precision,
                )
                self.history.append(cdo_command)
                self._hold_history = copy.deepcopy(self.history)

                self.current = out
                remove_safe(out)

        else:
            if zip:
                cdo_command = f"cdo {compression} "
            else:
                cdo_command = "cdo "

            self._execute = True
            run_this(cdo_command, self, out_file=out)
            self._execute = False
            self.current = out

        if os.path.exists(out) is False:
            raise ValueError("File zipping was not successful")

    cleanup()
