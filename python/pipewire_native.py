# SPDX-License-Identifier: GPL-2.0-only
"""Direct PipeWire inventory for the observer. No policy here.

It uses the ordinary session socket, as the writer does. Callers keep pw-dump
for a connection this reader cannot qualify.
"""
import ctypes as C
import errno
from functools import lru_cache
import json
import os
from pathlib import Path
import socket
import stat
import time

LIBRARY = Path(__file__).with_name("pipewire_writer.so")
MIN_PIPEWIRE = (1, 6, 2)
FRESH_TIMEOUT = 3.
PENDING = object()


def require_pipewire(lib=None):
    """Check the client library, independently of the Open Blaster module ABI."""
    if lib is None:
        lib = C.CDLL("libpipewire-0.3.so.0")
    minimum = ".".join(map(str, MIN_PIPEWIRE))
    try:
        check_version = lib.pw_check_library_version
        check_version.argtypes = (C.c_int, C.c_int, C.c_int)
        check_version.restype = C.c_bool
        if check_version(*MIN_PIPEWIRE):
            return
        version = lib.pw_get_library_version
        version.argtypes = ()
        version.restype = C.c_char_p
        detected = (version() or b"?").decode("ascii", "replace")
    except AttributeError as error:
        raise OSError(f"PipeWire >= {minimum}: version unavailable") from error
    raise OSError(f"PipeWire >= {minimum} required (installed: {detected})")


class Blob(C.Structure):
    _fields_ = [("revision", C.c_uint64), ("size", C.c_uint64)]


@lru_cache(maxsize=1)
def load(path=LIBRARY):
    lib = C.CDLL(str(path))
    require_pipewire(lib)
    ptr, slot, integer, u32, u64 = C.c_void_p, C.POINTER(C.c_void_p), C.c_int, C.c_uint32, C.c_uint64
    blob = C.POINTER(Blob)
    for name, (restype, *args) in {
        "graph_abi": (u32,),
        "graph_open": (integer, integer, slot),
        "graph_fd": (integer, ptr),
        "graph_client": (integer, ptr),
        "graph_read": (integer, ptr, u64, u64, C.POINTER(blob)),
        "graph_release": (None, blob),
        "graph_reconcile": (integer, ptr),
        "graph_close": (None, slot),
    }.items():
        function = getattr(lib, f"ob_{name}_v1")
        function.restype = restype
        function.argtypes = args
    if lib.ob_graph_abi_v1() != 1 << 16 | C.sizeof(Blob):
        raise OSError(errno.ENOTSUP, "Unexpected PipeWire reader ABI")
    return lib


def library():
    try:
        return load()
    except AttributeError as error:
        raise OSError(errno.ENOTSUP, "PipeWire reader unavailable") from error


def check(status):
    if status < 0:
        raise OSError(-status, os.strerror(-status))
    return status


def endpoint(environment):
    directory = environment.get("PIPEWIRE_RUNTIME_DIR") or environment.get("XDG_RUNTIME_DIR")
    remote = environment.get("PIPEWIRE_REMOTE") or "pipewire-0"
    if not directory or Path(remote).name != remote:
        raise OSError(errno.EINVAL, "Invalid PipeWire endpoint")
    path = Path(directory) / remote
    details = path.stat()
    if not stat.S_ISSOCK(details.st_mode):
        raise OSError(errno.ENOTSOCK, "PipeWire socket unavailable")
    return path, details.st_dev, details.st_ino


def connect(environment, deadline=None):
    """A connected descriptor owned by the caller, and the endpoint it reached."""
    target = endpoint(environment)
    with socket.socket(socket.AF_UNIX) as client:
        remaining = .5 if deadline is None else min(.5, deadline - time.monotonic())
        if remaining <= 0:
            raise TimeoutError(errno.ETIMEDOUT, "PipeWire connection deadline")
        client.settimeout(remaining)
        client.connect(str(target[0]))
        client.setblocking(True)
        if endpoint(environment) != target:
            raise OSError(errno.ESTALE, "PipeWire endpoint replaced")
        return client.detach(), target


def full_access(objects, client_id):
    """Only the client bound to this Core can qualify this inventory."""
    for obj in objects:
        if obj["id"] == client_id and obj["type"].endswith(":Client"):
            props = (obj.get("info") or {}).get("props") or {}
            return props.get("pipewire.sec.pid") == os.getpid() and props.get("pipewire.access") == "unrestricted"
    return False


class GraphReader:
    """One Core, one owner. Terminal after its first error."""

    def __init__(self, environment, deadline=None):
        self.lib = library()
        self.handle = C.c_void_p()
        self.revision = 0
        self.client_id = None
        descriptor, self.endpoint = connect(environment, deadline)
        check(self.lib.ob_graph_open_v1(descriptor, C.byref(self.handle)))
        try:
            self.fd = check(self.lib.ob_graph_fd_v1(self.handle))
        except BaseException:
            self.close()
            raise

    def read(self, timeout=0.):
        """Return a delta, None for unchanged, or PENDING for an incomplete barrier."""
        blob = C.POINTER(Blob)()
        deadline = time.monotonic_ns() + int(timeout * 1e9) if timeout else 0
        status = check(self.lib.ob_graph_read_v1(self.handle, self.revision, deadline, C.byref(blob)))
        if status == 1:
            return None
        if status == 2:
            return PENDING
        if status:
            raise OSError(errno.EPROTO, "Unexpected PipeWire reader status")
        try:
            head = blob.contents
            objects, live = json.loads(
                C.string_at(C.addressof(head) + C.sizeof(Blob), head.size).decode())
            revision = head.revision
        finally:
            self.lib.ob_graph_release_v1(blob)
        if self.client_id is None:
            self.client_id = check(self.lib.ob_graph_client_v1(self.handle))
        if self.client_id not in live or ((not self.revision or any(obj["id"] == self.client_id for obj in objects))
                                          and not full_access(objects, self.client_id)):
            raise PermissionError(errno.EACCES, "Restricted PipeWire client")
        self.revision = revision
        return objects, live

    def reconcile(self):
        check(self.lib.ob_graph_reconcile_v1(self.handle))

    def close(self):
        self.lib.ob_graph_close_v1(C.byref(self.handle))


def fresh_inventory(environment, deadline=None):
    """Read everything on a Core of its own, never from the monitor.

    Raises TimeoutError once the deadline is spent; another transport must not
    double it. Any other OSError or ValueError leaves the choice to the caller.
    """
    if deadline is None:
        deadline = time.monotonic() + FRESH_TIMEOUT
    reader = GraphReader(environment, deadline)
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(errno.ETIMEDOUT, "PipeWire inventory deadline")
        inventory = reader.read(remaining)
        if inventory is None or inventory is PENDING:
            raise TimeoutError(errno.ETIMEDOUT, "PipeWire inventory incomplete")
        if endpoint(environment) != reader.endpoint:
            raise OSError(errno.ESTALE, "PipeWire endpoint replaced")
    finally:
        reader.close()
    if time.monotonic() >= deadline:
        raise TimeoutError(errno.ETIMEDOUT, "PipeWire inventory deadline")
    return inventory[0]
