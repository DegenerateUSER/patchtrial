"""Source exports and real Synapse local Auto sessions; no app adapters."""
import ast
import asyncio
from contextlib import asynccontextmanager, contextmanager
from hashlib import file_digest, sha256
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tarfile
from time import monotonic, sleep

from model import CLI, NODE, NAME, ROUTE, STATIC, counts, digest, matches, require, seed, validate_catalog


def checksum(path):
    with Path(path).open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def namespace(outer):
    require(sys.platform == 'linux' and os.uname().machine == 'aarch64' and os.geteuid() == 0,
            'Run under an unprivileged Linux ARM64 user+network namespace')
    inner = os.readlink('/proc/self/ns/net')
    interfaces = [name for _, name in socket.if_nameindex()]
    mapped = [tuple(int(x) for x in line.split()) for line in Path('/proc/self/uid_map').read_text().splitlines()]
    require(inner != outer and interfaces == ['lo'] and any(a == 0 and b > 0 for a, b, _ in mapped),
            'Expected fresh unprivileged loopback-only isolation')
    for family in ('-4', '-6'):
        routes = subprocess.check_output(['ip', family, 'route', 'show', 'default'], timeout=3)
        require(not routes.strip(), 'Unexpected namespace default route')
    return {'outer': outer, 'inner': inner, 'interfaces': interfaces, 'default_routes': [], 'architecture': 'aarch64'}


def env(work):
    home = work / 'home'
    home.mkdir(mode=0o700, exist_ok=True)
    return {'HOME': str(home), 'PATH': os.defpath, 'TMPDIR': str(work), 'LC_ALL': 'C', 'TZ': 'UTC',
            'CI': '1', 'NO_COLOR': '1', 'SYNAPSE_TELEMETRY': '0', 'NO_PROXY': '127.0.0.1'}


def tree_fingerprint(root):
    files = {}
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise ValueError('Unexpected source symlink')
        if path.is_dir():
            continue
        require(path.is_file() and len(files) < 4096, 'Invalid or oversized source export')
        files[path.relative_to(root).as_posix()] = [checksum(path), path.stat().st_mode & 0o111]
    require(bool(files), 'Empty source export')
    return digest(files)


def export(repo, pin, url, dest, parent=None):
    settings = {'PATH': os.environ['PATH'], 'LC_ALL': 'C', 'GIT_CONFIG_NOSYSTEM': '1',
                'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0'}
    def git(*args):
        return subprocess.check_output(['git', '-C', str(repo), '-c', 'credential.helper=', *args],
                                       env=settings, stdin=subprocess.DEVNULL, timeout=12)
    require(git('rev-parse', 'HEAD', 'HEAD^{tree}').decode().splitlines() == [pin['commit'], pin['tree']] and
            git('config', '--local', '--get', 'remote.origin.url').decode().strip() == url and
            not git('status', '--porcelain', '--untracked-files=all'), 'Expected an exact clean upstream checkout')
    if parent:
        require(git('show', '-s', '--format=%P', 'HEAD').decode().strip() == parent,
                'Landed revision is not the pinned sole-parent change')
    with subprocess.Popen(['git', '-C', str(repo), 'archive', '--format=tar', pin['commit']],
                          env=settings, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL) as proc:
        data, _ = proc.communicate(timeout=12)
        require(proc.returncode == 0 and 0 < len(data) <= 16_777_216 and data, 'Expected bounded source archive')
    dest.mkdir(mode=0o700)
    with tarfile.open(fileobj=BytesIO(data), mode='r:') as archive:
        require(all(member.isfile() or member.isdir() for member in archive.getmembers()),
                'Only plain files and directories are supported in reviewed source exports')
        archive.extractall(dest, filter='data')
    return pin | {'archive_sha256': sha256(data).hexdigest(), 'files_sha256': tree_fingerprint(dest)}


