"""Reviewed pins for the Kanboard Synapse artifacts (nothing is regenerated at runtime)."""
from hashlib import sha256
from pathlib import Path

from .sandbox import ROOT

SERVER = ROOT / "generated" / "kanboard_move_server.py"
CONTRACT = ROOT / "generated" / "kanboard_move_contract.py"
ADAPTER = ROOT / "generated" / "kanboard_move_adapter.py"
SERVER_SHA256 = "b10299dc230035be51dfebb4bf9ae8ee13b1206e8da14597d5a40f128c413f95"
CONTRACT_SHA256 = "fe6ca8f8adca338650a2091c6fe20bf85935fd7fac1112020f189e7329251b74"
ADAPTER_SHA256 = "c1e0e347b394fbd1ce0332605329bf40f6f28f87d8e26df3b52554a951ffe561"
TYPE_BINDING = "strict-mcp-adapter/v1"


def verified_source(path: Path, expected: str) -> bytes:
    source = path.read_bytes()
    if sha256(source).hexdigest() != expected:
        raise ValueError("Unexpected Kanboard Synapse artifact")
    return source


def stage_kanboard_entrypoint(runtime: Path) -> Path:
    raw = verified_source(SERVER, SERVER_SHA256)
    adapted = verified_source(ADAPTER, ADAPTER_SHA256)
    verified_source(CONTRACT, CONTRACT_SHA256)
    (runtime / SERVER.name).write_bytes(raw)
    entrypoint = runtime / ADAPTER.name
    entrypoint.write_bytes(adapted)
    return entrypoint


def tool_provenance() -> dict[str, str]:
    return {"synapse_sha256": SERVER_SHA256, "synapse_contract_sha256": CONTRACT_SHA256,
            "synapse_adapter_sha256": ADAPTER_SHA256, "synapse_type_binding": TYPE_BINDING}
