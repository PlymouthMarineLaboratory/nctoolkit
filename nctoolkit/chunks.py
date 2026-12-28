import itertools
import math
import numbers
import os
import uuid

import netCDF4

# a chunk must be smaller than this in HDF5
MAX_CHUNK = 2**32

# amount of data to read at once
BLOCK = 256 * 1024**2


def check_chunks(chunks):
    """Check the chunks supplied to to_nc"""
    if not isinstance(chunks, dict):
        raise TypeError('chunks must be a dictionary, such as {"time": 12, "lat": 50, "lon": 50}')
    if len(chunks) == 0:
        raise ValueError("Please supply at least one dimension in chunks")
    for name, size in chunks.items():
        if not isinstance(name, str):
            raise TypeError(f"{name} is not the name of a dimension")
        if isinstance(size, bool) or not isinstance(size, numbers.Integral):
            raise TypeError(f"The chunk size of {name} must be an int")
        if size < 1 and size != -1:
            raise ValueError(
                f"The chunk size of {name} must be 1 or more, or -1 for the whole dimension"
            )


def is_time(ds, name):
    """Is a dimension time?"""
    if ds.dimensions[name].isunlimited():
        return True
    return name in ds.variables and " since " in str(getattr(ds[name], "units", ""))


def chunk_sizes(ds, variable, chunks):
    """
    The chunk sizes of a variable. None if it uses none of the dimensions in chunks, or is a coordinate.
    Dimensions that are not in chunks have a size of 1 for time, and are otherwise not split
    """
    dims = variable.dimensions
    if dims == (variable.name,) or not any(x in chunks for x in dims):
        return None

    sizes = []
    for name in dims:
        length = max(len(ds.dimensions[name]), 1)
        size = chunks.get(name, 1 if is_time(ds, name) else -1)
        sizes.append(length if size == -1 else min(int(size), length))

    if math.prod(sizes) * variable.dtype.itemsize >= MAX_CHUNK:
        raise ValueError(
            f"The chunks of {variable.name} would be {dict(zip(dims, sizes))}, which is over the limit of 4 GB. "
            "Please use smaller chunks"
        )
    return sizes


def blocks(shape, sizes, itemsize):
    """Split an array into slices made of whole chunks, so that no chunk is written twice"""
    step = list(sizes)
    for i in reversed(range(len(shape))):
        room = BLOCK // (math.prod(step) * itemsize)
        step[i] *= max(1, min(room, math.ceil(shape[i] / step[i])))
    return itertools.product(
        *[[slice(j, min(j + s, n)) for j in range(0, n, s)] for n, s in zip(shape, step)]
    )


def compression_options(ds, compress):
    """The options of createVariable for the zip argument of to_nc"""
    if not compress:
        return {}
    if isinstance(compress, str) and compress.startswith("zstd"):
        if not (hasattr(ds, "has_zstd_filter") and ds.has_zstd_filter()):
            raise ValueError(
                "The file could not be compressed. Is the zstd filter of netCDF4 installed? "
                "Set HDF5_PLUGIN_PATH, or use zip compression instead."
            )
        level = int(compress.split("_")[1]) if "_" in compress else 3
        return {"compression": "zstd", "complevel": level}
    level = int(str(compress).split("_")[-1]) if compress is not True else 1
    return {"compression": "zlib", "complevel": level, "shuffle": False}


def write_chunked(ff, out, chunks, compress):
    """Copy a netCDF file to out, with the chunk sizes and compression wanted"""
    # out is only replaced once everything has been written
    target = os.path.join(os.path.dirname(out), f".nctoolkit_{uuid.uuid4().hex[:12]}.nc")
    try:
        with netCDF4.Dataset(ff) as old, netCDF4.Dataset(target, "w") as new:
            missing = [x for x in chunks if x not in old.dimensions]
            if len(missing) > 0:
                available = ", ".join(f"{k} ({len(v)})" for k, v in old.dimensions.items())
                raise ValueError(
                    f"{', '.join(missing)} not in the dimensions of the dataset. Those available are: {available}"
                )
            options = compression_options(new, compress)
            old.set_auto_maskandscale(False)
            old.set_auto_chartostring(False)

            new.setncatts({x: old.getncattr(x) for x in old.ncattrs()})
            for name, dim in old.dimensions.items():
                new.createDimension(name, None if dim.isunlimited() else len(dim))

            for name, variable in old.variables.items():
                attributes = {x: variable.getncattr(x) for x in variable.ncattrs()}
                sizes = chunk_sizes(old, variable, chunks)
                copy = new.createVariable(
                    name,
                    variable.dtype,
                    variable.dimensions,
                    chunksizes=sizes,
                    fill_value=attributes.pop("_FillValue", None),
                    **(options if variable.ndim > 0 else {}),
                )
                copy.set_auto_maskandscale(False)
                copy.set_auto_chartostring(False)
                copy.setncatts(attributes)

                if variable.ndim == 0:
                    copy[...] = variable[...]
                    continue
                if sizes is None:
                    chunking = copy.chunking()
                    sizes = variable.shape if chunking == "contiguous" else chunking
                    sizes = [max(1, min(x, n)) for x, n in zip(sizes, variable.shape)]
                for block in blocks(variable.shape, sizes, variable.dtype.itemsize):
                    copy[block] = variable[block]
        os.replace(target, out)
    finally:
        if os.path.exists(target):
            os.remove(target)
