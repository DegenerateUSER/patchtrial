"""Offline tests for the fixed Team worker; no container engine is invoked."""
from copy import deepcopy
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from importlib import import_module
from io import StringIO
import json
import os
from pathlib import Path
import platform
import socket
import sys
from tempfile import gettempdir
from threading import Event
import time
from typing import Any, Callable
import unittest
from unittest.mock import patch


CASE = "datasette-1681"
BASE = "f40d838429f0c3ef963bb1561024b630f5f24804"
REFERENCE = "82ed8d47f9c45c3ca3a28f58c66efdcf0e3640fd"
FIXTURE = "95384de81c7ddb1192129036cb0aa0d80a15ebc7e8726c792187ef2a926e6d6d"
TOOL = "b2bd954f1a041303bcbb40778baf283a7b755ce64e014c86fafb13be47fbb935"
ARCHIVES = {
    "baseline": "92d35e101311d4a3fed06c0b1d0746dfc2d8dac7613bfb262a52e2bbe5f8a985",
    "reference": "2484e033f7e228bbdf2a6a0e656c3f82d22689756b77b8b0a00f95c9a6475112",
}
IMAGE = "sha256:" + "a" * 64
SEED = "b" * 64  # Deliberately not the host's SQLite file digest.
CID = "d" * 64


def worker_module():
    try:
        from patchtrial import team_worker
    except ImportError as exc:
        raise AssertionError("The fixed Team worker is not implemented") from exc
    return team_worker


def sample_envelope():
    """Construct a labeled mock in the retained replay's wire shape."""
    steps = (("control", "2"), ("above-decimal", "3.5"), ("above-negative", "-2"))
    values = {2: -1.5, 3: 0.0, 4: 2.0, 5: 3.5, 6: 4.25}
    captures = {}
    for role, results in (("baseline", ([5, 6], [], [])), ("reference", ([5, 6], [6], [2, 3, 4, 5, 6]))):
        calls = []
        for (step, threshold), ids in zip(steps, results, strict=True):
            calls.append({"step": step, "tool": "run_benchmark_step", "bridge_http": 200, "app": {
                "method": "GET", "path": f"/readings/adjusted.json?value__gt={threshold}&_sort=id", "status": 200,
                "body": {"ok": True, "truncated": False, "next": None, "next_url": None,
                         "rows": [{"id": ident, "value": values[ident]} for ident in ids]},
            }})
        captures[role] = {"calls": calls, "source_archive_sha256": ARCHIVES[role], "state": {"sqlite_unchanged": True}}
    return {
        "schema": "patchtrial-synapse-capture/v2", "case_id": CASE, "fixture_sha256": FIXTURE,
        "synapse_cli_version": "0.1.9", "synapse_sha256": TOOL, "captures": captures,
        "comparison": {"schema": "patchtrial-functional-comparison/v1", "case_id": CASE,
                       "baseline_commit": BASE, "reference_commit": REFERENCE, "seed_sha256": SEED,
                       "expectations": {"control": {"above_two": [999]}},
                       "builds": {role: {"commit": commit, "seed_sha256": SEED,
                                         "control": {"above_two": [999]}, "outcome": {}}
                                  for role, commit in (("baseline", BASE), ("reference", REFERENCE))}},
        "verdict": {"verdict": "HOLD", "reason": "IGNORED_GUEST_CLAIM"},
    }


