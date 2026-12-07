"""Held-out FreshRSS #8982: signed refresh intervals in an offline OPML import."""
from hashlib import sha256
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from freshrss_case import DB, SEED, _php, _read_file, _readback, _require_namespace, _source_tree

CASE = "freshrss-8982"
BASE = "988c678634ee5125ea71be43c05983389d8c2759"
FIX = "cf2ceafca167db2103691664ef14c58abffb3823"
URL = "https://github.com/FreshRSS/FreshRSS.git"
TREES = {"0ff774bdd9d0a33baa8f83555e65f0e4814fd559", "75afbc16c872fd424cbe5a989bbea7dedc0269cf"}
GROUP = "Subscriptions"
URLS = tuple(f"https://example.test/ttl-{index}.xml" for index in (1, 2, 3))
OPML = f'''<?xml version="1.0" encoding="UTF-8"?>
<opml version="2.0" xmlns:frss="https://freshrss.org/opml">
  <head><title>PatchTrial synthetic refresh intervals</title></head>
  <body><outline text="{GROUP}" title="{GROUP}">
    <outline type="rss" text="Active" xmlUrl="{URLS[0]}" frss:ttl="1800"/>
    <outline type="rss" text="Muted" xmlUrl="{URLS[1]}" frss:ttl="-2400"/>
    <outline type="rss" text="Default" xmlUrl="{URLS[2]}"/>
  </outline></body>
</opml>
'''.encode("utf-8")
CONTROL = {"integrity": "ok", "entries": 0, "categories": [GROUP, "Uncategorized"],
           "subscriptions": [[GROUP, url] for url in URLS]}
EXPECTED_BASE = {"control": CONTROL, "outcome": {"ttl": [0, 0, 0]}}
EXPECTED_FIX = {"control": CONTROL, "outcome": {"ttl": [1800, -2400, 0]}}
# Reuse the independent read-only helper's observation shape. The feed row's
# first element is the URL and its second is the signed database integer here.
TTL_SQL = b"""SELECT json_object(
    'integrity', (SELECT quick_check FROM pragma_quick_check),
    'categories', json((SELECT json_group_array(name) FROM (
        SELECT name FROM category ORDER BY name COLLATE BINARY
    ))),
    'feeds', json((SELECT json_group_array(json(row)) FROM (
        SELECT json_array(url, ttl) AS row FROM feed ORDER BY url COLLATE BINARY, id
    ))),
    'entries', (SELECT count(*) FROM entry)
);"""
CONTROL_SQL = Path(__file__).resolve().parents[2] / "benchmarks/fixtures/freshrss-9551.sql"
CONTROL_SQL_SHA = "cb4e1be7dba221c6d875fbb3d52216c58b970582b22edb64ef0da0e54970377d"


def _control_sql():
    sql = _read_file(CONTROL_SQL, 8192)
    if sha256(sql).hexdigest() != CONTROL_SQL_SHA:
        raise ValueError("FreshRSS SQLite observer differs from the frozen corpus")
    return sql


def _observe(db):
    state, intervals = _readback(db, _control_sql()), _readback(db, TTL_SQL)
    if [row[1] for row in state["feeds"]] != [row[0] for row in intervals["feeds"]]:
        raise ValueError("FreshRSS subscription and TTL readbacks disagree")
    ttl = [row[1] for row in intervals["feeds"]]
    if any(type(value) is not int for value in ttl):
        raise ValueError("Expected signed integer TTL values in SQLite")
    return {"control": {"integrity": state["integrity"], "entries": state["entries"],
                        "categories": state["categories"], "subscriptions": state["feeds"]},
            "outcome": {"ttl": ttl}}


def run(source: Path, scratch: Path, tool: Path) -> dict:
    """Run the pinned stock importer and observe signed TTLs outside its PHP models."""
    _require_namespace()
    source, scratch, tool = source.resolve(strict=True), scratch.resolve(), tool.resolve(strict=True)
    if not source.is_dir() or not tool.is_file() or not os.access(tool, os.X_OK):
        raise ValueError("Expected a FreshRSS tree and staged PHP executable")
    if scratch.is_relative_to(source):
        raise ValueError("FreshRSS scratch must be separate from the source tree")
    tree = _source_tree(source)
    if tree is None or tree.hex() not in TREES:
        raise ValueError("FreshRSS source differs from the pinned #8982 trees")
    sql = _control_sql()
    scratch.mkdir(mode=0o700, exist_ok=True)
    with TemporaryDirectory(prefix="freshrss-8982-", dir=scratch) as directory:
        work = Path(directory)
        for name in ("home", "sessions"):
            (work / name).mkdir(mode=0o700)
        data = work / "data"
        shutil.copytree(source / "data", data)
        opml = work / "subscriptions.opml"
        opml.write_bytes(OPML)
        _php(tool, source, work, "do-install.php", "--default-user=fixture", "--db-type=sqlite",
             "--auth-type=form", "--allow-anonymous=false", "--allow-anonymous-refresh=false",
             "--disable-update=true", "--api-enabled=false", expected_stderr="FreshRSS install…\n".encode())
        _php(tool, source, work, "create-user.php", "--user=fixture", "--no-default-feeds")
        if _readback(data / DB, sql) != SEED:
            raise ValueError("Unexpected FreshRSS seed; not a TTL verdict")
        _php(tool, source, work, "import-for-user.php", "--user=fixture", f"--filename={opml}")
        observed = _observe(data / DB)
        if _read_file(opml, 8192) != OPML or _source_tree(source) != tree:
            raise ValueError("FreshRSS source or OPML changed during replay")
        return observed
