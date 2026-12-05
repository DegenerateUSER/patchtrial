"""Hand-written MCP type adapter for the byte-exact Synapse 0.1.9 output.

The generated function still performs the actual HTTP operation. Its untyped
server is not run. This entry point admits exactly one curated argument pair.
"""
import asyncio

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

# This sibling is copied to the same isolated runtime by kanboard_tool_pin.
from kanboard_move_server import move_task_and_capture_estimate as generated_move

TOOL = "move_task_and_capture_estimate"
ARGUMENTS = {"task_id": 1, "column_id": 2}
server = Server("patchtrial-kanboard-move")


@server.list_tools()
async def list_tools():
    return [types.Tool(
        name=TOOL,
        description="Move the pinned task to the pinned column in a disposable Kanboard fixture and capture its estimate.",
        inputSchema={"type": "object", "properties": {
            key: {"type": "integer", "const": value} for key, value in ARGUMENTS.items()
        }, "required": list(ARGUMENTS), "additionalProperties": False},
    )]


@server.call_tool(validate_input=True)
async def call_tool(name, arguments):
    # JSON Schema accepts values like 1.0 as integers. The generated pathname
    # must use the exact, non-coerced, machine-pinned Python integer pair.
    if (name != TOOL or arguments != ARGUMENTS or
            any(type(value) is not int for value in arguments.values())):
        raise ValueError("Only the two pinned integer arguments are allowed")
    return generated_move(task_id=arguments["task_id"], column_id=arguments["column_id"])


async def main():
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
