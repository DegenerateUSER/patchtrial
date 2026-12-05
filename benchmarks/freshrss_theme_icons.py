"""Fixed FreshRSS #9564 website-link icon replay, not an app HTTP request."""
import argparse
import asyncio
from builtins import ExceptionGroup
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from benchmarks import freshrss_json_feed as php_runner
from patchtrial.benchmark_verdict import SCHEMA, evaluate

CASE_ID = "freshrss-9564"
SCOPE = "stock-link-icon-cli"
ROUTE = "/fixture/freshrss-9564/link-icon"
PINS = {"baseline": "f1c0dddae8d2ee5bb3e96711f2fc88ed24a3e462",
        "reference": "df1953f8d3748af15515faba12f12a968f94e0a6"}
COLD, PRELOADED = MODES = ("nord-cold", "nord-preloaded")
GENERIC, NORD = "../themes/icons/link.svg", "../themes/Nord/icons/link.svg"
ASSETS = {
    GENERIC: (2453, "8ad769be90b8f9592567c96d14e24ccda94e4dce609271ae38a4ebd41681c558"),
    NORD: (726, "b2c746d0a8b5797cf42c753a0eb7ae1d5e909ceef814d56e74532979b7073fd1"),
}
USER = (88, "ebac07251d5bc84b1b56bffe909a012bd21861a6a30c3e3f62a750efaa0a417f")
PROBE = (2237, "f81b51786b6bb796c58e9e5167519bd8b8bf755fee8a820998eaa46673c37612")
PROFILE = php_runner.FIXTURES / php_runner.PROFILE
PROFILE_PIN = (133, php_runner.INPUTS[php_runner.PROFILE])
THEMES = "app/Models/Themes.php"
THEME_SOURCE = {"baseline": ("parent", (6598, "3a0ec80e4f7303de9312a6e180cbd7c56f9269c07476321dcd2504f478715870")),
                "reference": ("landed", (6792, "fabdde2480c94963b6f39b690cf84d4ec12b3a66b60a67dedec23d6abe5052de"))}
SHARED = {
    "constants.php": (3739, "ae119e8467939daf65ead83ae81c6f4fe83434d2a1720d0b58a2e9eadd68d831"),
    "lib/lib_rss.php": (13460, "cf5a00391e4146457ca2d75b583f218a51ff619425b53c525c5a706e15ed869b"),
    "lib/Minz/Configuration.php": (8724, "e824e407a99e53b5081b293b2f7bd11d5513fe1699a9806503964a3354d8bfc7"),
    "lib/Minz/Helper.php": (795, "e505e445872245184e974454026986b3b96188612d36a69094235f3b39fed49d"),
    "lib/Minz/Model.php": (242, "337d889104baa1834eaa799efd6a0c468b804251e7867280722490abb1c9c944"),
    "lib/Minz/Url.php": (5873, "3ed7c5b43fd587a1eeb587eb0ed3a4db80ba8913b126be1731858486e8e5d10f"),
    "app/Models/Context.php": (25265, "ec7f6487dc1b02566b8b8429432e9c121950f2c033bfcb7032f4c2b9d92fbb7b"),
    "app/Models/FilterActionsTrait.php": (4437, "0761f04f26f615a0fa4cb8dd50762761aa444ecd9c8750ca826a4516d076c181"),
    "app/Models/UserConfiguration.php": (5660, "d44321242d2b1a9b477973b14b43b4a08e6fec72bb0181cab5b861f065597e4d"),
    "p/themes/Nord/metadata.json": (192, "e2d3f2677bbcecec8fc2dafb7fd25ce193d41d483691c407d1752ffb10e177ff"),
    **{f"p/{src.removeprefix('../')}": pin for src, pin in ASSETS.items()},
}
PHP_FILES = ["probe.php", "constants.php", "lib/lib_rss.php", "lib/Minz/Model.php", "lib/Minz/Configuration.php",
             "app/Models/FilterActionsTrait.php", "app/Models/UserConfiguration.php", "app/Models/Context.php",
             "lib/Minz/Helper.php", "lib/Minz/Url.php", THEMES, "user.php"]


def _asset(src):
    return {"src": src, "asset_sha256": ASSETS[src][1]}


def observe(html):
    """Read the selected asset independently of the PHP role and theme state."""
    error = "Expected one stock icon with a pinned local asset"
    if (type(html) is not str or not 0 < len(html) <= 256 or not html.startswith("<img ")
            or not html.endswith(" />") or "<" in html[1:]):
        raise ValueError(error)
    try:
        node = ET.fromstring(html)
    except (ET.ParseError, UnicodeError) as exc:
        raise ValueError(error) from exc
    src = node.attrib.get("src", "")
    if (node.tag != "img" or node.attrib != {"class": "icon", "src": src, "loading": "lazy", "alt": "↗️"}
            or src not in ASSETS):
        raise ValueError(error)
    return _asset(src)


