"""Model providers are simulated. The Nova replay and receipt verifier are real."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from patchtrial import self_host_model
from patchtrial.patch_lab import CASE, verify_evidence
from patchtrial.web import create_app

ROOT = '/api/patch-lab'


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_api_key_is_scoped_to_the_provider_and_output_is_typed(self):
        fixture_key = 'simulated-local-test-key'

        def exchange(request):
            self.assertEqual(str(request.url), 'https://api.openai.com/v1/responses')
            self.assertEqual(request.headers['authorization'], 'Bearer ' + fixture_key)
            body = json.loads(request.content)
            self.assertFalse(body['store'])
            self.assertNotIn('tools', body)
            self.assertEqual(body['text']['format']['schema']['properties']['choice']['enum'], ['keep', 'remove_1'])
            return httpx.Response(200, json={'status': 'completed', 'output': [{'type': 'message', 'role': 'assistant',
                'content': [{'type': 'output_text', 'text': '{"choice":"remove_1"}'}]}]})

        async_client = httpx.AsyncClient
        with patch.dict('os.environ', {'PATCHTRIAL_OPENAI_API_KEY': fixture_key, 'PATCHTRIAL_OPENAI_MODEL': 'test-model'}), patch(
                'patchtrial.self_host_model.httpx.AsyncClient', side_effect=lambda **args: async_client(
                    transport=httpx.MockTransport(exchange), **args)):
            result = await self_host_model.choose('openai', 'Choose a reviewed test edit.', ('keep', 'remove_1'))
        self.assertEqual(result['choice'], 'remove_1')
        self.assertNotIn(fixture_key, str(result))
        with patch('patchtrial.self_host_model._request_openai', return_value='{"choice":"unlisted"}'):
            with self.assertRaises(self_host_model.ModelUnavailable):
                await self_host_model.choose('openai', 'Choose a reviewed test edit.', ('keep', 'remove_1'))

    async def test_codex_child_uses_its_home_and_excludes_api_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / 'codex'
            binary.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
assert args[0] == 'exec' and '--ignore-user-config' in args and 'read-only' in args
assert '--ephemeral' in args and 'shell_tool' in args
assert 'OPENAI_API_KEY' not in os.environ and 'CODEX_API_KEY' not in os.environ
assert 'PATCHTRIAL_OPENAI_API_KEY' not in os.environ
assert pathlib.Path(os.environ['CODEX_HOME']).resolve() == pathlib.Path(sys.argv[0]).parent.resolve()
assert pathlib.Path.cwd().name.startswith('patchtrial-model-')
assert 'curated sample' in sys.stdin.read()
schema = json.loads(pathlib.Path(args[args.index('--output-schema') + 1]).read_text())
assert schema['properties']['choice']['enum'] == ['keep', 'remove_1']
pathlib.Path(args[args.index('--output-last-message') + 1]).write_text('{"choice":"remove_1"}')
''')
            binary.chmod(0o700)
            with patch.dict('os.environ', {'OPENAI_API_KEY': 'fixture-api', 'PATCHTRIAL_OPENAI_API_KEY': 'fixture-api'}), patch(
                    'patchtrial.self_host_model._codex_config', return_value=(binary, root)):
                result = await self_host_model.choose('codex', 'Choose for this curated sample.', ('keep', 'remove_1'))
            self.assertEqual(result['choice'], 'remove_1')


class NovaProviderWorkflowTests(unittest.TestCase):
    def test_consent_before_model_and_recompute_receipts_for_both_choices(self):
        for provider in ('codex', 'openai'):
            with self.subTest(provider=provider), patch(f'patchtrial.self_host_model._request_{provider}',
                    return_value='{"choice":"remove_1"}') as request, TestClient(
                    create_app(patch_lab=True), base_url="http://127.0.0.1:18774") as client:
                lock = client.post(ROOT + '/lock', json={'proposal_sha256': CASE.digest}).json()
                run = {'run_id': lock['run_id'], 'revision': lock['revision']}

                def post(path, **body):
                    response = client.post(ROOT + path, json=run | body)
                    self.assertEqual(response.status_code, 200, response.text)
                    value = response.json()
                    run['revision'] = value['revision']
                    return value

                post('/source', source='model')
                self.assertEqual(post('/candidate', model_provider=provider)['status'], 'HOLD')
                request.assert_not_awaited()
                generated = post('/candidate', model_provider=provider, consent=True)
                request.assert_awaited_once()
                review = generated['review']
                self.assertEqual(review['provenance']['provider'], provider)
                result = post('/replay', review_sha256=review['review_sha256'])
                self.assertEqual(result['receipt']['status'], 'VERIFIED')
                self.assertEqual(verify_evidence(result['receipt']), 'VERIFIED')
