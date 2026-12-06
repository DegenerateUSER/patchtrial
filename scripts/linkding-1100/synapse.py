"""Authentic Synapse Auto/stdio MCP for the fixed Linkding fixture."""
import asyncio
from contextlib import asynccontextmanager
from hashlib import file_digest, sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from rules import CLI, NODE, catalog_check, digest

VERSION = "0.1.9"
ROOT = Path(__file__).resolve().parent


def build(node, ram, runtime, selected):
    stage = runtime / "synapse"
    stage.mkdir()
    contract = ROOT / "contract.py"
    shutil.copyfile(contract, stage / "app.py")
    cli = ram / "synapse/node_modules/@2ndbrainlabs-ai/synapse-cli/dist/index.js"
    for path, expected in ((cli, CLI), (node, NODE)):
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"Pinned runtime bytes changed: {path.name}")
    env = os.environ | {"PATH": f"{node.parent}:/usr/bin:/bin"}
    cmd = [node, cli]
    version = subprocess.run([*cmd, "--version"], cwd=stage, env=env, stdin=subprocess.DEVNULL,
                             capture_output=True, check=True, timeout=8).stdout.strip().decode()
    if version != VERSION:
        raise ValueError("Unexpected Synapse CLI version")
    result = subprocess.run([*cmd, "build", "--auto", "--local", "--provider", "ollama",
        "--llm-base-url", "http://127.0.0.1:1", "--server-name", "patchtrial-linkding-1100",
        "--discover", "--endpoints", ",".join(f"GET {path}" for path in selected)],
        cwd=stage, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=24)
    if result.returncode:
        raise RuntimeError(f"Synapse Auto failed ({result.returncode}): {result.stdout[-1800:]!r} {result.stderr[-1800:]!r}")
    entry = stage / "synapse_auto_server.py"
    if entry.is_symlink() or not entry.is_file() or not 0 < entry.stat().st_size <= 32768:
        raise RuntimeError(f"Synapse Auto did not create a single entrypoint: {result.stdout[-1800:]!r}")
    return entry


@asynccontextmanager
async def session(entry, url=None):
    params = StdioServerParameters(command=sys.executable, args=["-I", "-B", str(entry)], cwd=entry.parent,
        env={"PATH": "/usr/bin:/bin", "HOME": os.environ["HOME"], "ENDPOINT_BASE_URL": url or "http://127.0.0.1:1",
             "SYNAPSE_TELEMETRY": "0", "NO_PROXY": "127.0.0.1"})
    with (entry.parent / "mcp.log").open("w") as log:
        async with asyncio.timeout(22), stdio_client(params, errlog=log) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                yield client


async def list_catalog(client, entry, selected):
    raw = (await client.list_tools()).model_dump(mode="json", by_alias=True, exclude_none=True)
    seal = {"version": VERSION, "cli_sha256": CLI, "node_sha256": NODE,
            "contract_sha256": sha256((ROOT / "contract.py").read_bytes()).hexdigest(),
            "generated_sha256": sha256(entry.read_bytes()).hexdigest(),
            "selected": [f"GET {path}" for path in selected], "catalog": raw}
    seal["catalog_sha256"] = digest(seal)
    catalog_check(seal, selected, seal["contract_sha256"])
    return seal