class HostOracleTests(unittest.TestCase):
    def test_review_pins_the_case_and_keeps_host_assertions(self):
        review = worker_module().review_case(IMAGE)
        self.assertEqual((review["case_id"], review["baseline_commit"], review["reference_commit"]), (CASE, BASE, REFERENCE))
        self.assertEqual(review["worker"]["image_id"], IMAGE)
        self.assertEqual(review["worker"]["schema"], "patchtrial-synapse-capture/v2")
        self.assertEqual(review["assertions"]["fixed"]["above_negative_two"], [2, 3, 4, 5, 6])

    def test_host_verifies_six_calls_without_trusting_guest_derived_fields(self):
        packet = sample_envelope()
        packet["captures"]["reference"]["calls"][0]["app"]["body"]["diagnostic"] = "DO_NOT_COPY"
        result = worker_module().verify_job(packet)
        self.assertEqual(result["status"], "VERIFIED")
        self.assertTrue(all(result["checks"].values()))
        evidence = result["evidence"]
        self.assertEqual(evidence["comparison"]["expectations"]["control"]["above_two"], [5, 6])
        self.assertEqual([len(evidence["captures"][role]["calls"]) for role in ARCHIVES], [3, 3])
        self.assertNotIn("DO_NOT_COPY", str(result))
        self.assertNotIn("IGNORED_GUEST_CLAIM", str(result))

    def test_worker_claimed_green_does_not_mask_wrong_reference_rows(self):
        packet = sample_envelope()
        packet["verdict"] = {"verdict": "VERIFIED"}
        packet["captures"]["reference"]["calls"][2]["app"]["body"]["rows"].pop()
        result = worker_module().verify_job(packet)
        self.assertEqual((result["status"], result["reason"]), ("HOLD", "REFERENCE_OUTCOME_MISMATCH"))
        self.assertFalse(result["checks"]["reference_matches"])

    def test_bad_call_and_provenance_never_verify(self):
        original = sample_envelope()
        for path, value in (
            (("case_id",), "datasette-3003"), (("schema",), "other"), (("fixture_sha256",), "c" * 64),
            (("synapse_sha256",), "c" * 64), (("synapse_cli_version",), "0.0.0"),
            (("captures", "baseline", "source_archive_sha256"), ARCHIVES["reference"]),
            (("captures", "reference", "state", "sqlite_unchanged"), 1),
            (("comparison", "baseline_commit"), REFERENCE),
            (("comparison", "builds", "reference", "commit"), BASE),
            (("comparison", "builds", "reference", "seed_sha256"), "c" * 64),
            (("comparison", "seed_sha256"), "NOT_A_HASH"),
            (("captures", "baseline", "calls"), []),
            (("captures", "baseline", "calls", 0, "step"), "above-decimal"),
            (("captures", "baseline", "calls", 0, "tool"), "another_tool"),
            (("captures", "baseline", "calls", 0, "bridge_http"), 502),
            (("captures", "baseline", "calls", 0, "app", "status"), 503),
            (("captures", "baseline", "calls", 0, "app", "status"), 200.0),
            (("captures", "baseline", "calls", 0, "app", "path"), "/other"),
            (("captures", "baseline", "calls", 0, "app", "method"), "POST"),
            (("captures", "baseline", "calls", 0, "app", "body", "next"), "more"),
            (("captures", "baseline", "calls", 0, "app", "body", "rows", 0, "value"), 999),
        ):
            with self.subTest(path=path):
                packet = deepcopy(original)
                target: Any = packet
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                result = worker_module().verify_job(packet)
                self.assertEqual(result["status"], "HOLD")
                if isinstance(value, str) and value in {"another_tool", "/other", "more"}:
                    self.assertNotIn(value, str(result))

    def test_worker_error_falls_back_instead_of_echoing_diagnostics(self):
        error = worker_module().WorkerError("podman: stderr with an environment path")
        self.assertEqual(error.reason, "WORKER_ERROR")
        self.assertEqual(str(error), "WORKER_ERROR")


