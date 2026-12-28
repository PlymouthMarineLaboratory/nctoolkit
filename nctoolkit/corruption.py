"""
Find corrupt files, by reading everything in them

The files are read in a separate Python process, as reading a damaged file can hang
or crash netCDF4. That process runs the code of this file, which therefore imports
only the standard library at the top, and anything from nctoolkit where it is used.

How a file is checked depends on its format:

- netCDF-4: the attributes are read, the index of where each chunk of data is stored
  is checked (netCDF4 can return missing values, without an error, if it is damaged),
  and every chunk is decompressed, which verifies its checksum. This uses the HDF5
  library netCDF4 has loaded, and is quicker than reading the data with netCDF4 as
  chunks can be decompressed in threads. Data that is not zlib compressed is read
  with netCDF4.
- netCDF-3: the size of the file is compared with the size its header gives, as
  netCDF4 reads what is missing from a file cut short as zeros, without an error
- anything else, and urls: CDO reads it

Values that have changed cannot be found if the file has no checksums, so data that is
not compressed can only be checked for missing or unreadable parts.
"""

import fcntl
import itertools
import json
import os
import signal
import struct
import subprocess
import sys
import threading
import warnings
import zlib

# seconds of CPU time without progress after which reading a file has hung. CPU time,
# as waiting for a slow disk is not a hang
CPU_LIMIT = 30
# bytes to read at once with netCDF4, and to decompress at once
SLAB = 16 << 20
SIGNATURE = b"\x89HDF\r\n\x1a\n"
# an address or size HDF5 does not have
UNDEFINED = 2**64 - 1

# threads decompressing data, and whether this is the process that may be killed
threads = 1
is_child = False


class Corrupt(Exception):
    """The file is corrupt"""


class Unchecked(Exception):
    """The file could not be checked, which does not mean it is corrupt"""


class NoFastPath(Exception):
    """HDF5 cannot be used directly, so the data is to be read with netCDF4"""


def alive():
    """Restart the timer that ends this process if reading a file hangs"""
    if is_child:
        signal.setitimer(signal.ITIMER_VIRTUAL, CPU_LIMIT * threads)


class Header:
    """Reads the header of a netCDF-3 file"""

    def __init__(self, fh, size):
        self.fh, self.size = fh, size

    def take(self, n):
        if n < 0 or self.fh.tell() + n > self.size:
            raise Corrupt("the header is incomplete or damaged")
        return self.fh.read(n)

    def number(self, wide=False):
        return struct.unpack(">Q" if wide else ">I", self.take(8 if wide else 4))[0]


# bytes per value of each netCDF-3 type
TYPE_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 4, 6: 8, 7: 1, 8: 2, 9: 4, 10: 8, 11: 8}


