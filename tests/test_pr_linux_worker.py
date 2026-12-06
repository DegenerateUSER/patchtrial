"""Offline policy tests; the real container engine and both apps stay stopped."""
import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


PIN = "sha256:" + "a" * 64
PYTHON = "/opt/patchtrial/app/bin/python"
CID = "b" * 64


def worker_module():
    try:
        from patchtrial import pr_linux_worker
    except ImportError as exc:
        raise AssertionError("LinuxWorker is not implemented") from exc
    return pr_linux_worker


class FakePodman:
    """Only the external Podman boundary is simulated."""

    def __init__(self):
        self.host = {"os": "linux", "arch": "arm64", "serviceIsRemote": False,
                     "security": {"rootless": True}, "cgroupVersion": "v2",
                     "cgroupControllers": ["cpu", "memory", "pids"]}
        self.image = [{"Id": PIN, "Os": "linux", "Architecture": "arm64"}]
        self.responses = {}
        self.calls = []
        self.containers = {}

    def __call__(self, prefix, *args, deadline):
        self.calls.append(tuple(args))
        if args in self.responses:
            return self.responses[args]
        if args == ("info", "--format=json"):
            return 0, json.dumps({"host": self.host}).encode()
        if args == ("image", "inspect", PIN):
            return 0, json.dumps(self.image).encode()
        if args[:2] == ("container", "exists"):
            return int(args[-1] not in (self.containers.keys() | set(self.containers.values()))), b""
        if args[:2] == ("rm", "--force"):
            self.containers = {name: cid for name, cid in self.containers.items() if cid != args[-1]}
            return 0, b""
        raise AssertionError(f"Unexpected control command: {args}")


class LocalPodmanTest(unittest.TestCase):
    def setUp(self):
        self.module = worker_module()
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.podman = FakePodman()
        self.enterContext(patch.object(self.module.sys, "platform", "linux"))
        self.enterContext(patch.object(self.module.platform, "machine", return_value="aarch64"))
        self.enterContext(patch.object(self.module.os, "access", return_value=True))
        self.enterContext(patch.object(self.module, "_host_environment", return_value={
            "HOME": str(self.root), "XDG_RUNTIME_DIR": str(self.root), "PATH": "/usr/bin:/bin", "LC_ALL": "C",
        }))
        self.enterContext(patch.object(self.module, "_podman", self.podman))


