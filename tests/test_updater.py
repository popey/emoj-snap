import copy
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('updater', ROOT / 'scripts/update-source.py')
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)


class ReleaseDiscoveryTest(unittest.TestCase):
    def test_discovery_authenticates_but_redirects_do_not_receive_token(self):
        for name in ('GH_TOKEN', 'GITHUB_TOKEN'):
            with self.subTest(name=name), patch.dict(updater.os.environ, {name: 'test-token'}, clear=True):
                with patch('sys.argv', ['update-source.py', 'latest']), patch.object(updater, 'update') as update:
                    with patch.object(updater.urllib.request, 'urlopen', return_value=io.StringIO('{"tag_name":"v4.2.0"}')) as fetch:
                        updater.main()
                request = fetch.call_args.args[0]
                self.assertEqual(request.full_url, 'https://api.github.com/repos/sindresorhus/emoj/releases/latest')
                self.assertEqual(request.get_header('Authorization'), 'Bearer test-token')
                redirect = updater.urllib.request.HTTPRedirectHandler().redirect_request(
                    request, None, 302, 'Found', {}, 'https://elsewhere.invalid/release')
                self.assertIsNone(redirect.get_header('Authorization'))
                update.assert_called_once_with(ROOT, 'v4.2.0')

    def test_discovery_failure_does_not_update_source(self):
        error = urllib.error.HTTPError('https://api.github.com/repos/sindresorhus/emoj/releases/latest', 403, 'rate limit exceeded', {}, None)
        with patch('sys.argv', ['update-source.py', 'latest']), patch.object(updater, 'update') as update:
            with patch.object(updater.urllib.request, 'urlopen', side_effect=error), self.assertRaises(urllib.error.HTTPError):
                updater.main()
        update.assert_not_called()


