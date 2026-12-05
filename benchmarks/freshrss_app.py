"""FreshRSS processes for a vetted archive and disposable fixture state only."""
from contextlib import closing, contextmanager
from itertools import combinations
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryFile
from time import monotonic, sleep


DB = Path('users/fixture/db.sqlite')
_CONFIG = Path(__file__).resolve().with_name('fixtures') / 'freshrss-8694-config.php'
_DIAGNOSTIC = re.compile(rb'\b(?:Fatal error|Warning|Deprecated|Notice|Parse error|Strict Standards)[: ]|\bUncaught ', re.I)
_LISTENING = re.compile(rb'\bDevelopment Server \(http://127\.0\.0\.1:(\d{1,5})\) started\r?\n')
_LOG_LIMIT = 64 * 1024
_START_TIMEOUT = 5
_STOP_TIMEOUT = 3


def _paths(tree, data, runtime):
    paths = tree.resolve(strict=True), data.resolve(), runtime.resolve()
    if any(a.is_relative_to(b) or b.is_relative_to(a) for a, b in combinations(paths, 2)):
        raise ValueError('FreshRSS archive, data, and runtime paths must be separate')
    return paths


def _empty(path):
    path.mkdir(mode=0o700, exist_ok=True)
    if any(path.iterdir()):
        raise ValueError('Expected an empty FreshRSS scratch directory')


def _runtime(runtime):
    _empty(runtime)
    (runtime / 'home').mkdir(mode=0o700)
    (runtime / 'sessions').mkdir(mode=0o700)


def _php_output(log):
    # Read without disturbing the offset of the child's stdout/stderr.
    output = os.pread(log.fileno(), _LOG_LIMIT + 1, 0)
    if len(output) > _LOG_LIMIT:
        raise RuntimeError('FreshRSS PHP output exceeded the diagnostic limit')
    if _DIAGNOSTIC.search(output):
        raise RuntimeError('PHP diagnostic from FreshRSS process')
    return output


def _check_app_logs(data):
    if any(path.stat().st_size for path in data.rglob('log.txt')):
        raise RuntimeError('FreshRSS application logged a diagnostic')


@contextmanager
def _php_child(php, data, runtime, *args):
    env = {'HOME': str(runtime / 'home'), 'PATH': '/usr/bin:/bin', 'TMPDIR': str(runtime),
           'LANG': 'C', 'LC_ALL': 'C', 'TZ': 'UTC', 'DATA_PATH': str(data)}
    command = (str(php.resolve(strict=True)), '-n', '-d', 'display_errors=stderr',
               '-d', 'error_reporting=-1', '-d', f'session.save_path={runtime / "sessions"}', *args)
    with TemporaryFile(dir=runtime) as log:
        child = subprocess.Popen(command, cwd=runtime, env=env, stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=subprocess.STDOUT)
        try:
            yield child, log
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=_STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=_STOP_TIMEOUT)
            _php_output(log)
            _check_app_logs(data)


def prepare_seed(tree: Path, data: Path, runtime: Path, php: Path, fixture: bytes) -> None:
    """Install in an absent/empty data dir and absent/empty runtime; parents exist.

    The vetted archive is read-only. Data and runtime are separate disposable
    paths owned by the caller, which must discard them on failure.
    """
    tree, data, runtime = _paths(tree, data, runtime)
    _empty(data)
    _runtime(runtime)
    shutil.copytree(tree / 'data', data, dirs_exist_ok=True)
    for script, flags in (
        ('do-install.php', ('--default-user=fixture', '--db-type=sqlite', '--auth-type=form',
                            '--allow-anonymous=true', '--allow-anonymous-refresh=false',
                            '--disable-update=true', '--api-enabled=false')),
        ('create-user.php', ('--user=fixture', '--no-default-feeds')),
    ):
        with _php_child(php, data, runtime, str(tree / 'cli' / script), *flags) as (child, _):
            try:
                status = child.wait(timeout=15)
            except subprocess.TimeoutExpired:
                raise RuntimeError(f'FreshRSS {script} timed out') from None
            if status != 0:
                raise RuntimeError(f'FreshRSS {script} exited with status {status}')
    with closing(sqlite3.connect((data / DB).as_uri() + '?mode=rw', uri=True)) as conn:
        conn.executescript(fixture.decode('utf-8'))
    shutil.copyfile(_CONFIG, data / 'config.php')


@contextmanager
def serve(tree: Path, data: Path, runtime: Path, php: Path):
    """Yield the port of one owned PHP listener on 127.0.0.1.

    Supply a fresh disposable copy of the prepared data and a separate
    absent/empty runtime (parent exists). The caller owns both paths and the
    bounded requests; only the listener is owned by this context.
    """
    tree, data, runtime = _paths(tree, data, runtime)
    docroot = tree / 'p' / 'i'
    if docroot.resolve() != docroot or not docroot.is_dir():
        raise ValueError('FreshRSS archive must have a p/i docroot')
    config, db = data / 'config.php', data / DB
    if config.is_symlink() or not config.is_file() or config.read_bytes() != _CONFIG.read_bytes():
        raise ValueError('FreshRSS data must contain the reviewed fixture config')
    if db.resolve() != db or not db.is_file() or db.stat().st_nlink != 1:
        raise ValueError('FreshRSS requires a disposable copy of the fixture database')
    _check_app_logs(data)
    _runtime(runtime)
    db.chmod(0o444)
    with _php_child(php, data, runtime, '-S', '127.0.0.1:0', '-t', str(docroot)) as (child, log):
        deadline = monotonic() + _START_TIMEOUT
        while child.poll() is None and monotonic() < deadline:
            match = _LISTENING.search(_php_output(log))
            if match and 0 < (port := int(match[1])) <= 65535 and child.poll() is None:
                yield port
                if child.poll() is not None:
                    raise RuntimeError('FreshRSS PHP listener stopped during capture')
                return
            sleep(0.05)
        raise RuntimeError('FreshRSS PHP did not start its loopback listener')
