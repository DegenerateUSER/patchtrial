"""Private subprocess entry for the reviewed application adapters."""
from contextlib import redirect_stdout
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit


USER = "patchtrial-bookmark-fixture"
THRESHOLDS = {"control": "2", "above-decimal": "3.5", "above-negative": "-2"}
DATASETTE_ROUTES = {
    **{step: ("readings.db", f"/readings/adjusted.json?value__gt={threshold}&_sort=id")
       for step, threshold in THRESHOLDS.items()},
    "json-raw": ("bench.db", "/bench/t.json?_shape=objects"),
    "json-decoded": ("bench.db", "/bench/t.json?_shape=objects&_json=value"),
}
PAGINATION_SORTS = {"page-by-id": "id", "page-by-status": "status"}
PAGINATION_ROUTE = "/bench/items.json"
MAX_PAGES = 5


def pagination_start(sort):
    return f"{PAGINATION_ROUTE}?_shape=objects&_sort={sort}"


def pagination_next(url, cursor, sort):
    if url is None and cursor is None:
        return None
    if type(url) is not str or type(cursor) is not str or not cursor:
        raise ValueError("Incomplete Datasette continuation")
    parsed = urlsplit(url)
    params = parse_qs(parsed.query, strict_parsing=True)
    if ((parsed.scheme, parsed.netloc, parsed.path, parsed.fragment) != ("http", "localhost", PAGINATION_ROUTE, "")
            or params != {"_shape": ["objects"], "_sort": [sort], "_next": [cursor]}):
        raise ValueError("Unexpected Datasette continuation")
    return f"{parsed.path}?{parsed.query}"


def datasette_pages(client, sort):
    first = pagination_start(sort)
    path = first
    results = []
    seen = set()
    for _ in range(MAX_PAGES):
        if path in seen:
            raise ValueError("Datasette repeated a page URL")
        seen.add(path)
        response = client.get(path, follow_redirects=False)
        body = response.json
        results.append({"path": path, "http_status": response.status, "body": body})
        if response.status != 200:
            break
        path = pagination_next(body["next_url"], body["next"], sort)
        if path is None:
            break
    else:
        raise ValueError("Datasette did not terminate within the fixture page limit")
    return {"method": "GET", "path": first, "status": results[0]["http_status"], "body": {"pages": results}}


def prevent_network(event, args):
    if event in {"socket.connect", "socket.sendto", "socket.getaddrinfo", "socket.gethostbyname"}:
        raise RuntimeError("Network is disabled for the trusted historical fixture")


def _linkding_listing_body(body):
    if not isinstance(body, dict):
        raise ValueError("Linkding bookmark listing body must be a JSON object")
    for field in ("count", "next", "previous", "results"):
        if field not in body:
            raise ValueError(f"Linkding bookmark listing is missing required field {field!r}")
    results = body["results"]
    if not isinstance(results, list):
        raise ValueError("Linkding bookmark listing 'results' must be a JSON array")
    rows = []
    for index, item in enumerate(results):
        if not isinstance(item, dict):
            raise ValueError(f"Linkding bookmark listing 'results' item {index} must be a JSON object")
        for field in ("id", "url"):
            if field not in item:
                raise ValueError(
                    f"Linkding bookmark listing 'results' item {index} is missing required field {field!r}"
                )
        rows.append({"id": item["id"], "url": item["url"]})
    return {
        "count": body["count"], "next": body["next"], "previous": body["previous"],
        "rows": rows,
    }


def linkding(action, root):
    os.environ.update(DJANGO_SETTINGS_MODULE="bookmarks.settings.base", LD_DB_ENGINE="sqlite",
                      LD_DISABLE_BACKGROUND_TASKS="1", LD_DISABLE_URL_VALIDATION="1")
    import django
    django.setup()
    import bookmarks.settings.base as app_settings
    from django.contrib.auth import get_user_model
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.core.management import call_command
    from django.core.management.utils import get_random_secret_key
    from django.db import connections
    from django.test import Client, override_settings
    from django.urls import reverse

    db = root / "data" / "db.sqlite3"
    if not app_settings.__file__ or Path(app_settings.__file__).resolve() != root / "bookmarks/settings/base.py":
        raise ValueError("Unexpected Linkding import")
    config = connections["default"].settings_dict
    if config["ENGINE"] != "django.db.backends.sqlite3" or Path(config["NAME"]).resolve() != db:
        raise ValueError("Linkding did not select its disposable SQLite copy")
    if db.is_file() != (action != "seed"):
        raise ValueError("Expected a new seed directory or a fresh copy of the seed")
    users = get_user_model()
    try:
        if action == "seed":
            call_command("migrate", interactive=False, verbosity=0)
            user = users.objects.create_user(USER)
            return {"owner_id": user.pk}
        user = users.objects.get(username=USER)
        with override_settings(ALLOWED_HOSTS=["testserver"], SECRET_KEY=get_random_secret_key()):
            client = Client()
            client.force_login(user)
            if action == "import-bookmarks":
                path = reverse("linkding:settings.import")
                payload = (root / "input.html").read_bytes()
                response = client.post(path, {"import_file": SimpleUploadedFile(
                    "fixture.html", payload, content_type="text/html")}, follow=False)
                return {"method": "POST", "path": path, "status": response.status_code,
                        "body": {"location": response.headers.get("Location"),
                                 "import_file_sha256": sha256(payload).hexdigest()}}
            path = "/api/bookmarks/"
            response = client.get(path, HTTP_ACCEPT="application/json")
            return {"method": "GET", "path": path, "status": response.status_code,
                    "body": _linkding_listing_body(response.json())}
    finally:
        connections.close_all()


def datasette(action, root):
    os.environ["DATASETTE_LOAD_PLUGINS"] = ""
    from datasette import app
    from datasette.cli import check_databases
    from datasette.plugins import pm
    from datasette.utils.testing import TestClient
    from asgiref.sync import async_to_sync

    if not app.__file__ or Path(app.__file__).resolve() != root / "datasette/app.py" or pm.list_plugin_distinfo():
        raise ValueError("Unexpected Datasette import or third-party plugins")
    sort = PAGINATION_SORTS.get(action)
    if sort is not None:
        ds = app.Datasette(immutables=[str(root / "bench.db")], settings={"default_page_size": 2})
    else:
        database, path = DATASETTE_ROUTES[action]
        ds = app.Datasette(immutables=[str(root / database)])
    async_to_sync(check_databases)(ds)
    async_to_sync(ds.invoke_startup)()
    ds._suppress_background_tasks = True
    client = TestClient(ds)
    if sort is not None:
        return datasette_pages(client, sort)
    response = client.get(path, follow_redirects=False)
    return {"method": "GET", "path": path, "status": response.status, "body": response.json}


def main():
    app, action = sys.argv[1:]
    if not ((app == "linkding" and action in ("seed", "list-before", "import-bookmarks", "list-after")) or
            (app == "datasette" and (action in DATASETTE_ROUTES or action in PAGINATION_SORTS))):
        raise ValueError("Unknown built-in app operation")
    root = Path.cwd().resolve()
    sys.path.insert(0, str(root))
    sys.addaudithook(prevent_network)
    with redirect_stdout(sys.stderr):
        result = (linkding if app == "linkding" else datasette)(action, root)
    print(json.dumps(result, allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