def check_classic(ff, size):
    """
    Check a netCDF-3 file. The layout is described in the netCDF file format
    specifications: a header, the fixed size variables, and then the records
    """
    with open(ff, "rb") as fh:
        h = Header(fh, size)
        version = h.take(4)[3]
        wide = version == 5
        big_offset = version in (2, 5)

        def pad(n):
            return (n + 3) // 4 * 4

        def name():
            try:
                h.take(pad(h.number(wide))).decode("utf-8")
            except UnicodeDecodeError:
                raise Corrupt("the header is damaged")

        def count(tag):
            found, n = h.number(), h.number(wide)
            if found not in (0, tag) or (found == 0 and n != 0):
                raise Corrupt("the header is damaged")
            return n

        def type_size():
            kind = h.number()
            if kind not in TYPE_SIZE or (kind > 6 and not wide):
                raise Corrupt("the header is damaged")
            return TYPE_SIZE[kind]

        def attributes():
            for _ in range(count(12)):
                name()
                width = type_size()
                h.take(pad(h.number(wide) * width))

        records = h.number(wide)
        streaming = records == (2**64 - 1 if wide else 2**32 - 1)
        dims = []
        for _ in range(count(10)):
            name()
            dims.append(h.number(wide))
        if dims.count(0) > 1:
            raise Corrupt("the header is damaged")
        attributes()
        fixed_end, record_vars = 0, []
        for _ in range(count(11)):
            name()
            ids = [h.number(wide) for _ in range(h.number(wide))]
            if any(i >= len(dims) for i in ids):
                raise Corrupt("the header is damaged")
            attributes()
            width = type_size()
            h.number(wide)
            begin = h.number(big_offset)
            shape = [dims[i] for i in ids]
            is_record = bool(shape) and shape[0] == 0
            if 0 in shape[1:]:
                raise Corrupt("the header is damaged")
            nbytes = width
            for n in shape[1:] if is_record else shape:
                nbytes *= n
            if is_record:
                record_vars.append((begin, nbytes))
            else:
                fixed_end = max(fixed_end, begin + nbytes)
        header_end = fh.tell()
        if any(b < header_end for b, n in record_vars):
            raise Corrupt("the header is damaged")
        need = max(fixed_end, header_end)
        if record_vars and records and not streaming:
            # a record is padded, unless it only has one variable
            step = record_vars[0][1]
            if len(record_vars) > 1:
                step = sum(pad(n) for _, n in record_vars)
            need = max(
                [need] + [b + (records - 1) * step + n for b, n in record_vars]
            )
        if size < need:
            raise Corrupt(f"the file is cut short: it has {size} bytes, but should have at least {need}")
        # nothing in the format can show changed values, but reading finds disk errors
        fh.seek(0)
        while fh.read(8 << 20):
            alive()


def hdf5():
    """The HDF5 library that netCDF4 uses, which must be found through netCDF4"""
    import ctypes as C
    import netCDF4

    lib = C.CDLL(netCDF4._netCDF4.__file__)
    hid, hs, P = C.c_int64, C.c_uint64, C.POINTER
    spec = {
        "H5get_libversion": (C.c_int, [P(C.c_uint)] * 3),
        "H5Eset_auto2": (C.c_int, [hid, C.c_void_p, C.c_void_p]),
        "H5Fopen": (hid, [C.c_char_p, C.c_uint, hid]),
        "H5Fclose": (C.c_int, [hid]),
        "H5Dopen2": (hid, [hid, C.c_char_p, hid]),
        "H5Dclose": (C.c_int, [hid]),
        "H5Dget_type": (hid, [hid]),
        "H5Tget_size": (C.c_size_t, [hid]),
        "H5Tclose": (C.c_int, [hid]),
        "H5Dget_space": (hid, [hid]),
        "H5Sget_simple_extent_dims": (C.c_int, [hid, P(hs), P(hs)]),
        "H5Sclose": (C.c_int, [hid]),
        "H5Dget_create_plist": (hid, [hid]),
        "H5Pget_layout": (C.c_int, [hid]),
        "H5Pget_chunk": (C.c_int, [hid, C.c_int, P(hs)]),
        "H5Pget_nfilters": (C.c_int, [hid]),
        "H5Pget_filter2": (C.c_int, [hid, C.c_uint, P(C.c_uint), P(C.c_size_t), P(C.c_uint), C.c_size_t, C.c_char_p, P(C.c_uint)]),
        "H5Pclose": (C.c_int, [hid]),
        "H5Dget_num_chunks": (C.c_int, [hid, hid, P(hs)]),
        "H5Dget_chunk_info": (C.c_int, [hid, hid, hs, P(hs), P(C.c_uint), P(hs), P(hs)]),
        "H5Dget_chunk_storage_size": (C.c_int, [hid, P(hs), P(hs)]),
    }
    try:
        for n, (res, args) in spec.items():
            f = getattr(lib, n)
            f.restype, f.argtypes = res, args
    except AttributeError as e:
        raise NoFastPath(str(e))
    v = [C.c_uint() for _ in range(3)]
    lib.H5get_libversion(*[C.byref(x) for x in v])
    lib.version = tuple(x.value for x in v)
    if lib.version < (1, 10, 5):
        raise NoFastPath("old HDF5")
    lib.H5Eset_auto2(0, None, None)
    lib.OP = C.CFUNCTYPE(C.c_int, P(hs), C.c_uint, hs, hs, C.c_void_p)
    lib.iter = None
    if lib.version >= (1, 14, 0) and hasattr(lib, "H5Dchunk_iter"):
        lib.H5Dchunk_iter.restype = C.c_int
        lib.H5Dchunk_iter.argtypes = [hid, hid, lib.OP, C.c_void_p]
        lib.iter = lib.H5Dchunk_iter
    return lib


