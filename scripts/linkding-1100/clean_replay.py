#!/usr/bin/env python3
"""Run and offline-verify the fixed Linkding #1100 trial from a Linux ARM64 clone."""
from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


ADAPTER = Path(__file__).resolve().parent
SOURCE = ADAPTER.parents[1]
EXPERIMENT = "64fd7832670a719325a18b2dff169be1dbeb73a1"
LANDED = "549554cc17ab395b4c73c3e9bf0fc28603fd6dc3"
PARENT = "20e31397cc4a7d06befcab1f375998b8bdfad55c"
ADAPTER_HASHES = {
    "app.py": "5490c258477bb4943ed0adf5513a4f6c68d245fbb2870abf7ec5c97bed188cd7",
    "contract.py": "2614840a50114d0a2b49ca9a03e128a02f3de215b7bf0b9f379d2ef157bded2e",
    "fixture.json": "4f85edd7777307492c5edc61e6d6c95bb074a92e15f8e8364f54d2a8072aea30",
    "isolate.sh": "faf3d32e3535a82a1904b3ae46ecc157d940b1fa90648dc32094fc33535cf166",
    "oracle.py": "b1feebdc37d063f199f48a575a1c8425b6c6846cd84c5df66a7e689bda7c49a6",
    "rules.py": "ccc89d78e2101c285077a64f1ea8b9453623fe58f684851c70a7ed1d26df8a49",
    "runner.py": "26202ba97a3ac264b68580e01e27aca926d55d5e47a3637c1cc6ce3c1695f7ad",
    "synapse.py": "9c63baa7418487c473a137bede89bf7fa88826cefdf825cdbcea5b1ee3054ab0",
    "verify.py": "f95f8a1560a4e8fb33e93d138c25c9dda9a53c6670c09f616342c8c8230261ce",
}
EXPECTED = {"fix": (0, "VERIFIED", "ORDERED_BUNDLE_LIST_MATCHES_SQLITE", 1, 2),
            "noop": (2, "HOLD", "SAME_TREE_ROUTE_ABSENT", 0, 2),
            "stale": (2, "HOLD", "STALE_SYNAPSE_CATALOG", 0, 0)}


def check_adapter(directory):
    for filename, expected in ADAPTER_HASHES.items():
        path = directory / filename
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing reviewed adapter file: {filename}")
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"Reviewed adapter bytes changed: {filename}")


def git(*args):
    env = {"PATH": os.environ["PATH"], "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": "0"}
    result = subprocess.run(["git", "-c", "credential.helper=", "-c", "core.hooksPath=/dev/null", *map(str, args)],
                            check=True, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, timeout=120)
    return result.stdout.strip()


def stage_sources(root):
    for folder, repo, commit, depth in (("patchtrial", "DegenerateUSER/patchtrial", EXPERIMENT, 1),
                                       ("upstream", "sissbruecker/linkding", LANDED, 2)):
        path = root / folder
        git("init", "-q", "--template=", path)
        git("-C", path, "remote", "add", "origin", f"https://github.com/{repo}.git")
        git("-C", path, "fetch", "-q", "--no-tags", f"--depth={depth}", "origin", commit)
        git("-C", path, "checkout", "-q", "--detach", commit)
    git("-C", root / "upstream", "worktree", "add", "-q", "--detach", root / "upstream-base", PARENT)
    target = root / "patchtrial/scripts/linkding-1100"
    target.mkdir()
    for filename in ADAPTER_HASHES:
        shutil.copyfile(ADAPTER / filename, target / filename)
    check_adapter(target)

    # The unchanged runner addresses Git by a fixed path inside its private root.
    git_dir = root / "git-runtime/usr"
    (git_dir / "bin").mkdir(parents=True)
    (git_dir / "lib").mkdir()
    (git_dir / "bin/git").symlink_to(shutil.which("git"))
    (git_dir / "lib/git-core").symlink_to(Path(git("--exec-path")).resolve(strict=True), target_is_directory=True)
    return target


NETNS = r'''test "$(readlink /proc/self/ns/net)" != "$1"
shift
ip link set dev lo up
test "$(ip -o link show | wc -l)" -eq 1
test -z "$(ip -4 route show default)"
test -z "$(ip -6 route show default)"
exec "$@"'''


def isolated(working, command, log, expected=0):
    working.mkdir()
    for name in ("home", "tmp"):
        (working / name).mkdir()
    outer = os.readlink("/proc/self/ns/net")
    environment = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "TZ": "UTC", "CI": "1", "NO_COLOR": "1",
                   "SYNAPSE_TELEMETRY": "0", "HOME": str(working / "home"), "TMPDIR": str(working / "tmp")}
    argv = ["unshare", "--user", "--map-root-user", "--net", "--fork", "--kill-child", "--", "/bin/sh", "-ec",
            NETNS, "linkding-replay", outer, *map(str, command)]
    with log.open("xb") as out:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                env=environment, cwd=working, timeout=150)
    if result.returncode != expected:
        raise ValueError(f"{log.name} exited {result.returncode}, expected {expected}. See {log}")


