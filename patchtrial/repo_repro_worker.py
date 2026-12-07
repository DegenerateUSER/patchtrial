"""Trusted stdlib-only entry point staged outside the reviewed repo snapshot."""
import ctypes
import importlib
from importlib.machinery import SourceFileLoader
import importlib.util
import inspect
import json
import os
from pathlib import Path
import resource
import sys

MAX_VALUE = 4096
ISOLATION_FAILURE = 70
FILTER_NONE = 0
FILTER_PATH = 1


def _limits():
    ceilings = {
        resource.RLIMIT_CPU: 2,
        resource.RLIMIT_FSIZE: 16 * 1024,
        resource.RLIMIT_NOFILE: 64,
        resource.RLIMIT_CORE: 0,
    }
    for kind, cap in ceilings.items():
        soft, hard = resource.getrlimit(kind)
        limit = min((cap, *(value for value in (soft, hard) if value != resource.RLIM_INFINITY)))
        resource.setrlimit(kind, (limit, limit))


def _probe(python, stdlib, root, work):
    # No project import path (or input file) is used before the kernel probe.
    if not (sys.platform == "darwin" and sys.flags.isolated and sys.flags.no_site
            and sys.dont_write_bytecode and sys.executable == python and "site" not in sys.modules):
        raise RuntimeError("Wrong Python bootstrap")
    if os.environ != {"HOME": str(work), "TMPDIR": str(work), "PATH": "", "LC_ALL": "C", "TZ": "UTC"}:
        raise RuntimeError("Unexpected Python worker environment")
    # sandbox_check queries the current process's actual policy; no network,
    # shell command or secondary process is used to test the denied operations.
    sandbox = ctypes.CDLL("/usr/lib/libsandbox.1.dylib")
    check = sandbox.sandbox_check
    check.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int)
    check.restype = ctypes.c_int
    pid = os.getpid()
    if any(check(pid, name, FILTER_NONE) != 1 for name in
           (b"network-inbound", b"network-outbound", b"network-bind", b"process-fork")):
        raise RuntimeError("Unexpected process or network permission")
    path_checks = (
        # The kernel query names the exec operation group, not the SBPL action.
        (b"process-exec*", python, 0),
        (b"process-exec*", "/bin/sh", 1),
        (b"file-read-data", root / "host-witness", 1),
        (b"file-read-data", stdlib / "site-packages", 1),
        (b"file-read-data", stdlib / "dist-packages", 1),
        (b"file-write-create", root / "source", 1),
        (b"file-write-data", root / "source", 1),
        (b"file-write-create", root / "deps", 1),
        (b"file-write-data", root / "deps", 1),
        (b"file-write-create", work, 1),
    )
    for name, path, expected in path_checks:
        if check(pid, name, FILTER_PATH, ctypes.c_char_p(os.fsencode(path))) != expected:
            raise RuntimeError("Unexpected file or execution permission")
    try:
        with (root / "host-witness").open("rb"):
            raise RuntimeError("The outside witness was accessible")
    except PermissionError:
        pass


def _bounded(value, remaining=MAX_VALUE, depth=0):
    """Reject lossy coercion and bound traversal before encoding exact JSON types."""
    if remaining < 1 or depth > 64:
        raise ValueError("Oversized JSON result")
    remaining -= 1
    kind = type(value)
    if value is None or kind in (bool, int, float):
        return remaining
    if kind is str:
        remaining -= len(value)
    elif kind is list:
        for item in value:
            remaining = _bounded(item, remaining, depth + 1)
    elif kind is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("Not a JSON object")
            remaining = _bounded(key, remaining, depth + 1)
            remaining = _bounded(item, remaining, depth + 1)
    else:
        raise ValueError("Not a JSON value")
    if remaining < 0:
        raise ValueError("Oversized JSON result")
    return remaining


def _encode(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("ascii")


def _call(target, args, kwargs):
    if not callable(target) or inspect.iscoroutinefunction(target) or inspect.isasyncgenfunction(target):
        raise TypeError("Not a synchronous callable")
    return target(*args, **kwargs)


def _run(root, import_root, work):
    try:
        request = json.loads((work / "request.json").read_bytes())
        op, arguments = request["operation"], request["input"]
        sources = root / "source" / import_root
        sys.path.extend([str(sources), str(root / "deps")])
        spec = importlib.util.find_spec(op["module"])
        if (spec is None or type(spec.loader) is not SourceFileLoader or not spec.origin
                or not Path(spec.origin).resolve(strict=True).is_relative_to(sources)):
            raise ImportError("Expected a source module in the reviewed repository")
        module = importlib.import_module(op["module"])
    except BaseException:
        return b'{"error":"import"}'
    try:
        target = getattr(module, op["symbol"])
        if op["method"]:
            instance = _call(target, arguments["args"], arguments["kwargs"])
            value = _call(getattr(instance, op["method"]), arguments["call_args"], arguments["call_kwargs"])
        else:
            if isinstance(target, type):
                raise TypeError("A class requires a method operation")
            value = _call(target, arguments["args"], arguments["kwargs"])
    except BaseException:
        return b'{"error":"call"}'
    try:
        _bounded(value)
        encoded = _encode(value)
        if len(encoded) > MAX_VALUE:
            raise ValueError("Oversized JSON result")
        return b'{"value":' + encoded + b'}'
    except BaseException:
        return b'{"error":"output"}'


def main():
    try:
        mode, python, stdlib_path, root_path, work_path, import_root = sys.argv[1:]
        stdlib, root, work = map(Path, (stdlib_path, root_path, work_path))
        _limits()
        _probe(python, stdlib, root, work)
        # Keep only the two approved stdlib roots, never site, cwd, or a stdlib zip.
        sys.path[:] = [str(stdlib), str(stdlib / "lib-dynload")]
        # -B disables writes, not reads; never consume a snapshot's cached .pyc.
        sys.pycache_prefix = str(work / "empty-pycache")
    except Exception:
        return ISOLATION_FAILURE
    if mode == "probe":
        sys.stdout.buffer.write(b'{"probe":"seatbelt"}')
    elif mode == "call":
        # Separate the trusted reply from both Python and native writes to stdout.
        with os.fdopen(os.dup(1), "wb") as output:
            os.dup2(2, 1)
            output.write(_run(root, import_root, work))
    else:
        return ISOLATION_FAILURE
    return 0


if __name__ == "__main__":
    sys.exit(main())
