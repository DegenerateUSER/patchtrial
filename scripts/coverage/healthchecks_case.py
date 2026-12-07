"""Exercise Healthchecks monthly report alignment with an in-memory outbox."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from benchmarks.healthchecks_report import DATABASE, expectations, observe, read_sqlite

CASE = 'healthchecks-1236'
BASE = '5e274e6aebf71fa69f83cd29fadf10fb40fba7a2'
FIX = '3bc1d12f92ee06948ccb8f851fa695f866cebab4'
URL = 'https://github.com/healthchecks/healthchecks/commit/' + FIX
BEFORE = {'integrity': 'ok',
          'checks': [['New check', '2025-11-10', '2025-11-30 23:00:00', 'up'],
                     ['Older control', '2025-09-15', '2025-11-30 23:00:00', 'up']],
          'profile': [['monthly', 'UTC', '2025-12-01']], 'flips': 0}
AFTER = BEFORE | {'profile': [['monthly', 'UTC', '2026-01-01']]}
CONTROL = {'subject': 'Monthly Report', 'header': ['Status', 'Name', 'Oct. 2025', 'Nov. 2025'],
           'older': ['up', 'All good!', 'All good!']}
EXPECTED_BASE = {'control': CONTROL, 'result': {'new': ['up', 'All good!']}, 'sqlite_before': BEFORE, 'sqlite_after': AFTER}
EXPECTED_FIX = EXPECTED_BASE | {'result': {'new': ['up', '', 'All good!']}}


def run(source, scratch, tool):
    scratch.mkdir()
    for folder in ('hc', 'templates'):
        shutil.copytree(source / folder, scratch / folder)
    shutil.copyfile(source / 'CHANGELOG.md', scratch / 'CHANGELOG.md')
    worker = REPO / 'benchmarks/healthchecks_worker.py'
    env = {'HOME': str(scratch), 'TMPDIR': str(scratch), 'PATH': os.defpath, 'TZ': 'UTC', 'LC_ALL': 'C'}
    seed = scratch.parent.parent / 'health-seed.sqlite3'
    db = scratch / DATABASE

    def call(action):
        process = subprocess.run([tool, '-I', '-B', worker, action], env=env, cwd=scratch,
                                 stdin=subprocess.DEVNULL, capture_output=True, timeout=45)
        if process.returncode or process.stderr:
            raise ValueError(f'Healthchecks {action}: {process.stderr.decode(errors="replace")[-1300:]}')
        if len(process.stdout) > 8192:
            raise ValueError('Healthchecks fixture output exceeds the expected limit')
        return json.loads(process.stdout)

    if not seed.exists():
        if call('seed') != {'seeded': True}:
            raise ValueError('Healthchecks seed creation failed')
        shutil.copyfile(db, seed)
    else:
        shutil.copyfile(seed, db)
    pristine = seed.read_bytes()
    before = read_sqlite(db)
    expectations(before)
    control, result = observe(call('report'))
    after = read_sqlite(db)
    if seed.read_bytes() != pristine:
        raise ValueError('Pristine Healthchecks seed changed')
    return {'control': control, 'result': result, 'sqlite_before': before, 'sqlite_after': after}
