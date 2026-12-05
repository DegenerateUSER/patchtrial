"""Exercise the real generated MCP tool, bounded bridge, and app observations."""
import asyncio
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread, current_thread
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit


def capture_module():
    try:
        from patchtrial import synapse_capture
    except ImportError as exc:
        raise AssertionError("The shared Synapse capture path is not implemented") from exc
    return synapse_capture


class CaptureTests(unittest.TestCase):
    def test_real_tool_observes_mutation_then_read_and_keeps_app_status(self):
        m = capture_module()
        state = []

        def create():
            state.append("saved")
            return m.AppResponse("POST", "/settings/import", 302, {"location": "/settings/general"})

        def read():
            return m.AppResponse("GET", "/api/bookmarks/", 200, {"records": state[:]})

        with TemporaryDirectory() as directory:
            root = Path(directory)
            evidence = asyncio.run(m.capture_steps({"import": create, "list": read}, root))
            self.assertEqual(list(root.iterdir()), [])
        self.assertEqual(state, ["saved"])
        self.assertEqual([item["step"] for item in evidence], ["import", "list"])
        self.assertEqual([item["tool"] for item in evidence], ["run_benchmark_step"] * 2)
        self.assertEqual([item["bridge_http"] for item in evidence], [200, 200])
        self.assertEqual([item["app"]["status"] for item in evidence], [302, 200])
        self.assertEqual(evidence[1]["app"]["body"], {"records": ["saved"]})

    def test_only_current_post_dispatches_once(self):
        m = capture_module()
        calls = []

        def step(name):
            def run():
                calls.append(name)
                return m.AppResponse("GET", "/narrow", 200, {"result": name})
            return run

        with m._observe_steps({"first": step("first"), "second": step("second")}) as (url, observed, _):
            target = urlsplit(url)
            host = target.hostname
            assert host == "127.0.0.1"
            steps = target.path + "/steps/"

            def send(method, path, body=None, headers=None):
                with closing(HTTPConnection(host, target.port, timeout=3)) as connection:
                    connection.request(method, path, body=body, headers=headers or {})
                    response = connection.getresponse()
                    response.read()
                    return response.status

            self.assertEqual(send("POST", "/not-the-private-path/steps/first"), 404)
            self.assertEqual(send("POST", steps + "first?target=elsewhere"), 404)
            self.assertEqual(send("GET", steps + "first"), 405)
            self.assertEqual(send("POST", steps + "first", body=b"x"), 400)
            self.assertEqual(send("POST", steps + "first", headers={"Origin": "https://elsewhere.invalid"}), 403)
            self.assertEqual(send("POST", steps + "second"), 409)
            self.assertEqual(calls, [])
            self.assertEqual(send("POST", steps + "first"), 200)
            self.assertEqual(send("POST", steps + "first"), 409)
            self.assertEqual(send("POST", steps + "second"), 200)
            self.assertEqual(calls, ["first", "second"])
            self.assertEqual(len(observed), 2)
        with self.assertRaises(OSError):
            with closing(HTTPConnection(host, target.port, timeout=1)) as connection:
                connection.connect()

    def test_next_step_can_start_after_prior_body_before_handler_returns(self):
        m = capture_module()
        first = m.AppResponse("GET", "/synthetic", 200, {"step": "first"})
        second = m.AppResponse("GET", "/synthetic", 200, {"step": "second"})
        body_sent, let_first_return, first_resuming = Event(), Event(), Event()
        first_wire = first.encode()
        original_setup = m.BaseHTTPRequestHandler.setup

        class PausedWriter:
            def __init__(self, stream):
                self.stream = stream

            def write(self, data):
                count = self.stream.write(data)
                if data == first_wire:
                    body_sent.set()
                    let_first_return.wait(6)
                    first_resuming.set()
                return count

            def __getattr__(self, name):
                return getattr(self.stream, name)

        def pause_after_body(handler):
            original_setup(handler)
            handler.wfile = PausedWriter(handler.wfile)

        with patch.object(m.BaseHTTPRequestHandler, "setup", pause_after_body), \
                m._observe_steps({"first": lambda: first, "second": lambda: second}) as (url, observed, errors):
            target = urlsplit(url)
            host = target.hostname
            assert host == "127.0.0.1"

            def post(step):
                with closing(HTTPConnection(host, target.port, timeout=2)) as connection:
                    connection.request("POST", f"{target.path}/steps/{step}")
                    response = connection.getresponse()
                    return response.status, response.read()

            try:
                self.assertEqual(post("first"), (200, first_wire))
                self.assertTrue(body_sent.wait(2), "first response body was not sent")
                status, body = post("second")
                self.assertFalse(first_resuming.is_set(), "first handler was not held through the second POST")
                self.assertEqual(status, 200)
                self.assertEqual(body, second.encode())
            finally:
                let_first_return.set()
            self.assertEqual([item["status"] for item in observed], [200, 200])
            self.assertEqual(errors, {})

    def test_changed_generated_artifact_is_rejected_before_an_operation(self):
        m = capture_module()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            nonmatching = root / "not-generated.py"
            nonmatching.write_text("raise SystemExit('must not run')", encoding="utf-8")
            with patch.object(m, "ARTIFACT", nonmatching), self.assertRaisesRegex(ValueError, "artifact"):
                asyncio.run(m.capture_steps({"run": lambda: self.fail("operation dispatched")}, root))

    def test_failed_observation_leaves_no_partial_success_or_retry(self):
        m = capture_module()
        calls = []

        def bad():
            calls.append("bad")
            return m.AppResponse("GET", "/app", 200, {"data": "x" * 65_536})

        with TemporaryDirectory() as directory, self.assertRaisesRegex(RuntimeError, "bad"):
            asyncio.run(m.capture_steps({"bad": bad, "later": lambda: self.fail("operation dispatched")}, Path(directory)))
        self.assertEqual(calls, ["bad"])

    def test_timeout_joins_an_inflight_step_before_deleting_its_runtime(self):
        m = capture_module()
        allow_finish = Event()
        callbacks = []
        active_handlers = []
        runtime_was_present = []
        original_join = Thread.join

        def on_join(thread, *args, **kwargs):
            # Give the real handler a chance to finish only when teardown joins it.
            if thread in active_handlers:
                allow_finish.set()
            return original_join(thread, *args, **kwargs)

        async def replay_with_timeout(root):
            loop = asyncio.get_running_loop()
            deadline = asyncio.timeout(None)

            def first():
                callbacks.append("first")
                return m.AppResponse("GET", "/fixture", 200, {"step": "first"})

            def in_flight():
                callbacks.append("in-flight")
                active_handlers.append(current_thread())
                runtime = next(root.glob("patchtrial-step-mcp-*"))
                loop.call_soon_threadsafe(deadline.reschedule, loop.time())
                if not allow_finish.wait(5):
                    raise AssertionError("Teardown did not join the fixture callback")
                runtime_was_present.append((runtime / m.ARTIFACT.name).is_file())
                return m.AppResponse("GET", "/fixture", 200, {"step": "in-flight"})

            def later():
                callbacks.append("later")
                return m.AppResponse("GET", "/fixture", 200, {"step": "later"})

            with self.assertRaises(TimeoutError):
                async with deadline:
                    await m.capture_steps({"first": first, "in-flight": in_flight, "later": later}, root)

        with TemporaryDirectory() as directory, patch.object(Thread, "join", on_join):
            root = Path(directory)
            try:
                asyncio.run(replay_with_timeout(root))
                self.assertEqual(runtime_was_present, [True], "Runtime removed before the callback was joined")
                self.assertEqual(callbacks, ["first", "in-flight"])
                self.assertEqual(list(root.iterdir()), [])
            finally:
                allow_finish.set()
                for thread in active_handlers:
                    original_join(thread, timeout=6)

    def test_invalid_plan_fails_before_listening(self):
        m = capture_module()
        with TemporaryDirectory() as directory:
            for steps in ({}, {"../other": lambda: self.fail("operation dispatched")}):
                with self.subTest(steps=steps), self.assertRaisesRegex(ValueError, "step"):
                    asyncio.run(m.capture_steps(steps, Path(directory)))
