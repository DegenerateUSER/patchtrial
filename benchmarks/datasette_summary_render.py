"""Restricted renderer for the two reviewed Datasette #2012 content blocks."""
import asyncio
from base64 import urlsafe_b64encode
from collections.abc import AsyncIterator
from csv import reader
from hashlib import sha1, sha256
from importlib.machinery import PathFinder
import json
import os
from pathlib import Path
import stat
import sys

PYTHON_PIN = (19_396_672, "51504e3c551bf50ebff1f4d88aa68ec1a1cb8c742f9b8bd3baccd6c3991141b7")
PACKAGES = {
    "jinja2": ("3.1.6", "4551b3fb657b85a9f01e961c0f8a235da65d758149b619400211964b3ac02bdc"),
    "markupsafe": ("3.0.4", "235655dd6851158c64c3cb4316a04f7916fc249b6b19bbecebc5662f5afb00bd"),
}
INDEX = {
    "baseline": (2130, "033492798374ac7c118147b4a9590c5827668214",
                 "55deda5264f8d93f33041527be5dff33979c960b59e99b37943645a663ddf976"),
    "reference": (2043, "dabf48041562076c74016e9b3ef44ac7ebba240f",
                  "224e0e5405dd9989f2eac6077463201ea1d4b58b30f87efaff969c9f0000c0d9"),
}
SHARED = {
    "_action_menu.html": (2462, "86089992d1a04a4fa95d5c554653404fe442e2b9",
                          "3fa8a51aa79b8b932e33a0b27d8863a6d24272454bf4a217a22155bdd9155514"),
    "_description_source_license.html": (1441, "f852268f32a713997d3729c9673f6ac7e1a49314",
                                         "45ba2ede2f32bda0603d5c8aa02b3ccc6020577897b3cb525cb687940b43c223"),
}
HTML_LIMIT = 8192


