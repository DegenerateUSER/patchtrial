"""Offline Git provenance for the self-hosted Datasette #1681 profile."""
import asyncio
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from hashlib import sha1, sha256
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

from benchmarks.run import MAX_ARCHIVE, git

from .issue_connect_replay import CASE, DatasetteRuntime


# Root trees and app tar bytes from the reviewed Datasette #1681 preflight.
REVIEWED_BASELINE_TREE = "49eb7aca66f6173541c840ee65bca0272dc5aca9"
REVIEWED_REFERENCE_TREE = "afe9e9c9884dbfbc750784fa70c9941d0e4f58b8"
_BASELINE_ARCHIVE_SHA256 = "92d35e101311d4a3fed06c0b1d0746dfc2d8dac7613bfb262a52e2bbe5f8a985"
_REFERENCE_ARCHIVE_SHA256 = "2484e033f7e228bbdf2a6a0e656c3f82d22689756b77b8b0a00f95c9a6475112"


_OID = re.compile(rb"[0-9a-f]{40}")
_MAX_COMMIT = 1024 * 1024
_READ_ERRORS = (OSError, RuntimeError, ValueError, subprocess.SubprocessError)


@dataclass(frozen=True)
class LocalSnapshot:
    """Operator-supplied bare Git directory and literal SHA-1 commit ID."""

    git_dir: Path
    commit: str


@dataclass(frozen=True)
class LocalFolder:
    """Operator-enrolled working folder and trusted repository holding the reviewed tree."""

    directory: Path
    git_dir: Path


async def _bare_repo(git_dir: Path) -> Path:
    if not isinstance(git_dir, Path):
        raise ValueError
    repo = git_dir.resolve(strict=True)
    if not repo.is_dir() or await asyncio.to_thread(
        git, repo, Path(os.devnull), "rev-parse", "--is-bare-repository"
    ) != b"true\n":
        raise ValueError
    return repo


