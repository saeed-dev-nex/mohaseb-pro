"""Thin client for the Bale Bot API (https://tapi.bale.ai).

Bale is a free Iranian messenger whose Bot API mirrors Telegram's: the
bot token travels in the URL path (``/bot<token>/<method>``). Only the
methods the delivery channels need live here; standard library only.

Because the token sits inside the URL, URLs are never logged and errors
are re-raised sanitised — an HTTPError's attributes carry the full URL.
"""

import json
import urllib.error
import urllib.request
import uuid

from django.conf import settings

API_ROOT = 'https://tapi.bale.ai'


def _resolve_token(token):
    token = (token if token is not None else getattr(settings, 'BALE_BOT_TOKEN', '') or '').strip()
    if not token:
        raise ValueError('DJANGO_BALE_BOT_TOKEN is not set')
    return token


def _open(request, timeout):
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        # Never let the token-bearing URL leak through the exception.
        raise RuntimeError(f'Bale API returned HTTP {exc.code}') from None


def _call(method, payload, token, timeout=15):
    url = f'{API_ROOT}/bot{token}/{method}'
    data = json.dumps(payload).encode('utf-8')
    request = urllib.request.Request(
        url, data=data, headers={'Content-Type': 'application/json'}, method='POST'
    )
    return _open(request, timeout)


def send_message(chat_id, text, token=None, reply_markup=None):
    """Send a text message; returns the decoded API body (``ok`` flag inside).

    ``reply_markup`` (e.g. a reply keyboard with a ``request_contact``
    button) is included only when given. Raises ValueError without a
    token and RuntimeError on HTTP failures.
    """
    token = _resolve_token(token)
    payload = {'chat_id': chat_id, 'text': text}
    if reply_markup is not None:
        payload['reply_markup'] = reply_markup
    return _call('sendMessage', payload, token)


def get_updates(offset=0, timeout=30, token=None):
    """Long-poll for updates; returns the decoded API body.

    The HTTP timeout sits above the long-poll ``timeout`` so the server
    — not the client — decides when an empty answer comes back.
    """
    token = _resolve_token(token)
    payload = {'offset': offset, 'timeout': timeout}
    return _call('getUpdates', payload, token, timeout=timeout + 15)


def send_document(chat_id, file_bytes, filename, caption='', token=None):
    """Send a file with a multipart/form-data POST (field ``document``).

    Kept for the future server-side invoice PDF; same sanitised error
    contract as send_message.
    """
    token = _resolve_token(token)
    boundary = f'mohaseb-{uuid.uuid4().hex}'
    parts = []

    def field(name, value):
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
            f'\r\n\r\n{value}\r\n'.encode('utf-8')
        )

    field('chat_id', str(chat_id))
    if caption:
        field('caption', caption)
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="document"; '
        f'filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode('utf-8')
        + file_bytes + b'\r\n'
    )
    parts.append(f'--{boundary}--\r\n'.encode('utf-8'))
    body = b''.join(parts)
    url = f'{API_ROOT}/bot{token}/sendDocument'
    request = urllib.request.Request(
        url, data=body, method='POST',
        headers={'Content-Type': f'multipart/form-data; boundary={boundary}'},
    )
    return _open(request, 30)