def bounded_read(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("Expected bounded regular replay input")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Replay input exceeds its bound")
    return data


def binary_digest(path):
    size, digest = PYTHON_PIN
    raw = bounded_read(path, size)
    if len(raw) != size or sha256(raw).hexdigest() != digest or not os.access(path, os.X_OK):
        raise ValueError("Expected the reviewed arm64 render interpreter")
    return digest


def pinned_templates(directory, role):
    if role not in INDEX or directory.resolve(strict=True) != directory:
        raise ValueError("Expected a real directory for the fixed role")
    data, digests = {}, {}
    for name, (size, blob, digest) in {"index.html": INDEX[role], **SHARED}.items():
        try:
            raw = bounded_read(directory / name, size)
        except (OSError, ValueError) as exc:
            raise ValueError(f"Missing reviewed {role} template: {name}") from exc
        if (len(raw) != size or sha256(raw).hexdigest() != digest
                or sha1(f"blob {len(raw)}\0".encode("ascii") + raw, usedforsecurity=False).hexdigest() != blob):
            raise ValueError(f"Contents differ from reviewed {role} template: {name}")
        data[name], digests[name] = raw, digest
    return data, digests


def verified_packages(site):
    """Verify the local installed bytes before adding the two allowed imports."""
    if site.name != "site-packages" or site.resolve(strict=True) != site:
        raise ValueError("Expected the reviewed local site-packages root")
    files = {}
    for name, (version, digest) in PACKAGES.items():
        record = bounded_read(site / f"{name}-{version}.dist-info" / "RECORD", 16384)
        if sha256(record).hexdigest() != digest:
            raise ValueError(f"Unexpected package RECORD for {name}")
        expected = set()
        for rel, tag, size in reader(record.decode("utf-8").splitlines()):
            relative = Path(rel)
            if not rel.startswith(name + "/") or relative.suffix not in {".py", ".so"}:
                continue
            count = int(size)
            path = site / relative
            if ".." in relative.parts or path.resolve(strict=True) != path or not 0 < count <= 262144:
                raise ValueError(f"Unexpected path in reviewed package {name}")
            raw = bounded_read(path, count)
            block = sha256(raw)
            encoded = urlsafe_b64encode(block.digest()).decode("ascii").rstrip("=")
            if tag != "sha256=" + encoded or len(raw) != count or path in expected:
                raise ValueError(f"Installed {name} bytes differ from its reviewed RECORD")
            files[path] = block.hexdigest()
            expected.add(path)
        actual = {p for p in (site / name).rglob("*") if p.suffix in {".py", ".so", ".dylib"}
                  or (p.suffix == ".pyc" and "__pycache__" not in p.parts)}
        if not expected or actual != expected:
            raise ValueError(f"Unexpected executable inventory for {name}")
    if len(files) != 28:
        raise ValueError("Unexpected renderer package file count")
    return files


class RenderPackages:
    def __init__(self, site):
        self.site = site

    def find_spec(self, fullname, path=None, target=None):
        if path is None and fullname in PACKAGES:
            return PathFinder.find_spec(fullname, [str(self.site)])
        return None


class Links:
    @staticmethod
    def database(name):
        return f"/{name}"

    @staticmethod
    def table(name, table):
        return f"/{name}/{table}"


async def empty_slot():
    return ""


def fixed_context():
    fixtures = {"one_view": ({}, ("alpha",)), "two_views": ({}, ("alpha", "beta")),
                "mixed": ({"items": 2}, ("alpha",)), "table_only": ({"items": 2}, ())}
    databases = []
    for name, (tables, views) in fixtures.items():
        databases.append({"name": name, "color": "336699", "private": False, "tables_count": len(tables),
                          "table_rows_sum": sum(tables.values()), "show_table_row_counts": bool(tables),
                          "hidden_tables_count": 0, "hidden_table_rows_sum": 0, "views_count": len(views),
                          "tables_and_views_more": False, "tables_and_views_truncated": [
                            {"name": entry, "count": tables.get(entry), "private": False}
                            for entry in (*tables, *views)]})
    return {"databases": databases, "metadata": {}, "private": False, "homepage_actions": [],
            "top_homepage": empty_slot, "urls": Links}


async def render(data):
    from jinja2 import DictLoader, Environment

    loaded = []

    class AuditedLoader(DictLoader):
        def get_source(self, environment, template):
            loaded.append(template)
            return super().get_source(environment, template)

    loader = AuditedLoader({name: raw.decode("utf-8") for name, raw in data.items()})
    environment = Environment(loader=loader, enable_async=True, autoescape=True, cache_size=0)
    template = environment.get_template("index.html")
    context = template.new_context(fixed_context())
    parts = template.blocks["content"](context)
    if not isinstance(parts, AsyncIterator):
        raise ValueError("Expected an async Jinja content block")
    fragment = "".join([part async for part in parts])
    if loaded != list(data) or not fragment.isascii() or not 0 < len(fragment) <= HTML_LIMIT:
        raise ValueError("Unexpected stock-block closure or fragment")
    return loaded, fragment


def main(argv):
    if (len(argv) != 2 or argv[0] not in INDEX or sys.platform != "darwin" or os.uname().machine != "arm64"
            or sys.version_info[:3] != (3, 14, 9) or not sys.flags.isolated or not sys.flags.no_site
            or not sys.dont_write_bytecode or sys.flags.optimize or sys.pycache_prefix is None):
        raise ValueError("Expected the fixed isolated local renderer invocation")
    scratch = Path.cwd()
    unused_cache = scratch / "unused-pycache"
    if Path(sys.pycache_prefix) != unused_cache or unused_cache.exists():
        raise ValueError("Expected an unused private bytecode path")
    role, location = argv
    data, digests = pinned_templates(scratch / "source", role)
    site = Path(location)
    files = verified_packages(site)
    sys.meta_path.insert(0, RenderPackages(site))
    loaded, fragment = asyncio.run(render(data))
    for mod in ("jinja2", "markupsafe", "markupsafe._speedups"):
        location = sys.modules[mod].__file__
        if location is None:
            raise ValueError("Renderer module source is missing")
        source = Path(location).resolve(strict=True)
        if source not in files or sha256(bounded_read(source, 262144)).hexdigest() != files[source]:
            raise ValueError("Renderer imported unverified module bytes")
    if unused_cache.exists():
        raise ValueError("Renderer created unexpected bytecode")
    print(json.dumps({"loaded_templates": loaded, "fragment": fragment, "template_sha256": digests},
                     sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        print(f"Datasette renderer stopped: {exc}"[:900], file=sys.stderr)
        raise SystemExit(1) from None
