import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[1] / 'scripts/discovery'


def module():
    spec = importlib.util.spec_from_file_location('discovery_model', HERE / 'model.py')
    assert spec is not None and spec.loader is not None
    answer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(answer)
    return answer


class FreshDiscoveryTests(unittest.TestCase):
    def test_discovery_delta_uses_live_catalog_and_not_oracle(self):
        m = module()
        first = {'routes': {'common': '/ready'}, 'catalog': {'tools': [{'name': 'common'}]}}
        second = {'routes': {'common': '/ready', 'newly_seen': '/observations'},
                  'catalog': {'tools': [{'name': 'common'}, {'name': 'newly_seen'}]}}
        self.assertEqual(m.select(first, second), {'tool': 'newly_seen', 'path': '/observations'})
        self.assertIsNone(m.select(first, first))
        second['routes']['ambiguous'] = '/ambiguous'
        second['catalog']['tools'].append({'name': 'ambiguous'})
        with self.assertRaisesRegex(ValueError, 'exactly one'):
            m.select(first, second)

    def test_duplicate_path_or_tool_is_not_a_candidate(self):
        m = module()
        parent = {'routes': {}, 'catalog': {'tools': []}}
        names = [{'name': 'first'}, {'name': 'second'}]
        duplicate_path = {'routes': {'first': '/new', 'second': '/new'}, 'catalog': {'tools': names}}
        duplicate_name = {'routes': {'first': '/new'}, 'catalog': {'tools': [names[0], names[0]]}}
        for seal in (duplicate_path, duplicate_name):
            with self.assertRaisesRegex(ValueError, 'Duplicate'):
                m.select(parent, seal)

    def test_operation_independent_fixture_and_readonly_counts(self):
        m = module()
        app = json.loads((HERE / 'examples/parrottasks.json').read_bytes())
        oracle = json.loads((HERE / 'examples/parrottasks-oracle.json').read_bytes())
        independent = json.loads((HERE / 'examples/parrottasks.json').read_bytes())
        independent['fixture']['recordings']['columns'].reverse()
        self.assertNotEqual(m.digest(independent), m.digest(app))
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / 'fixture.db'
            m.seed(db, app['fixture'])
            before = db.read_bytes()
            self.assertEqual(m.counts(db, oracle['counts']), oracle['fixture_counts'])
            self.assertEqual(before, db.read_bytes())
            with self.assertRaisesRegex(ValueError, 'identifier'):
                m.counts(db, {'bad': 'tasks; SELECT 1'})

    def test_module_target_is_data_not_arbitrary_shell(self):
        m = module()
        app = json.loads((HERE / 'examples/parrottasks.json').read_bytes())
        self.assertEqual(m.validate_app(app), app)
        app['launch']['target'] = 'app.main:app;sh'
        with self.assertRaisesRegex(ValueError, 'launch'):
            m.validate_app(app)


if __name__ == '__main__':
    unittest.main()
