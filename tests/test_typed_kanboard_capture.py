"""Typed team Kanboard bridge contract; the default corpus stays generic."""
import asyncio
from contextlib import closing
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from patchtrial import synapse_capture as capture
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class TypedKanboardCaptureTests(unittest.TestCase):
    def test_typed_mcp_adapter_refuses_coercion_overrides_and_extras_before_bridge(self):
        from patchtrial.kanboard_tool_pin import stage_kanboard_entrypoint

        called = []

        def move():
            called.append(True)
            return capture.AppResponse("POST", "/fixture/move-task", 200, {"time_estimated": 5})

        async def exercise(root):
            entrypoint = stage_kanboard_entrypoint(root)
            with capture._observe_steps({"move-task": move}, route_suffixes={"move-task": capture.KANBOARD_MOVE_PATH}) as (url, observed, _):
                params = StdioServerParameters(command=sys.executable, args=[str(entrypoint)], cwd=root,
                    env=capture.python_child_environment(ENDPOINT_BASE_URL=url, HOME=str(root), TMPDIR=str(root), NO_PROXY="127.0.0.1"))
                with (root / "stderr.log").open("w") as log:
                    async with asyncio.timeout(12), stdio_client(params, errlog=log) as (reader, writer):
                        async with ClientSession(reader, writer) as client:
                            await client.initialize()
                            tool, = (await client.list_tools()).tools
                            self.assertEqual(tool.inputSchema["properties"], {
                                "task_id": {"type": "integer", "const": 1}, "column_id": {"type": "integer", "const": 2},
                            })
                            self.assertIs(tool.inputSchema["additionalProperties"], False)
                            for args in ({}, {"task_id": "1", "column_id": 2}, {"task_id": True, "column_id": 2},
                                         {"task_id": 1.0, "column_id": 2}, {"task_id": 1, "column_id": 1},
                                         {"task_id": 2, "column_id": 2}, {"task_id": 1, "column_id": 2, "url": "/other"}):
                                with self.subTest(args=args):
                                    response = await client.call_tool(tool.name, args)
                                    self.assertTrue(response.isError)
                                    self.assertEqual(observed, [])
                            result = await client.call_tool(tool.name, {"task_id": 1, "column_id": 2})
                            self.assertFalse(result.isError)
                            self.assertEqual(result.structuredContent["body"]["time_estimated"], 5)
                            self.assertEqual(len(observed), 1)

        with TemporaryDirectory() as tmp:
            asyncio.run(exercise(Path(tmp)))
        self.assertEqual(called, [True])

    def test_real_generated_move_preserves_typed_input_and_observed_result(self):
        called = []
        result = {"moved": True, "task_id": 1, "column_id": 2, "time_estimated": 5}

        def move():
            called.append(True)
            return capture.AppResponse("POST", "/fixture/move-task", 200, result)

        with TemporaryDirectory() as scratch:
            observed = asyncio.run(capture.capture_kanboard_move(move, Path(scratch)))
        self.assertEqual(called, [True])
        self.assertEqual(observed["tool"], "move_task_and_capture_estimate")
        self.assertEqual(observed["arguments"], {"task_id": 1, "column_id": 2})
        self.assertEqual(observed["app"]["body"], result)
        self.assertEqual(observed["bridge_http"], 200)
        self.assertIs(type(observed["duration_ms"]), int)
        self.assertGreaterEqual(observed["duration_ms"], 0)

    def test_typed_bridge_rejects_wrong_task_and_column_before_side_effect(self):
        from http.client import HTTPConnection
        from urllib.parse import urlsplit

        calls = []

        def move():
            calls.append(True)
            return capture.AppResponse("POST", "/fixture/move-task", 200, {})

        with capture._observe_steps({"move-task": move}, route_suffixes={"move-task": capture.KANBOARD_MOVE_PATH}) as (base, _, _):
            target = urlsplit(base)

            def post(path):
                with closing(HTTPConnection(target.hostname, target.port, timeout=3)) as client:
                    client.request("POST", target.path + path)
                    response = client.getresponse()
                    response.read()
                    return response.status

            self.assertEqual(post("/kanboard/tasks/2/move/2/capture-estimate"), 404)
            self.assertEqual(post("/kanboard/tasks/1/move/3/capture-estimate"), 404)
            self.assertEqual(calls, [])
            self.assertEqual(post(capture.KANBOARD_MOVE_PATH), 200)
            self.assertEqual(post(capture.KANBOARD_MOVE_PATH), 409)
        self.assertEqual(calls, [True])
