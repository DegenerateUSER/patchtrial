"""Verify the exact no-copy Node/Synapse dependency tree before mounting it."""
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import stat
import tarfile

from .pr_linux_worker import VENDOR_BIN, VENDOR_LINKS

MANIFEST = "INPUTS.sha256"
MANIFEST_SHA256 = "40755eb2ec88be90ae7d1ebe2a76712280ade6c69a0944524100e7d4be3f00d6"
# Effective runtime, including runtime/abi; the upstream three-file manifest is unchanged.
TREE_SHA256 = "3cffdb2ef6d50b9724d9f6ec6a5b4146f92781062cc5961e3da3f89543ca66c8"
MAX_ENTRIES = 40_000
MAX_BYTES = 384 * 1024 * 1024


def _link(path, target):
    if path.parent != Path(VENDOR_BIN) or VENDOR_LINKS.get(path.name) != target:
        raise ValueError("Unexpected vendor link")
    return ["link", target]


def _digest(records):
    if len(records) > MAX_ENTRIES:
        raise ValueError("Vendor tree entry bound exceeded")
    payload = json.dumps(sorted(records.items()), ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    return sha256(payload.encode("ascii")).hexdigest()


def _file(path, info):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        current = os.fstat(stream.fileno())
        if (not stat.S_ISREG(current.st_mode) or current.st_nlink != 1 or current.st_uid != os.getuid()
                or current.st_mode & 0o7022 or (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns)
                != (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)):
            raise ValueError("Vendor file was replaced or has unsafe metadata")
        result = file_digest(stream, "sha256").hexdigest()
        after = os.fstat(stream.fileno())
        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (current.st_size, current.st_mtime_ns, current.st_ctime_ns):
            raise ValueError("Vendor file changed during the check")
    return result


def tree_digest(root):
    """Seal relative paths, entry types, contents and executable roles."""
    top = root.lstat()
    if not stat.S_ISDIR(top.st_mode) or top.st_uid != os.getuid() or stat.S_IMODE(top.st_mode) != 0o700:
        raise ValueError("Vendor root must be an owner-only directory")
    records, pending, total = {}, [root], 0
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if len(records) >= MAX_ENTRIES:
                    raise ValueError("Vendor tree entry bound exceeded")
                path = Path(entry.path)
                relative = path.relative_to(root)
                info = entry.stat(follow_symlinks=False)
                if info.st_uid != os.getuid() or info.st_dev != top.st_dev:
                    raise ValueError("Unexpected vendor entry owner or device")
                if stat.S_ISLNK(info.st_mode):
                    record = _link(relative, os.readlink(path))
                elif info.st_mode & 0o7022:
                    raise ValueError("Vendor entry has unsafe permissions")
                elif stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                    record = ["dir"]
                elif stat.S_ISREG(info.st_mode):
                    total += info.st_size
                    if total > MAX_BYTES:
                        raise ValueError("Vendor byte bound exceeded")
                    record = ["file", bool(info.st_mode & stat.S_IXUSR), _file(path, info)]
                else:
                    raise ValueError("Unexpected vendor entry type")
                records[relative.as_posix()] = record
    return _digest(records)


def archive_tree_digest(path, expected_sha256):
    """Owner-side packaging audit: derive the same seal from the pinned archive without extraction."""
    records, total = {}, 0
    with path.open("rb") as raw:
        if file_digest(raw, "sha256").hexdigest() != expected_sha256:
            raise ValueError("Vendor archive digest mismatch")
        raw.seek(0)
        with tarfile.open(fileobj=raw, mode="r|gz") as archive:
            for entry in archive:
                relative = Path(entry.name)
                if (not relative.parts or relative.is_absolute() or ".." in relative.parts or relative.as_posix() != entry.name.rstrip("/")
                        or (relative.parts[0] not in {"runtime", "synapse"} and relative != Path(MANIFEST))
                        or relative.as_posix() in records
                        or len(records) >= MAX_ENTRIES):
                    raise ValueError("Unexpected vendor archive entry")
                if entry.isdir():
                    record = ["dir"]
                elif entry.issym():
                    record = _link(relative, entry.linkname)
                elif entry.isfile():
                    total += entry.size
                    if total > MAX_BYTES:
                        raise ValueError("Vendor archive byte bound exceeded")
                    data = archive.extractfile(entry)
                    if data is None:
                        raise ValueError("Missing vendor archive member bytes")
                    digest = sha256()
                    with data:
                        while chunk := data.read(256 * 1024):
                            digest.update(chunk)
                    record = ["file", bool(entry.mode & stat.S_IXUSR), digest.hexdigest()]
                else:
                    raise ValueError("Unexpected vendor archive entry type")
                records[relative.as_posix()] = record
    return _digest(records)


def verify_vendor(root):
    manifest = root / MANIFEST
    info = manifest.lstat()
    if info.st_size != 305 or _file(manifest, info) != MANIFEST_SHA256 or tree_digest(root) != TREE_SHA256:
        raise ValueError("Mounted Synapse vendor bytes differ from the approved pins")
