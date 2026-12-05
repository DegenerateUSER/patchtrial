import asyncio
from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from benchmarks import freshrss, freshrss_case
from patchtrial.synapse_capture import capture_steps


RAW = b'{"feeds":{"22":4,"33":0},"tags":{"44":2}}'


@contextmanager
def response_server(status, body, location=None, content_length=True):
    observed = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            observed.append(self.path)
            self.send_response(status)
            self.send_header("Content-Type", freshrss_case.MIME)
            if content_length:
                self.send_header("Content-Length", str(len(body)))
            if location is not None:
                self.send_header("Location", location)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield server.server_port, observed
        finally:
            server.shutdown()
            thread.join()


class FreshRSSCurlCapability(unittest.TestCase):
    def test_streaming_size_cap_requires_suitable_curl(self):
        for banner in (b"curl 8.4.0 (test)\n", b"curl 9.1.2 libcurl/9.1.2\n"):
            self.assertTrue(freshrss._supports_streaming_limit(banner))
        for banner in (b"curl 8.3.1\n", b"curl 7.84.0\n", b"not curl 8.7.1\n", b"curl 8.4\n"):
            self.assertFalse(freshrss._supports_streaming_limit(banner))


class FreshRSSHttpCapture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as directory:
            try:
                banner = subprocess.check_output((freshrss.CURL, "--disable", "--version"),
                    stdin=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    env=freshrss._curl_environment(Path(directory)), timeout=5)
            except (OSError, subprocess.SubprocessError) as exc:
                raise unittest.SkipTest("requires a working /usr/bin/curl 8.4+") from exc
        if not freshrss._supports_streaming_limit(banner):
            raise unittest.SkipTest("requires curl 8.4+ for streamed response limits")

    def test_records_the_fixed_route_and_exact_response(self):
        with TemporaryDirectory() as directory, response_server(200, RAW) as (port, observed):
            result = freshrss.request_unreads(port, Path(directory))
            self.assertEqual(observed, [freshrss_case.ROUTE])
            self.assertEqual((result.method, result.path, result.status), ("GET", freshrss_case.ROUTE, 200))
            self.assertEqual(result.body, {"raw": RAW.decode("ascii"), "sha256": sha256(RAW).hexdigest(),
                                          "content_type": freshrss_case.MIME, "redirect": False})
            self.assertFalse(list(Path(directory).iterdir()))

    def test_redirect_is_recorded_and_not_followed(self):
        with TemporaryDirectory() as directory, response_server(302, RAW, "/not-the-case") as (port, observed):
            result = freshrss.request_unreads(port, Path(directory))
            self.assertTrue(result.body["redirect"])
            self.assertEqual(result.status, 302)
            self.assertEqual(observed, [freshrss_case.ROUTE])

    def test_oversized_response_fails_and_leaves_no_body_file(self):
        for known_length in (True, False):
            with (self.subTest(known_length=known_length), TemporaryDirectory() as directory,
                  response_server(200, b"0" * 20_000, content_length=known_length) as (port, _)):
                with self.assertRaisesRegex(ValueError, "HTTP client failed"):
                    freshrss.request_unreads(port, Path(directory))
                self.assertFalse(list(Path(directory).iterdir()))

    def test_generated_mcp_tool_runs_both_live_http_callbacks(self):
        with TemporaryDirectory() as directory, response_server(200, RAW) as (port, observed):
            scratch = Path(directory)
            trace = asyncio.run(capture_steps({step: lambda: freshrss.request_unreads(port, scratch)
                                               for step in freshrss_case.STEPS}, scratch))
            self.assertEqual(observed, [freshrss_case.ROUTE] * 2)
            self.assertEqual(freshrss_case.observation(trace), (
                {"visible_feeds": {"22": 4, "33": 0}, "tags": {"44": 2}}, {"other_feeds": {}}))
            self.assertFalse(list(scratch.iterdir()))
