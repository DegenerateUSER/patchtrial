"""Keep source issue numbers and distinguish reviewed Linux controls in history."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from patchtrial.pr_review import LINUX_RUN_SCHEMA
from patchtrial.team_store import TeamStore


class TeamHistoryTests(unittest.TestCase):
    def test_linux_controls_are_visible_without_changing_source_numbers_or_legacy_rows(self):
        legacy = 'patchtrial-team-run/v1'
        rows = (
            (legacy, 'datasette-1681', 1, None, 'VERIFIED', 'LEGACY_RESULT'),
            (legacy, 'kanboard-5376', 2, None, 'VERIFIED', 'LEGACY_RESULT'),
            (LINUX_RUN_SCHEMA, 'datasette-1980', 1980, 'fix', 'VERIFIED', 'REFERENCE_RESTORED_EXPECTED_OUTCOME'),
            (LINUX_RUN_SCHEMA, 'kanboard-5376', 2, 'noop', 'HOLD', 'REFERENCE_OUTCOME_MISMATCH'),
            (LINUX_RUN_SCHEMA, 'kanboard-5376', 2, 'fix', 'HOLD', 'STALE_SYNAPSE_CATALOG'),
        )
        with TemporaryDirectory() as folder:
            os.chmod(folder, 0o700)
            store = TeamStore(Path(folder), 'qa', 'team/tracker', 123)
            with store.open():
                for index, (schema, case, source, candidate, status, reason) in enumerate(rows, 1):
                    run_id = f'{index:032x}'
                    review = {'case_id': case, 'candidate': candidate}
                    issue = {'number': source}
                    approval = {'approval_id': run_id, 'operator': 'reviewer'}
                    record = {'run_id': run_id, 'schema': schema, 'case': {'id': case}, 'source': issue,
                              'review': review, 'approval': approval, 'status': 'RUNNING', 'started_at': 'started'}
                    store.approve_team(approval, issue, review)
                    store.start_team(record)
                    store.finish(record, result={'run_id': run_id, 'status': status, 'reason': reason})
                before = {f'{i:032x}': store.get(f'{i:032x}') for i in range(1, 6)}
                recent = store.recent()
                self.assertEqual({run_id: store.get(run_id) for run_id in before}, before)
        self.assertEqual([(row['issue_number'], row.get('case_id'), row.get('control')) for row in recent], [
            (2, 'kanboard-5376', 'stale'), (2, 'kanboard-5376', 'noop'), (1980, 'datasette-1980', 'fix'),
            (2, None, None), (1, None, None),
        ])
        for row in recent[-2:]:
            self.assertEqual(set(row), {'run_id', 'issue_number', 'status', 'started_at'})
