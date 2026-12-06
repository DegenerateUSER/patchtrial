"""Install the pinned Apple Silicon runtime and stage the reviewed source archives."""
from argparse import ArgumentParser
from hashlib import file_digest
import os
from pathlib import Path
import platform
from shutil import copyfile
from subprocess import CalledProcessError, run
import sys


HERE = Path(__file__).resolve().parent
LOCKS = HERE / "synapse-review"
CLI = Path("synapse/node_modules/@2ndbrainlabs-ai/synapse-cli/dist/index.js")
CLI_SHA256 = "014b8c37745748d42ee1c69d9d5bf51edfe702f26b81e5e0a9942570fe00c9ba"
HOMEBREW = Path("/opt/homebrew/bin")
GIT = "/usr/bin/git"
DATASETTE = "https://github.com/simonw/datasette.git"
KANBOARD = "https://github.com/kanboard/kanboard.git"

ARCHIVES = {
    "datasette-1980": (
        "0002", ("datasette", "LICENSE", "pyproject.toml"), (
            ("base", "e4e6f9196245e03a2ba124f8ba0c6fa13f48ee2d", "cea10fe53e472af8ac7b182c9fd8ffbbecc93a8f5bbc75ec93db6bb10d4dece3"),
            ("fix", "5c9aa3e52ae39454033d9a41bf5e244a26cced9e", "ee71477870c14075fd4bec31bf0e5ba7b2bfb7e6a4e6192b8a813e9898fcdeba"),
            ("noop", "122cfdc7c7e07ba19deb59b547363b6b0e919b61", "d70ea3154e36a750fff0a6a7bc636bc20e5737b1eab491f007a9cd14e632582e"),
        ),
    ),
    "kanboard-5376": (
        "0022", ("app", "libs", "vendor", "LICENSE", "composer.json", "composer.lock"), (
            ("base", "86a7fff9d484f65f1620888ae51da7b27a168b03", "8bbc99e071ef25a62134efcb782a8c1e857bf42a0d277fd08037208911247e50"),
            ("fix", "63bd9f1bb6e9b460e189592c80f014d5ea772217", "a2892fef4798cabed85ba9361145ba070ce287457acecc0d05056c71304c3fff"),
            ("noop", "4215cbf24deb953dee9874ad52a22e0ddbbf7513", "4190c106f32448ef870b30c4e590dfe80974c043046fc3b69a982bf716fbe32f"),
        ),
    ),
    "datasette-512": (
        "0022", ("datasette",), (
            ("base", "7deb302aea0f91442fc3a7bddd485a97d79332cf", "3cecf92a5509824160eface202e043ec14abd3e0c29ec78e25c787c04d8e081b"),
            ("fix", "cf113a59850862125b86ce1a58c117aa21341e07", "93114ce6c8ef880e9ffa00b4540119d43dae6ad2a8340868c2417ce8c84020ae"),
            ("noop", "7deb302aea0f91442fc3a7bddd485a97d79332cf", "3cecf92a5509824160eface202e043ec14abd3e0c29ec78e25c787c04d8e081b"),
        ),
    ),
}


def require(path, expected):
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != expected:
            raise RuntimeError(f"SHA-256 mismatch for {path.name}")


def environment(root):
    home = root / "home"
    home.mkdir(mode=0o700)
    return {
        "HOME": str(home), "PATH": f"{HOMEBREW}:/usr/bin:/bin", "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
        "UV_CACHE_DIR": str(root / "uv-cache"), "UV_PYTHON_DOWNLOADS": "never",
        "SYNAPSE_TELEMETRY": "0",
    }


