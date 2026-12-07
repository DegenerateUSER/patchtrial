"""Read-only GitHub setup for a local operator's self-hosted workspace."""
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .operators import parse_json_map
from .patch_lab_api import Input, read_input
from .public_issue import MAX_URL, PublicIssueError, parse_urls
from .self_host_github import repository_key

MODES = {
    'anonymous': 'Public GitHub access',
    'gh': 'Existing GitHub CLI sign-in',
    'app': 'GitHub App installation',
}
MAX_RECORD = 8192


class Connect(Input):
    repository_url: str = Field(min_length=1, max_length=MAX_URL)
    issue_url: str | None = Field(default=None, max_length=MAX_URL)


def _storage(request):
    journal = getattr(request.app.state, 'receipts', None)
    if journal is None:
        raise HTTPException(503, 'The local connection store is unavailable.')
    folder = Path(journal.directory) / 'github-connections'
    folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise OSError('Unsafe connection store')
    owner = getattr(request.state, 'operator', None) or 'anonymous-local'
    return folder / (sha256(owner.encode()).hexdigest() + '.json')


def _read(request, mode):
    try:
        path = _storage(request)
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise OSError('Unsafe connection record')
            raw = source.read(MAX_RECORD + 1)
        if len(raw) > MAX_RECORD:
            raise ValueError
        record = json.loads(raw, object_pairs_hook=parse_json_map)
        if record is None or (isinstance(record, dict) and record.get('mode') != mode):
            return None
        fields = {'mode', 'repository', 'default_revision', 'issue_checked', 'binding'}
        if not isinstance(record, dict) or set(record) != fields or not isinstance(record['binding'], str):
            raise ValueError
        repo = record['repository']
        if (not isinstance(repo, dict) or set(repo) != {'id', 'repository', 'url', 'private', 'default_branch'}
                or type(repo['id']) is not int or repository_key(repo['url']) != repo['repository']):
            raise ValueError
        return record
    except FileNotFoundError:
        return None
    except (OSError, TypeError, ValueError, RecursionError) as exc:
        raise HTTPException(503, 'The local GitHub connection could not be read.') from exc


def _write(request, record):
    temporary = None
    try:
        path = _storage(request)
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            json.dump(record, file, ensure_ascii=True, allow_nan=False)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        temporary = None
    except (OSError, ValueError) as exc:
        raise HTTPException(503, 'The local GitHub connection could not be saved.') from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def require_connection(request, mode, key, *, repository_id=None, binding=None):
    """Private-capable credentials stay scoped to the repo the operator verified."""
    if mode == 'anonymous':
        return None
    record = _read(request, mode)
    if (record is None or record['repository']['repository'] != key
            or (repository_id is not None and record['repository']['id'] != repository_id)
            or (binding is not None and record['binding'] != binding)):
        raise HTTPException(409, 'Connect this GitHub repository before starting a review.')
    return record['binding']


def github_connect_router(github):
    router = APIRouter(prefix='/api/self-host/github-connect')

    @router.get('')
    async def connection_status(request: Request):
        record = _read(request, github.mode)
        return {'mode': github.mode, 'label': MODES[github.mode],
                'connection': {key: value for key, value in record.items() if key != 'binding'} if record else None}

    @router.post('')
    async def connect(request: Request):
        args = await read_input(request, Connect)
        try:
            key = repository_key(args.repository_url)
            issue = parse_urls(args.repository_url, args.issue_url) if args.issue_url else None
            repo = await github.repository(key)
            revision = await github.revision(key, 'branch', repo['default_branch'])
            issue_result = await github.issue(issue) if issue else None
        except PublicIssueError as exc:
            raise HTTPException(exc.status, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        record = {'mode': github.mode, 'repository': repo, 'default_revision': revision,
                  'issue_checked': {'number': issue_result['number'], 'url': issue_result['url']} if issue_result else None}
        _write(request, record | {'binding': uuid4().hex})
        return record

    @router.post('/disconnect')
    async def disconnect(request: Request):
        await read_input(request, Input)
        _write(request, None)
        return {'status': 'DISCONNECTED'}

    return router
