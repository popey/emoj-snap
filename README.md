# emoj-snap
[![emoj](https://github.com/popey/emoj-snap/actions/workflows/test-snap-can-build.yml/badge.svg)](https://github.com/popey/emoj-snap/actions)

[![emoj](https://snapcraft.io/emoj/badge.svg)](https://snapcraft.io/emoj)
[![emoj](https://snapcraft.io/emoj/trending.svg?name=0)](https://snapcraft.io/emoj)

![Alt](https://repobeats.axiom.co/api/embed/a0329e3d41806b69daa60b12fe80a26c44c372fb.svg "Repobeats analytics image")

Find and display emoji in your terminal:

![image](https://github.com/popey/emoj-snap/assets/1841272/8cde5362-1750-4714-9939-c324f95c57c1)


[![Get it from the Snap Store](https://snapcraft.io/static/images/badges/en/snap-store-white.svg)](https://snapcraft.io/emoj)

## Updating the source and dependencies

With Python 3, PyYAML, git, and Node matching the major version in the recipe:

```sh
python3 scripts/update-source.py             # Offline identity checks
python3 scripts/update-source.py latest      # Prepare a new release
python3 -m unittest discover -s tests -v
```

The updater resolves a release tag to its immutable commit and prepares the snap
version, `snap/local/upstream.json` package manifest and npm lockfile together.
It rejects version/source mismatches, moved tags, downgrades and unreviewed
dependency sources. An unchanged release keeps the current lockfile bytes. npm
lock generation disables lifecycle scripts; the build checks its fetched
`package.json` against the reviewed manifest before using `npm ci` and compiling.

The scheduled workflow creates a PR, dispatches strict installed CI once, and
waits up to 90 minutes for a successful run on that exact PR commit. It rejects
moved branches, ambiguous runs, failures and timeouts. Review the source/dependency diff and exact-head test result before
merging. It does not merge or publish. Stable promotion remains manual.
