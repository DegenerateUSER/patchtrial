"""Only Node's generator argv uses the reviewed compatibility loader."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from patchtrial import pr_linux_process


class LinuxProcessTests(unittest.TestCase):
    def test_reviewed_generation_uses_loader_only_for_node(self):
        with TemporaryDirectory() as folder:
            cli = Path(folder) / "index.js"
            payload = b"test only"
            cli.write_bytes(payload)
            with (patch.object(pr_linux_process, "CLI", cli),
                  patch.object(pr_linux_process, "CLI_SHA", sha256(payload).hexdigest()),
                  patch.object(pr_linux_process.subprocess, "check_output", return_value=b"0.1.9\n") as version,
                  patch.object(pr_linux_process.subprocess, "run") as generate):
                pr_linux_process.generate("datasette-1980")
        abi = "/opt/patchtrial/pr-vendor/runtime/abi"
        argv = [f"{abi}/ld-linux-aarch64.so.1", "--library-path", abi,
                "/opt/patchtrial/pr-vendor/runtime/bin/node", str(cli)]
        self.assertEqual(version.call_args.args[0], [*argv, "--version"])
        self.assertEqual(generate.call_args.args[0][:6], [*argv, "build"])
        self.assertNotIn("env", version.call_args.kwargs)
        self.assertNotIn("env", generate.call_args.kwargs)
