"""Independent SQLite expectations and exact observations for FreshRSS #8694."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3


CASE_ID = "freshrss-8694"
BASELINE = "1a490f778fb83fe30d4731e92cf224f610fc2873"
REFERENCE = "244d9169665994fe148048e773099e241c9a5d09"
ROUTE = "/?c=javascript&a=nbUnreadsPerFeed"
STEPS = ("unread-counts", "repeat-unread-counts")
MIME = "application/json; charset=UTF-8"
MAX_BODY = 16_384
VISIBLE = ("22", "33")
IDENT = re.compile(r"[1-9][0-9]*")


def expectations(db: Path):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as seed:
        if seed.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or seed.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("FreshRSS SQLite seed failed integrity or relation checks")
        feeds = seed.execute("""
            SELECT f.id, f.priority, f.cache_nbEntries, f.cache_nbUnreads,
                COUNT(e.id), COUNT(CASE WHEN e.is_read = 0 THEN 1 END)
            FROM feed AS f LEFT JOIN entry AS e ON e.id_feed = f.id
            GROUP BY f.id ORDER BY f.id
        """).fetchall()
        tags = seed.execute("""
            SELECT t.id, COUNT(et.id_entry), COUNT(CASE WHEN e.is_read = 0 THEN 1 END)
            FROM tag AS t LEFT JOIN entrytag AS et ON et.id_tag = t.id
            LEFT JOIN entry AS e ON e.id = et.id_entry
            GROUP BY t.id ORDER BY t.id
        """).fetchall()
    if feeds != [(11, -10, 3, 3, 3, 3), (22, 10, 5, 4, 5, 4), (33, -5, 1, 0, 1, 0)]:
        raise ValueError("FreshRSS SQLite feed rows or caches differ from the reviewed fixture")
    if tags != [(44, 3, 2)]:
        raise ValueError("FreshRSS SQLite tag links differ from the reviewed fixture")
    counts = {str(row[0]): row[5] for row in feeds}
    return {"control": {"visible_feeds": {key: counts[key] for key in VISIBLE},
                        "tags": {str(row[0]): row[2] for row in tags}},
            "baseline": {"other_feeds": {"11": counts["11"]}},
            "fixed": {"other_feeds": {}}}


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate FreshRSS JSON object key")
        obj[key] = value
    return obj


def _count_maps(raw):
    try:
        result = json.loads(raw, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid FreshRSS JSON response") from exc
    if type(result) is not dict or result.keys() != {"feeds", "tags"} or any(
            type(counts) is not dict or any(type(key) is not str or IDENT.fullmatch(key) is None or
                                            type(value) is not int or value < 0 for key, value in counts.items())
            for counts in result.values()):
        raise ValueError("Unexpected FreshRSS count maps")
    return result


def observation(calls):
    if type(calls) is not list or len(calls) != len(STEPS):
        raise ValueError("Incomplete FreshRSS capture sequence")
    first = None
    for item, step in zip(calls, STEPS, strict=True):
        if type(item) is not dict or (item.get("step"), item.get("tool")) != (step, "run_benchmark_step"):
            raise ValueError("Unexpected FreshRSS captured operation")
        app = item.get("app")
        if type(app) is not dict or (app.get("method"), app.get("path")) != ("GET", ROUTE):
            raise ValueError("Unexpected FreshRSS application operation")
        body = app.get("body")
        if (type(item.get("bridge_http")) is not int or item["bridge_http"] != 200 or
                type(app.get("status")) is not int or app["status"] != 200 or type(body) is not dict or
                body.keys() != {"content_type", "redirect", "raw", "sha256"} or
                body["content_type"] != MIME or body["redirect"] is not False):
            raise ValueError("Unexpected FreshRSS HTTP response")
        if type(body["raw"]) is not str or len(body["raw"]) > MAX_BODY:
            raise ValueError("Invalid FreshRSS captured body size or type")
        raw = body["raw"].encode("utf-8")
        if not 0 < len(raw) <= MAX_BODY or sha256(raw).hexdigest() != body["sha256"]:
            raise ValueError("FreshRSS raw response digest or length mismatch")
        if first is None:
            first = raw
        elif first != raw:
            raise ValueError("FreshRSS raw response changed on repeat")
    if first is None:
        raise ValueError("Incomplete FreshRSS capture sequence")
    outcome = _count_maps(first)
    # Do not drop an unexpected feed: all non-control IDs belong to the outcome.
    return {"visible_feeds": {key: value for key, value in outcome["feeds"].items() if key in VISIBLE},
            "tags": outcome["tags"]}, {
                "other_feeds": {key: value for key, value in outcome["feeds"].items() if key not in VISIBLE}}
