#!/usr/bin/env python3
"""Update the Emoj release commit, source manifest and npm lock together."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.request

import yaml

ROOT = Path(__file__).resolve().parents[1]
RECIPE = Path('snap/snapcraft.yaml')
LOCK = Path('snap/local/package-lock.json')
SOURCE = Path('snap/local/upstream.json')
REPOSITORY = 'sindresorhus/emoj'
URL = f'https://github.com/{REPOSITORY}.git'


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d+\.\d+\.\d+', value):
        raise ValueError('Expected an X.Y.Z release version')
    return tuple(map(int, value.split('.')))


def validate(recipe, source, lock):
    part = recipe['parts']['emoj']
    package = source['package']
    value = recipe['version']
    version(value)
    if recipe['name'] != 'emoj' or part['source'] != URL or part['source-type'] != 'git':
        raise ValueError('Unexpected source repository')
    if any(key in part for key in ('source-tag', 'source-branch')):
        raise ValueError('Expected only an immutable source commit')
    if not re.fullmatch(r'[0-9a-f]{40}', part['source-commit']):
        raise ValueError('Expected a full source commit')
    if source['repository'] != REPOSITORY or source['commit'] != part['source-commit'] or source['tag'] != 'v' + value:
        raise ValueError('Recipe and resolved source identity disagree')
    if package['name'] != 'emoj' or package['version'] != value:
        raise ValueError('Upstream package does not match the declared version')
    if lock.get('lockfileVersion') != 3 or lock.get('name') != 'emoj' or lock.get('version') != value:
        raise ValueError('Lock does not match the release')
    locked = lock['packages']['']
    for key in ('name', 'version', 'dependencies', 'devDependencies', 'optionalDependencies', 'engines'):
        if locked.get(key) != package.get(key):
            raise ValueError(f'Lock does not match upstream package field {key}')
    bins = package.get('bin', {})
    if isinstance(bins, str):
        bins = {'emoj': bins}
    if locked.get('bin', {}) != {name: path.removeprefix('./') for name, path in bins.items()}:
        raise ValueError('Lock does not match upstream executable paths')
    for path, item in lock['packages'].items():
        if not path:
            continue
        if item.get('link') or not item.get('resolved', '').startswith('https://registry.npmjs.org/'):
            raise ValueError(f'Unreviewed dependency source: {path}')
        integrity = item.get('integrity', '')
        if not integrity.startswith('sha512-'):
            raise ValueError(f'Missing SHA-512 dependency integrity: {path}')
        if len(base64.b64decode(integrity[7:], validate=True)) != 64:
            raise ValueError(f'Invalid dependency integrity: {path}')
    return value


def check(root, source_manifest=None):
    recipe = yaml.safe_load((root / RECIPE).read_text())
    source = json.loads((root / SOURCE).read_text())
    lock = json.loads((root / LOCK).read_text())
    value = validate(recipe, source, lock)
    if source_manifest and json.loads(source_manifest.read_text()) != source['package']:
        raise ValueError('Fetched source package.json differs from the reviewed source manifest')
    return recipe, source, lock, value


def run(command, cwd):
    try:
        return subprocess.check_output(command, cwd=cwd, text=True, stderr=subprocess.PIPE).strip()
    except subprocess.CalledProcessError as error:
        detail = error.stderr or '(no stderr)'
        # Keep useful git/npm diagnostics without exposing credentials in CI.
        secrets = {secret for name, secret in os.environ.items()
                   if secret and any(word in name.upper() for word in ('TOKEN', 'PASSWORD', 'SECRET'))}
        for secret in sorted(secrets, key=len, reverse=True):
            detail = detail.replace(secret, '[redacted]')
        detail = re.sub(r'(https?://)[^\s/@]+(?::[^\s/@]*)?@', r'\1[redacted]@', detail)
        # Query strings can carry credentials unknown to this environment,
        # including provider-specific or percent-encoded parameter names.
        detail = re.sub(r'(https?://[^\s?#]+)\?[^\s]*', r'\1?[redacted]', detail)
        raise RuntimeError(f'{Path(command[0]).name} failed (exit {error.returncode}): {detail[-4000:]}') from None


def resolve_source(tag, directory):
    if not tag.startswith('v'):
        raise ValueError('Expected a vX.Y.Z release tag')
    version(tag[1:])
    run(['git', 'init', '--quiet', str(directory)], ROOT)
    run(['git', 'fetch', '--quiet', '--depth=1', URL, 'refs/tags/' + tag], directory)
    commit = run(['git', 'rev-parse', 'FETCH_HEAD^{commit}'], directory)
    package = json.loads(run(['git', 'show', commit + ':package.json'], directory))
    if package['name'] != 'emoj' or package['version'] != tag[1:]:
        raise ValueError('Release tag and source package version disagree')
    return {'repository': REPOSITORY, 'tag': tag, 'commit': commit, 'package': package}


def generate_lock(package, directory, node_version):
    actual_node = run(['node', '--version'], directory).removeprefix('v')
    expected_node = node_version.split('.')
    if actual_node.split('.')[:len(expected_node)] != expected_node:
        raise ValueError('Use a Node version matching the reviewed recipe')
    # Resolve only registry version ranges; do not run lifecycle scripts or allow
    # git/file/workspace dependencies to introduce a second source mechanism.
    for key in ('dependencies', 'devDependencies', 'optionalDependencies'):
        for name, constraint in package.get(key, {}).items():
            if not re.fullmatch(r'[~^]?\d+(?:\.\d+){0,2}', constraint):
                raise ValueError(f'Review unsupported dependency constraint: {name}={constraint}')
    if package.get('workspaces') or package.get('overrides'):
        raise ValueError('Review workspace/override dependency resolution explicitly')
    (directory / 'package.json').write_text(json.dumps(package, indent=2) + '\n')
    run(['npm', 'install', '--package-lock-only', '--ignore-scripts', '--include=dev',
         '--lockfile-version=3', '--registry=https://registry.npmjs.org/', '--no-audit', '--no-fund'], directory)
    return (directory / 'package-lock.json').read_bytes()


def update(root, tag):
    recipe, previous, _, current = check(root)
    version(tag.removeprefix('v'))
    if version(tag.removeprefix('v')) < version(current):
        raise ValueError('Refusing an application downgrade')
    originals = {path: (root / path).read_bytes() for path in (RECIPE, SOURCE, LOCK)}
    with tempfile.TemporaryDirectory(prefix='emoj-update-') as temporary:
        directory = Path(temporary)
        source = resolve_source(tag, directory / 'git')
        if tag == previous['tag']:
            if source != previous:
                raise ValueError('The already reviewed release tag or manifest changed')
            print(f'{tag} source and lock are current; retaining existing dependency bytes')
            return
        package_dir = directory / 'package'
        package_dir.mkdir()
        lock_bytes = generate_lock(source['package'], package_dir, recipe['parts']['emoj']['npm-node-version'])
        text = originals[RECIPE].decode()
        text, version_count = re.subn(r"^version: '[^']+'$", f"version: '{tag[1:]}'", text, flags=re.M)
        text, commit_count = re.subn(r'^    source-commit: [0-9a-f]{40}$',
                                    '    source-commit: ' + source['commit'], text, flags=re.M)
        if version_count != 1 or commit_count != 1:
            raise ValueError('Recipe no longer has the reviewed version/commit layout')
        validate(yaml.safe_load(text), source, json.loads(lock_bytes))
        replacements = {RECIPE: text.encode(), SOURCE: (json.dumps(source, indent=2) + '\n').encode(), LOCK: lock_bytes}
        if any((root / path).read_bytes() != old for path, old in originals.items()):
            raise ValueError('Files changed while resolving the update')
        # Nothing is written until the complete update validates. If an I/O
        # failure interrupts replacement, restore the original reviewable set.
        try:
            for path, data in replacements.items():
                (root / path).write_bytes(data)
        except OSError:
            for path, data in originals.items():
                (root / path).write_bytes(data)
            raise
    print(f"Prepared {tag} at {source['commit']} with matching dependency lock")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tag', nargs='?', help='vX.Y.Z or latest; omit for offline checks')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--source-manifest', type=Path)
    args = parser.parse_args()
    if not args.tag:
        _, _, _, value = check(args.root, args.source_manifest)
        print(f'Validated Emoj {value} source/version/lock identity')
        return
    tag = args.tag
    if tag == 'latest':
        request = urllib.request.Request(f'https://api.github.com/repos/{REPOSITORY}/releases/latest',
                                         headers={'User-Agent': 'emoj-snap-updater'})
        token = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
        if token:
            # Authenticate discovery without forwarding the token on redirects.
            request.add_unredirected_header('Authorization', 'Bearer ' + token)
        with urllib.request.urlopen(request, timeout=30) as response:
            release = json.load(response)
        if release.get('draft') or release.get('prerelease'):
            raise ValueError('Expected a published stable release')
        tag = release['tag_name']
    update(args.root, tag)


if __name__ == '__main__':
    main()