def audit(lib, dset, path, size):
    """
    Check the index of the chunks of a variable. Returns the chunks as (address, bytes
    stored, bytes once decompressed, path), or None if they cannot be decompressed here,
    because the variable is not in chunks or uses more than zlib and shuffle.
    Chunks that were never written are allowed, and are not in the index.
    """
    import ctypes as C

    dcpl = lib.H5Dget_create_plist(dset)
    if dcpl < 0:
        raise Corrupt(f"variable {path} is damaged")
    try:
        if lib.H5Pget_layout(dcpl) != 2:
            return None
        dims = (C.c_uint64 * 33)()
        nd = lib.H5Pget_chunk(dcpl, 33, dims)
        chunk = list(dims[:nd])
        filters = []
        for i in range(lib.H5Pget_nfilters(dcpl)):
            a, b, c = C.c_uint(), C.c_size_t(0), C.c_uint()
            filters.append(lib.H5Pget_filter2(dcpl, i, C.byref(a), C.byref(b), None, 0, None, C.byref(c)))
    finally:
        lib.H5Pclose(dcpl)
    space = lib.H5Dget_space(dset)
    shape = (C.c_uint64 * 33)()
    lib.H5Sget_simple_extent_dims(space, shape, None)
    lib.H5Sclose(space)
    shape = list(shape[:nd])
    kind = lib.H5Dget_type(dset)
    expected = lib.H5Tget_size(kind)
    lib.H5Tclose(kind)
    for n in chunk:
        expected *= n

    chunks = []
    if lib.iter:
        def visit(offset, mask, addr, nbytes, data):
            chunks.append((addr, nbytes, mask, tuple(offset[:nd])))
            if len(chunks) % 10000 == 0:
                alive()
            return 0
        callback = lib.OP(visit)
        if lib.iter(dset, 0, callback, None) < 0:
            raise Corrupt(f"the index of variable {path} is damaged")
    else:
        n = C.c_uint64()
        space = lib.H5Dget_space(dset)
        ok = lib.H5Dget_num_chunks(dset, space, C.byref(n)) >= 0
        try:
            if not ok:
                raise Corrupt(f"the index of variable {path} is damaged")
            if n.value > 5000:  # each lookup walks the index in old versions
                return None
            off, mask, addr, nb = (C.c_uint64 * 33)(), C.c_uint(), C.c_uint64(), C.c_uint64()
            for i in range(n.value):
                if lib.H5Dget_chunk_info(dset, space, i, off, C.byref(mask), C.byref(addr), C.byref(nb)) < 0:
                    raise Corrupt(f"the index of variable {path} is damaged")
                chunks.append((addr.value, nb.value, mask.value, tuple(off[:nd])))
        finally:
            lib.H5Sclose(space)

    seen = set()
    found = C.c_uint64()
    for i, (addr, nbytes, mask, offset) in enumerate(chunks):
        if addr == UNDEFINED:
            continue
        bad = (
            nbytes == 0 or addr == 0 or addr + nbytes > size or addr in seen
            or any(o % c or o >= s for o, c, s in zip(offset, chunk, shape))
            or (not filters and nbytes != expected)
        )
        if not bad:
            found.value = 0
            status = lib.H5Dget_chunk_storage_size(dset, (C.c_uint64 * nd)(*offset), C.byref(found))
            bad = status < 0 or found.value != nbytes
        if bad:
            raise Corrupt(f"the index of variable {path} is damaged")
        seen.add(addr)
        if i % 10000 == 0:
            alive()
    if 1 not in filters or not set(filters) <= {1, 2} or filters[-1] != 1:
        return None
    if any(c[2] for c in chunks):
        return None
    return [(c[0], c[1], expected, path) for c in chunks if c[0] != UNDEFINED]


