"""Run trusted sample sources with separate files and non-inherited configuration."""
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import shutil
import socket
import subprocess
import sys
from threading import Thread
import time
from pathlib import Path

from .fixtures import CASES, RECOVERY

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "sandbox_app"
BUILDS = {"original": APP / "activation.py",
          "fake": APP / "candidates" / "fake.py", "corrected": APP / "candidates" / "corrected.py"}


@dataclass(frozen=True)
class SampleSources:
    app: bytes
    activation: bytes


def python_child_environment(**settings: str) -> dict[str, str]:
    # A managed Python can add installed packages to sys.path. Preserve just
    # those roots, not the parent environment or arbitrary import directories.
    roots = dict.fromkeys(str(Path(path).resolve()) for path in sys.path
                          if os.path.isabs(path) and Path(path).name in {"site-packages", "dist-packages"})
    return {"PYTHONPATH": os.pathsep.join(roots), "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1", **settings}


def wait_until_ready(process, host, port, log_path):
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline and process.poll() is None:
        connection = HTTPConnection(host, port, timeout=0.3)
        try:
            connection.request("GET", "/health")
            response = connection.getresponse()
            if response.status == 200 and b"workspace-sandbox" in response.read():
                return
        except OSError:
            pass
        finally:
            connection.close()
        time.sleep(0.025)
    details = log_path.read_text(encoding="utf-8", errors="replace")[-1500:]
    raise RuntimeError(f"Sample process did not start (exit={process.poll()}): {details}")


@contextmanager
def isolated_sample(directory, build, seed_file, *, sources: SampleSources | None = None):
    directory.mkdir()
    db_path = directory / "state.sqlite"
    shutil.copyfile(seed_file, db_path)
    if sources is None:
        sources = SampleSources((APP / "app.py").read_bytes(), BUILDS[build].read_bytes())
    (directory / "app.py").write_bytes(sources.app)
    (directory / "activation.py").write_bytes(sources.activation)
    log_path = directory / "app.stderr"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener, log_path.open("w") as log:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        host, port = listener.getsockname()
        process = subprocess.Popen(
            [sys.executable, str(directory / "app.py"), str(listener.fileno())], cwd=directory,
            env=python_child_environment(PATCHTRIAL_DB=str(db_path)),
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, pass_fds=(listener.fileno(),),
        )
        try:
            wait_until_ready(process, host, port, log_path)
            yield db_path, (host, port)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)


@contextmanager
def observe_http(target):
    """Trusted loopback observer. Never accepts a client-selected host or credentials."""
    records = []
    allowed = {("POST", f"/activations/{case.activation_id}") for case in CASES.values()}
    allowed.update(("GET", f"/recovery-jobs/{job_id}") for job_id, *_ in RECOVERY)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def forward(self):
            if (self.command, self.path) not in allowed:
                self.send_error(404)
                return
            connection = HTTPConnection(*target, timeout=3)
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 <= length <= 4096:
                    self.send_error(413)
                    return
                body = self.rfile.read(length) if length else None
                headers = {"Content-Type": "application/json"} if body else {}
                connection.request(self.command, self.path, body, headers)
                response = connection.getresponse()
                payload = response.read(65537)
                if len(payload) > 65536:
                    self.send_error(502)
                    return
                records.append({"method": self.command, "path": self.path, "status": response.status})
                self.send_response(response.status)
                self.send_header("Content-Type", response.getheader("Content-Type", "application/json"))
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (OSError, ValueError):
                self.close_connection = True
            finally:
                connection.close()

        do_GET = forward
        do_POST = forward

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        host, port = server.server_address[:2]
        try:
            yield f"http://{host}:{port}", records
        finally:
            server.shutdown()
            thread.join(timeout=2)