class MockPodman:
    """Record fixed commands, but never execute Podman or start a guest."""

    def __init__(self):
        self.argv = []
        self.local_info = {"host": {"os": "linux", "arch": "arm64", "serviceIsRemote": False,
                                    "security": {"rootless": True}, "cgroupVersion": "v2",
                                    "cgroupControllers": ["cpu", "memory", "pids"]}}
        self.image = [{"Id": IMAGE, "Architecture": "arm64", "Os": "linux"}]
        self.orphan = False
        self.occupied_names = set()
        self.own_cid = False
        self.launch: Callable[..., tuple[int, bytes]] | None = None
        self.remove: Callable[..., tuple[int, bytes]] | None = None

    def __call__(self, argv, *, env, deadline, limit, stop=None):
        self.argv.append(list(argv))
        assert argv[0:2] == ("/usr/bin/podman", "--remote=false")
        hooks = Path(argv[2].split("=", 1)[1])
        mounts = Path(argv[3].split("=", 1)[1])
        assert hooks.is_dir() and list(hooks.iterdir()) == []
        assert mounts.read_bytes() == b""
        assert Path(env["CONTAINERS_CONF"]).read_bytes() == b""
        assert not {"CONTAINER_HOST", "CONTAINER_CONNECTION", "HTTP_PROXY", "DOCKER_HOST"} & set(env)
        args = argv[4:]
        if args == ("info", "--format=json"):
            return 0, json.dumps(self.local_info).encode()
        if args == ("image", "inspect", IMAGE):
            return 0, json.dumps(self.image).encode()
        if args[:2] == ("container", "exists"):
            return int(not (self.own_cid or self.orphan and args[-1] != CID or args[-1] in self.occupied_names)), b""
        if args[0] == "run" and self.launch is not None:
            return self.launch(args, stop)
        if args[0] == "rm" and self.remove is not None:
            return self.remove(args)
        raise AssertionError(f"unexpected mock Podman request: {args}")