class ReadinessTests(LocalPodmanTest):
    def test_approved_image_identity_is_read_only(self):
        worker = self.module.LinuxWorker(PIN)
        self.assertEqual(getattr(worker, "image_id", None), PIN)
        with self.assertRaises(AttributeError):
            setattr(worker, "image_id", "sha256:" + "b" * 64)

    def test_requires_exact_local_linux_arm64_image(self):
        worker = self.module.LinuxWorker(PIN)
        self.assertIsNone(worker.readiness_reason())
        self.assertEqual(self.podman.calls, [("info", "--format=json"), ("image", "inspect", PIN)])
        self.podman.image[0]["Id"] = PIN[7:]
        self.assertIsNone(worker.readiness_reason())
        for image in ([], [self.podman.image[0]] * 2, [{"Id": PIN[7:19], "Os": "linux", "Architecture": "arm64"}],
                      [{"Id": PIN, "Os": "windows", "Architecture": "arm64"}],
                      [{"Id": PIN, "Os": "linux", "Architecture": "amd64"}]):
            with self.subTest(image=image):
                self.podman.image = image
                self.assertEqual(worker.readiness_reason(), "PINNED_IMAGE_UNAVAILABLE")

    def test_invalid_pin_is_never_given_to_podman(self):
        for value in (None, "", "latest", "--all", PIN + "\n", "sha256:" + "F" * 64, PIN[:24]):
            with self.subTest(value=value):
                self.assertIn(self.module.LinuxWorker(value).readiness_reason(),  # type: ignore[arg-type]
                              ("IMAGE_NOT_PINNED", "INVALID_IMAGE_PIN"))
        self.assertEqual(self.podman.calls, [])

    def test_mac_wrong_arch_and_root_are_refused_before_using_podman(self):
        worker = self.module.LinuxWorker(PIN)
        with patch.object(self.module.sys, "platform", "darwin"):
            self.assertEqual(worker.readiness_reason(), "UNSUPPORTED_HOST")
        with patch.object(self.module.platform, "machine", return_value="x86_64"):
            self.assertEqual(worker.readiness_reason(), "UNSUPPORTED_HOST")
        with patch.object(self.module.os, "getuid", return_value=0):
            self.assertEqual(worker.readiness_reason(), "UNSUPPORTED_HOST")
        with patch.object(self.module.os, "geteuid", return_value=0):
            self.assertEqual(worker.readiness_reason(), "UNSUPPORTED_HOST")
        with patch.object(self.module.os, "access", return_value=False):
            self.assertEqual(worker.readiness_reason(), "PODMAN_NOT_INSTALLED")
        self.assertEqual(self.podman.calls, [])

    def test_requires_verified_local_rootless_delegated_cgroups(self):
        worker = self.module.LinuxWorker(PIN)
        for field, bad_values in (
            ("os", ["freebsd"]), ("arch", ["amd64"]), ("serviceIsRemote", [None, True, "false", 0]),
            ("security", [{}, {"rootless": 1}, {"rootless": False}]), ("cgroupVersion", ["v1"]),
            ("cgroupControllers", [["memory", "pids"], ["cpu", "pids"], ["cpu", "memory"], "cpu memory pids"]),
        ):
            good = self.podman.host[field]
            for bad in bad_values:
                with self.subTest(field=field, bad=bad):
                    self.podman.host[field] = bad
                    self.assertEqual(worker.readiness_reason(), "PODMAN_NOT_LOCAL_ROOTLESS_CGROUP2")
            self.podman.host[field] = good
        self.assertTrue(self.podman.calls)
        self.assertEqual(set(self.podman.calls), {("info", "--format=json")})

    def test_inspect_errors_and_malformed_json_return_fixed_reasons(self):
        worker = self.module.LinuxWorker(PIN)
        info = ("info", "--format=json")
        for response in ((125, b"private Podman error"), (0, b"not json"),
                         (0, b'{"host":null,"host":{}}'), (0, b'{"extra":NaN}')):
            with self.subTest(response=response):
                self.podman.responses[info] = response
                self.assertEqual(worker.readiness_reason(), "PODMAN_PROBE_FAILED")
        self.podman.responses.clear()
        inspect = ("image", "inspect", PIN)
        for response in ((125, b"private image error"), (0, b"["), (0, b"\xff")):
            self.podman.responses[inspect] = response
            self.assertEqual(worker.readiness_reason(), "PINNED_IMAGE_UNAVAILABLE")

    def test_readiness_never_exposes_os_errors(self):
        worker = self.module.LinuxWorker(PIN)
        for error in (OSError("private path"), subprocess.TimeoutExpired(["private arg"], 1)):
            with patch.object(self.module, "_podman", side_effect=error):
                self.assertEqual(worker.readiness_reason(), "PODMAN_PROBE_FAILED")