def install(root, env):
    synapse = root / "synapse"
    synapse.mkdir()
    for name in ("package.json", "package-lock.json"):
        copyfile(LOCKS / name, synapse / name)
    npm_env = env | {
        "npm_config_userconfig": str(root / "empty-user.npmrc"),
        "npm_config_globalconfig": str(root / "empty-global.npmrc"),
        "npm_config_cache": str(root / "npm-cache"),
        "npm_config_registry": "https://registry.npmjs.org",
    }
    for key in ("npm_config_userconfig", "npm_config_globalconfig"):
        Path(npm_env[key]).touch(exist_ok=False)
    run([HOMEBREW / "npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
        cwd=synapse, env=npm_env, check=True)
    require(root / CLI, CLI_SHA256)
    version = run([HOMEBREW / "node", root / CLI, "--version"],
                  cwd=synapse, env=env, check=True, capture_output=True, text=True).stdout.strip()
    if version != "0.1.9":
        raise RuntimeError(f"Unexpected Synapse CLI version {version!r}")

    venv = root / "venv"
    run([HOMEBREW / "uv", "--no-config", "venv", "--python", HOMEBREW / "python3.14", venv],
        cwd=root, env=env, check=True)
    run([HOMEBREW / "uv", "--no-config", "pip", "sync", "--python", venv / "bin/python",
         "--require-hashes", "--no-build", "--default-index", "https://pypi.org/simple",
         LOCKS / "requirements.lock"], cwd=root, env=env, check=True)


def git_at(repo):
    return [GIT, "--git-dir", repo, "-c", "credential.helper="]


def fetch(repo, url, cases, env):
    run([GIT, "-c", "init.templateDir=", "init", "--bare", "--quiet", repo], env=env, check=True)
    commits = [commit for case in cases for role, commit, _ in ARCHIVES[case][2] if role != "noop"]
    run([*git_at(repo), "fetch", "--quiet", "--no-tags", "--depth=1", url, *commits],
        env=env, check=True)


def original_noop(repo, case, name, email, date, message, env):
    parent = ARCHIVES[case][2][0][1]
    expected = ARCHIVES[case][2][2][1]
    identity = dict(GIT_AUTHOR_NAME=name, GIT_AUTHOR_EMAIL=email, GIT_AUTHOR_DATE=date,
                    GIT_COMMITTER_NAME=name, GIT_COMMITTER_EMAIL=email, GIT_COMMITTER_DATE=date)
    actual = run([*git_at(repo), "-c", "commit.gpgSign=false", "commit-tree",
                  f"{parent}^{{tree}}", "-p", parent, "-m", message],
                 env=env | identity, check=True, capture_output=True, text=True).stdout.strip()
    if actual != expected:
        raise RuntimeError(f"Reconstructed no-op commit differs for {case}")


def export(repo, inputs, case, env):
    mask, paths, pins = ARCHIVES[case]
    target = inputs / case
    target.mkdir()
    for role, commit, digest in pins:
        file = target / f"source-{role}.tar"
        with file.open("xb") as out:
            run([*git_at(repo), "-c", f"tar.umask={mask}", "archive", "--format=tar", commit, "--", *paths],
                check=True, env=env, stdout=out)
        require(file, digest)


def stage_archives(root, env):
    inputs = root / "inputs"
    inputs.mkdir()
    datasette, kanboard = root / "datasette.git", root / "kanboard.git"
    fetch(datasette, DATASETTE, ("datasette-1980", "datasette-512"), env)
    fetch(kanboard, KANBOARD, ("kanboard-5376",), env)
    original_noop(datasette, "datasette-1980", "PatchTrial Replay Fixture", "patchtrial@example.invalid",
                  "1796540833 +0530", "PatchTrial #1980 no-op control: preserve the reviewed base tree", env)
    original_noop(kanboard, "kanboard-5376", "PatchTrial QA", "qa@patchtrial.invalid",
                  "1794685874 +0000", "PatchTrial Kanboard #5376 same-tree no-op control", env)
    export(datasette, inputs, "datasette-1980", env)
    export(datasette, inputs, "datasette-512", env)
    export(kanboard, inputs, "kanboard-5376", env)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="A new output directory")
    args = parser.parse_args()
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        parser.exit(2, "This bootstrap requires native Apple Silicon macOS.\n")
    for name in ("node", "npm", "uv", "python3.14"):
        if not os.access(HOMEBREW / name, os.X_OK):
            parser.exit(2, f"Install the Homebrew prerequisite {name}.\n")
    os.umask(0o077)
    root = args.directory.expanduser().absolute()
    try:
        root.mkdir(mode=0o700, parents=True)
        env = environment(root)
        install(root, env)
        stage_archives(root, env)
    except (OSError, RuntimeError, CalledProcessError) as error:
        parser.exit(1, f"Bootstrap stopped: {error}\n")

    print(f"Python: {root / 'venv/bin/python'}")
    print(f"Synapse CLI: {root / CLI}")
    print(f"Reviewed archives: {root / 'inputs'}")


if __name__ == "__main__":
    main()
