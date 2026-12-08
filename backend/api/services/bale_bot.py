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

from django.conf import settings

API_ROOT = 'https://tapi.bale.ai'


def _call(method, payload, token):
    url = f'{API_ROOT}/bot{token}/{method}'
    data = json.dumps(payload).encode('utf-8')
    request = urllib.request.Request(
        url, data=data, headers={'Content-Type': 'application/json'}, method='POST'
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        # Never let the token-bearing URL leak through the exception.
        raise RuntimeError(f'Bale API returned HTTP {exc.code}') from None


def send_message(chat_id, text, token=None):
    """Send a text message; returns the decoded API body (``ok`` flag inside).

    Raises ValueError without a token and RuntimeError on HTTP failures.
    """
    token = (token if token is not None else getattr(settings, 'BALE_BOT_TOKEN', '') or '').strip()
    if not token:
        raise ValueError('DJANGO_BALE_BOT_TOKEN is not set')
    return _call('sendMessage', {'chat_id': chat_id, 'text': text}, token)