class UpdaterTest(unittest.TestCase):
    def test_overlapping_secrets_and_url_queries_are_redacted(self):
        error = subprocess.CalledProcessError(1, ['git'], stderr='short-long-tail short https://host.invalid/repo?token=unknown-secret&other=value https://host.invalid/?%74oken=encoded-secret')
        with patch.object(updater.subprocess, 'check_output', side_effect=error), patch.dict(updater.os.environ, {'FIRST_TOKEN': 'short', 'SECOND_TOKEN': 'short-long-tail'}):
            with self.assertRaises(RuntimeError) as caught:
                updater.run(['git', 'fetch'], ROOT)
        message = str(caught.exception)
        for secret in ('short', 'long-tail', 'unknown-secret', 'encoded-secret', 'other=value'):
            self.assertNotIn(secret, message)
        self.assertIn('https://host.invalid/repo?[redacted]', message)

    def test_command_failure_preserves_bounded_redacted_stderr(self):
        error = subprocess.CalledProcessError(42, ['npm'], stderr='x' * 5000 + '\nregistry unavailable token-value https://user:password@host.invalid/')
        with patch.object(updater.subprocess, 'check_output', side_effect=error), patch.dict(updater.os.environ, {'GH_TOKEN': 'token-value'}):
            with self.assertRaises(RuntimeError) as caught:
                updater.run(['npm', 'install'], ROOT)
        message = str(caught.exception)
        self.assertIn('registry unavailable', message)
        self.assertIn('exit 42', message)
        self.assertNotIn('token-value', message)
        self.assertNotIn('user:password', message)
        self.assertLess(len(message), 4100)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.originals = {}
        for path in (updater.RECIPE, updater.SOURCE, updater.LOCK):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / path, self.root / path)
            self.originals[path] = (self.root / path).read_bytes()
        self.recipe, self.source, self.lock, self.value = updater.check(self.root)

    def unchanged(self):
        for path, data in self.originals.items():
            self.assertEqual((self.root / path).read_bytes(), data)

    def new_release(self):
        source = copy.deepcopy(self.source)
        source.update(tag='v99.0.0', commit='b' * 40)
        source['package']['version'] = '99.0.0'
        lock = copy.deepcopy(self.lock)
        lock['version'] = lock['packages']['']['version'] = '99.0.0'
        return source, json.dumps(lock).encode()

    def test_version_only_commit_only_and_dependency_mismatches_fail(self):
        for changed in ('version', 'commit', 'dependencies', 'source_manifest'):
            recipe, source, lock = copy.deepcopy((self.recipe, self.source, self.lock))
            if changed == 'version':
                recipe['version'] = '99.0.0'
            elif changed == 'commit':
                recipe['parts']['emoj']['source-commit'] = 'a' * 40
            elif changed == 'dependencies':
                lock['packages']['']['dependencies']['react'] = '^99.0.0'
            else:
                source['package']['version'] = '99.0.0'
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                updater.validate(recipe, source, lock)

    def test_fetched_source_manifest_must_equal_reviewed_source(self):
        manifest = self.root / 'package.json'
        manifest.write_text(json.dumps(self.source['package']))
        updater.check(self.root, manifest)
        altered = copy.deepcopy(self.source['package'])
        altered['scripts']['build'] = 'unexpected command'
        manifest.write_text(json.dumps(altered))
        with self.assertRaises(ValueError):
            updater.check(self.root, manifest)

    def test_dependency_integrity_and_registry_are_required(self):
        path = next(p for p in self.lock['packages'] if p)
        for key, value in [('resolved', 'https://elsewhere.invalid/a.tgz'), ('integrity', 'sha512-invalid'), ('link', True)]:
            lock = copy.deepcopy(self.lock)
            lock['packages'][path][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                updater.validate(self.recipe, self.source, lock)

    def test_unchanged_release_preserves_every_byte_without_npm(self):
        with patch.object(updater, 'resolve_source', return_value=self.source), patch.object(updater, 'generate_lock') as generate:
            updater.update(self.root, self.source['tag'])
            generate.assert_not_called()
        self.unchanged()

    def test_moved_tag_and_downgrade_do_not_modify_files(self):
        changed = dict(self.source, commit='a' * 40)
        with patch.object(updater, 'resolve_source', return_value=changed):
            with self.assertRaises(ValueError):
                updater.update(self.root, self.source['tag'])
        with self.assertRaises(ValueError):
            updater.update(self.root, 'v0.0.0')
        self.unchanged()

    def test_lock_failure_leaves_source_recipe_and_lock_untouched(self):
        source, _ = self.new_release()
        with patch.object(updater, 'resolve_source', return_value=source), patch.object(updater, 'generate_lock', side_effect=RuntimeError('npm failed')):
            with self.assertRaises(RuntimeError):
                updater.update(self.root, 'v99.0.0')
        self.unchanged()

    def test_success_updates_the_coupled_source_version_and_lock(self):
        source, lock = self.new_release()
        with patch.object(updater, 'resolve_source', return_value=source), patch.object(updater, 'generate_lock', return_value=lock):
            updater.update(self.root, 'v99.0.0')
        recipe, actual, _, value = updater.check(self.root)
        self.assertEqual(value, '99.0.0')
        self.assertEqual(actual, source)
        self.assertEqual(recipe['parts']['emoj']['npm-node-version'], self.recipe['parts']['emoj']['npm-node-version'])

    def test_generation_disables_scripts_and_rejects_unreviewed_sources(self):
        def command(args, cwd):
            if args[0] == 'node':
                return 'v22.23.1'
            self.assertIn('--ignore-scripts', args)
            self.assertIn('--package-lock-only', args)
            (cwd / 'package-lock.json').write_text(json.dumps(self.lock))
            return ''
        with patch.object(updater, 'run', side_effect=command):
            updater.generate_lock(self.source['package'], self.root, '22.23.1')
            updater.generate_lock(self.source['package'], self.root, '22')
            for mismatch in ('2', '24', '22.23.2'):
                with self.assertRaises(ValueError):
                    updater.generate_lock(self.source['package'], self.root, mismatch)
            package = copy.deepcopy(self.source['package'])
            package['dependencies']['react'] = 'git+https://example.com/repo'
            with self.assertRaises(ValueError):
                updater.generate_lock(package, self.root, '22.23.1')


if __name__ == '__main__':
    unittest.main()