class CommandTests(LocalPodmanTest):
    def setUp(self):
        super().setUp()
        self.worker = self.module.LinuxWorker(PIN)
        self.mount = self.module.Mount
        self.work = self.root / "work"
        self.work.mkdir(mode=0o700)

    @staticmethod
    def field(argv, flag):
        return next(arg[len(flag) + 1:] for arg in argv if arg.startswith(flag + "="))

    def test_confined_argv_and_only_owned_container_removed_on_cancellation(self):
        self.podman.containers["unrelated"] = "c" * 64
        names = set()
        with patch.dict(os.environ, {"HTTP_PROXY": "DO_NOT_FORWARD", "CONTAINER_HOST": "DO_NOT_FORWARD"}):
            for _ in range(2):
                with self.assertRaises(asyncio.CancelledError):
                    with self.worker.command([PYTHON, "-I", "-B", "/support/pr_linux_process.py"],
                            mounts=(self.mount(self.work, "/work", True),), timeout=64,
                            environment={"SYNAPSE_TELEMETRY": "0", "CI": "1", "NO_COLOR": "1"}) as argv:
                        self.assertIsInstance(argv, list)
                        self.assertEqual(argv[:2], ["/usr/bin/env", "-i"])
                        self.assertNotIn("DO_NOT_FORWARD", str(argv))
                        self.assertEqual(argv[-4:], [PIN, "-I", "-B", "/support/pr_linux_process.py"])
                        for flag in ("--network=none", "--pull=never", "--userns=keep-id:uid=10000,gid=10000",
                                     "--user=10000:10000", "--read-only", "--read-only-tmpfs=false", "--image-volume=ignore",
                                     "--cap-drop=ALL", "--security-opt=no-new-privileges", "--http-proxy=false",
                                     "--unsetenv-all", "--pid=private", "--ipc=private", "--uts=private",
                                     "--cgroupns=private", "--cpus=1", "--memory=512m", "--memory-swap=512m",
                                     "--pids-limit=64", "--timeout=64", f"--entrypoint={PYTHON}",
                                     "--env=SYNAPSE_TELEMETRY=0"):
                            self.assertIn(flag, argv)
                        for flag in ("--interactive", "--tty", "--privileged"):
                            self.assertNotIn(flag, argv)
                        name = self.field(argv, "--name")
                        names.add(name)
                        Path(self.field(argv, "--cidfile")).write_text(CID + "\n")
                        self.podman.containers[name] = CID
                        raise asyncio.CancelledError
        self.assertEqual(len(names), 2)
        self.assertEqual(self.podman.containers, {"unrelated": "c" * 64})
        self.assertEqual([args[-1] for args in self.podman.calls if args[0] == "rm"], [CID, CID])
        self.assertFalse(any(args[0] == "run" for args in self.podman.calls))

    def test_never_removes_by_name_without_an_owned_cid(self):
        with self.assertRaisesRegex(RuntimeError, "^CONTAINER_CLEANUP_FAILED$"):
            with self.worker.command([PYTHON]) as argv:
                self.podman.containers[self.field(argv, "--name")] = CID
        self.assertFalse(any(args[0] == "rm" for args in self.podman.calls))

    def test_preflight_is_required_on_every_command(self):
        self.podman.host["serviceIsRemote"] = True
        with self.assertRaisesRegex(RuntimeError, "^PODMAN_NOT_LOCAL_ROOTLESS_CGROUP2$"):
            with self.worker.command([PYTHON]):
                self.fail("must not yield")

    def test_only_one_read_only_private_socket_for_interactive_python(self):
        server = self.enterContext(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        original = Path.cwd()
        try:
            os.chdir(self.root)
            server.bind("bridge")
        finally:
            os.chdir(original)
        path = self.root / "bridge"
        bridge = self.mount(path, "/bridge/socket")
        command = [PYTHON, "-I", "-B", "/support/pr_linux_process.py", "serve", "datasette-1980"]
        with self.worker.command(command, mounts=(bridge,), interactive=True, timeout=18) as argv:
            self.assertIn("--interactive", argv)
            self.assertNotIn("--tty", argv)
            self.assertIn(f"src={path},dst=/bridge/socket,ro", self.field(argv, "--mount"))
        for mounts, interactive in (((bridge,), False), ((bridge, bridge), True),
                                    ((self.mount(path, "/work/bridge"),), True),
                                    ((self.mount(path, "/bridge/socket", True),), True),
                                    ((self.mount(self.root, "/bridge"),), True),
                                    ((self.mount(self.root, "/work"),), True)):
            with self.subTest(mounts=mounts, interactive=interactive), self.assertRaises(ValueError):
                with self.worker.command(command, mounts=mounts, interactive=interactive):
                    self.fail("unsafe mounts must not be yielded")
        with self.assertRaises(ValueError), self.worker.command([PYTHON, "-c", "pass", *command[3:]],
                                                                 mounts=(bridge,), interactive=True):
            self.fail("only the reviewed MCP launcher may access the socket")

    def test_approved_regular_mounts_and_binaries(self):
        support = self.work / "a script.py"
        support.touch()
        for binary in (PYTHON, "/opt/patchtrial/kanboard/php", "/usr/bin/sqlite3"):
            with self.worker.command([binary], mounts=(self.mount(support, "/support/pr_linux_process.py"),)) as argv:
                self.assertIn(f"--entrypoint={binary}", argv)
                self.assertIn(f"src={support},dst=/support/pr_linux_process.py,ro", self.field(argv, "--mount"))
        command = [PYTHON, "-I", "-B", "/support/pr_linux_process.py", "generate", "datasette-1980"]
        vendor = self.mount(self.work, "/opt/patchtrial/pr-vendor")
        with self.worker.command(command, mounts=(vendor,)) as argv:
            self.assertIn("dst=/opt/patchtrial/pr-vendor,ro", self.field(argv, "--mount"))
        with self.assertRaises(ValueError), self.worker.command([PYTHON], mounts=(vendor,)):
            self.fail("vendor mount is only for reviewed generation")

    def test_only_pinned_vendor_symlinks_are_allowed(self):
        node_modules = self.work / "synapse" / "node_modules"
        bin_dir = node_modules / ".bin"
        bin_dir.mkdir(parents=True)
        for name, relative in (
            ("node-gyp-build", "node-gyp-build/bin.js"),
            ("node-gyp-build-optional", "node-gyp-build/optional.js"),
            ("node-gyp-build-test", "node-gyp-build/build-test.js"),
            ("proto-loader-gen-types", "@grpc/proto-loader/build/bin/proto-loader-gen-types.js"),
            ("synapse", "@2ndbrainlabs-ai/synapse-cli/dist/index.js"),
        ):
            destination = node_modules / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.touch()
            (bin_dir / name).symlink_to("../" + relative)
        command = [PYTHON, "-I", "-B", "/support/pr_linux_process.py", "generate", "kanboard-5376"]
        vendor = self.mount(self.work, "/opt/patchtrial/pr-vendor")
        with self.worker.command(command, mounts=(vendor,)) as argv:
            self.assertIn("dst=/opt/patchtrial/pr-vendor,ro", self.field(argv, "--mount"))
        with self.assertRaises(ValueError), self.worker.command(command, mounts=(self.mount(self.work, "/source"),)):
            self.fail("non-vendor links must be rejected")
        link = bin_dir / "node-gyp-build"
        link.unlink()
        link.symlink_to("/usr/bin/env")
        with self.assertRaises(ValueError), self.worker.command(command, mounts=(vendor,)):
            self.fail("a reviewed link name does not allow a different target")

    def test_invalid_targets_sources_and_options_never_reach_podman(self):
        journal = self.work / "runs.sqlite3"
        journal.touch()
        fifo = self.root / "named-pipe"
        os.mkfifo(fifo)
        bad_file = self.root / "source,ro=false"
        bad_file.touch()
        symlink = self.root / "redirect"
        symlink.symlink_to(self.work, target_is_directory=True)
        for path in (Path("relative"), Path("/"), Path("/etc"), Path.home(), journal, self.work,
                     self.work / "missing", bad_file, fifo, symlink, symlink / journal.name):
            with self.subTest(path=path), self.assertRaises(ValueError):
                with self.worker.command([PYTHON], mounts=(self.mount(path, "/source"),)):
                    self.fail("unsafe source must not be yielded")
        src = self.root / "legitimate"
        src.touch()
        for dest in ("/work/../etc", "/workbench", "/work//x", "/work/x/", "/etc", "/work/x,ro=false", "/work/x:rw"):
            with self.subTest(dest=dest), self.assertRaises(ValueError):
                with self.worker.command([PYTHON], mounts=(self.mount(src, dest),)):
                    self.fail("unsafe target must not be yielded")
        for options in ({"timeout": 0}, {"timeout": -1}, {"timeout": True}, {"timeout": 65}, {"timeout": 1.2},
                        {"cwd": "/work/../etc"}, {"interactive": "true"},
                        {"mounts": (self.mount(src, "/source", True),)},
                        {"mounts": (self.mount(src, "/opt/patchtrial/pr-vendor", True),)},
                        *({"environment": env} for env in ({"GH_TOKEN": "secret"}, {"NO_PROXY": "127.0.0.1"},
                          {"http_proxy": "secret"}, {"HOME": "/etc"}, {"LD_PRELOAD": "/x"}, {"CI": "secret"},
                          {"NO_COLOR=1": ""}, {"NO_COLOR": "1\x00"}, {"CI": True}))):
            with self.subTest(options=options), self.assertRaises(ValueError):
                with self.worker.command([PYTHON], **options):  # type: ignore[arg-type]
                    self.fail("invalid options must not be yielded")
        for argv in ([], "python", ["python"], ["/bin/sh"], ["/work/python"], [PYTHON, "x\x00"]):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                with self.worker.command(argv):  # type: ignore[arg-type]
                    self.fail("unsupported guest argv must not be yielded")
        self.assertEqual(self.podman.calls, [])
