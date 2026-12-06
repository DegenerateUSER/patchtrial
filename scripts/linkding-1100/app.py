"""Migrate and serve one pinned Linkding tree for a synthetic local GET only."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sys
from wsgiref.simple_server import WSGIRequestHandler, make_server

OWNER = "patchtrial-linkding-1100"
BUNDLES = "/api/bundles/"
CONTROL = "/api/user/profile/"
STAMP = datetime(2020, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def serve(source: Path, fixture: Path, runtime: Path):
    # Use unmodified upstream Django settings and route table, with app state in
    # the disposable run directory rather than in either source checkout.
    os.chdir(runtime)
    (runtime / "data").mkdir()
    sys.path.insert(0, str(source))
    os.environ.update(TZ="UTC", LD_DISABLE_BACKGROUND_TASKS="true", LD_ENABLE_REFRESH_FAVICONS="false")
    from bookmarks.settings import base
    base.BASE_DIR = str(runtime)
    base.DEBUG = False
    base.ALLOWED_HOSTS = ["127.0.0.1"]
    base.SECRET_KEY = secrets.token_hex(32)
    base.DATABASES["default"]["NAME"] = runtime / "data" / "db.sqlite3"
    base.HUEY["filename"] = str(runtime / "data" / "tasks.sqlite3")
    base.LD_ASSET_FOLDER = str(runtime / "data" / "assets")
    base.LD_PREVIEW_FOLDER = str(runtime / "data" / "previews")
    base.LD_FAVICON_FOLDER = str(runtime / "data" / "favicons")
    os.environ["DJANGO_SETTINGS_MODULE"] = "bookmarks.settings.base"
    import django
    import rest_framework
    from django.core.management import call_command
    from django.core.wsgi import get_wsgi_application
    from django.db import connections
    from django.urls import Resolver404, resolve

    django.setup()
    call_command("check", verbosity=0)
    call_command("migrate", interactive=False, verbosity=0)
    from django.contrib.auth import get_user_model
    from rest_framework.authtoken.models import Token
    from bookmarks.models import BookmarkBundle, GlobalSettings, UserProfile

    user = get_user_model().objects.create_user(username=OWNER)
    UserProfile.objects.get_or_create(user=user)
    GlobalSettings.get()
    token, _ = Token.objects.get_or_create(user=user)
    for record in json.loads(fixture.read_text()):
        row = BookmarkBundle.objects.create(owner=user, **record)
        BookmarkBundle.objects.filter(pk=row.pk).update(date_created=STAMP, date_modified=STAMP)
    # The real app DB is now read-only, in addition to the GET-only front gate.
    connections.close_all()
    connections["default"].settings_dict["NAME"] = (runtime / "data" / "db.sqlite3").as_uri() + "?mode=ro"
    wsgi = get_wsgi_application()
    routes = {}
    for path in (CONTROL, BUNDLES):
        try:
            match = resolve(path)
        except Resolver404:
            routes[path] = None
        else:
            routes[path] = getattr(match.func, "actions", {})

    class QuietHandler(WSGIRequestHandler):
        def log_message(self, format, *args):
            pass

    def read_only(environ, start_response):
        path = environ.get("PATH_INFO")
        if (environ.get("REQUEST_METHOD") != "GET" or path not in (BUNDLES, CONTROL)
            or environ.get("QUERY_STRING") or environ.get("HTTP_AUTHORIZATION") != f"Token {token.key}"):
            start_response("403 Forbidden", [("Content-Type", "text/plain")])
            return [b"Only fixed synthetic authenticated GETs are enabled"]

        def observe(status, headers, exc_info=None):
            with (runtime / "upstream-dispatch.jsonl").open("a", encoding="utf-8") as out:
                print(json.dumps({"method": "GET", "path": path, "status": int(status.split()[0])}), file=out)
            return start_response(status, headers, exc_info)

        return wsgi(environ, observe)

    with make_server("127.0.0.1", 0, read_only, handler_class=QuietHandler) as server:
        state = runtime / ".ready.tmp"
        state.write_text(json.dumps({"port": server.server_port, "token": token.key, "routes": routes,
            "versions": {"django": django.get_version(), "drf": rest_framework.VERSION,
                         "python": sys.version.split()[0]}}))
        state.replace(runtime / "ready.json")
        server.serve_forever()


if __name__ == "__main__":
    os.umask(0o077)
    serve(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
