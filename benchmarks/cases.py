"""Application-specific expectations for the curated functional cases."""
from collections import Counter
from dataclasses import dataclass

from .app_worker import MAX_PAGES, PAGINATION_SORTS, pagination_next, pagination_start


BOOKMARK_URL = "https://patchtrial.invalid"
KEEP_URL = BOOKMARK_URL + "/keep"


@dataclass(frozen=True)
class Case:
    app: str
    baseline: str
    reference: str
    fixture: str
    fixture_sha256: str
    extract: tuple[str, ...]
    steps: tuple[str, ...]


CASES = {
    "linkding-1372": Case("linkding", "6985d56e2622db32fc15eeb4f73c75e4c94fc23e",
        "30510d3463237f0653ea8c1cdbd889c070062566", "linkding-1372.html",
        "0f3e325b46bbf99a46a063ed677196e5ec1c57dc6f6a469c75e164dd8ef59730", ("bookmarks", "version.txt"),
        ("list-before", "import-bookmarks", "list-after")),
    "datasette-1681": Case("datasette", "f40d838429f0c3ef963bb1561024b630f5f24804",
        "82ed8d47f9c45c3ca3a28f58c66efdcf0e3640fd", "datasette-1681.sql",
        "95384de81c7ddb1192129036cb0aa0d80a15ebc7e8726c792187ef2a926e6d6d", ("datasette",),
        ("control", "above-decimal", "above-negative")),
    "datasette-3003": Case("datasette", "2c5eb8e1cb6804b34122111306f4fd84b15c51ef",
        "030d4821f3da5a9a6a236ec27f9e527b1ad1fb93", "datasette-3003.sql",
        "9382759c063aeef6d8b7bcf638383886d90933c10e6ef3843d2df9ce1e29c795", ("datasette", "LICENSE", "pyproject.toml"),
        ("json-raw", "json-decoded")),
    "datasette-3054": Case("datasette", "1a8cdb8f7194fa669cfaa14ec1cfac3b4e20d564",
        "fc67ea939ce50d507d6f39bf54e4827ff6f9b7f3", "datasette-3054.sql",
        "9d33288cce4ca18617a2e68c283573ec208cc4f762cfed81b3774aa4b14caf25", ("datasette", "LICENSE", "pyproject.toml"),
        ("page-by-id", "page-by-status")),
}


def _app(step, label, method, path):
    app = step["app"]
    if (step["step"], app["method"], app["path"]) != (label, method, path):
        raise ValueError("Unexpected application operation in replay evidence")
    return app


def _bookmark_pairs(rows):
    return Counter((row["id"], row["url"]) for row in rows)


def _listing_pairs(app):
    body = app["body"]
    rows = body.get("rows")
    if (app["status"] != 200 or any(key not in body or body[key] is not None for key in ("next", "previous")) or
            type(rows) is not list or type(body.get("count")) is not int or body["count"] != len(rows) or
            any(type(row) is not dict or row.keys() != {"id", "url"} or type(row["id"]) is not int or
                row["id"] < 1 or type(row["url"]) is not str for row in rows)):
        raise ValueError("Unexpected or incomplete bookmark listing")
    return _bookmark_pairs(rows)


def linkding_expectations():
    return {"control": {"initial_empty": True, "import_http": 302, "listing_http": 200, "unique_count": 1},
            "baseline": {"equivalent_url_count": 2, "equivalent_urls": [BOOKMARK_URL, BOOKMARK_URL + "/"]},
            "fixed": {"equivalent_url_count": 1, "equivalent_urls": [BOOKMARK_URL]}}


