"""Version single-source-of-truth guard (issue #40).

The repo-root ``VERSION`` file is the one authoritative app version:
the backend updater reads it for ``current_version`` (and compares it
against ``origin/<branch>:VERSION`` for ``latest_version``), and the
frontend build injects it as ``__APP_VERSION__`` via ``vite.config.js``.
``frontend/package.json`` (and its lockfile) merely mirror it for npm
tooling — they once drifted to 3.0.1 while the app was at 3.5.1, which
is why these tests exist: bump ``VERSION`` and ``package.json``
together, or this suite fails. The browser-extension manifests are
deliberately NOT covered: they version independently (1.1.x line).
"""

import json
from pathlib import Path

from django.test import SimpleTestCase

REPO_ROOT = Path(__file__).resolve().parents[3]
FRONTEND_DIR = REPO_ROOT / 'frontend'


def _authoritative_version():
    return (REPO_ROOT / 'VERSION').read_text(encoding='utf-8').strip()


class VersionConsistencyTests(SimpleTestCase):
    def setUp(self):
        if not (FRONTEND_DIR / 'package.json').is_file():
            self.skipTest(
                'frontend/package.json not present in this checkout; '
                'version consistency is only checked on a full repo tree'
            )

    def test_package_json_matches_version_file(self):
        expected = _authoritative_version()
        package = json.loads(
            (FRONTEND_DIR / 'package.json').read_text(encoding='utf-8')
        )
        self.assertEqual(
            package.get('version'),
            expected,
            'Version drift: frontend/package.json declares '
            f"{package.get('version')!r} but the authoritative VERSION "
            f'file declares {expected!r}. Bump both together — VERSION '
            'is the single source of truth (see README "Versioning").',
        )

    def test_package_lock_matches_version_file(self):
        expected = _authoritative_version()
        lock = json.loads(
            (FRONTEND_DIR / 'package-lock.json').read_text(encoding='utf-8')
        )
        copies = {
            'package-lock.json "version"': lock.get('version'),
            'package-lock.json packages[""] "version"': lock.get(
                'packages', {}
            )
            .get('', {})
            .get('version'),
        }
        for label, value in copies.items():
            self.assertEqual(
                value,
                expected,
                f'Version drift: {label} declares {value!r} but the '
                f'authoritative VERSION file declares {expected!r}. '
                'Regenerate the lockfile (npm install) after bumping '
                'package.json so all copies stay in sync.',
            )
