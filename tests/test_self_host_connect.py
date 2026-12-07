"""GitHub setup uses real route/auth boundaries and simulated GitHub reads."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from patchtrial.operators import Operators, create_operator_file
from patchtrial.self_host_api import SelfHostConfig
from patchtrial.self_host_github import GitHubSource
from patchtrial.web import create_app

ROOT = '/api/self-host/github-connect'
REPO = 'example/private-qa'
URL = f'https://github.com/{REPO}'


class ConnectWorkflowTests(unittest.TestCase):
    def test_connect_with_read_only_checks_persists_and_is_per_operator(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            operator_file = root/'operators.json'
            keys = create_operator_file(operator_file, ['reviewer', 'other'])
            state = root/'state'
            app = create_app(self_host=SelfHostConfig(github=GitHubSource('gh')),
                             state_dir=state, operators=Operators.load(operator_file))
            repo = {'repository': REPO, 'url': URL, 'private': True, 'id': 401, 'default_branch': 'main'}
            revision = {'commit': '1' * 40, 'tree': '2' * 40}
            issue = {'number': 1, 'url': URL + '/issues/1'}
            with patch.object(GitHubSource, 'repository', AsyncMock(return_value=repo)) as lookup, patch.object(
                    GitHubSource, 'revision', AsyncMock(return_value=revision)) as branch, patch.object(
                    GitHubSource, 'issue', AsyncMock(return_value=issue)) as issues:
                with TestClient(app, base_url='http://127.0.0.1:18775') as client:
                    auth = ('reviewer', keys['reviewer'])
                    self.assertEqual(client.get(ROOT).status_code, 401)
                    self.assertIsNone(client.get(ROOT, auth=auth).json()['connection'])
                    denied = client.post(ROOT, json={'repository_url': URL}, auth=auth, headers={'Origin': 'https://wrong.example'})
                    self.assertEqual(denied.status_code, 403)
                    lookup.assert_not_awaited()
                    found = client.post(ROOT, json={'repository_url': URL, 'issue_url': issue['url']}, auth=auth)
                    self.assertEqual(found.status_code, 200, found.text)
                    self.assertTrue(found.json()['repository']['private'])
                    self.assertEqual(found.json()['issue_checked']['number'], 1)
                    branch.assert_awaited_once_with(REPO, 'branch', 'main')
                    issues.assert_awaited_once()
                    self.assertIsNone(client.get(ROOT, auth=('other', keys['other'])).json()['connection'])
                with TestClient(app, base_url='http://127.0.0.1:18775') as client:
                    self.assertEqual(client.get(ROOT, auth=auth).json()['connection'], found.json())
                    removed = client.post(ROOT+'/disconnect', json={}, auth=auth)
                    self.assertEqual(removed.status_code, 200, removed.text)
                    self.assertIsNone(client.get(ROOT, auth=auth).json()['connection'])
            raw, = [path.read_text() for path in (state/'github-connections').glob('*.json')]
            self.assertNotIn(keys['reviewer'], raw)


class AppConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_uses_scoped_permission_and_one_repository(self):
        import json
        import httpx
        from patchtrial.team_github import GitHubIssues

        inbound = []
        permissions = {'contents': 'read', 'issues': 'read', 'metadata': 'read'}
        repo = {'id': 401, 'full_name': REPO, 'private': True, 'default_branch': 'main',
                'url': f'https://api.github.com/repos/{REPO}', 'html_url': URL}

        def respond(request):
            inbound.append((request.method, request.url.path))
            if request.method == 'POST':
                self.assertEqual(json.loads(request.content), {'repository_ids': [401],
                    'permissions': {'issues': 'read', 'contents': 'read'}})
                return httpx.Response(201, json={'permissions': permissions,
                    'token': 'fixture-scoped-access-token', 'expires_at': '2100-01-01T00:00:00Z'})
            if request.url.path == '/installation/repositories':
                return httpx.Response(200, json={'total_count': 1, 'repositories': [repo]})
            self.assertEqual(request.url.path, f'/repos/{REPO}')
            self.assertEqual(request.headers['Authorization'], 'Bearer fixture-scoped-access-token')
            return httpx.Response(200, json=repo)

        transport = httpx.MockTransport(respond)
        installer = GitHubIssues(REPO, 401, 42, 'fixtureClient', Path('/unused.pem'),
                                 read_contents=True, transport=transport)
        github = GitHubSource('app', (REPO,), transport=transport, app_installation=installer)
        with patch('patchtrial.team_github._sign', return_value='fixture-signed-assertion'):
            one = await github.repository(REPO)
            two = await github.repository(REPO)
        self.assertEqual(one, two)
        self.assertTrue(one['private'])
        self.assertNotIn('fixture', str(one))
        self.assertEqual(inbound, [('POST', '/app/installations/42/access_tokens'),
                                   ('GET', '/installation/repositories'),
                                   ('GET', f'/repos/{REPO}'), ('GET', f'/repos/{REPO}')])
