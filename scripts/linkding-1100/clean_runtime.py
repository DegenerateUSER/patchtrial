"""Provision the pinned Linkding trial runtimes in one fresh Linux scratch directory."""
from hashlib import file_digest
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory


PYPI = "https://files.pythonhosted.org/packages/"
PIP = ("44/3c/d717024885424591d5376220b5e836c2d5293ce2011523c9de23ff7bf068/pip-25.3-py3-none-any.whl",
       "9655943313a94722b7774661c21049070f6bbb0a1516bf02f7c8d5d9201514cd")
SETUPTOOLS = ("a3/dc/17031897dae0efacfea57dfd3a82fdd2a2aeb58e0ff71b77b87e44edc772/setuptools-80.9.0-py3-none-any.whl",
              "062d34222ad13e0cc312a4c02d73f059e86a4acbfbdea8f8f76b28c99f306922")
WHEEL = ("0b/2c/87f3254fd8ffd29e4c02732eee68a83a1d3c346ae39bc6822dcbcb697f2b/wheel-0.45.1-py3-none-any.whl",
         "708e7481cc80179af0e556bbf0cc00b8444c7321e2700b8d8580231d13017248")
HUEY = ("8b/fb/8f4375ba045260a0c0584ab9f7527de82d45fee7d2a00dde57d613bff0d1/huey-2.5.1.tar.gz",
        "8a323783ab434a095a4e72b8c48c5b8f957f9031fa860474a390a0927e957112")
HUEY_WHEEL = "0e886b9070d2e2428fdddca0a7cbb4b6fb3b47e794eb59384bfd39fe96ec5fd2"
NODE_DIST = "node-v22.20.0-linux-arm64"
NODE_ARCHIVE = "06907b9c088ce62305bc1530e5c1ae1510245114645768f7750c349c5b6fe667"
NODE_BIN = "840d5ee21241ce964443ace2e1dd8224c84e51379b6202e3e93cc716325df356"
SYNAPSE_CLI = "014b8c37745748d42ee1c69d9d5bf51edfe702f26b81e5e0a9942570fe00c9ba"
APP_ENV = "linkding-runtime.YX3wFt/venv"  # Path consumed by the unchanged adapter.
LOCKS = {
    "scripts/linkding-1100/linux-aarch64-py313-sqlite.lock": "accfba3b0d17dd3244610e0f6756204fe74186c1a7f909c4ed0d2e7acdc92016",
    "scripts/synapse-review/requirements.lock": "bc29d46ba1d16623800076fb1bce43a8df587b5b915cc509849d70680963df4e",
    "scripts/synapse-review/package.json": "b1fd3918978c5d747071b70c65970ff3e886f846c03c7d7b4417d02501f9bf97",
    "scripts/synapse-review/package-lock.json": "c7ee9d20275b64c57d5ef539c0d476d745d1330bf77edc745b2963e9e8bf559c",
}


