"""Tests for the fixed synthetic VM proof, not for candidate execution."""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from isolation_proof import verify


NONCE = "a" * 32
CANARY = Path("/private/scratch with spaces/patchtrial-worker.probe/host-only.txt")


def packet(mode="normal", **changes):
    fields = {
        "mode": mode,
        "phase": "passed" if mode == "normal" else "held",
        "nonce": NONCE,
        "system": "Linux",
        "machine": "aarch64",
        "cpus": 1,
        "mem_kib": 480_000,
        "interfaces": ["lo"],
        "virtio_ids": [3],
        "diskless": True,
        "host_canary_absent": True,
        "guest_fixture_read": True,
        "local_tcp4": True,
        "local_tcp6": True,
        "off_guest_tcp4": "ENETUNREACH",
        "off_guest_tcp6": "ENETUNREACH",
        "workspace_bytes": 1_048_576,
        "workspace_initially_empty": True,
        "workspace_write_ok": True,
        "workspace_limit_enforced": True,
    }
    return b"PATCHTRIAL_VM_RESULT " + json.dumps(fields | changes).encode() + b"\r\n"


class WorkerProbeTests(unittest.TestCase):
    def test_outcome_needs_exact_guest_record(self):
        self.assertEqual(verify.parse_serial(b"boot\r\n" + packet() + b"Power down\r\n", "normal", NONCE)["cpus"], 1)
        for data in (
            b"",
            packet() * 2,
            b"PATCHTRIAL_VM_ERROR guest-failed\n" + packet(),
            packet(nonce="b" * 32),
            packet(cpus=True),
            packet(mem_kib=524_289),
            packet(mem_kib=300_000),
            packet(interfaces=["lo", "eth0"]),
            packet(virtio_ids=[3, 1]),
            packet(host_canary_absent=False),
            packet(diskless=False),
            packet(off_guest_tcp4="ETIMEDOUT"),
            packet(local_tcp6=False),
            packet(workspace_limit_enforced=False),
            packet(extra=True),
            packet().replace(b'"cpus": 1', b'"cpus": 2, "cpus": 1'),
        ):
            with self.subTest(data=data[:120]), self.assertRaises(ValueError):
                verify.parse_serial(data, "normal", NONCE)

    def test_stall_needs_live_post_marker_host_deadline(self):
        record = verify.parse_serial(packet("stall"), "stall", NONCE)
        verify.check_exit("stall", record, -15, True)
        for mode, payload, rc, deadline in (
            ("stall", None, -15, True),
            ("stall", record, 0, False),
            ("stall", record, -15, False),
            ("stall", record, 0, True),
            ("normal", verify.parse_serial(packet(), "normal", NONCE), -15, True),
        ):
            with self.subTest(mode=mode, rc=rc, deadline=deadline), self.assertRaises(ValueError):
                verify.check_exit(mode, payload, rc, deadline)
        with self.assertRaises(ValueError):
            verify.parse_serial(packet(), "stall", NONCE)
        verify.check_exit("normal", verify.parse_serial(packet(), "normal", NONCE), 0, False)

    def test_three_runs_keep_usable_memory_measurements_without_requiring_equality(self):
        def runs(stall_kib=478_764, fresh_kib=478_760):
            result = []
            for mode, nonce, memory in (
                ("normal", NONCE, 478_760), ("stall", "b" * 32, stall_kib),
                ("normal", "c" * 32, fresh_kib),
            ):
                result.append(verify.parse_serial(packet(mode, nonce=nonce, mem_kib=memory), mode, nonce))
            return result

        measured = runs()
        self.assertTrue(hasattr(verify, "summarize_runs"), "Missing per-run usable memory comparison")
        result = verify.summarize_runs(measured)
        self.assertEqual(result["guest_mem_kib_by_run"], {"normal": 478_760, "stall": 478_764, "fresh": 478_760})
        self.assertNotIn("mem_kib", result["observations"])
        self.assertEqual(result["run_modes"], ["normal", "stall", "normal"])
        self.assertEqual(result["observations"]["interfaces"], ["lo"])
        for name, wrong in {
            "memory spread": runs(stall_kib=478_825),
            "missing trial": measured[:2],
            "wrong order": [measured[1], measured[0], measured[2]],
            "reused nonce": [*measured[:2], measured[2] | {"nonce": NONCE}],
            "network changed": [*measured[:2], measured[2] | {"local_tcp6": False}],
        }.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                verify.summarize_runs(wrong)

    def test_vm_argv_exposes_only_serial(self):
        root = CANARY.parent
        kernel = root / "Image"
        initrd = root / "guest.cpio"
        serial = root / "serial.log"
        actual = verify.command(kernel, initrd, serial, "normal", NONCE, CANARY)
        self.assertEqual(actual[1:9], ["--cpus", "1", "--memory", "512", "--restful-uri", "none://", "--device", f"virtio-serial,logFilePath={serial}"])
        self.assertEqual(actual[9:13], ["--kernel", str(kernel), "--initrd", str(initrd)])
        self.assertEqual(actual[13], "--kernel-cmdline")
        self.assertIn("patchtrial.canary=" + str(CANARY).encode().hex(), actual[14])
        self.assertEqual(len(actual), 15)
        for bad, name in ((root / "comma,serial", "normal"), (serial, "arbitrary")):
            with self.subTest(bad=bad, name=name), self.assertRaises(ValueError):
                verify.command(kernel, initrd, bad, name, NONCE, CANARY)

    def test_initramfs_entries_are_only_fixed_payload(self):
        archive = verify.initramfs(b"synthetic ELF bytes")
        self.assertEqual(archive, verify.initramfs(b"synthetic ELF bytes"))
        offset = 0
        entries = {}
        while offset < len(archive):
            self.assertEqual(archive[offset:offset + 6], b"070701")
            raw = archive[offset + 6:offset + 110]
            fields = [int(raw[i:i + 8], 16) for i in range(0, 104, 8)]
            offset += 110
            name = archive[offset:offset + fields[11] - 1].decode()
            offset = (offset + fields[11] + 3) & ~3
            entries[name] = (fields[1], fields[9:11], archive[offset:offset + fields[6]])
            offset = (offset + fields[6] + 3) & ~3
        self.assertEqual(set(entries), {"dev", "dev/console", "proc", "sys", "workspace", "fixture.txt", "init", "TRAILER!!!"})
        self.assertEqual(entries["dev/console"], (stat.S_IFCHR | 0o600, [5, 1], b""))
        self.assertEqual(entries["init"], (stat.S_IFREG | 0o755, [0, 0], b"synthetic ELF bytes"))

    def test_cancel_during_spawn_and_cleanup_still_reaps_before_return(self):
        self.assertTrue(hasattr(verify, "Cancellation"), "Cancellation must be deferred until an owned child is reaped")
        cancellation = verify.Cancellation()
        child = Mock()
        child.pid = 1234
        child.poll.return_value = None

        def spawn(*args, **kwargs):
            cancellation.request(signal.SIGTERM, None)
            return child

        def finish(*, timeout):
            if child.wait.call_count == 1:
                cancellation.request(signal.SIGINT, None)
                raise subprocess.TimeoutExpired("fixed synthetic child", timeout)
            return -9

        child.wait.side_effect = finish
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()
            with patch.object(verify, "check_launch", create=True), patch.object(verify.subprocess, "Popen", side_effect=spawn):
                with self.assertRaises(KeyboardInterrupt):
                    verify.run_vm(path / "trial", path / "out", path / "Image", path / "initrd",
                                  "normal", {}, cancellation)
            log = json.loads((path / "out" / "host.json").read_bytes())
            self.assertFalse((path / "out" / "summary.json").exists())
        child.terminate.assert_called_once_with()
        child.kill.assert_called_once_with()
        self.assertEqual(child.wait.call_count, 2)
        self.assertIsNone(cancellation.live_pid)
        self.assertEqual(log["returncode"], -9)
        self.assertEqual(log["cancel_signal"], signal.SIGTERM)
        self.assertFalse(log["host_deadline"])
        self.assertLessEqual(log["term_elapsed_s"], log["kill_elapsed_s"])

    def test_retains_scratch_if_reaping_could_not_be_confirmed(self):
        self.assertTrue(hasattr(verify, "Cancellation"), "Ownership must survive a failed reap")
        cancellation = verify.Cancellation()
        child = Mock()
        child.pid = 1234
        child.poll.return_value = None
        child.wait.side_effect = subprocess.TimeoutExpired("fixed synthetic child", 3)

        def spawn(*args, **kwargs):
            cancellation.request(signal.SIGTERM, None)
            return child

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()
            with patch.object(verify, "check_launch", create=True), patch.object(verify.subprocess, "Popen", side_effect=spawn):
                with self.assertRaisesRegex(RuntimeError, "reap"):
                    verify.run_vm(path / "trial", path / "out", path / "Image", path / "initrd",
                                  "normal", {}, cancellation)
            self.assertEqual(cancellation.live_pid, 1234)
            with self.assertRaisesRegex(RuntimeError, "retained"):
                verify.remove_scratch(path / "trial", cancellation)
            self.assertTrue((path / "trial").exists())

    def test_cli_cancels_during_summary_serialization(self):
        dump = json.dump
        for signum in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signum=signum), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp)
                argv = ["verify", "--kernel", "unused", "--scratch", tmp, "--output", tmp]
                previous_handler = signal.getsignal(signum)

                def write_then_signal(result, stream, **kwargs):
                    dump(result, stream, **kwargs)
                    signal.raise_signal(signum)

                with (patch.object(sys, "argv", argv),
                      patch.object(verify, "verify", return_value={"scratch_removed": True}),
                      patch.object(verify.json, "dump", side_effect=write_then_signal),
                      redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr):
                    rc = verify.main()
                self.assertEqual(rc, 130)
                self.assertEqual(stdout.getvalue(), "")
                self.assertIn("Synthetic VM proof interrupted", stderr.getvalue())
                self.assertEqual(list(output.iterdir()), [])
                self.assertIs(signal.getsignal(signum), previous_handler)

    def test_cli_rolls_back_its_summary_if_signaled_during_install(self):
        real_link = verify.os.link
        result = {"scratch_removed": True}
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            argv = ["verify", "--kernel", "unused", "--scratch", tmp, "--output", tmp]

            def install_then_signal(staged, target):
                self.assertNotIn(target, output.iterdir())
                self.assertEqual(json.loads(staged.read_bytes()), result)
                real_link(staged, target)
                signal.raise_signal(signal.SIGTERM)
                signal.raise_signal(signal.SIGINT)

            with (patch.object(sys, "argv", argv), patch.object(verify, "verify", return_value=result),
                  patch.object(verify.os, "link", side_effect=install_then_signal) as install,
                  redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr):
                rc = verify.main()
            install.assert_called_once()
            self.assertEqual(rc, 130)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn("Synthetic VM proof interrupted", stderr.getvalue())
            self.assertEqual(list(output.iterdir()), [])

    def test_cli_publishes_complete_json_without_overwriting_a_result(self):
        result = {"scratch_removed": True}
        for previous in (False, True):
            with self.subTest(previous=previous), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp)
                target = output / "summary.json"
                marker = b"pre-existing result must not change\n"
                if previous:
                    target.write_bytes(marker)
                argv = ["verify", "--kernel", "unused", "--scratch", tmp, "--output", tmp]
                with (patch.object(sys, "argv", argv), patch.object(verify, "verify", return_value=result),
                      redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr):
                    rc = verify.main()
                self.assertEqual(list(output.iterdir()), [target])
                if previous:
                    self.assertEqual(rc, 1)
                    self.assertEqual(target.read_bytes(), marker)
                    self.assertEqual(stdout.getvalue(), "")
                    self.assertIn("Synthetic VM proof stopped", stderr.getvalue())
                else:
                    self.assertEqual(rc, 0)
                    self.assertEqual(target.read_text(), json.dumps(result, indent=2) + "\n")
                    self.assertIn("Synthetic VM proof passed", stdout.getvalue())
                    self.assertEqual(stderr.getvalue(), "")

    def test_scratch_rejects_nonprivate_leaf_and_writable_ancestor(self):
        self.assertTrue(hasattr(verify, "private_scratch"), "The scratch parent must be validated")
        with tempfile.TemporaryDirectory() as tmp:
            ancestor = Path(tmp) / "ancestor"
            ancestor.mkdir(mode=0o700)
            path = ancestor / "leaf"
            path.mkdir(mode=0o700)
            path.chmod(0o705)
            with self.assertRaisesRegex(ValueError, "Scratch must be private"):
                verify.private_scratch(path)
            path.chmod(0o700)
            ancestor.chmod(0o777)
            with self.assertRaisesRegex(ValueError, "Untrusted scratch ancestor.*ancestor"):
                verify.private_scratch(path)

    def test_changed_initramfs_and_path_link_cannot_reach_popen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()
            kernel, image, binary = (path / name for name in ("Image", "initrd", "vfkit"))
            for artifact in (kernel, image, binary):
                artifact.write_bytes(artifact.name.encode())
            pins = {"KERNEL_SHA": sha256(kernel.read_bytes()).hexdigest(), "KERNEL_SIZE": 5,
                    "INITRAMFS_SHA": sha256(image.read_bytes()).hexdigest(), "VFKIT": binary,
                    "VFKIT_SHA": sha256(binary.read_bytes()).hexdigest()}
            try:
                with patch.multiple(verify, create=True, **pins), patch.object(verify.subprocess, "Popen") as popen:
                    self.assertTrue(hasattr(verify, "check_launch"), "The boot inputs must be enforced before launch")
                    verify.check_launch(kernel, image)
                    for invalid in ("content", "link"):
                        if invalid == "content":
                            image.write_bytes(b"wrong")
                        else:
                            image.unlink()
                            replacement = path / "replacement"
                            replacement.write_bytes(b"initrd")
                            image.symlink_to(replacement)
                        with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "initramfs"):
                            verify.run_vm(path / invalid, path / (invalid + "-out"), kernel, image,
                                          "normal", {}, verify.Cancellation())
                    popen.assert_not_called()
            finally:
                image.unlink(missing_ok=True)