class PodmanStatusTests(unittest.TestCase):
    def setUp(self):
        self.module = worker_module()
        self.command = MockPodman()
        self.enterContext(patch.object(self.module, "_command", self.command))

    def supported(self):
        self.enterContext(patch.object(sys, "platform", "linux"))
        self.enterContext(patch.object(platform, "machine", return_value="aarch64"))
        self.enterContext(patch.object(os, "getuid", return_value=23456))
        self.enterContext(patch.object(os, "geteuid", return_value=23456))
        self.enterContext(patch.object(os, "access", return_value=True))
        self.enterContext(patch.object(self.module, "_podman_environment", return_value={"HOME": "/local-test"}))

    def test_non_linux_never_calls_the_engine(self):
        with patch.object(sys, "platform", "darwin"):
            worker = self.module.PodmanWorker(IMAGE, "lab-team")
            self.assertEqual(worker.status(), {"status": "UNAVAILABLE", "reason": "UNSUPPORTED_HOST"})
            with self.assertRaises(self.module.WorkerError) as error:
                worker.observe("run-1", Event())
            self.assertEqual(error.exception.reason, "UNSUPPORTED_HOST")
        self.assertEqual(self.command.argv, [])

    def test_neither_no_pin_nor_mutable_tags_touch_the_engine(self):
        self.supported()
        for pin, reason in ((None, "IMAGE_NOT_PINNED"), ("trusted:latest", "INVALID_IMAGE_PIN"),
                            (IMAGE + "\n", "INVALID_IMAGE_PIN"), (IMAGE[7:], "INVALID_IMAGE_PIN")):
            with self.subTest(pin=pin):
                worker = self.module.PodmanWorker(pin, "lab-team")
                self.assertEqual(worker.status(), {"status": "UNAVAILABLE", "reason": reason})
        self.assertEqual(self.command.argv, [])

    def test_only_local_rootless_cgroup2_and_exact_arm64_image_can_be_ready(self):
        self.supported()
        worker = self.module.PodmanWorker(IMAGE, "lab-team")
        self.assertEqual(worker.status(), {"status": "READY", "reason": "READY"})
        self.command.local_info["host"]["serviceIsRemote"] = True
        self.assertEqual(worker.status()["status"], "UNAVAILABLE")
        self.command.local_info["host"]["serviceIsRemote"] = False
        self.command.local_info["host"]["security"]["rootless"] = False
        self.assertEqual(worker.status()["status"], "UNAVAILABLE")
        self.command.local_info["host"]["security"]["rootless"] = True
        self.command.local_info["host"]["cgroupVersion"] = "v1"
        self.assertEqual(worker.status()["status"], "UNAVAILABLE")
        self.command.local_info["host"]["cgroupVersion"] = "v2"
        self.command.local_info["host"]["cgroupControllers"] = ["memory", "pids"]
        self.assertEqual(worker.status()["status"], "UNAVAILABLE")
        self.command.local_info["host"]["cgroupControllers"] = ["cpu", "memory", "pids"]
        for key, value in (("Architecture", "amd64"), ("Os", "darwin"), ("Id", "sha256:" + "f" * 64)):
            with self.subTest(field=key):
                prior, self.command.image[0][key] = self.command.image[0][key], value
                self.assertEqual(worker.status()["status"], "UNAVAILABLE")
                self.command.image[0][key] = prior

    def test_fixed_name_with_an_orphan_is_never_removed_or_run(self):
        self.supported()
        self.command.orphan = True
        worker = self.module.PodmanWorker(IMAGE, "lab-team")
        self.assertEqual(worker.status(), {"status": "UNAVAILABLE", "reason": "CONTAINER_NAME_IN_USE"})
        with self.assertRaises(self.module.WorkerError) as error:
            worker.observe("different-run", Event())
        self.assertEqual(error.exception.reason, "CONTAINER_NAME_IN_USE")
        probes = [argv[4:] for argv in self.command.argv if argv[4:6] == ["container", "exists"]]
        self.assertEqual(len(probes), 2)
        self.assertEqual(probes[0], probes[1])
        self.assertRegex(probes[0][-1], r"^patchtrial-team-datasette-1681-[0-9a-f]{24}$")

    def test_other_case_orphan_blocks_preflight_after_process_restart(self):
        self.supported()
        prior = self.module.PodmanWorker(IMAGE, "lab-team", "kanboard-5376")
        self.command.occupied_names.add(prior._name)
        restarted = self.module.PodmanWorker(IMAGE, "lab-team", CASE)
        self.assertEqual(restarted.status(), {"status": "UNAVAILABLE", "reason": "CONTAINER_NAME_IN_USE"})
        with self.assertRaises(self.module.WorkerError) as error:
            restarted.observe("new", Event())
        self.assertEqual(error.exception.reason, "CONTAINER_NAME_IN_USE")
        self.assertFalse(any(argv[4] in ("run", "rm") for argv in self.command.argv))

    def test_v2_cases_share_one_atomic_container_name_and_block_legacy_slots(self):
        self.supported()
        datasette = self.module.PodmanWorker(IMAGE, "lab-team", CASE, shared_slot=True)
        kanboard = self.module.PodmanWorker(IMAGE, "lab-team", "kanboard-5376", shared_slot=True)
        legacy = self.module.PodmanWorker(IMAGE, "lab-team", CASE)
        self.assertEqual(datasette._name, kanboard._name)
        self.assertNotEqual(datasette._name, legacy._name)
        self.command.occupied_names.add(legacy._name)
        self.assertEqual(datasette.status()["reason"], "CONTAINER_NAME_IN_USE")

    def test_observe_launches_one_locked_down_digest_and_returns_raw(self):
        self.supported()
        packet = sample_envelope()

        def launch(args, stop):
            self.assertFalse(stop.is_set())
            self.assertEqual(args[-4:], (IMAGE, "-B", "-m", "patchtrial.team_guest"))
            self.assertEqual(set(args[1:-4]) - {flag for flag in args if flag.startswith(("--name=", "--cidfile="))}, {
                "--rm", "--pull=never", "--platform=linux/arm64", "--network=none", "--no-hosts",
                "--hostname=patchtrial", "--read-only", "--read-only-tmpfs=false", "--image-volume=ignore",
                "--http-proxy=false", "--unsetenv-all", "--user=10000:10000", "--cap-drop=ALL",
                "--security-opt=no-new-privileges", "--pid=private", "--ipc=private", "--uts=private",
                "--cgroupns=private", "--cgroups=enabled", "--memory=512m", "--memory-swap=512m", "--pids-limit=64",
                "--cpus=1", "--timeout=90", "--stop-timeout=2", "--log-driver=none", "--no-healthcheck",
                "--tmpfs=/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777", "--workdir=/opt/patchtrial/code",
                "--entrypoint=/opt/patchtrial/runner/bin/python",
            })
            return 0, json.dumps(packet).encode()

        self.command.launch = launch
        result = self.module.PodmanWorker(IMAGE, "lab-team").observe("untrusted-id --volume=/host", Event())
        self.assertEqual(result, packet)
        self.assertNotIn("untrusted-id", str(self.command.argv))
        self.assertEqual(sum(argv[4] == "run" for argv in self.command.argv), 1)
        self.assertEqual(self.command.argv[-1][4:6], ["container", "exists"])

    def test_late_stop_cleans_only_the_owned_cid_and_never_returns_a_green_result(self):
        self.supported()
        stop = Event()

        def launch(args, _stop):
            cid = Path(next(arg.split("=", 1)[1] for arg in args if arg.startswith("--cidfile=")))
            cid.write_text(CID)
            self.command.own_cid = True
            return 0, json.dumps(sample_envelope()).encode()

        def remove(args):
            self.assertEqual(args, ("rm", "--force", "--ignore", "--time=2", CID))
            self.command.own_cid = False
            stop.set()  # After the successful guest output, during cleanup.
            return 0, b""

        self.command.launch, self.command.remove = launch, remove
        worker = self.module.PodmanWorker(IMAGE, "lab-team")
        with self.assertRaises(self.module.WorkerError) as error:
            worker.observe("late", stop)
        self.assertEqual(error.exception.reason, "WORKER_CANCELLED")
        self.assertEqual(self.command.argv[-2][4:], ["container", "exists", CID])
        self.assertEqual(worker.status()["status"], "READY")

    def test_uncertain_cleanup_cannot_return_guest_output_or_remove_an_unowned_name(self):
        self.supported()

        def launch_without_cid(args, _stop):
            self.command.orphan = True
            return 0, json.dumps(sample_envelope()).encode()

        self.command.launch = launch_without_cid
        worker = self.module.PodmanWorker(IMAGE, "lab-team")
        with self.assertRaises(self.module.WorkerError) as error:
            worker.observe("cleanup", Event())
        self.assertEqual(error.exception.reason, "CONTAINER_CLEANUP_FAILED")
        self.assertFalse(any(argv[4] == "rm" for argv in self.command.argv))
        self.assertEqual(worker.status()["reason"], "CONTAINER_NAME_IN_USE")

    def test_invalid_process_output_is_not_echoed(self):
        self.supported()
        worker = self.module.PodmanWorker(IMAGE, "lab-team")
        for code, raw, reason in (
            (1, b"DO_NOT_LEAK_GUEST_DIAGNOSTICS", "GUEST_PROCESS_FAILED"),
            (0, b"DO_NOT_LEAK_GUEST_DIAGNOSTICS", "INVALID_GUEST_ENVELOPE"),
            (0, b'{"case_id": "first", "case_id": "second"}', "INVALID_GUEST_ENVELOPE"),
        ):
            with self.subTest(exit_code=code, reason=reason):
                self.command.launch = lambda *_: (code, raw)
                with self.assertRaises(self.module.WorkerError) as error:
                    worker.observe("bad-output", Event())
                self.assertEqual(str(error.exception), reason)


