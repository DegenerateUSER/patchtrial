"""Offline, independent functional evidence for Datasette #1980."""
from contextlib import closing
from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sqlite3
import stat


BASELINE_COMMIT = "e4e6f9196245e03a2ba124f8ba0c6fa13f48ee2d"
OFFICIAL_FIX_COMMIT = "5c9aa3e52ae39454033d9a41bf5e244a26cced9e"
CASE_ID = "datasette-1980"
_COMPARISON_SCHEMA = "patchtrial-functional-comparison/v1"
_MAX_EVIDENCE_BYTES = 2 * 1024 * 1024
_RESPONSES = {
    "menu": ("/fixture/widgets", "menu.html", "text/html"),
    "control_menu": ("/fixture/control", "control_menu.html", "text/html"),
    "name_sort": ("/fixture/widgets.json?_shape=objects&_sort=name", "name_sort.json", "application/json"),
    "blocked_id": ("/fixture/widgets.json?_shape=objects&_sort=id", "blocked_id.json", "application/json"),
    "blocked_color": ("/fixture/widgets.json?_shape=objects&_sort=color", "blocked_color.json", "application/json"),
}


def _read_bytes(path: Path, limit: int = _MAX_EVIDENCE_BYTES) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(f"{path.name}: expected a regular evidence file")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"{path.name}: exceeds the allowed size")
    return raw


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key in evidence")
        result[key] = value
    return result


def _nonfinite(value):
    raise ValueError(f"Nonfinite JSON constant in evidence: {value}")


def _json_object(raw: bytes) -> dict:
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_nonfinite)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON evidence object")
    return value


def _invalid_sort(column: str) -> dict:
    # Pinned _sort_order raises DatasetteError; the JSON handler uses error_body.
    message = f"Cannot sort table by {column}"
    return {"status": 400, "body": {
        "ok": False, "error": message, "errors": [message], "status": 400,
    }}


def _valid_rows(rows) -> bool:
    return isinstance(rows, list) and all(
        isinstance(row, dict) and row.keys() == {"id", "name", "color"}
        and type(row["id"]) is int and isinstance(row["name"], str) and isinstance(row["color"], str)
        for row in rows
    )


def _check_fixture_schema(db: sqlite3.Connection) -> None:
    tables = {name for name, in db.execute(
        "SELECT name FROM main.sqlite_schema WHERE type='table' AND name IN ('widgets','control')"
    )}
    if tables != {"widgets", "control"}:
        raise ValueError("Expected widgets and control fixture tables")
    for pragma in ("PRAGMA main.table_info(widgets)", "PRAGMA main.table_info(control)"):
        columns = db.execute(pragma).fetchall()
        if ([(name, kind.upper(), pk) for _, name, kind, _, _, pk in columns]
                != [("id", "INTEGER", 1), ("name", "TEXT", 0), ("color", "TEXT", 0)]
                or [column[3] for column in columns[1:]] != [1, 1]):
            raise ValueError("Unexpected column schema in the fixture tables")


def expectations(database: Path, metadata: Path) -> dict:
    """Derive the checks from the frozen fixture, not from either application's output."""
    config = _json_object(_read_bytes(metadata))
    try:
        tables = config["databases"]["fixture"]["tables"]
        widgets = tables["widgets"]["sortable_columns"]
        control = tables["control"]["sortable_columns"]
    except (KeyError, TypeError) as exc:
        raise ValueError("Missing sortable_columns in fixture metadata") from exc
    if widgets != ["name"] or control != ["id", "name"]:
        raise ValueError("Unexpected sortable_columns in fixture metadata")

    uri = database.resolve(strict=True).as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        _check_fixture_schema(db)
        db.row_factory = sqlite3.Row
        rows = [dict(row) for row in db.execute("SELECT id,name,color FROM widgets ORDER BY name")]
        control_rows = [dict(row) for row in db.execute("SELECT id,name,color FROM control ORDER BY name")]
    if (not _valid_rows(rows) or not _valid_rows(control_rows) or rows != control_rows
            or len(rows) < 3 or len({row["name"] for row in rows}) != len(rows)):
        raise ValueError("Expected the same rows and at least three distinct names in both fixture tables")

    return {
        "control": {
            "control_menu": {"status": 200, "options": ["", *control]},
            "name_sort": {"status": 200, "ok": True, "rows": rows},
            "blocked_id": _invalid_sort("id"),
            "blocked_color": _invalid_sort("color"),
        },
        # The reviewed baseline puts a simple primary key first regardless of metadata.
        "baseline": {"menu_status": 200, "menu_options": ["", "id", *widgets]},
        "fixed": {"menu_status": 200, "menu_options": ["", *widgets]},
    }


class _SortMenu(HTMLParser):
    # script/style are already handled by HTMLParser. Ignore tokens inside
    # the remaining text containers even on Python versions without RCDATA.
    _TEXT = frozenset(("textarea", "title", "xmp", "iframe", "noembed", "noframes", "noscript", "plaintext"))
    _INERT = frozenset(("template", "svg", "math"))

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.options: list[str] | None = None
        self.select_open = False
        self.target_open = False
        self.text_tag: str | None = None
        self.inert_tags: list[str] = []

    def handle_starttag(self, tag, attrs):
        if self.text_tag is not None:
            return
        if tag in self._TEXT:
            self.text_tag = tag
            return
        if tag in self._INERT:
            self.inert_tags.append(tag)
        if self.inert_tags:
            return
        if tag == "select":
            if self.select_open:
                raise ValueError("Nested select in menu HTML")
            self.select_open = True
            names = [value for key, value in attrs if key == "name"]
            if "_sort" in names:
                if len(names) != 1 or self.options is not None:
                    raise ValueError("Ambiguous select named _sort")
                self.options = []
                self.target_open = True
        elif tag == "option" and self.target_open:
            values = [value for key, value in attrs if key == "value"]
            if len(values) != 1 or values[0] is None:
                raise ValueError("Each _sort option must have one explicit value")
            assert self.options is not None
            self.options.append(values[0])

    def handle_endtag(self, tag):
        if self.text_tag is not None:
            if tag == self.text_tag:
                self.text_tag = None
        elif self.inert_tags:
            if tag == self.inert_tags[-1]:
                self.inert_tags.pop()
        elif tag == "select":
            self.select_open = self.target_open = False

    def handle_startendtag(self, tag, attrs):
        if self.text_tag is None and (tag in ("select", "template") or tag in self._TEXT):
            raise ValueError(f"Unexpected self-closing {tag} in menu HTML")
        super().handle_startendtag(tag, attrs)