def comparison(rendered):
    if set(rendered) != PINS.keys() or any(set(modes) != set(MODES) for modes in rendered.values()):
        raise ValueError("Expected both FreshRSS roles and both fixed icon modes")
    seed = USER[1]
    builds = {
        role: {"commit": pin, "seed_sha256": seed, "outcome": observe(rendered[role][COLD]),
               "control": observe(rendered[role][PRELOADED])}
        for role, pin in PINS.items()
    }
    return {"schema": SCHEMA, "case_id": CASE_ID, "baseline_commit": PINS["baseline"],
            "reference_commit": PINS["reference"], "seed_sha256": seed,
            "expectations": {"baseline": _asset(GENERIC), "fixed": _asset(NORD), "control": _asset(NORD)},
            "builds": builds}


def _layout(role):
    if role not in PINS:
        raise ValueError("Unknown FreshRSS replay role")
    revision, theme = THEME_SOURCE[role]
    return {**{name: (f"source-review-1/shared/{name}", pin) for name, pin in SHARED.items()},
            THEMES: (f"source-review-1/{revision}/{THEMES}", theme),
            "probe.php": ("direct-spec-1/probe.php", PROBE), "user.php": ("direct-spec-1/user.php", USER)}


def _read_pinned(path, pin):
    if path.resolve(strict=True) != path:
        raise ValueError(f"Unexpected FreshRSS input path: {path.name}")
    size, digest = pin
    raw = php_runner._read_regular(path, size)
    if len(raw) != size or sha256(raw).hexdigest() != digest:
        raise ValueError(f"Pinned FreshRSS input differs: {path.name}")
    return raw


def _snapshot(root, role):
    layout = _layout(role)
    files = {Path(name) for name in layout}
    dirs = {Path("data"), *(parent for path in files for parent in path.parents if parent != Path("."))}
    if ({path.relative_to(root) for path in root.rglob("*")} != files | dirs or
            any((root / path).is_symlink() or not (root / path).is_dir() for path in dirs)):
        raise ValueError(f"Unexpected staged input inventory for {role}")
    result = {}
    for name, (_, pin) in layout.items():
        path = root / name
        if stat.S_IMODE(path.lstat().st_mode) != 0o400:
            raise ValueError(f"Expected a read-only staged file: {name}")
        result[name] = sha256(_read_pinned(path, pin)).hexdigest()
    return result


def stage_sources(inputs, destination, role):
    """Validate the reviewed closure in full before copying any executable bytes."""
    sources = {name: _read_pinned(inputs / source, pin) for name, (source, pin) in _layout(role).items()}
    destination.mkdir(mode=0o700)
    (destination / "data").mkdir(mode=0o700)
    for name, raw in sources.items():
        path = destination / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(raw)
        path.chmod(0o400)
    return _snapshot(destination, role)


def _run_icon(php, profile, root, work, mode):
    with TemporaryDirectory(prefix=f"{mode}-", dir=work) as directory:
        worker = Path(directory)
        home, tmp = worker / "home", worker / "tmp"
        home.mkdir(mode=0o700)
        tmp.mkdir(mode=0o700)
        env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(tmp), "LC_ALL": "C",
               "TZ": "UTC", "DATA_PATH": str(root / "data")}
        command = ["/usr/bin/sandbox-exec", "-D", f"SCRATCH={tmp}", "-f", str(profile), str(php), "-n",
                   "-d", "date.timezone=UTC", "-d", "display_errors=stderr", "-d", "error_reporting=-1",
                   "-d", "log_errors=0", "-d", "memory_limit=32M", "-d", "max_execution_time=5",
                   "-d", "allow_url_fopen=0", "-d", "allow_url_include=0", "-d", "ffi.enable=false",
                   "-d", "disable_functions=openlog,syslog", "-d", f"open_basedir={root}", str(root / "probe.php"), mode]
        # Reuse the existing bounded pipe reader, deadline, and process-group cleanup.
        code, raw = php_runner._run_php(command, tmp, env, b"")
        if any(home.iterdir()) or any(tmp.iterdir()):
            raise ValueError(f"FreshRSS {mode} unexpectedly wrote local state")
    return {"exit_code": code, "stderr": "", "stdout": raw.decode("ascii"), "stdout_sha256": sha256(raw).hexdigest()}


