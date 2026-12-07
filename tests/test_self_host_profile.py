"""Offline Git-object tests; no app or remote is used."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import FrozenInstanceError, replace
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from patchtrial import self_host_profile as profile
from patchtrial.issue_connect_replay import CASE, DatasetteRuntime
from patchtrial.self_host_profile import LocalSnapshot, check_reviewed_runtime, resolve_snapshot


class SelfHostProfileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="patchtrial-profile-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "bare fixture.git"
        self.git("init", "--bare", "--template=", "--object-format=sha1")

    def git(self, *args, data=None):
        executable = ["/usr/bin/git"]
        if sys.platform == "darwin" and os.uname().machine == "arm64":
            executable = ["/usr/bin/arch", "-arm64", *executable]
        return subprocess.run(
            [*executable, "--git-dir", str(self.repo), "-c", "protocol.allow=never", "-c", "tar.umask=0022", *args],
            input=data, capture_output=True, check=True, timeout=10, cwd=self.root,
            env={"PATH": os.defpath, "HOME": str(self.root), "GIT_CONFIG_NOSYSTEM": "1",
                 "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ALLOW_PROTOCOL": "",
                 "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                 "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
                 "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"},
        ).stdout

    def commit(self, payload, *parents):
        blob = self.git("hash-object", "-w", "--stdin", data=payload).strip().decode("ascii")
        app = self.git("mktree", data=f"100644 blob {blob}\tprobe.txt\n".encode("ascii")).strip().decode("ascii")
        tree = self.git("mktree", data=f"040000 tree {app}\tdatasette\n".encode("ascii")).strip().decode("ascii")
        ancestry = [arg for parent in parents for arg in ("-p", parent)]
        commit = self.git("commit-tree", tree, *ancestry, "-m", "Fixture commit").strip().decode("ascii")
        return commit, tree

    async def test_resolves_exact_commit_from_bare_object_store(self):
        commit, tree = await asyncio.to_thread(self.commit, b"fixture\n")
        result = await resolve_snapshot(LocalSnapshot(self.repo, commit))
        self.assertEqual(result, {"commit": commit, "tree": tree})

    def test_snapshot_descriptor_is_frozen(self):
        snapshot = LocalSnapshot(self.repo, "0" * 40)
        with self.assertRaises(FrozenInstanceError):
            setattr(snapshot, "commit", "1" * 40)

    async def test_snapshot_rejects_refs_abbreviations_and_noncanonical_ids(self):
        commit, _ = await asyncio.to_thread(self.commit, b"fixture\n")
        hex_ref = "a" * 40
        await asyncio.to_thread(self.git, "symbolic-ref", "HEAD", "refs/heads/fixture")
        await asyncio.to_thread(self.git, "update-ref", "refs/heads/fixture", commit)
        await asyncio.to_thread(self.git, "update-ref", "refs/heads/" + hex_ref, commit)
        for invalid in ("HEAD", commit[:12], commit.upper(), commit + "\n", commit + "^", "0" * 40, "é" * 40, hex_ref):
            with self.subTest(commit=invalid), self.assertRaisesRegex(ValueError, "^Invalid local Git snapshot$"):
                await resolve_snapshot(LocalSnapshot(self.repo, invalid))

    async def test_snapshot_rejects_nonbare_git_directory(self):
        self.repo = self.root / ".git"
        await asyncio.to_thread(self.git, "init", "--template=", "--object-format=sha1")
        commit, _ = await asyncio.to_thread(self.commit, b"fixture\n")
        with self.assertRaisesRegex(ValueError, "^Invalid local Git snapshot$"):
            await resolve_snapshot(LocalSnapshot(self.repo, commit))

    async def test_snapshot_rejects_peeled_tag_and_tree_ids(self):
        commit, tree = await asyncio.to_thread(self.commit, b"fixture\n")
        await asyncio.to_thread(self.git, "tag", "-a", "fixture", "-m", "Fixture tag", commit)
        tag = (await asyncio.to_thread(self.git, "rev-parse", "refs/tags/fixture")).strip().decode("ascii")
        for invalid in (tag, tree):
            with self.subTest(commit=invalid), self.assertRaisesRegex(ValueError, "^Invalid local Git snapshot$"):
                await resolve_snapshot(LocalSnapshot(self.repo, invalid))

    async def test_snapshot_ignores_replace_refs(self):
        commit, tree = await asyncio.to_thread(self.commit, b"fixture\n")
        replacement, _ = await asyncio.to_thread(self.commit, b"replacement\n")
        await asyncio.to_thread(self.git, "replace", commit, replacement)
        self.assertEqual(await resolve_snapshot(LocalSnapshot(self.repo, commit)), {"commit": commit, "tree": tree})

    async def test_snapshot_rejects_a_missing_tree_without_diagnostics(self):
        commit, tree = await asyncio.to_thread(self.commit, b"fixture\n")
        (self.repo / "objects" / tree[:2] / tree[2:]).unlink()
        with self.assertRaisesRegex(ValueError, "^Invalid local Git snapshot$"):
            await resolve_snapshot(LocalSnapshot(self.repo, commit))

    def build_reviewed_fixture(self, merge):
        baseline, baseline_tree = self.commit(b"before\n")
        parents = (baseline, self.commit(b"another parent\n")[0]) if merge else (baseline,)
        reference, reference_tree = self.commit(b"after\n", *parents)
        hashes = {
            role: sha256(self.git("archive", "--format=tar", commit, "--", "datasette")).hexdigest()
            for role, commit in (("baseline", baseline), ("reference", reference))
        }
        return replace(CASE, baseline=baseline, reference=reference), baseline_tree, reference_tree, hashes

    @asynccontextmanager
    async def reviewed_fixture(self, *, merge=False):
        case, baseline_tree, reference_tree, hashes = await asyncio.to_thread(self.build_reviewed_fixture, merge)
        # Only the runtime descriptor and pins are substituted; all Git reads are real.
        runtime = Mock(spec=DatasetteRuntime, git_dir=self.repo)
        with patch.multiple(profile, CASE=case,
                            REVIEWED_BASELINE_TREE=baseline_tree, REVIEWED_REFERENCE_TREE=reference_tree,
                            _BASELINE_ARCHIVE_SHA256=hashes["baseline"], _REFERENCE_ARCHIVE_SHA256=hashes["reference"]):
            yield runtime, hashes

    async def test_runtime_returns_hashes_of_both_reviewed_archives(self):
        async with self.reviewed_fixture() as (runtime, hashes):
            self.assertEqual(await check_reviewed_runtime(runtime), hashes)
            runtime.assert_not_called()

    async def test_runtime_rejects_extra_reference_parents(self):
        async with self.reviewed_fixture(merge=True) as (runtime, _):
            with self.assertRaisesRegex(ValueError, "^Invalid reviewed Datasette runtime$"):
                await check_reviewed_runtime(runtime)

    async def test_runtime_requires_both_reviewed_tree_ids(self):
        async with self.reviewed_fixture() as (runtime, _):
            for pin in ("REVIEWED_BASELINE_TREE", "REVIEWED_REFERENCE_TREE"):
                with self.subTest(pin=pin), patch.object(profile, pin, "0" * 40), self.assertRaises(ValueError):
                    await check_reviewed_runtime(runtime)

    async def test_runtime_requires_both_reviewed_archive_digests(self):
        async with self.reviewed_fixture() as (runtime, _):
            for pin in ("_BASELINE_ARCHIVE_SHA256", "_REFERENCE_ARCHIVE_SHA256"):
                with self.subTest(pin=pin), patch.object(profile, pin, "0" * 64), self.assertRaises(ValueError):
                    await check_reviewed_runtime(runtime)

    async def test_runtime_rejects_archive_output_over_the_byte_cap(self):
        async with self.reviewed_fixture() as (runtime, _):
            with patch.object(profile, "MAX_ARCHIVE", 512), self.assertRaises(ValueError):
                await check_reviewed_runtime(runtime)