class CommandCaptureTests(unittest.TestCase):
    """Exercise the asynchronous pipe with harmless ordinary Python children."""

    def call_python(self, code, *, limit, seconds: float = 3):
        return worker_module()._command((sys.executable, "-I", "-B", "-c", code), env={"LC_ALL": "C"},
                                        deadline=time.monotonic() + seconds, limit=limit)

    def test_bounded_stdout_with_large_discarded_stderr(self):
        status, raw = self.call_python("import sys; sys.stderr.write('x' * 200000); print('done')", limit=5)
        self.assertEqual((status, raw), (0, b"done\n"))

    def test_spam_limit_is_enforced_while_child_is_alive(self):
        with self.assertRaises(worker_module().WorkerError) as error:
            self.call_python("import os, time; os.write(1, b'x' * 100000); time.sleep(10)", limit=15)
        self.assertEqual(error.exception.reason, "STDOUT_LIMIT")

    def test_deadline_still_applies_after_stdout_closes(self):
        with self.assertRaises(worker_module().WorkerError) as error:
            self.call_python("import os, time; os.close(1); time.sleep(10)", limit=10, seconds=0.3)
        self.assertEqual(error.exception.reason, "WORKER_TIMEOUT")


class GuestEntryTests(unittest.TestCase):
    def invoke(self, *, bad_archive=None, interfaces=((1, "lo"),), uid=10000):
        guest = import_module("patchtrial.team_guest")
        self.assertEqual(guest.ARCHIVE_SHA256, ARCHIVES)
        packet = sample_envelope()
        archives = {role: role.encode() for role in ARCHIVES}
        expected = {role: sha256(data).hexdigest() for role, data in archives.items()}
        events = []

        def archive(repo, scratch, *args):
            self.assertEqual(str(repo), "/opt/patchtrial/datasette.git")
            self.assertTrue(scratch.is_dir())
            role = {BASE: "baseline", REFERENCE: "reference"}[args[2]]
            self.assertEqual(args, ("archive", "--format=tar", args[2], "--", "datasette"))
            events.append(role)
            return b"unreviewed source" if role == bad_archive else archives[role]

        def replay(case, repo, python, scratch):
            self.assertEqual(events, ["baseline", "reference"])
            self.assertEqual((case, str(repo), str(python)), (CASE, "/opt/patchtrial/datasette.git", "/opt/patchtrial/app/bin/python"))
            self.assertTrue(scratch.is_dir())
            events.append("replay")
            print("discarded replay diagnostic")
            return packet

        out, err = StringIO(), StringIO()
        with (patch.object(sys, "argv", ["team_guest"]), patch.object(sys, "platform", "linux"),
              patch.object(platform, "machine", return_value="aarch64"), patch.object(socket, "if_nameindex", return_value=interfaces),
              patch.object(os, "getuid", return_value=uid), patch.object(os, "geteuid", return_value=uid),
              patch.object(os, "getgid", return_value=10000), patch.object(os, "getegid", return_value=10000),
              patch.object(guest, "GUEST_TMP", Path(gettempdir())), patch.object(guest, "ARCHIVE_SHA256", expected),
              patch.object(guest, "git", archive), patch.object(guest, "replay", replay), redirect_stdout(out), redirect_stderr(err)):
            code = guest.main()
        return code, out.getvalue(), events, packet

    def test_guest_emits_raw_evidence_only_after_both_pinned_archives(self):
        code, output, events, packet = self.invoke()
        self.assertEqual((code, events), (0, ["baseline", "reference", "replay"]))
        self.assertEqual(json.loads(output), packet)

    def test_guest_never_replays_with_an_unreviewed_archive(self):
        for role in ARCHIVES:
            with self.subTest(role=role):
                code, output, events, _ = self.invoke(bad_archive=role)
                self.assertEqual((code, output), (1, ""))
                self.assertNotIn("replay", events)

    def test_guest_guard_rejects_root_and_nonloopback_before_git(self):
        for uid, interfaces in ((0, ((1, "lo"),)), (10000, ((1, "lo"), (2, "eth0")))):
            with self.subTest(uid=uid, interfaces=interfaces):
                code, output, events, _ = self.invoke(uid=uid, interfaces=interfaces)
                self.assertEqual((code, output, events), (1, "", []))
