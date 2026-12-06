"""Child process for one reviewed Datasette footer replay; no app network I/O."""
import asyncio
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import platform
import sqlite3
import sys

ABOUT = "PatchTrial fixture attribution"
ABOUT_URL = "https://example.com/patchtrial-about"
SOURCE = "PatchTrial fixture source"
LICENSE = "PatchTrial fixture license"
LICENSE_URL = "https://example.com/patchtrial-license"
FIXTURES = {
    "about_only": {"about": ABOUT, "about_url": ABOUT_URL},
    "source_and_about": {"source": SOURCE, "about": ABOUT, "about_url": ABOUT_URL},
    "license_only": {"license": LICENSE, "license_url": LICENSE_URL},
    "empty": {},
}


async def capture(source):
    # Both the app import and the fixtures run after the audit guard is set.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from patchtrial.pr_datasette_support.probe import deny_external_io, load_app

    sys.addaudithook(deny_external_io)
    app = load_app(source)
    import httpx2

    responses = {}
    for name, metadata in FIXTURES.items():
        ds = app.Datasette(metadata=metadata.copy())
        try:
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=ds.app()),
                    base_url="http://localhost", trust_env=False) as client:
                reply = await client.get("/", follow_redirects=False)
            body = reply.content.decode("utf-8")
            if len(reply.content) > 32_768 or any(str(path) in body for path in (
                    source, Path.cwd(), Path(sys.prefix), Path(os.environ["TMPDIR"]))):
                raise ValueError("Datasette response exceeds bounds or contains a local path")
            responses[name] = {"path": "/", "status": reply.status_code,
                               "content_type": reply.headers.get("content-type", ""), "body": body}
        finally:
            await ds.invoke_shutdown()
    return {"runtime": {"system": platform.system(), "machine": platform.machine(),
                        "python": platform.python_version(), "sqlite": sqlite3.sqlite_version},
            "responses": responses}


def main():
    if len(sys.argv) != 2 or not (sys.flags.isolated and sys.dont_write_bytecode):
        raise SystemExit("Use python -I -B pr_heldout_support.py SOURCE")
    source = Path(sys.argv[1]).resolve(strict=True)
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture(source))
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))


if __name__ == "__main__":
    main()