def run(args, *, cwd=None, env=None):
    return subprocess.run([str(item) for item in args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          check=True, timeout=240)


def verify_sha(path, expected):
    with path.open("rb") as stream:
        actual = file_digest(stream, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"SHA-256 mismatch for {path.name}: {actual}")


def download(url, expected, directory):
    target = directory / url.rsplit("/", 1)[1]
    run(["curl", "--disable", "--proto", "=https", "--proto-redir", "=https", "--fail", "--silent",
         "--show-error", "--max-time", "90", "--output", target, url])
    verify_sha(target, expected)
    return target


def pip_args(python):
    return [python, "-m", "pip", "--isolated", "--disable-pip-version-check"]


def make_python(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    run([sys.executable, "-I", "-m", "venv", "--without-pip", path])
    return path / "bin/python"


def prepare_python(root, checkout, stage):
    pip, setuptools, wheel, huey = [download(PYPI + path, digest, stage)
                                     for path, digest in (PIP, SETUPTOOLS, WHEEL, HUEY)]
    env = {"PATH": os.environ["PATH"], "TMPDIR": str(stage), "LC_ALL": "C", "TZ": "UTC",
           "PYTHONPATH": str(pip), "PIP_CONFIG_FILE": "/dev/null"}
    builder = make_python(stage / "huey-build")
    run([*pip_args(builder), "install", "--no-index", "--no-deps", "--no-cache-dir", setuptools, wheel], env=env, cwd=stage)
    run(["unshare", "--user", "--map-root-user", "--net", "--fork", "--kill-child", "--", *pip_args(builder),
         "wheel", "--no-index", "--no-deps", "--no-build-isolation", "--no-cache-dir", "--wheel-dir", stage, huey],
        env=env | {"SOURCE_DATE_EPOCH": "1749999999"}, cwd=stage)
    verify_sha(stage / "huey-2.5.1-py3-none-any.whl", HUEY_WHEEL)

    app = make_python(root / APP_ENV)
    mcp = make_python(root / "mcp-python")
    locks = ((app, checkout / "scripts/linkding-1100/linux-aarch64-py313-sqlite.lock"),
             (mcp, checkout / "scripts/synapse-review/requirements.lock"))
    for python, lock in locks:
        run([*pip_args(python), "install", "--only-binary=:all:", "--no-deps", "--require-hashes", "--no-cache-dir",
             "--index-url", "https://pypi.org/simple", "--find-links", stage, "-r", lock], env=env, cwd=stage)
        run([*pip_args(python), "check"], env=env, cwd=stage)
    return app, mcp


def prepare_synapse(root, checkout, stage):
    archive = download(f"https://nodejs.org/dist/v22.20.0/{NODE_DIST}.tar.xz", NODE_ARCHIVE, stage)
    run(["tar", "-xJf", archive, "-C", stage, f"{NODE_DIST}/bin/node", f"{NODE_DIST}/lib/node_modules/npm"])
    archive.unlink()
    extracted = stage / NODE_DIST
    staged_node = extracted / "bin/node"
    verify_sha(staged_node, NODE_BIN)
    node = root / NODE_DIST / "bin/node"
    node.parent.mkdir(parents=True)
    staged_node.rename(node)

    synapse = root / "synapse"
    synapse.mkdir()
    for name in ("package.json", "package-lock.json"):
        (synapse / name).write_bytes((checkout / "scripts/synapse-review" / name).read_bytes())
    user_config, global_config = (stage / "npm-user-empty", stage / "npm-global-empty")
    user_config.touch()
    global_config.touch()
    cli_env = {"PATH": f"{node.parent}:{os.environ['PATH']}", "TMPDIR": str(stage), "LC_ALL": "C", "CI": "1",
               "npm_config_update_notifier": "false", "SYNAPSE_TELEMETRY": "0"}
    run([node, extracted / "lib/node_modules/npm/bin/npm-cli.js", "ci", "--ignore-scripts", "--omit=optional",
         "--no-audit", "--no-fund", "--registry=https://registry.npmjs.org/", "--cache", stage / "npm-cache",
         "--userconfig", user_config, "--globalconfig", global_config], cwd=synapse, env=cli_env)
    cli = synapse / "node_modules/@2ndbrainlabs-ai/synapse-cli/dist/index.js"
    verify_sha(cli, SYNAPSE_CLI)
    version = subprocess.check_output([node, cli, "--version"], cwd=synapse, env=cli_env,
                                      stdin=subprocess.DEVNULL, text=True, timeout=10).strip()
    if version != "0.1.9":
        raise ValueError(f"Unexpected Synapse CLI version: {version}")
    return node, cli


def bootstrap(replay_root, source_dir):
    """Acquire locked public dependencies, with no prior package cache or privileged writes."""
    root, checkout = Path(replay_root).resolve(strict=True), Path(source_dir).resolve(strict=True)
    for relative, expected in LOCKS.items():
        verify_sha(checkout / relative, expected)
    names = (APP_ENV, "mcp-python", NODE_DIST, "synapse")
    if any((root / item).exists() or (root / item).is_symlink() for item in names):
        raise ValueError("Replay dependency paths must be new")
    with TemporaryDirectory(prefix=".bootstrap-", dir=root) as scratch:
        stage = Path(scratch)
        app, mcp = prepare_python(root, checkout, stage)
        node, cli = prepare_synapse(root, checkout, stage)
    print("Fresh pinned Linkding, Node and Synapse MCP runtimes verified", flush=True)
    return {"app_python": app, "mcp_python": mcp, "node": node, "synapse_cli": cli}