async def _bounded_git(repo: Path, maximum: int, *args: str) -> bytes:
    # Mirrors benchmarks.run.git, but bounds stdout before buffering raw objects or tar bytes.
    command = ["/usr/bin/git"]
    if sys.platform == "darwin" and os.uname().machine == "arm64":
        command = ["/usr/bin/arch", "-arm64", *command]
    process = await asyncio.create_subprocess_exec(
        *command, "--no-pager", "--git-dir", str(repo), "-c", "protocol.allow=never",
        "-c", "core.hooksPath=/dev/null", "-c", "tar.umask=0022", *args,
        env={"PATH": os.defpath, "HOME": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
             "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ALLOW_PROTOCOL": "", "GIT_NO_REPLACE_OBJECTS": "1",
             "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    assert process.stdout is not None
    output = bytearray()
    try:
        async with asyncio.timeout(15):
            while chunk := await process.stdout.read(min(65536, maximum + 1 - len(output))):
                output.extend(chunk)
                if len(output) > maximum:
                    raise ValueError
            if await process.wait() != 0:
                raise ValueError
    except BaseException:
        with suppress(ProcessLookupError):
            process.kill()
        with suppress(TimeoutError):
            async with asyncio.timeout(2):
                await process.communicate()
        raise
    return bytes(output)


async def _read_object(repo: Path, kind: str, oid: bytes, maximum: int) -> bytes:
    if not _OID.fullmatch(oid):
        raise ValueError
    raw = await _bounded_git(repo, maximum, "cat-file", kind, oid.decode("ascii"))
    # cat-file can peel a tag; require the returned bytes to identify the literal object.
    digest = sha1(f"{kind} {len(raw)}\0".encode("ascii"), usedforsecurity=False)
    digest.update(raw)
    if digest.hexdigest().encode("ascii") != oid:
        raise ValueError
    return raw


async def _commit_tree(repo: Path, commit: str) -> tuple[str, tuple[bytes, ...]]:
    raw = await _read_object(repo, "commit", commit.encode("ascii"), _MAX_COMMIT)
    header, separator, _ = raw.partition(b"\n\n")
    first, *rest = header.split(b"\n")
    if not separator or not first.startswith(b"tree "):
        raise ValueError
    tree = first.removeprefix(b"tree ")
    await _read_object(repo, "tree", tree, MAX_ARCHIVE)
    parents = tuple(line.removeprefix(b"parent ") for line in rest if line.startswith(b"parent "))
    if any(not _OID.fullmatch(parent) for parent in parents):
        raise ValueError
    return tree.decode("ascii"), parents



def _check_folder(directory: Path, tree: bytes, *, max_bytes=16 * 1024 * 1024) -> None:
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    entries = [entry for entry in tree.split(b'\0') if entry]
    if not 1 <= len(entries) <= 2000:
        raise ValueError
    remaining = max_bytes
    with ExitStack() as root:
        root_fd = os.open(directory, directory_flags)
        root.callback(os.close, root_fd)
        for entry in entries:
            header, _, name = entry.partition(b'\t')
            mode, kind, oid = header.split(b' ')
            parts = name.split(b'/')
            if (mode not in (b'100644', b'100755') or kind != b'blob' or not _OID.fullmatch(oid)
                    or any(part in (b'', b'.', b'..', b'.git') for part in parts)):
                raise ValueError
            with ExitStack() as parents:
                parent = root_fd
                for part in parts[:-1]:
                    parent = os.open(part, directory_flags, dir_fd=parent)
                    parents.callback(os.close, parent)
                fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                with os.fdopen(fd, 'rb') as file:
                    info = os.fstat(file.fileno())
                    expected_mode = b'100755' if info.st_mode & stat.S_IXUSR else b'100644'
                    if not stat.S_ISREG(info.st_mode) or expected_mode != mode or info.st_size > remaining:
                        raise ValueError
                    data = file.read(info.st_size + 1)
                digest = sha1(f'blob {len(data)}\0'.encode('ascii'), usedforsecurity=False)
                digest.update(data)
                if len(data) != info.st_size or digest.hexdigest().encode('ascii') != oid:
                    raise ValueError
                remaining -= len(data)


async def _resolve_folder(snapshot: LocalFolder) -> dict:
    repo = await _bare_repo(snapshot.git_dir)
    tree, _ = await _commit_tree(repo, CASE.reference)
    if tree != REVIEWED_REFERENCE_TREE or not snapshot.directory.is_absolute():
        raise ValueError
    tracked = await _bounded_git(repo, MAX_ARCHIVE, 'ls-tree', '-rz', CASE.reference)
    await asyncio.to_thread(_check_folder, snapshot.directory, tracked)
    return {'commit': CASE.reference, 'tree': tree}

async def resolve_snapshot(snapshot: LocalSnapshot | LocalFolder) -> dict:
    """Return the exact commit and tree IDs without exposing Git diagnostics."""
    try:
        if isinstance(snapshot, LocalFolder):
            return await _resolve_folder(snapshot)
        if not isinstance(snapshot, LocalSnapshot) or not isinstance(snapshot.commit, str):
            raise ValueError
        if not _OID.fullmatch(snapshot.commit.encode("ascii")):
            raise ValueError
        repo = await _bare_repo(snapshot.git_dir)
        tree, _ = await _commit_tree(repo, snapshot.commit)
        return {"commit": snapshot.commit, "tree": tree}
    except _READ_ERRORS:
        raise ValueError("Invalid local Git snapshot") from None


async def check_reviewed_runtime(runtime: DatasetteRuntime) -> dict:
    """Verify both pinned app archives in memory; never invoke the runtime."""
    try:
        if not isinstance(runtime, DatasetteRuntime):
            raise ValueError
        repo = await _bare_repo(runtime.git_dir)
        baseline_tree, _ = await _commit_tree(repo, CASE.baseline)
        reference_tree, parents = await _commit_tree(repo, CASE.reference)
        if (baseline_tree != REVIEWED_BASELINE_TREE or reference_tree != REVIEWED_REFERENCE_TREE
                or parents != (CASE.baseline.encode("ascii"),)):
            raise ValueError

        hashes = {}
        for role, commit, expected in (
            ("baseline", CASE.baseline, _BASELINE_ARCHIVE_SHA256),
            ("reference", CASE.reference, _REFERENCE_ARCHIVE_SHA256),
        ):
            digest = sha256(await _bounded_git(repo, MAX_ARCHIVE, "archive", "--format=tar",
                                              commit, "--", *CASE.extract)).hexdigest()
            if digest != expected:
                raise ValueError
            hashes[role] = digest
        return hashes
    except _READ_ERRORS:
        raise ValueError("Invalid reviewed Datasette runtime") from None