def inflate(fd, chunk):
    """Decompress a chunk, which checks it against its checksum"""
    addr, nbytes, expected, path = chunk
    raw = os.pread(fd, nbytes, addr)
    try:
        if expected <= SLAB:
            total = len(zlib.decompress(raw, bufsize=expected + 1))
        else:
            z, total = zlib.decompressobj(), 0
            data = raw
            while not z.eof:
                got = len(z.decompress(data, 4 << 20))
                data = z.unconsumed_tail
                total += got
                if not got and not data and not z.eof:
                    raise zlib.error("incomplete")
                alive()
    except zlib.error:
        raise Corrupt(f"variable {path} could not be decompressed")
    if total != expected:
        raise Corrupt(f"variable {path} could not be decompressed")


def inflate_all(ff, chunks):
    """Decompress chunks in the order they are in the file"""
    chunks.sort()

    def batches():
        batch, total = [], 0
        for c in chunks:
            batch.append(c)
            total += c[2]
            if total >= 4 << 20:
                yield batch
                batch, total = [], 0
        if batch:
            yield batch

    source, lock, errors = batches(), threading.Lock(), []
    fd = os.open(ff, os.O_RDONLY)

    def work():
        try:
            while not errors:
                with lock:
                    batch = next(source, None)
                if batch is None:
                    return
                for c in batch:
                    inflate(fd, c)
                alive()
        except BaseException as e:
            errors.append(e)

    try:
        if threads == 1:
            work()
        else:
            pool = [threading.Thread(target=work) for _ in range(threads)]
            for t in pool:
                t.start()
            for t in pool:
                t.join()
    finally:
        os.close(fd)
    if errors:
        raise errors[0]


def judge(error, what):
    """Raise Corrupt or Unchecked for an error raised by netCDF4"""
    text = str(error)
    if isinstance(error, MemoryError):
        raise Unchecked("not enough memory")
    if "Filter error" in text or "undefined filter" in text:
        raise Unchecked("it uses a compression filter that is not installed")
    if isinstance(error, OSError) and error.errno is not None and error.errno > 0:
        raise Unchecked(os.strerror(error.errno))
    raise Corrupt(f"{what} could not be read")


