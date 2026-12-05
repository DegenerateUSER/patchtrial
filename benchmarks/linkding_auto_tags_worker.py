"""Exercise the pinned Linkding bookmark check using existing synthetic bookmarks."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import sys
from urllib.parse import urlencode


def prevent_network(event, _):
    if event in {"socket.connect", "socket.sendto", "socket.getaddrinfo", "socket.gethostbyname"}:
        raise RuntimeError("Network is disabled for the fixture")


def main():
    action, = sys.argv[1:]
    root = Path.cwd().resolve()
    sys.path.insert(0, str(root))
    sys.addaudithook(prevent_network)
    os.environ.update(DJANGO_SETTINGS_MODULE="siteroot.settings.prod", LD_DB_ENGINE="sqlite",
                      LD_DISABLE_BACKGROUND_TASKS="1", LD_DISABLE_URL_VALIDATION="1")
    import django

    django.setup()
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from django.db import connections
    from django.test import Client, override_settings
    from bookmarks.models import Bookmark
    from siteroot.settings import base as app_settings

    db = root / "data/db.sqlite3"
    config = connections["default"].settings_dict
    if (Path(app_settings.__file__).resolve() != root / "siteroot/settings/base.py"
            or config["ENGINE"] != "django.db.backends.sqlite3"
            or Path(config["NAME"]).resolve() != db):
        raise ValueError("Linkding did not select this disposable profile")
    fixtures = json.loads((root / "input.json").read_bytes())
    user_model = get_user_model()
    try:
        if action == "seed":
            call_command("migrate", interactive=False, verbosity=0)
            user = user_model.objects.create_user("fixture")
            user.profile.auto_tagging_rules = fixtures["rule"]
            user.profile.save(update_fields=["auto_tagging_rules"])
            stamp = datetime(2025, 1, 1, tzinfo=timezone.utc)
            for url in fixtures["urls"]:
                Bookmark.objects.create(owner=user, url=url, website_title="Saved fixture",
                                        date_added=stamp, date_modified=stamp)
            return {"owner_id": user.pk}
        choices = ("with-port", "without-port", "other-host")
        if action not in choices:
            raise ValueError("Unknown bookmark check")
        url = fixtures["urls"][choices.index(action)]
        user = user_model.objects.get(username="fixture")
        if not Bookmark.objects.filter(owner=user, url=url).exists():
            raise ValueError("Bookmark must already be saved in the fixture")
        path = "/api/bookmarks/check/?" + urlencode({"url": url})
        logging.getLogger("django.request").disabled = True
        with override_settings(ALLOWED_HOSTS=["testserver"], SECRET_KEY="local-linkding-fixture-key"):
            client = Client(raise_request_exception=False)
            client.force_login(user)
            response = client.get(path, HTTP_ACCEPT="application/json", follow=False)
        if response.exc_info:
            body = {"error_type": response.exc_info[0].__name__}
        else:
            body = response.json()
        return {"method": "GET", "path": path, "status": response.status_code, "body": body}
    finally:
        connections.close_all()


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = main()
    print(json.dumps(result, sort_keys=True))
