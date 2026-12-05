"""Exercise the disposable seed and PHP process boundary without a PHP dependency."""
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import shlex
import signal
import socket
import sqlite3
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent
from time import monotonic
import unittest
from unittest.mock import patch


FIXTURES = Path(__file__).resolve().parents[1] / 'benchmarks' / 'fixtures'
CONFIG = FIXTURES / 'freshrss-8694-config.php'


def app():
    try:
        from benchmarks import freshrss_app
    except ImportError as exc:
        raise AssertionError('The FreshRSS app launcher is not implemented') from exc
    return freshrss_app


class FixtureTests(unittest.TestCase):
    def test_reviewed_input_bytes_are_unchanged(self):
        for path, digest in (
            (CONFIG, '6ac785c5fc5313f2f8ae0ac118aa53a203cc74cedc234acc77d256d92d9209f0'),
            (FIXTURES / 'freshrss-8694.sql',
             '011f98fab0c3b7442946e39ce8aca52c8b308b4a66bdff1741c9f1dd895cb061'),
        ):
            with self.subTest(path=path.name):
                self.assertTrue(path.is_file(), f'Missing reviewed input: {path.name}')
                self.assertEqual(sha256(path.read_bytes()).hexdigest(), digest)


class ScratchTest(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(prefix='fresh rss ')
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.tree = self.root / 'tree'
        self.tree.mkdir()
        self.data = self.root / 'data'
        self.runtime = self.root / 'runtime'

    def executable(self, source):
        """A controlled child process; the shell wrapper handles spaces in paths."""
        script = self.root / 'test_php.py'
        script.write_text(dedent(source), encoding='utf-8')
        exe = self.root / 'test-php'
        exe.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -I -B '
                       f'{shlex.quote(str(script))} "$@"\n', encoding='utf-8')
        exe.chmod(0o700)
        return exe


class SeedTests(ScratchTest):
    def test_seed_installs_in_disposable_data_and_applies_supplied_sql(self):
        archived_data = self.tree / 'data'
        archived_data.mkdir()
        (archived_data / 'stock').write_bytes(b'untouched')
        self.runtime.mkdir()
        child = self.executable('''
            import os, sqlite3, sys
            from pathlib import Path
            data = Path(os.environ['DATA_PATH'])
            runtime = Path.cwd()
            assert data == runtime.parent / 'data'
            assert dict(os.environ)['HOME'] == str(runtime / 'home')
            assert 'PHPRC' not in os.environ and 'PHP_CLI_SERVER_WORKERS' not in os.environ
            assert '-n' in sys.argv and f'session.save_path={runtime / "sessions"}' in sys.argv
            assert (runtime / 'sessions').is_dir()
            assert (data / 'stock').read_bytes() == b'untouched'
            cli = runtime.parent / 'tree' / 'cli'
            config = data / 'config.php'
            if str(cli / 'do-install.php') in sys.argv:
                assert set(sys.argv[sys.argv.index(str(cli / 'do-install.php')) + 1:]) == {
                    '--default-user=fixture', '--db-type=sqlite', '--auth-type=form',
                    '--allow-anonymous=true', '--allow-anonymous-refresh=false',
                    '--disable-update=true', '--api-enabled=false',
                }
                assert not config.exists()
                config.write_bytes(b'installer config')
            else:
                offset = sys.argv.index(str(cli / 'create-user.php'))
                assert sys.argv[offset + 1:] == ['--user=fixture', '--no-default-feeds']
                assert config.read_bytes() == b'installer config'
                user = data / 'users' / 'fixture'
                user.mkdir(parents=True)
                with sqlite3.connect(user / 'db.sqlite') as conn:
                    conn.execute('CREATE TABLE probe (value TEXT)')
        ''')
        m = app()
        with patch.dict(os.environ, {'DATA_PATH': '/outside', 'PHPRC': '/outside',
                                    'PHP_CLI_SERVER_WORKERS': '8'}):
            m.prepare_seed(self.tree, self.data, self.runtime, child,
                           b"INSERT INTO probe VALUES ('from fixture');")
        self.assertEqual(m.DB, Path('users/fixture/db.sqlite'))
        self.assertEqual((self.data / 'config.php').read_bytes(), CONFIG.read_bytes())
        with closing(sqlite3.connect((self.data / m.DB).as_uri() + '?mode=ro', uri=True)) as conn:
            self.assertEqual(conn.execute('SELECT value FROM probe').fetchall(), [('from fixture',)])
        self.assertEqual(list(archived_data.iterdir()), [archived_data / 'stock'])

    def test_seed_rejects_nonempty_data_before_running_cli(self):
        (self.tree / 'data').mkdir()
        self.data.mkdir()
        marker = self.data / 'keep'
        marker.write_bytes(b'existing data')
        child = self.executable("raise AssertionError('CLI must not run')")
        with self.assertRaisesRegex(ValueError, 'empty'):
            app().prepare_seed(self.tree, self.data, self.runtime, child, b'')
        self.assertEqual(marker.read_bytes(), b'existing data')

    def test_seed_stops_on_redacted_php_diagnostic(self):
        (self.tree / 'data').mkdir()
        child = self.executable(r'''
            import sys
            from pathlib import Path
            with Path.cwd().joinpath('started').open('ab') as invocations:
                invocations.write(b'one\n')
            print('PHP Warning: synthetic session material', file=sys.stderr)
        ''')
        with self.assertRaisesRegex(RuntimeError, 'PHP diagnostic') as caught:
            app().prepare_seed(self.tree, self.data, self.runtime, child, b'')
        self.assertNotIn('synthetic session material', str(caught.exception))
        self.assertEqual((self.runtime / 'started').read_bytes(), b'one\n')