def _receipt_html(cli, mode):
    error = f"Unexpected FreshRSS PHP observation for {mode}"
    if (type(cli) is not dict or cli.keys() != {"exit_code", "stderr", "stdout", "stdout_sha256"}
            or type(cli["exit_code"]) is not int or cli["exit_code"] != 0 or cli["stderr"] != ""
            or type(cli["stdout"]) is not str or not 0 < len(cli["stdout"]) <= 2048 or not cli["stdout"].isascii()
            or sha256(cli["stdout"].encode("ascii")).hexdigest() != cli["stdout_sha256"]):
        raise ValueError(error)
    packet = json.loads(cli["stdout"])
    config = packet.get("configuration") if type(packet) is dict else None
    if (type(packet) is not dict or packet.keys() != {"html", "mode", "included_php", "configuration", "preloaded_theme"}
            or type(config) is not dict or config.keys() != {"theme", "icons_as_emojis"}
            or config["theme"] != "Nord" or config["icons_as_emojis"] is not False
            or packet["mode"] != mode or packet["included_php"] != PHP_FILES
            or packet["preloaded_theme"] != ("Nord" if mode == PRELOADED else None)):
        raise ValueError(f"Unexpected FreshRSS fixture or include inventory for {mode}")
    return packet["html"]


def capture_record(call, role, source):
    step = f"icon-{role}"
    if (role not in PINS or call.get("step") != step or call.get("tool") != "run_benchmark_step"
            or type(call.get("bridge_http")) is not int or call["bridge_http"] != 200):
        raise ValueError(f"Unexpected FreshRSS bridge observation for {role}")
    app = call.get("app")
    if (type(app) is not dict or app.keys() != {"method", "path", "status", "body"}
            or type(app["status"]) is not int or (app["method"], app["path"], app["status"]) != ("POST", ROUTE, 200)):
        raise ValueError(f"Unexpected FreshRSS bridge envelope for {role}")
    body = app["body"]
    if (type(body) is not dict or body.keys() != {"transport", "cli", "before", "after"} or body["transport"] != SCOPE
            or body["before"] != source or body["after"] != source
            or type(body["cli"]) is not dict or set(body["cli"]) != set(MODES)):
        raise ValueError(f"Unexpected FreshRSS staged inputs or modes for {role}")
    rendered = {mode: _receipt_html(body["cli"][mode], mode) for mode in MODES}
    return {"step": step, "tool": call["tool"], "bridge_http": call["bridge_http"], **body}, rendered


def replay(inputs, php, work):
    from patchtrial.synapse_capture import ARTIFACT_SHA256, SYNAPSE_VERSION, AppResponse, capture_steps

    php_digest = php_runner._validate_php(php)
    profile = work / "offline.sb"
    profile.write_bytes(_read_pinned(PROFILE, PROFILE_PIN))
    profile.chmod(0o400)
    roots = {role: work / role for role in PINS}
    sources = {role: stage_sources(inputs, root, role) for role, root in roots.items()}

    def render(role):
        root = roots[role]
        before = _snapshot(root, role)
        cli = {mode: _run_icon(php, profile, root, work, mode) for mode in MODES}
        return AppResponse("POST", ROUTE, 200, {"transport": SCOPE, "cli": cli,
                                               "before": before, "after": _snapshot(root, role)})

    calls = asyncio.run(capture_steps({f"icon-{role}": lambda role=role: render(role) for role in PINS}, work))
    captures, rendered = {}, {}
    for role, call in zip(PINS, calls, strict=True):
        captures[role], rendered[role] = capture_record(call, role, sources[role])
    if php_runner._validate_php(php) != php_digest:
        raise ValueError("FreshRSS PHP binary changed during capture")
    _read_pinned(profile, PROFILE_PIN)
    packet = comparison(rendered)
    return {"schema": "patchtrial-freshrss-theme-icon-capture/v1", "case_id": CASE_ID, "scope": SCOPE,
            "php_binary_sha256": php_digest, "sandbox_profile_sha256": PROFILE_PIN[1],
            "synapse_cli_version": SYNAPSE_VERSION, "synapse_sha256": ARTIFACT_SHA256,
            "captures": captures, "comparison": packet, "verdict": evaluate(packet)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("inputs", "php", "scratch"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        inputs, php, scratch = (path.resolve(strict=True) for path in (args.inputs, args.php, args.scratch))
        info = scratch.stat()
        if not inputs.is_dir() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Expected reviewed inputs and owner-only scratch")
        with TemporaryDirectory(prefix="patchtrial-freshrss-theme-icons-", dir=scratch) as directory:
            evidence = replay(inputs, php, Path(directory))
    except KeyboardInterrupt:
        print("FreshRSS icon replay interrupted", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, ExceptionGroup) as exc:
        cause = f": {exc.__cause__}" if exc.__cause__ else ""
        print(f"FreshRSS icon replay stopped: {exc}{cause}"[:1600], file=sys.stderr)
        return 1
    print(json.dumps(evidence, indent=2, sort_keys=True, allow_nan=False))
    return 0 if evidence["verdict"]["verdict"] == "VERIFIED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
