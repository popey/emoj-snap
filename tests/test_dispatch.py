import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('dispatch', Path(__file__).resolve().parents[1] / 'scripts/dispatch-and-wait.py')
dispatch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dispatch)
HEAD = 'a' * 40


class DispatchTest(unittest.TestCase):
    def setUp(self):
        self.clock = 0
        self.posts = 0
        self.polls = 0
        self.branch = HEAD
        self.conclusion = 'success'
        self.run_head = HEAD
        self.ambiguous = False
        self.no_run = False
        self.post_error = False
        self.move_branch = False
        self.detail_head = HEAD
        self.observed = []

    def sleep(self, seconds):
        self.clock += seconds

    def run_record(self, number):
        return dict(id=number, head_sha=self.run_head, head_branch=dispatch.BRANCH,
                    event='workflow_dispatch', status='in_progress', conclusion=None)

    def api(self, path, method='GET', fields=None):
        if '/git/ref/' in path:
            return {'object': {'sha': self.branch}}
        if method == 'POST':
            self.posts += 1
            self.assertEqual(fields, {'ref': dispatch.BRANCH})
            if self.post_error:
                raise RuntimeError('ambiguous request failure')
            if self.move_branch:
                self.branch = 'b' * 40
            return None
        if '/runs?' in path:
            records = [self.run_record(1)]  # old successful/active runs cannot count
            if self.posts and not self.no_run:
                records.append(self.run_record(2))
                if self.ambiguous:
                    records.append(self.run_record(3))
            return {'workflow_runs': records}
        if path.endswith('/runs/2'):
            self.polls += 1
            self.observed.append(2)
            return dict(self.run_record(2), head_sha=self.detail_head,
                        status='completed' if self.polls >= 2 else 'in_progress',
                        conclusion=self.conclusion)
        raise AssertionError(path)

    def execute(self, timeout=200):
        with patch.object(dispatch, 'api', side_effect=self.api), \
                patch.object(dispatch.time, 'monotonic', side_effect=lambda: self.clock), \
                patch.object(dispatch.time, 'sleep', side_effect=self.sleep):
            return dispatch.dispatch_and_wait('owner/repo', HEAD, timeout)

    def test_waits_for_new_matching_run_to_complete(self):
        self.assertEqual(self.execute(), 2)
        self.assertEqual(self.posts, 1)
        self.assertEqual(self.polls, 2)
        self.assertGreater(self.clock, 0)

    def test_unsuccessful_conclusions_fail(self):
        for conclusion in ('failure', 'cancelled', 'timed_out', 'skipped', None):
            with self.subTest(conclusion=conclusion):
                self.setUp()
                self.conclusion = conclusion
                with self.assertRaisesRegex(RuntimeError, 'concluded'):
                    self.execute()

    def test_wrong_commit_or_missing_run_times_out(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                self.setUp()
                self.no_run = missing
                self.run_head = 'b' * 40
                with self.assertRaisesRegex(RuntimeError, 'did not appear'):
                    self.execute()
                self.assertEqual(self.polls, 0)
                self.assertEqual(self.posts, 1)

    def test_ambiguous_runs_fail(self):
        self.ambiguous = True
        with self.assertRaisesRegex(RuntimeError, 'Multiple'):
            self.execute()

    def test_branch_move_before_or_after_dispatch_fails(self):
        self.branch = 'b' * 40
        with self.assertRaisesRegex(RuntimeError, 'branch moved'):
            self.execute()
        self.assertEqual(self.posts, 0)
        self.branch = HEAD
        self.move_branch = True
        with self.assertRaisesRegex(RuntimeError, 'branch moved'):
            self.execute()
        self.assertEqual(self.posts, 1)

    def test_run_detail_identity_is_rechecked(self):
        self.detail_head = 'b' * 40
        with self.assertRaisesRegex(RuntimeError, 'identity changed'):
            self.execute()

    def test_post_failure_is_never_retried(self):
        self.post_error = True
        with self.assertRaisesRegex(RuntimeError, 'ambiguous request'):
            self.execute()
        self.assertEqual(self.posts, 1)

    def test_api_timeout_warns_about_ambiguous_dispatch_without_retry(self):
        with patch.object(dispatch.subprocess, 'run', side_effect=dispatch.subprocess.TimeoutExpired(['gh'], 60)) as run:
            with self.assertRaisesRegex(RuntimeError, 'POST timed out; inspect the Actions run before retrying'):
                dispatch.api('repos/owner/repo/actions/workflows/test.yml/dispatches', 'POST', {'ref': 'branch'})
            self.assertEqual(run.call_count, 1)

    def test_overall_deadline_fails(self):
        with self.assertRaisesRegex(RuntimeError, 'Timed out'):
            self.execute(timeout=10)


if __name__ == '__main__':
    unittest.main()
