"""Held-out Linkding #1080, checked with an authenticated local API request."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys


CASE = 'linkding-1080'
BASE = '578680c3c174c8f8d9b70356628f6707d7eafc4b'
FIX = 'bb796c9bdb9c31f26302cb575c8703d6b3bd8286'
URL = 'https://github.com/sissbruecker/linkding/pull/1080'
CUTOFF = '2025-03-01T00:00:00Z'
ALL = ['At cutoff', 'Before cutoff', 'Later']
EXPECTED_BASE = {'http_status': [200, 200], 'unfiltered': ALL, 'filtered': ALL,
                 'sqlite_after_cutoff': ['Later'], 'sqlite_unchanged': True}
EXPECTED_FIX = EXPECTED_BASE | {'filtered': ['Later']}


def run(source, scratch, tool):
    scratch.mkdir()
    # Linkding reads its release version relative to the working directory.
    (scratch / "version.txt").write_bytes((source / "version.txt").read_bytes())
    env = {'HOME': str(scratch), 'TMPDIR': str(scratch), 'PATH': os.defpath, 'TZ': 'UTC', 'LC_ALL': 'C',
           'LD_DISABLE_BACKGROUND_TASKS': 'true', 'LD_ENABLE_REFRESH_FAVICONS': 'false'}
    proc = subprocess.run([tool, '-I', '-B', __file__, source, scratch], cwd=scratch, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=40)
    if proc.returncode or proc.stderr or len(proc.stdout) > 8192:
        raise ValueError(f'Linkding fixture failed ({proc.returncode}): {proc.stderr.decode(errors="replace")[-1500:]}')
    return json.loads(proc.stdout)


def observe(source, scratch):
    sys.path.insert(0, str(source))
    database = scratch / 'db.sqlite3'
    from bookmarks.settings import base
    base.DEBUG = False
    base.SECRET_KEY = 'local-synthetic-fixture-only'
    base.ALLOWED_HOSTS = ['testserver']
    base.DATABASES['default']['NAME'] = database
    base.HUEY['filename'] = str(scratch / 'tasks.sqlite3')
    base.LD_ASSET_FOLDER = str(scratch / 'assets')
    base.LD_PREVIEW_FOLDER = str(scratch / 'previews')
    base.LD_FAVICON_FOLDER = str(scratch / 'favicons')
    os.environ['DJANGO_SETTINGS_MODULE'] = 'bookmarks.settings.base'

    import django
    django.setup()
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from django.db import connections
    from django.test import Client
    from rest_framework.authtoken.models import Token
    from bookmarks.models import Bookmark, GlobalSettings, UserProfile

    call_command('migrate', interactive=False, verbosity=0)
    # Initialize the settings row that middleware would create on its first request.
    GlobalSettings.get()
    owner = get_user_model().objects.create_user(username='fixture')
    UserProfile.objects.get_or_create(user=owner)
    token, _ = Token.objects.get_or_create(user=owner)
    cases = (('before', 'Before cutoff', (2025, 1, 1)), ('boundary', 'At cutoff', (2025, 3, 1)),
             ('later', 'Later', (2025, 5, 15)))
    for slug, title, stamp in cases:
        at = datetime(*stamp, tzinfo=timezone.utc)
        bookmark = Bookmark.objects.create(owner=owner, url=f'https://example.test/{slug}', title=title,
                                           date_added=at, date_modified=at)
        Bookmark.objects.filter(pk=bookmark.pk).update(date_added=at, date_modified=at)
    connections.close_all()
    with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as sql:
        eligible = [title for (title,) in sql.execute(
            'SELECT title FROM bookmarks_bookmark WHERE owner_id=? AND date_modified > ? ORDER BY title',
            (owner.pk, '2025-03-01 00:00:00'))]
        healthy, = sql.execute('PRAGMA quick_check').fetchone()
    if healthy != 'ok' or eligible != ['Later']:
        raise ValueError('Independent SQLite seed does not distinguish the cutoff boundary')
    before = sha256(database.read_bytes()).hexdigest()
    client = Client(HTTP_AUTHORIZATION=f'Token {token.key}', HTTP_ACCEPT='application/json')
    unfiltered = client.get('/api/bookmarks/')
    filtered = client.get('/api/bookmarks/', {'modified_since': CUTOFF})
    connections.close_all()

    def titles(response):
        if response.status_code != 200:
            raise ValueError(f'Unexpected bookmark response HTTP {response.status_code}')
        return sorted(row['title'] for row in response.json()['results'])

    return {'http_status': [unfiltered.status_code, filtered.status_code], 'unfiltered': titles(unfiltered),
            'filtered': titles(filtered), 'sqlite_after_cutoff': eligible,
            'sqlite_unchanged': before == sha256(database.read_bytes()).hexdigest()}


if __name__ == '__main__':
    print(json.dumps(observe(*map(Path, sys.argv[1:]))))
