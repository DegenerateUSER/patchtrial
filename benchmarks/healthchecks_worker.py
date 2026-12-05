"""Run Healthchecks' monthly report against one isolated synthetic profile."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import StringIO
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch


REPORT_TIME = datetime(2025, 12, 1, 2, tzinfo=timezone.utc)
RECIPIENT = "fixture@example.test"


def prevent_network(event, args):
    if event in {"socket.connect", "socket.sendto", "socket.getaddrinfo", "socket.gethostbyname"}:
        raise RuntimeError("Network is disabled for this report fixture")


def date(month, day):
    return datetime(2025, month, day, tzinfo=timezone.utc)


def main():
    action, = sys.argv[1:]
    root = Path.cwd().resolve()
    sys.path.insert(0, str(root))
    sys.addaudithook(prevent_network)
    database = root / "fixture.sqlite3"
    if action not in {"seed", "report"} or database.is_file() != (action == "report"):
        raise ValueError("Expected an empty seed directory or a copied SQLite fixture")
    os.environ.update(DJANGO_SETTINGS_MODULE="hc.settings", DB_NAME=str(database), SITE_NAME="PatchTrial Fixture")

    import django

    django.setup()
    from django.conf import settings
    from django.contrib.auth.models import User
    from django.core import mail
    from django.core.management import call_command
    from django.db import connections
    from django.test.utils import override_settings
    from hc import settings as app_settings
    from hc.accounts.models import Profile, Project
    from hc.api.management.commands.sendreports import Command
    from hc.api.models import Check

    if Path(app_settings.__file__).resolve() != root / "hc/settings.py":
        raise ValueError("Unexpected Healthchecks import")
    config = settings.DATABASES["default"]
    if config["ENGINE"] != "django.db.backends.sqlite3" or Path(config["NAME"]) != database:
        raise ValueError("Healthchecks did not select its disposable database")

    try:
        if action == "seed":
            call_command("migrate", interactive=False, verbosity=0)
            user = User.objects.create(username="fixture", email=RECIPIENT)
            project = Project.objects.create(owner=user, name="Synthetic reports")
            Profile.objects.create(user=user, reports="monthly", next_report_date=date(12, 1), tz="UTC")
            for name, created in (("New check", date(11, 10)), ("Older control", date(9, 15))):
                Check.objects.create(project=project, name=name, created=created,
                                     last_ping=date(11, 30).replace(hour=23), status="up")
            return {"seeded": True}
        stdout = StringIO()
        with (override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                                EMAIL_HOST="fixture.invalid", DEFAULT_FROM_EMAIL="report@example.test"),
              patch("hc.lib.date.now", return_value=REPORT_TIME),
              patch("hc.accounts.models.now", return_value=REPORT_TIME),
              patch("hc.api.models.now", return_value=REPORT_TIME),
              patch("hc.api.management.commands.sendreports.now", return_value=REPORT_TIME),
              patch.object(Command, "pause")):
            with mail.get_connection() as backend:
                if backend.__class__.__module__ != "django.core.mail.backends.locmem":
                    raise ValueError("Expected the local in-memory mail backend")
                mail.outbox.clear()
                handled = Command(stdout=stdout).handle_one_report()
                if len(mail.outbox) != 1 or mail.outbox[0].to != [RECIPIENT]:
                    raise ValueError("Expected exactly one report to the fixture recipient")
                email = mail.outbox[0]
                return {"handled": handled, "subject": email.subject, "text": email.body,
                        "command_stdout": stdout.getvalue()}
    finally:
        connections.close_all()


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = main()
    print(json.dumps(result, sort_keys=True))
