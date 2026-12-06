"""Capture five unmodified HTTP responses from an already reviewed checkout."""

import asyncio
import importlib
import importlib.util
import json
import os
import platform
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path


ROUTES = {
    "menu": "/fixture/widgets",
    "name_sort": "/fixture/widgets.json?_shape=objects&_sort=name",
    "blocked_id": "/fixture/widgets.json?_shape=objects&_sort=id",
    "blocked_color": "/fixture/widgets.json?_shape=objects&_sort=color",
    "control_menu": "/fixture/control",
}


def deny_external_io(event, _args):
    # CPython side-effect guard, not a sandbox for unreviewed code.
    if event.startswith(("socket.", "subprocess.")) or event in {
        "os.exec",
        "os.fork",
        "os.forkpty",
        "os.posix_spawn",
        "os.spawn",
        "os.system",
    }:
        raise PermissionError("sockets and process creation are disabled in the replay")


def load_app(source_root):
    source_root = source_root.resolve(strict=True)
    package_dir = source_root / "datasette"
    origins = {
        "datasette": package_dir / "__init__.py",
        "datasette.app": package_dir / "app.py",
    }
    if any(not path.is_file() or path.resolve() != path for path in origins.values()):
        raise RuntimeError("source_root must contain the local Datasette package")
    if any(name == "datasette" or name.startswith("datasette.") for name in sys.modules):
        raise RuntimeError("Datasette was imported before source_root could be checked")
    sys.path.insert(0, str(source_root))
    for name, path in origins.items():
        spec = importlib.util.find_spec(name)
        if spec is None or spec.origin != str(path):
            raise RuntimeError(f"{name} would not load from source_root")
    app = importlib.import_module("datasette.app")
    if any(
        getattr(sys.modules[name], "__file__", None) != str(path)
        for name, path in origins.items()
    ):
        raise RuntimeError("Datasette was not loaded from source_root")
    return app


async def collect_responses(client):
    responses = {}
    for name, path in ROUTES.items():
        response = await client.get(path, follow_redirects=False)
        responses[name] = {
            "path": path,
            "status": response.status_code,
            "content_type": response.headers.get("content-type", ""),
            "body": response.content.decode("utf-8"),
        }
    return responses


async def capture(source_root, fixture_db, metadata_json):
    # asyncio.run has already created its local event-loop wakeup socketpair.
    sys.addaudithook(deny_external_io)
    source_root = source_root.resolve(strict=True)
    fixture_db = fixture_db.resolve(strict=True)
    metadata_json = metadata_json.resolve(strict=True)
    # The pinned Database.connect interpolates this path into a SQLite URI.
    if fixture_db.name != "fixture.db" or not fixture_db.is_file() or any(
        ch in str(fixture_db) for ch in "?#%"
    ):
        raise ValueError("fixture_db must be a regular fixture.db with a URI-safe path")
    if not metadata_json.is_file():
        raise ValueError("metadata_json must be a regular file")
    metadata = json.loads(metadata_json.read_text(encoding="utf-8"))
    app = load_app(source_root)
    import httpx2

    # No config directory, local plugins, SQLite extensions, or user database writes.
    ds = app.Datasette(immutables=[str(fixture_db)], metadata=metadata)
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=ds.app()),
            base_url="http://localhost",
            trust_env=False,
        ) as client:
            responses = await collect_responses(client)
    finally:
        await ds.invoke_shutdown()

    # An unexpected app error can echo a path. Do not emit that capture or redact the body.
    local_paths = (source_root, fixture_db, metadata_json, sys.prefix, tempfile.gettempdir())
    if any(
        str(path) in entry["body"]
        for entry in responses.values()
        for path in local_paths
    ):
        raise RuntimeError("response contains a local path; capture not emitted")
    system = os.uname()
    return {
        "runtime": {
            "python": platform.python_version(),
            "system": system.sysname,
            "release": system.release,
            "machine": system.machine,
            "sqlite": app.sqlite3.sqlite_version,
            "datasette": app.__version__,
        },
        "responses": responses,
    }


def main():
    if len(sys.argv) != 4 or not (sys.flags.isolated and sys.dont_write_bytecode):
        raise SystemExit("usage: python -I -B probe.py source_root fixture_db metadata_json")
    # Keep only the launcher-selected scratch location for Datasette's internal DB.
    for key in list(os.environ):
        if key != "TMPDIR":
            del os.environ[key]
    # This disables entry-point discovery, not the built-in hooks required by the app.
    os.environ["DATASETTE_LOAD_PLUGINS"] = ""
    with redirect_stdout(sys.stderr):
        payload = asyncio.run(capture(*(Path(arg) for arg in sys.argv[1:])))
    print(json.dumps(payload))


if __name__ == "__main__":
    main()
