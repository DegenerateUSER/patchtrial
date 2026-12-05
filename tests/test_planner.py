"""Real loopback HTTP contract tests; completion fixtures are not model evidence."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib
import json

from socket import socket
import threading
import unittest

from fastapi.testclient import TestClient

from patchtrial.web import create_app


def local_planner(port):
    try:
        module = importlib.import_module('patchtrial.planner')
    except ModuleNotFoundError as exc:
        raise AssertionError(f'Local planner is not implemented: {exc}') from None
    return module.LocalPlanner(port=port, model='fixture-model')


@contextmanager
def completion_fixture(selection):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            length = int(self.headers['Content-Length'])
            requests.append((self.path, json.loads(self.rfile.read(length))))
            body = json.dumps({'model': 'fixture-model', 'choices': [{'finish_reason': 'stop', 'message': {
                'content': json.dumps(selection) if isinstance(selection, dict) else selection}}]}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.server_port, requests
        finally:
            server.shutdown()
            worker.join(timeout=2)


def selection(case='archive', **changes):
    return {'action': 'activate', 'activation_id': f'activation-{case}', 'customer_id': f'customer-{case}',
            'reason': 'The activation reference and missing workspace are in the alert.', **changes}


def console(port):
    return TestClient(create_app(planner=local_planner(port)), base_url='http://127.0.0.1:8765')


class LocalPlannerTests(unittest.TestCase):
    def test_known_healthy_fixture_clears_old_approval_without_model_call(self):
        with completion_fixture(selection()) as (port, requests), console(port) as client:
            previous = client.post('/api/proposals', json={'case_id': 'archive'}).json()
            approval = client.post('/api/approvals', json={key: previous[key] for key in ('proposal_id', 'proposal_sha256')}).json()
            requests.clear()
            response = client.post('/api/proposals', json={'case_id': 'control'})
            self.assertEqual(response.status_code, 422, response.text)
            self.assertIn('Healthy demo observation', response.json()['detail'])
            self.assertNotIn('proposal_id', response.json())
            self.assertEqual(requests, [])
            self.assertEqual(client.post('/api/trials', json={'approval_id': approval['approval_id']}).status_code, 409)

    def test_local_model_selects_a_supported_operation_and_operator_locks_its_outcome(self):
        with completion_fixture(selection()) as (port, requests), console(port) as client:
            response = client.post('/api/proposals', json={'case_id': 'archive'})
            self.assertEqual(response.status_code, 200, response.text)
            proposal = response.json()
            self.assertEqual(proposal['mode'], 'LOCAL MODEL — fixture-model')
            self.assertEqual(proposal['expected']['workspace_count'], 1)
            self.assertEqual(proposal['expected']['activation_id'], 'activation-archive')
            self.assertEqual(proposal['explanation'], selection()['reason'])
            self.assertEqual(len(requests), 1)
            path, payload = requests[0]
            self.assertEqual(path, '/v1/chat/completions')
            self.assertEqual(payload['model'], 'fixture-model')
            self.assertIn('activation-archive', payload['messages'][1]['content'])
            self.assertIn('customer-archive', payload['messages'][1]['content'])
            self.assertEqual(client.post('/api/trials', json={'approval_id': 'not-approved'}).status_code, 409)
            approval = client.post('/api/approvals', json={'proposal_id': proposal['proposal_id'],
                                                          'proposal_sha256': proposal['proposal_sha256']}).json()
            result = client.post('/api/trials', json={'approval_id': approval['approval_id']}).json()
            self.assertEqual(result['status'], 'VERIFIED', result['notes'])
            self.assertEqual(result['mode'], proposal['mode'])
            self.assertEqual(result['runs'][0]['tool_calls'][0]['arguments'], {'activation_id': 'activation-archive'})

    def test_mismatched_identifiers_cannot_leave_an_old_proposal_approvable(self):
        with completion_fixture(selection()) as (port, _), console(port) as client:
            previous = client.post('/api/proposals', json={'case_id': 'archive'}).json()
            response = client.post('/api/proposals', json={'case_id': 'nova'})
            self.assertEqual(response.status_code, 422, response.text)
            self.assertNotIn('proposal_id', response.json())
            response = client.post('/api/approvals', json={'proposal_id': previous['proposal_id'],
                                                          'proposal_sha256': previous['proposal_sha256']})
            self.assertEqual(response.status_code, 409)

    def test_imported_alert_sends_only_fixture_evidence_and_model_hold_revokes_approval(self):
        with completion_fixture(selection()) as (port, requests), console(port) as client:
            prior = client.post('/api/proposals', json={'case_id': 'archive'})
            self.assertEqual(prior.status_code, 200, prior.text)
            locked = client.post('/api/approvals', json={key: prior.json()[key] for key in ('proposal_id', 'proposal_sha256')})
            self.assertEqual(locked.status_code, 200, locked.text)
            example = client.get('/api/cases').json()['alert_example']
            item = example['alerts'][0]
            item['annotations']['description'] = 'UNREVIEWED_ALERT_TEXT'
            item['generatorURL'] = 'https://outside.invalid/ignored'
            requests.clear()
            refused = client.post('/api/alert-proposals', json=example)
            self.assertEqual(refused.status_code, 422, refused.text)
            self.assertNotIn('proposal_id', refused.json())
            self.assertEqual(len(requests), 1)
            sent = json.dumps(requests[0][1]['messages'])
            self.assertIn('activation-nova', sent)
            self.assertNotIn('UNREVIEWED_ALERT_TEXT', sent)
            self.assertNotIn('outside.invalid', sent)
            self.assertNotIn(item['fingerprint'], sent)
            self.assertEqual(client.post('/api/trials', json={'approval_id': locked.json()['approval_id']}).status_code, 409)

    def test_malformed_or_held_model_selections_do_not_become_proposals(self):
        for content in ('not a JSON proposal', selection(action='hold'), selection(command='not allowed')):
            with self.subTest(content=content), completion_fixture(content) as (port, _), console(port) as client:
                response = client.post('/api/proposals', json={'case_id': 'archive'})
                self.assertEqual(response.status_code, 422, response.text)
                self.assertNotIn('proposal_id', response.json())

    def test_unavailable_model_returns_explicit_error_not_a_guided_proposal(self):
        with socket() as held_port:
            held_port.bind(('127.0.0.1', 0))
            with console(held_port.getsockname()[1]) as client:
                response = client.post('/api/proposals', json={'case_id': 'archive'})
                self.assertEqual(response.status_code, 503, response.text)
                self.assertNotIn('proposal_id', response.json())