class ServeTests(ScratchTest):
    def setUp(self):
        super().setUp()
        (self.tree / 'p' / 'i').mkdir(parents=True)
        self.db = self.data / 'users' / 'fixture' / 'db.sqlite'
        self.db.parent.mkdir(parents=True)
        self.db.touch()
        (self.data / 'config.php').write_bytes(CONFIG.read_bytes())
        self.pidfile = self.runtime / 'pid'
        self.addCleanup(self.reap_if_leftover)

    def listener(self, on_connect=''):
        return self.executable(dedent('''
            import os, signal, socket, sys
            from pathlib import Path
            signal.alarm(12)
            runtime = Path.cwd()
            data = Path(os.environ['DATA_PATH'])
            assert data == runtime.parent / 'data'
            assert os.environ['HOME'] == str(runtime / 'home')
            assert os.environ['TMPDIR'] == str(runtime)
            assert 'PHP_CLI_SERVER_WORKERS' not in os.environ and 'PHPRC' not in os.environ
            assert f'session.save_path={runtime / "sessions"}' in sys.argv
            assert sys.argv[-4:] == ['-S', '127.0.0.1:0', '-t', str(runtime.parent / 'tree/p/i')]
            assert not ((data / 'users/fixture/db.sqlite').stat().st_mode & 0o222)
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(('127.0.0.1', 0))
            sock.listen()
            Path('pid').write_text(str(os.getpid()))
            print(f'PHP 8.5.2 Development Server (http://127.0.0.1:{sock.getsockname()[1]}) started',
                  flush=True)
            conn, _ = sock.accept()
        ''') + on_connect + dedent('''
            conn.sendall(b'OK')
            conn.close()
            signal.pause()
        '''))

    def reap_if_leftover(self):
        if self.pidfile.is_file():
            pid = int(self.pidfile.read_text())
            try:
                finished, _ = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                return
            if not finished:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)

    def serving(self, child):
        m = app()
        self.assertTrue(hasattr(m, 'serve'), 'The FreshRSS loopback server is not implemented')
        return m.serve(self.tree, self.data, self.runtime, child)

    def connect(self, port):
        self.assertIs(type(port), int)
        with socket.create_connection(('127.0.0.1', port), timeout=2) as conn, conn.makefile('rb') as reply:
            self.assertEqual(reply.read(2), b'OK')

    def assert_child_reaped(self):
        with self.assertRaises(ChildProcessError):
            os.waitpid(int(self.pidfile.read_text()), os.WNOHANG)

    def test_owned_listener_is_ready_on_yield_and_closed_on_exit(self):
        child = self.listener()
        with patch.dict(os.environ, {'DATA_PATH': '/outside', 'PHPRC': '/outside',
                                    'PHP_CLI_SERVER_WORKERS': '8'}):
            with self.serving(child) as port:
                self.connect(port)
        self.assert_child_reaped()
        with self.assertRaises(OSError), socket.create_connection(('127.0.0.1', port), timeout=1):
            pass

    def test_owned_listener_reaps_child_when_caller_raises(self):
        child = self.listener()
        with self.assertRaisesRegex(ValueError, 'caller failed'):
            with self.serving(child) as port:
                self.connect(port)
                raise ValueError('caller failed')
        self.assert_child_reaped()

    def test_startup_deadline_kills_and_reaps_child_that_ignores_terminate(self):
        child = self.executable('''
            import os, signal
            from pathlib import Path
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            signal.alarm(12)
            Path('pid').write_text(str(os.getpid()))
            signal.pause()
        ''')
        m = app()
        started = monotonic()
        with patch.object(m, '_START_TIMEOUT', 1.5, create=True), patch.object(m, '_STOP_TIMEOUT', .2):
            with self.assertRaisesRegex(RuntimeError, 'listener'), self.serving(child):
                self.fail('startup should not succeed without the PHP banner')
        self.assertLess(monotonic() - started, 5)
        self.assert_child_reaped()

    def test_php_diagnostic_on_exit_does_not_disclose_output(self):
        child = self.listener("print('PHP Warning: synthetic session material', file=sys.stderr, flush=True)\n")
        with self.assertRaisesRegex(RuntimeError, 'PHP diagnostic') as caught, self.serving(child) as port:
            self.connect(port)
        self.assertNotIn('synthetic session material', str(caught.exception))
        self.assert_child_reaped()

    def test_nonempty_application_log_fails_after_reaping(self):
        child = self.listener("(data / 'users/fixture/log.txt').write_text('synthetic application message')\n")
        with self.assertRaisesRegex(RuntimeError, 'application logged a diagnostic'), self.serving(child) as port:
            self.connect(port)
        self.assert_child_reaped()

    def test_rejects_nonfixture_configuration_before_starting_php(self):
        (self.data / 'config.php').write_bytes(b'not the read-only fixture config')
        child = self.executable("raise AssertionError('PHP must not run')")
        with self.assertRaisesRegex(ValueError, 'fixture config'), self.serving(child):
            self.fail('cannot serve unreviewed application configuration')

    def test_rejects_database_outside_disposable_data(self):
        existing = self.root / 'existing.sqlite'
        existing.write_bytes(b'do not change')
        mode = existing.stat().st_mode
        self.db.unlink()
        self.db.symlink_to(existing)
        child = self.executable("raise AssertionError('PHP must not run')")
        with self.assertRaisesRegex(ValueError, 'fixture database'), self.serving(child):
            self.fail('cannot serve outside disposable data')
        self.assertEqual(existing.stat().st_mode, mode)
