"""Generate the allowlisted MCP surface with the pinned Synapse CLI."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from .sandbox import APP, ROOT

VERSION = "0.1.9"
ROUTES = "POST /activations/{activation_id},GET /recovery-jobs/{job_id}"
OUTPUT = ROOT / "generated" / "synapse_auto_server.py"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, help="Use a preinstalled copy of the pinned CLI")
    args = parser.parse_args()
    path = os.environ.get("PATH", os.defpath)
    npm = shutil.which("npx", path=path)
    if args.cli is None and npm is None:
        parser.error("Install Node.js and npm, or pass --cli pointing to Synapse CLI 0.1.9")
    command = ([str(args.cli.resolve())] if args.cli else
               [npm, "--yes", "--package", f"@2ndbrainlabs-ai/synapse-cli@{VERSION}", "synapse"])
    with tempfile.TemporaryDirectory(prefix="synapse-build-", dir=ROOT / ".patchtrial-runtime") as directory:
        root = Path(directory)
        source = root / "workspace-service"
        source.mkdir()
        home = root / "home"
        home.mkdir()
        for name in ("app.py", "activation.py"):
            shutil.copyfile(APP / name, source / name)
        env = {"PATH": path, "HOME": str(home), "NO_COLOR": "1", "SYNAPSE_TELEMETRY": "0",
               "TMPDIR": str(root), "npm_config_fetch_retries": "0", "npm_config_fetch_timeout": "25000"}
        version = subprocess.check_output(command + ["--version"], cwd=source, env=env, text=True, timeout=65).strip()
        if version != VERSION:
            raise SystemExit(f"Unexpected Synapse CLI: {version!r}; expected {VERSION}")
        subprocess.run(command + ["build", "--auto", "--local", "--provider", "ollama", "--llm-base-url",
                                 "http://127.0.0.1:1", "--endpoints", ROUTES],
                       cwd=source, env=env, check=True, timeout=75)
        server = source / OUTPUT.name
        source_code = server.read_bytes()
        compile(source_code, str(server), "exec")
        OUTPUT.parent.mkdir(exist_ok=True)
        staged = OUTPUT.with_suffix(".tmp")
        staged.write_bytes(source_code)
        staged.replace(OUTPUT)
        print(f"Generated with Synapse CLI {version}: {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    (ROOT / ".patchtrial-runtime").mkdir(exist_ok=True)
    main()