def _menu_options(raw: bytes) -> list[str]:
    parser = _SortMenu()
    parser.feed(raw.decode("utf-8"))
    parser.close()
    if parser.options is None or parser.target_open:
        raise ValueError("Expected one complete select named _sort")
    return parser.options


def _read_response(directory: Path, name: str, record: dict) -> tuple[int, bytes]:
    path, filename, medium = _RESPONSES[name]
    if not isinstance(record, dict) or record.get("path") != path or record.get("filename") != filename:
        raise ValueError(f"{name}: unexpected response path or filename")
    content_type = record.get("content_type")
    if not isinstance(content_type, str) or not re.fullmatch(
        re.escape(medium) + r'(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*(?:utf-8|"utf-8"))?[ \t]*',
        content_type, flags=re.IGNORECASE | re.ASCII,
    ):
        raise ValueError(f"{name}: unexpected response content type")
    status, size = record.get("status"), record.get("size")
    if type(status) is not int or not 100 <= status <= 599:
        raise ValueError(f"{name}: invalid HTTP status")
    if type(size) is not int or not 0 < size <= _MAX_EVIDENCE_BYTES:
        raise ValueError(f"{name}: invalid response size")
    raw = _read_bytes(directory / filename, size)
    if len(raw) != size or sha256(raw).hexdigest() != record.get("sha256"):
        raise ValueError(f"{name}: response size or SHA-256 mismatch")
    return status, raw


def _successful_sort(status: int, raw: bytes) -> dict:
    body = _json_object(raw)
    rows = body.get("rows")
    if body.get("ok") is not True or "error" in body or "errors" in body or not _valid_rows(rows):
        raise ValueError("name_sort: expected a successful JSON response with widget row objects")
    return {"status": status, "ok": body["ok"], "rows": rows}


def _blocked_sort(status: int, raw: bytes) -> dict:
    body = _json_object(raw)
    if (body.keys() != {"ok", "error", "errors", "status"} or body["ok"] is not False
            or type(body["status"]) is not int or body["status"] != status
            or not isinstance(body["error"], str) or not isinstance(body["errors"], list)
            or not all(isinstance(error, str) for error in body["errors"])):
        raise ValueError("Blocked sort: expected a JSON error without rows and with the captured HTTP status")
    return {"status": status, "body": body}


def _observe(directory: Path, manifest: dict) -> dict:
    responses = manifest.get("responses")
    if not isinstance(responses, dict) or responses.keys() != _RESPONSES.keys():
        raise ValueError("app.json: expected the five named responses")
    captures = {name: _read_response(directory, name, responses[name]) for name in _RESPONSES}
    menu_status, menu = captures["menu"]
    control_status, control_menu = captures["control_menu"]
    return {
        "control": {
            "control_menu": {"status": control_status, "options": _menu_options(control_menu)},
            "name_sort": _successful_sort(*captures["name_sort"]),
            "blocked_id": _blocked_sort(*captures["blocked_id"]),
            "blocked_color": _blocked_sort(*captures["blocked_color"]),
        },
        "outcome": {"menu_status": menu_status, "menu_options": _menu_options(menu)},
    }


def observe(directory: Path) -> dict:
    """Check the capture envelope and extract actual controls and target menu evidence."""
    return _observe(directory, _json_object(_read_bytes(directory / "app.json")))


def comparison(database: Path, metadata: Path, baseline_dir: Path, candidate_dir: Path) -> dict:
    """Build the packet; the caller still authenticates the captures and metadata.

    Each app.json must supply commit and seed_sha256. The baseline commit is
    pinned; reference_commit identifies the candidate, not necessarily the
    official fix. The expected seed is hashed independently from the frozen DB.
    """
    expected = expectations(database, metadata)
    seed = sha256()
    with database.open("rb") as stream:
        for chunk in iter(lambda: stream.read(64 * 1024), b""):
            seed.update(chunk)
    builds = {}
    for role, directory in (("baseline", baseline_dir), ("reference", candidate_dir)):
        manifest = _json_object(_read_bytes(directory / "app.json"))
        for field, length in (("commit", 40), ("seed_sha256", 64)):
            value = manifest.get(field)
            if not isinstance(value, str) or not re.fullmatch(rf"[0-9a-f]{{{length}}}", value):
                raise ValueError(f"{role} app.json: invalid {field}")
        builds[role] = {"commit": manifest["commit"], "seed_sha256": manifest["seed_sha256"],
                        **_observe(directory, manifest)}
    reference_commit = builds["reference"]["commit"]
    if reference_commit == BASELINE_COMMIT:
        raise ValueError("Candidate must have a commit ID distinct from the pinned baseline")

    return {
        "schema": _COMPARISON_SCHEMA,
        "case_id": CASE_ID,
        "baseline_commit": BASELINE_COMMIT,
        "reference_commit": reference_commit,
        "seed_sha256": seed.hexdigest(),
        "expectations": expected,
        "builds": builds,
    }
