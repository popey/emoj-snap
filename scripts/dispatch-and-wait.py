#!/usr/bin/env python3
"""Dispatch strict CI once, then require a successful run for the PR commit."""
import json
import os
import re
import subprocess
import time

BRANCH = 'update-emoj-source'
WORKFLOW = 'test-snap-can-build.yml'


def api(path, method='GET', fields=None):
    command = ['gh', 'api', '--method', method, path]
    for key, value in (fields or {}).items():
        command += ['-f', f'{key}={value}']
    try:
        result = subprocess.run(command, text=True, capture_output=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'GitHub API {method} timed out; inspect the Actions run before retrying') from None
    if result.returncode:
        # Do not expose authenticated CLI diagnostics or retry ambiguous POSTs.
        raise RuntimeError(f'GitHub API {method} failed (exit {result.returncode}); inspect the Actions run before retrying')
    return json.loads(result.stdout) if result.stdout.strip() else None


def dispatch_and_wait(repository, expected, timeout=5400):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
        raise ValueError('Expected owner/repository')
    if not re.fullmatch(r'[0-9a-f]{40}', expected):
        raise ValueError('Expected full PR head SHA')
    prefix = f'repos/{repository}'
    runs_path = f'{prefix}/actions/workflows/{WORKFLOW}/runs?branch={BRANCH}&event=workflow_dispatch&per_page=100'

    def check_branch():
        if api(f'{prefix}/git/ref/heads/{BRANCH}')['object']['sha'] != expected:
            raise RuntimeError('PR branch moved; refusing to validate a different commit')

    check_branch()
    previous = {run['id'] for run in api(runs_path)['workflow_runs']}
    check_branch()
    deadline = time.monotonic() + timeout
    discovery_deadline = min(deadline, time.monotonic() + 180)
    api(f'{prefix}/actions/workflows/{WORKFLOW}/dispatches', 'POST', {'ref': BRANCH})
    run_id = None
    while time.monotonic() < deadline:
        check_branch()
        # Never select an old run or guess between concurrent matching runs.
        matches = [run for run in api(runs_path)['workflow_runs']
                   if run['id'] not in previous and run['head_sha'] == expected
                   and run['head_branch'] == BRANCH and run['event'] == 'workflow_dispatch']
        if len(matches) > 1:
            raise RuntimeError('Multiple matching CI runs; cannot identify this dispatch uniquely')
        if matches:
            if run_id is not None and run_id != matches[0]['id']:
                raise RuntimeError('Matching run changed while waiting')
            run_id = matches[0]['id']
        if run_id is None:
            if time.monotonic() >= discovery_deadline:
                raise RuntimeError('Dispatched run did not appear for the expected commit')
        else:
            run = api(f'{prefix}/actions/runs/{run_id}')
            if (run['head_sha'], run['head_branch'], run['event']) != (expected, BRANCH, 'workflow_dispatch'):
                raise RuntimeError('Dispatched run identity changed')
            if run['status'] == 'completed':
                check_branch()
                url = f'https://github.com/{repository}/actions/runs/{run_id}'
                if run['conclusion'] != 'success':
                    raise RuntimeError(f'Strict CI concluded {run["conclusion"]}: {url}')
                print(f'Strict CI passed for {expected}: {url}', flush=True)
                return run_id
        time.sleep(15)
    raise RuntimeError('Timed out waiting for strict CI; no successful validation recorded')


if __name__ == '__main__':
    dispatch_and_wait(os.environ['GITHUB_REPOSITORY'], os.environ['EXPECTED_HEAD'])