def replay(root, target, tools, evidence):
    proposal_dir = evidence / "proposals"
    outer = os.readlink("/proc/self/ns/net")

    def run_phase(phase, arguments, log, exit_code=0):
        work = root / phase
        runner = [tools["mcp_python"], "-E", "-s", "-B", target / "runner.py", root, root, work, outer,
                  "--node", tools["node"]]
        isolated(work, [*runner, *arguments], log, expected=exit_code)

    run_phase("review", ["review", proposal_dir], evidence / "review.log")
    receipts = []
    for mode, (code, status, reason, mcp_calls, dispatches) in EXPECTED.items():
        proposal = proposal_dir / f"{mode}-proposal.json"
        saved = json.loads(proposal.read_bytes())
        reviewed = json.dumps(saved["review"], sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")
        digest = sha256(reviewed).hexdigest()
        if digest != saved["review_sha256"] or mode != saved["review"]["mode"]:
            raise ValueError(f"Invalid saved {mode} proposal")
        print(f"{mode} reviewed SHA-256 {digest}", flush=True)
        receipt = evidence / f"{mode}-receipt.json"
        run_phase(f"run-{mode}", ["run", "--proposal", proposal, "--reviewed-sha256", digest, "--receipt", receipt],
                  evidence / f"{mode}-run.log", exit_code=code)
        sha = sha256(receipt.read_bytes()).hexdigest()
        offline = evidence / f"{mode}-offline.json"
        isolated(root / f"offline-{mode}", [sys.executable, "-E", "-s", "-B", target / "verify.py", receipt, sha], offline)
        result = json.loads(offline.read_bytes())
        actual = tuple(result[k] for k in ("mode", "status", "reason", "mcp_calls", "bundle_dispatches", "receipt_sha256"))
        if actual != (mode, status, reason, mcp_calls, dispatches, sha):
            raise ValueError(f"The offline {mode} result differs from the expected control")
        receipts.append(result)
        print(f"{mode} {status} {reason} · offline verified", flush=True)
    if len({item["run_id"] for item in receipts}) != len(EXPECTED):
        raise ValueError("Expected distinct fresh run IDs")
    (evidence / "SHA256SUMS").write_text("".join(f"{r['receipt_sha256']}  {r['mode']}-receipt.json\n" for r in receipts))
    (evidence / "summary.json").write_text(json.dumps({"source_commit": git("-C", SOURCE, "rev-parse", "HEAD"),
                                                      "receipts": receipts}, indent=2) + "\n")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--accept-fixed-read-only", action="store_true", required=True,
                        help="approve the three fixed synthetic local controls on the reviewed Linkding trees")
    parser.add_argument("--evidence", type=Path, required=True, help="new output directory outside the clone")
    parser.add_argument("--scratch-parent", type=Path, help="existing scratch filesystem with space for dependencies")
    args = parser.parse_args()
    evidence = args.evidence.resolve()
    if args.evidence.is_symlink() or evidence.exists():
        parser.error("Evidence path must be new")
    if evidence.is_relative_to(SOURCE):
        parser.error("Evidence must be stored outside the clean clone")
    if platform.system() != "Linux" or platform.machine() != "aarch64" or sys.version_info[:3] != (3, 13, 5) or os.getuid() == 0:
        parser.error("Run as an unprivileged user on Linux ARM64 with CPython 3.13.5")
    if not Path("/sys/fs/cgroup/cgroup.controllers").is_file():
        parser.error("The recorded Linux trial requires cgroup v2")
    for name in ("git", "curl", "tar", "xz", "unshare", "ip"):
        if shutil.which(name) is None:
            parser.error(f"Missing OS prerequisite: {name}")
    if git("-C", SOURCE, "status", "--porcelain"):
        parser.error("Start in a clean clone of the release containing this launcher")
    check_adapter(ADAPTER)
    os.umask(0o077)
    evidence.mkdir(mode=0o700)
    sys.path.insert(0, str(ADAPTER))
    from clean_runtime import bootstrap

    with TemporaryDirectory(prefix="patchtrial-linkding-1100-", dir=args.scratch_parent) as scratch:
        root = Path(scratch).resolve()
        target = stage_sources(root)
        tools = bootstrap(root, SOURCE)
        replay(root, target, tools, evidence)
    print(f"Receipts and checksums: {evidence}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error)) from error