def check_lock(ff):
    """
    HDF5 locks files, so cannot open one that is being written by another program, or
    any file if the file system does not support locks. Neither means it is corrupt.
    """
    if os.environ.get("HDF5_USE_FILE_LOCKING", "").upper() in ("FALSE", "0"):
        return
    fd = os.open(ff, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
    except BlockingIOError:
        raise Unchecked("it is being written by another program")
    except OSError as e:
        raise Unchecked(f"it could not be locked: {e.strerror}")
    finally:
        os.close(fd)


def groups(ds):
    yield ds
    for g in ds.groups.values():
        yield from groups(g)


def slabs(shape, chunk, itemsize):
    """Split an array into slabs of whole chunks, so no chunk is read twice"""
    step = [min(c, n) for c, n in zip(chunk, shape)]
    total = itemsize
    for n in step:
        total *= n
    for i in reversed(range(len(shape))):
        grow = max(1, min(-(-shape[i] // max(step[i], 1)), SLAB // max(total, 1)))
        step[i] *= grow
        total *= grow
        if step[i] < shape[i]:
            break
    return itertools.product(*[[slice(a, min(a + s, n)) for a in range(0, n, s)] for n, s in zip(shape, step)])


def read_variable(var, path):
    try:
        if 0 in var.shape:
            return
        if not var.shape:
            var[...]
            return
        chunk = var.chunking()
        if not isinstance(chunk, (list, tuple)):
            chunk = [1] * len(var.shape)
        itemsize = getattr(var.dtype, "itemsize", 0) or 64
        for s in slabs(var.shape, chunk, itemsize):
            alive()
            var[s]
    except Exception as e:
        judge(e, f"variable {path}")


def check_hdf5(ff, size, start):
    """Check a netCDF-4 file, whose HDF5 signature is at start"""
    import netCDF4

    def opened():
        alive()
        try:
            ds = netCDF4.Dataset(ff)
        except Exception as e:
            check_lock(ff)
            judge(e, "the file")
        ds.set_auto_maskandscale(False)
        ds.set_auto_chartostring(False)
        return ds

    names = []
    with opened() as ds:
        for g in groups(ds):
            prefix = g.path.rstrip("/") + "/"
            for obj, label in [(g, "group " + g.path)] + [(v, "variable " + prefix + n) for n, v in g.variables.items()]:
                alive()
                try:
                    for a in obj.ncattrs():
                        try:
                            obj.getncattr(a)
                        except KeyError:
                            pass  # a type netCDF4 does not support
                except Exception as e:
                    if "unsupported" not in str(e):
                        judge(e, f"an attribute of {label}")
            names += [(prefix, n) for n in g.variables]

    done, chunks = set(), []
    try:
        # addresses in the file are relative to this
        with open(ff, "rb") as fh:
            fh.seek(start + 8)
            version = fh.read(1)[0]
            fh.seek(start + {0: 24, 1: 28}.get(version, 12))
            if start or int.from_bytes(fh.read(8), "little") != 0:
                raise NoFastPath("base address")
        lib = hdf5()
        f = lib.H5Fopen(os.fsencode(ff), 0, 0)
        if f < 0:
            raise NoFastPath("H5Fopen")
        try:
            for prefix, n in names:
                alive()
                for stored in (n, "_nc4_non_coord_" + n):
                    dset = lib.H5Dopen2(f, (prefix + stored).encode(), 0)
                    if dset >= 0:
                        break
                if dset < 0:
                    continue
                try:
                    found = audit(lib, dset, (prefix + n)[1 if prefix == "/" else 0:], size)
                finally:
                    lib.H5Dclose(dset)
                if found is not None:
                    chunks += found
                    done.add((prefix, n))
        finally:
            lib.H5Fclose(f)
        inflate_all(ff, chunks)
    except NoFastPath:
        done = set()

    if len(done) < len(names):
        with opened() as ds:
            for g in groups(ds):
                prefix = g.path.rstrip("/") + "/"
                for n, v in g.variables.items():
                    if (prefix, n) not in done:
                        read_variable(v, (prefix + n)[1 if prefix == "/" else 0:])


def check(ff):
    """
    Check a local file. Raises Corrupt or Unchecked if there is a problem, and returns
    "other" if the format is one for CDO to read
    """
    if os.path.isdir(ff):
        return "other"
    try:
        size = os.path.getsize(ff)
        with open(ff, "rb") as fh:
            head = fh.read(8)
            if size == 0:
                raise Corrupt("the file is empty")
            if head[:3] == b"CDF" and head[3:4] in (b"\x01", b"\x02", b"\x05"):
                return check_classic(ff, size)
            start = 0
            while head != SIGNATURE:
                start = max(512, start * 2)
                if start + 8 > size:
                    return "other"
                fh.seek(start)
                head = fh.read(8)
    except OSError as e:
        raise Unchecked(e.strerror)
    check_hdf5(ff, size, start)


def main():
    """Check the files given as json on stdin, printing one line of json for each"""
    global threads, is_child
    given = json.load(sys.stdin)
    threads, is_child = given["threads"], True
    # Python's own handlers would not run while netCDF4 hangs
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGVTALRM):
        signal.signal(s, signal.SIG_DFL)
    warnings.simplefilter("ignore")
    for ff in given["files"]:
        alive()
        try:
            result = [check(ff) or "ok", ""]
        except Corrupt as e:
            result = ["corrupt", str(e)]
        except Unchecked as e:
            result = ["unchecked", str(e)]
        print(json.dumps(result), flush=True)


# Everything above runs in the separate process, and everything below in the user's

CHILD = """
import json, sys
sys.path[:] = json.loads(sys.argv[1])
with open(sys.argv[2], encoding="utf-8") as fh:
    code = compile(fh.read(), sys.argv[2], "exec")
space = {"__name__": "nctoolkit_corruption"}
exec(code, space)
space["main"]()
"""


def run(command, text=None):
    """
    Run a command, given as a list. Returns (exit code, output). It is killed if
    nctoolkit is stopped, as in run_shell
    """
    from nctoolkit.session import active_cdo

    out = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    active_cdo.add(out)
    try:
        result, _ = out.communicate(None if text is None else text.encode())
    except BaseException:
        try:
            os.killpg(out.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
        out.wait()
        raise
    finally:
        active_cdo.discard(out)
    return out.returncode, result.decode(errors="replace")


def run_child(files, cores):
    """Check files in a new process. Returns (exit code, results until it ended)"""
    command = [sys.executable, "-c", CHILD, json.dumps(sys.path), __file__]
    code, output = run(command, json.dumps({"threads": cores, "files": files}))
    results = []
    for line in output.splitlines():
        # libraries may print messages as well
        if line.startswith('["'):
            try:
                results.append(json.loads(line))
            except ValueError:
                pass
    return code, results


def check_cdo(ff, url=False):
    """Check a file by reading it with CDO, writing nothing"""
    code, output = run(["cdo", "-s", "-f", "ext", "copy", ff, os.devnull])
    if code == 0:
        return ["ok", ""]
    if url or os.path.isdir(ff):
        return ["unchecked", "CDO could not read it"]
    if "Filter error" in output:
        return ["unchecked", "it uses a compression filter that is not installed"]
    return ["corrupt", "CDO could not read it"]


def check_files(files, cores=1):
    """
    Check files, using up to cores threads. Returns a list with [status, reason] for
    each file, where status is "ok", "corrupt" or "unchecked"
    """
    results = {}
    local = []
    for ff in dict.fromkeys(files):
        if "://" in ff:
            results[ff] = check_cdo(ff, url=True)
        elif os.path.exists(ff):
            local.append(ff)
        else:
            raise FileNotFoundError(f"{ff} does not exist")

    # sys.executable is something else if Python is embedded in another program
    if "py" not in os.path.basename(sys.executable or "").lower():
        results.update({ff: ["other", ""] for ff in local})
        local = []

    retry = False
    while local:
        code, found = run_child(local[:1] if retry else local, cores)
        results.update(zip(local, found))
        if len(found) == len(local) or (retry and found):
            local, retry = local[len(found) :], False
            continue
        # the process ended early, while reading this file
        local = local[len(found) :]
        ff = local[0]
        if code == -signal.SIGVTALRM:
            results[ff] = ["corrupt", "reading it hangs"]
        elif code == -signal.SIGKILL:
            results[ff] = ["unchecked", "the process reading it was killed"]
        elif code >= 0:
            # not the fault of the file, e.g. netCDF4 could not be imported
            results[ff] = ["other", ""]
        elif retry:
            results[ff] = ["corrupt", "reading it crashes"]
        else:
            # make sure that it is this file
            retry = True
            continue
        local, retry = local[1:], False

    for ff, result in results.items():
        if result[0] == "other":
            results[ff] = check_cdo(ff)
    return [results[ff] for ff in files]
