"""Content-Security-Policy for the single-process production serving.

The SPA documents are served by WhiteNoise in ``core.asgi``, outside
Django's middleware stack, so the header is attached there (see
``SpaWhiteNoise``). This module owns the policy text and the mapping
from ``settings.CSP_MODE`` to the header to send:

- ``report-only`` (default): ``Content-Security-Policy-Report-Only`` —
  browsers report violations but block nothing, so the policy can be
  validated against real use before it can break anything.
- ``enforce``: ``Content-Security-Policy`` — violations are blocked.
- ``off``: no header.

Baseline from issue #44, verified against the app on 2026-11-29:

- ``index.html`` has no inline scripts; the bundle is an external
  module, so ``script-src 'self'`` needs no ``unsafe-inline``/``eval``.
- The Vazirmatn fonts and ``/service-worker.js`` are same-origin.
- PDF previews/downloads and image previews use ``blob:`` URLs
  (``URL.createObjectURL`` in InvoiceDetail/CustomerDetail/Chat/
  Reports), hence ``blob:`` in ``img-src``/``media-src``/``frame-src``.
- React renders inline ``style`` attributes throughout the UI, so
  ``style-src`` keeps ``'unsafe-inline'`` (styles only — script-src
  has none).
- WebSockets connect to the same host over ws:/wss: (LAN deployments
  may be plain HTTP), hence ``connect-src 'self' ws: wss:``.
- ``frame-ancestors 'self'`` matches ``X_FRAME_OPTIONS='SAMEORIGIN'``:
  the app frames its own documents, nobody else frames the app.
"""

from django.conf import settings

CSP_POLICY = '; '.join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self'",
    "media-src 'self' blob:",
    "connect-src 'self' ws: wss:",
    "worker-src 'self'",
    "frame-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'self'",
])

_HEADER_NAMES = {
    'report-only': 'Content-Security-Policy-Report-Only',
    'enforce': 'Content-Security-Policy',
}


def csp_header():
    """Return the ``(name, value)`` CSP header for the configured mode.

    Returns ``None`` when CSP is switched off. Unknown modes cannot
    occur through settings (validated there), but any unrecognized
    value is treated as ``report-only``: visible, never breaking.
    """
    mode = getattr(settings, 'CSP_MODE', 'report-only')
    name = _HEADER_NAMES.get(mode)
    if name is None:
        if mode == 'off':
            return None
        name = _HEADER_NAMES['report-only']
    return name, CSP_POLICY