def generated_routes(text):
    """Recover routes from actual request callsites, not descriptions or the oracle."""
    syntax = ast.parse(text)
    routes = {}
    all_calls = [node for node in ast.walk(syntax) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                 and node.func.value.id == 'requests']
    for node in syntax.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        require(len(node.decorator_list) == 1, 'Unsupported generated function')
        decorate = node.decorator_list[0]
        require(isinstance(decorate, ast.Call) and ast.unparse(decorate.func) == 'mcp.tool', 'Unknown generated decorator')
        names = [item.value.value for item in decorate.keywords if item.arg == 'name' and isinstance(item.value, ast.Constant)]
        require(len(names) == 1 and matches(NAME, names[0]) and names[0] not in routes, 'Duplicate or invalid generated tool name')
        urls = [s.value for s in node.body if isinstance(s, ast.Assign) and len(s.targets) == 1
                and isinstance(s.targets[0], ast.Name) and s.targets[0].id == 'url']
        require(len(urls) == 1 and isinstance(urls[0], ast.JoinedStr), 'Unrecognized generated URL template')
        chunks = urls[0].values
        require(bool(chunks) and isinstance(chunks[0], ast.FormattedValue) and
                ast.unparse(chunks[0].value) == "os.environ['ENDPOINT_BASE_URL']", 'URL must use the scoped loopback base')
        parts = []
        for part in chunks[1:]:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                parts.append(part.value)
            elif isinstance(part, ast.FormattedValue) and isinstance(part.value, ast.Name) and part.conversion == -1 and part.format_spec is None:
                parts.append('{' + part.value.id + '}')
            else:
                raise ValueError('Unsupported generated route expression')
        path = ''.join(parts)
        calls = [child for child in ast.walk(node) if child in all_calls]
        require(matches(ROUTE, path) and len(calls) == 1 and ast.unparse(calls[0].func) == 'requests.get' and
                len(calls[0].args) == 1 and ast.unparse(calls[0].args[0]) == 'url',
                'Only native, direct generated GET operations are supported')
        if matches(STATIC, path):
            require(all(key.arg == 'headers' and ast.unparse(key.value) == 'headers' for key in calls[0].keywords) and
                    any(isinstance(s, ast.Assign) and len(s.targets) == 1 and ast.unparse(s.targets[0]) == 'headers'
                        and isinstance(s.value, ast.Dict) and not s.value.keys for s in node.body),
                    'Static GET must not require arguments, headers or query construction')
        routes[names[0]] = path
    require(0 < len(routes) == len(all_calls) <= 64 and len(set(routes.values())) == len(routes),
            'Invalid or duplicate generated GET paths')
    return routes


def build(tools, source, work, projection=None):
    work.mkdir(mode=0o700)
    scan = work / 'upstream'
    shutil.copytree(source, scan)
    entry = scan / 'synapse_auto_server.py'
    require(not entry.exists(), 'Upstream already contains the generator output filename')
    node = tools / 'node-v22.20.0-linux-arm64/bin/node'
    cli = tools / 'synapse/node_modules/@2ndbrainlabs-ai/synapse-cli/dist/index.js'
    require(checksum(node) == NODE and checksum(cli) == CLI, 'Official runtime bytes differ')
    settings = env(work) | {'PATH': f'{node.parent}:{os.defpath}'}
    prefix = [node, cli]
    ver = subprocess.check_output([*prefix, '--version'], cwd=scan, env=settings, timeout=12, text=True).strip()
    require(ver == '0.1.9', 'Wrong Synapse CLI version')
    selected = ['--all-endpoints'] if projection is None else [
        '--endpoints', ','.join('GET ' + path for path in projection)]
    with (work / 'generation.log').open('xb') as log:
        # No model calls: native static local Auto in a no-route namespace.
        subprocess.run([*prefix, 'build', '--auto', '--local', '--provider', 'ollama',
                        '--llm-base-url', 'http://127.0.0.1:1', '--server-name', 'patchtrial-discovery',
                        '--discover', *selected], cwd=scan, env=settings, stdin=subprocess.DEVNULL,
                       stdout=log, stderr=subprocess.STDOUT, timeout=28, check=True)
    require(entry.is_file() and not entry.is_symlink() and 0 < entry.stat().st_size <= 65_536,
            'Missing bounded official generated entrypoint')
    text = entry.read_text()
    require('Generated by Synapse' in text, 'Missing vendor generated banner')
    # The app launches from a different untouched export. Run the generated
    # standalone entrypoint outside the upstream import path.
    detached = work / entry.name
    entry.rename(detached)
    return detached, {'version': ver, 'cli_sha256': CLI, 'node_sha256': NODE,
                      'generated_sha256': checksum(detached), 'routes': generated_routes(text),
                      'selection': projection}