def linkding_observation(steps, initial, durable):
    if len(steps) != 3:
        raise ValueError("Incomplete Linkding operation sequence")
    before = _app(steps[0], "list-before", "GET", "/api/bookmarks/")
    imported = _app(steps[1], "import-bookmarks", "POST", "/settings/import")
    after = _app(steps[2], "list-after", "GET", "/api/bookmarks/")
    if _listing_pairs(before) != _bookmark_pairs(initial) or _listing_pairs(after) != _bookmark_pairs(durable):
        raise ValueError("Bookmark API and independent SQLite rows disagree")
    if imported["status"] != 302 or imported["body"].get("location") != "/settings/general":
        raise ValueError("Unexpected bookmark import redirect")
    if imported["body"].get("import_file_sha256") != CASES["linkding-1372"].fixture_sha256:
        raise ValueError("Unexpected uploaded fixture digest")
    # Do not normalize unrelated bookmarks or silently drop extra rows.
    urls = [row["url"] for row in durable]
    if set(urls) - {BOOKMARK_URL, BOOKMARK_URL + "/", KEEP_URL}:
        raise ValueError("Unexpected unrelated bookmark in fixture replay")
    control = {"initial_empty": not initial, "import_http": imported["status"], "listing_http": after["status"],
               "unique_count": urls.count(KEEP_URL)}
    equivalents = sorted(url for url in urls if url != KEEP_URL)
    outcome = {"equivalent_url_count": len(equivalents), "equivalent_urls": equivalents}
    return control, outcome


def _datasette_rows(body):
    rows = body.get("rows")
    if (body.get("ok") is not True or body.get("truncated") is not False or
            any(key not in body or body[key] is not None for key in ("next", "next_url")) or
            type(rows) is not list or any(type(row) is not dict or type(row.get("id")) is not int for row in rows)):
        raise ValueError("Unexpected or incomplete Datasette filter result")
    return rows


def datasette_ids(body):
    return [row["id"] for row in _datasette_rows(body)]


def datasette_observation(steps):
    if len(steps) != 3:
        raise ValueError("Incomplete Datasette operation sequence")
    ids = []
    for captured, label, threshold in zip(steps, CASES["datasette-1681"].steps, ("2", "3.5", "-2")):
        app = _app(captured, label, "GET", f"/readings/adjusted.json?value__gt={threshold}&_sort=id")
        if app["status"] != 200:
            raise ValueError("Unexpected Datasette application status")
        ids.append(datasette_ids(app["body"]))
    return {"above_two": ids[0]}, {"above_three_point_five": ids[1], "above_negative_two": ids[2]}


def datasette_json_observation(steps):
    if len(steps) != 2:
        raise ValueError("Incomplete Datasette JSON operation sequence")
    observations = []
    base_path = "/bench/t.json?_shape=objects"
    for step, label, path in zip(steps, CASES["datasette-3003"].steps, (base_path, base_path + "&_json=value")):
        app = _app(step, label, "GET", path)
        if app["status"] != 200:
            raise ValueError("Unexpected Datasette application status")
        rows = _datasette_rows(app["body"])
        if any(row.keys() != {"id", "value"} for row in rows):
            raise ValueError("Unexpected columns in Datasette JSON rows")
        observations.append({"rows": rows})
    return observations[0], observations[1]


def datasette_pagination_observation(steps):
    labels = CASES["datasette-3054"].steps
    if len(steps) != len(labels):
        raise ValueError("Incomplete Datasette pagination operations")
    observations = []
    for step, label in zip(steps, labels, strict=True):
        sort = PAGINATION_SORTS[label]
        expected_path = pagination_start(sort)
        app = _app(step, label, "GET", expected_path)
        pages = app["body"].get("pages")
        if app["status"] != 200 or type(pages) is not list or not 1 <= len(pages) <= MAX_PAGES:
            raise ValueError("Invalid Datasette page sequence")
        rows = []
        for page in pages:
            if expected_path is None or page["path"] != expected_path or page["http_status"] != 200:
                raise ValueError("Invalid Datasette page or continuation")
            body = page["body"]
            page_rows = body.get("rows")
            if (body.get("ok") is not True or body.get("truncated") is not False or type(page_rows) is not list
                    or not 1 <= len(page_rows) <= 2
                    or any(type(row) is not dict or row.keys() != {"id", "status"} or
                           any(type(value) is not str for value in row.values()) for row in page_rows)):
                raise ValueError("Unexpected or incomplete Datasette page")
            rows.extend(page_rows)
            expected_path = pagination_next(body["next_url"], body["next"], sort)
        if expected_path is not None:
            raise ValueError("Missing Datasette continuation page")
        observations.append({"rows": rows})
    return observations[0], observations[1]
