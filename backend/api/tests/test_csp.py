"""CSP header on the SPA documents served by core.asgi (issue #44).

The single-process production app serves the built frontend through
WhiteNoise, outside Django's middleware stack, so these tests exercise
the real WSGI app (``core.asgi.build_frontend_app``) against a minimal
throwaway ``dist`` and assert the header contract for each CSP_MODE.
"""

import io
import tempfile
from pathlib import Path

from django.test import SimpleTestCase, override_settings

from core.asgi import build_frontend_app
from core.csp import CSP_POLICY, csp_header


def _call_wsgi(app, path):
    captured = {}

    def start_response(status, headers, exc_info=None):
        captured['status'] = status
        captured['headers'] = dict(headers)

    environ = {
        'REQUEST_METHOD': 'GET',
        'PATH_INFO': path,
        'SCRIPT_NAME': '',
        'SERVER_NAME': 'testserver',
        'SERVER_PORT': '80',
        'HTTP_HOST': 'testserver',
        'wsgi.input': io.BytesIO(b''),
        'wsgi.errors': io.StringIO(),
        'wsgi.version': (1, 0),
        'wsgi.multithread': False,
        'wsgi.multiprocess': False,
        'wsgi.run_once': True,
        'wsgi.url_scheme': 'http',
    }
    body = b''.join(app(environ, start_response))
    return captured['status'], captured['headers'], body


class CspHeaderTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._tmp = tempfile.TemporaryDirectory()
        dist = Path(cls._tmp.name)
        (dist / 'index.html').write_text(
            '<!doctype html><html><body>app shell</body></html>',
            encoding='utf-8',
        )
        (dist / 'assets').mkdir()
        (dist / 'assets' / 'app.js').write_text('console.log(1)', encoding='utf-8')
        cls.app = staticmethod(build_frontend_app(dist))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()
        super().tearDownClass()

    def test_document_gets_report_only_header_by_default(self):
        status, headers, _ = _call_wsgi(self.app, '/')
        self.assertTrue(status.startswith('200'))
        self.assertEqual(
            headers.get('Content-Security-Policy-Report-Only'), CSP_POLICY
        )
        self.assertNotIn('Content-Security-Policy', headers)

    def test_spa_fallback_document_gets_the_header(self):
        status, headers, _ = _call_wsgi(self.app, '/invoices/3')
        self.assertTrue(status.startswith('200'))
        self.assertEqual(
            headers.get('Content-Security-Policy-Report-Only'), CSP_POLICY
        )

    def test_assets_get_no_csp_header(self):
        status, headers, _ = _call_wsgi(self.app, '/assets/app.js')
        self.assertTrue(status.startswith('200'))
        self.assertNotIn('Content-Security-Policy-Report-Only', headers)
        self.assertNotIn('Content-Security-Policy', headers)

    def test_policy_shape(self):
        # Scripts stay strict (no unsafe-inline/eval — index.html has no
        # inline scripts), plugins are off, and the app may only frame
        # itself; blob: is present where the UI genuinely uses it.
        self.assertIn("default-src 'self'", CSP_POLICY)
        self.assertIn("script-src 'self'", CSP_POLICY)
        self.assertNotIn('unsafe-eval', CSP_POLICY)
        script_src = next(
            part for part in CSP_POLICY.split('; ')
            if part.startswith('script-src')
        )
        self.assertNotIn('unsafe-inline', script_src)
        self.assertIn("object-src 'none'", CSP_POLICY)
        self.assertIn("frame-ancestors 'self'", CSP_POLICY)
        self.assertIn('blob:', CSP_POLICY)

    @override_settings(CSP_MODE='enforce')
    def test_enforce_mode_sends_the_blocking_header(self):
        status, headers, _ = _call_wsgi(self.app, '/')
        self.assertTrue(status.startswith('200'))
        self.assertEqual(headers.get('Content-Security-Policy'), CSP_POLICY)
        self.assertNotIn('Content-Security-Policy-Report-Only', headers)

    @override_settings(CSP_MODE='off')
    def test_off_mode_sends_no_header(self):
        status, headers, _ = _call_wsgi(self.app, '/')
        self.assertTrue(status.startswith('200'))
        self.assertNotIn('Content-Security-Policy-Report-Only', headers)
        self.assertNotIn('Content-Security-Policy', headers)

    @override_settings(CSP_MODE='bogus')
    def test_unknown_mode_falls_back_to_report_only(self):
        name, value = csp_header()
        self.assertEqual(name, 'Content-Security-Policy-Report-Only')
        self.assertEqual(value, CSP_POLICY)