@asynccontextmanager
async def session(entry, url='http://127.0.0.1:1'):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=sys.executable, args=['-I', '-B', str(entry)], cwd=entry.parent,
                                   env=env(entry.parent) | {'ENDPOINT_BASE_URL': url})
    with (entry.parent / 'mcp.log').open('a') as errors:
        async with asyncio.timeout(55), stdio_client(params, errlog=errors) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                yield client


async def seal(client, pins):
    reply = (await client.list_tools()).model_dump(mode='json', by_alias=True, exclude_none=True)
    result = pins | {'catalog': reply}
    result['catalog_sha256'] = digest(result)
    validate_catalog(result)
    return result


ACCESS = re.compile(r'^INFO:\s+127\.0\.0\.1:\d+ - "(\S+) (\S+) HTTP/1\.[01]" (\d{3})(?: .*)?$')


@contextmanager
def application(source, py, launch, fixture, oracle, work):
    """Launch unchanged upstream through Uvicorn, with no intermediary route."""
    work.mkdir(mode=0o700)
    db = work / 'fixture.db'
    seed(db, fixture)
    before = {'db_before': checksum(db), 'oracle_before': counts(db, oracle['counts'])}
    # Hand an already-bound loopback socket to stock Uvicorn. A connect probe
    # is not used for health, so all HTTP dispatches are in its access log.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        log_path = work / 'uvicorn.log'
        with log_path.open('xb') as log:
            args = [py, '-I', '-B', '-m', 'uvicorn', launch['target'], '--app-dir', source,
                    '--fd', str(listener.fileno()), '--no-proxy-headers', '--no-use-colors', '--log-level', 'info']
            settings = env(work) | {launch['sqlite_env']: 'sqlite:///' + db.as_uri() + '?mode=ro&immutable=1&uri=true'}
            process = subprocess.Popen(args, cwd=source, env=settings, stdin=subprocess.DEVNULL, stdout=log,
                                       stderr=subprocess.STDOUT, pass_fds=(listener.fileno(),))
            try:
                deadline = monotonic() + 15
                while b'Uvicorn running on' not in log_path.read_bytes():
                    if process.poll() is not None or monotonic() >= deadline:
                        raise RuntimeError('Stock app failed startup: ' + log_path.read_text()[-1600:])
                    sleep(0.05)
                yield port, before
            finally:
                process.terminate()
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=4)
    require(process.returncode in (0, -15), 'Unexpected app termination')
    trace = []
    for line in log_path.read_text().splitlines():
        found = ACCESS.fullmatch(line)
        if found:
            method, path, status = found.groups()
            trace.append({'method': method, 'path': path, 'status': int(status)})
        elif 'HTTP/1.' in line and ' - "' in line:
            raise ValueError('Unrecognized app access log entry')
    require(not any(Path(str(db) + ext).exists() for ext in ('-wal', '-shm', '-journal')), 'Unexpected database journal')
    before.update(db_after=checksum(db), oracle_after=counts(db, oracle['counts']), trace=trace)
