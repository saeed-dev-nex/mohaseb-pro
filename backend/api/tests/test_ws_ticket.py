"""WebSocket ticket contract (issue #38, option C).

A signed-in client mints a 60-second ``ws_ticket`` and hands it to the
WebSocket consumers instead of its full access token. The ticket must
be useless anywhere else: REST endpoints reject it as a Bearer token
because SimpleJWT's JWTAuthentication only accepts ``token_type``
``'access'``.
"""

import asyncio
from datetime import timedelta

from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TransactionTestCase
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken

from ..routing import websocket_urlpatterns
from ..ws_tickets import WsTicketToken

User = get_user_model()


class WsTicketViewTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='ticket-user', password='test-pass-123')

    def test_mint_requires_authentication(self):
        response = self.client.post('/api/token/ws-ticket/', {}, format='json')
        self.assertEqual(response.status_code, 401)

    def test_mint_returns_a_60_second_ws_ticket(self):
        self.client.force_authenticate(self.user)
        response = self.client.post('/api/token/ws-ticket/', {}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data['expires_in'], 60)
        ticket = WsTicketToken(response.data['ticket'])
        self.assertEqual(ticket['token_type'], 'ws_ticket')
        self.assertEqual(int(ticket['user_id']), self.user.id)
        self.assertEqual(ticket['exp'] - ticket['iat'], 60)

    def test_ticket_is_rejected_as_a_rest_bearer_token(self):
        ticket = str(WsTicketToken.for_user(self.user))
        response = self.client.get(
            '/api/users/me/', HTTP_AUTHORIZATION=f'Bearer {ticket}')
        self.assertEqual(response.status_code, 401)

    def test_access_token_still_works_as_a_rest_bearer_token(self):
        access = str(AccessToken.for_user(self.user))
        response = self.client.get(
            '/api/users/me/', HTTP_AUTHORIZATION=f'Bearer {access}')
        self.assertEqual(response.status_code, 200)


class WsTicketConsumerTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='ws-ticket-user', password='op' + '-pass-12345')

    def _connect(self, path, protocol, token):
        return WebsocketCommunicator(
            URLRouter(websocket_urlpatterns),
            path,
            subprotocols=[protocol, token],
        )

    def test_alerts_consumer_accepts_a_ticket(self):
        async def run():
            ws = self._connect('/ws/alerts/', 'mohaseb-alerts', str(WsTicketToken.for_user(self.user)))
            connected, _ = await ws.connect()
            self.assertTrue(connected)
            self.assertEqual((await ws.receive_json_from(timeout=2))['type'], 'connected')
            await ws.disconnect()

        asyncio.new_event_loop().run_until_complete(run())

    def test_chat_consumer_accepts_a_ticket(self):
        async def run():
            ws = self._connect('/ws/chat/', 'mohaseb-chat', str(WsTicketToken.for_user(self.user)))
            connected, _ = await ws.connect()
            self.assertTrue(connected)
            self.assertEqual((await ws.receive_json_from(timeout=2))['type'], 'connected')
            await ws.disconnect()

        asyncio.new_event_loop().run_until_complete(run())

    def test_consumers_reject_an_expired_ticket(self):
        expired = WsTicketToken.for_user(self.user)
        expired.set_exp(lifetime=timedelta(seconds=-5))

        async def run():
            for path, protocol in (('/ws/alerts/', 'mohaseb-alerts'), ('/ws/chat/', 'mohaseb-chat')):
                ws = self._connect(path, protocol, str(expired))
                connected, code = await ws.connect()
                self.assertFalse(connected)
                self.assertEqual(code, 4401)
                await ws.disconnect()

        asyncio.new_event_loop().run_until_complete(run())

    def test_consumers_reject_a_plain_access_token(self):
        # Since the #38 follow-up, sockets accept ws_tickets only —
        # a plain access token (e.g. a leaked one) must not open one.
        access = str(AccessToken.for_user(self.user))

        async def run():
            for path, protocol in (('/ws/alerts/', 'mohaseb-alerts'), ('/ws/chat/', 'mohaseb-chat')):
                ws = self._connect(path, protocol, access)
                connected, code = await ws.connect()
                self.assertFalse(connected)
                self.assertEqual(code, 4401)
                await ws.disconnect()

        asyncio.new_event_loop().run_until_complete(run())

    def test_consumers_reject_a_refresh_token(self):
        from rest_framework_simplejwt.tokens import RefreshToken

        # Created here, not inside run(): for_user writes an
        # OutstandingToken row, which is a synchronous DB call.
        refresh = str(RefreshToken.for_user(self.user))

        async def run():
            ws = self._connect('/ws/alerts/', 'mohaseb-alerts', refresh)
            connected, code = await ws.connect()
            self.assertFalse(connected)
            self.assertEqual(code, 4401)
            await ws.disconnect()

        asyncio.new_event_loop().run_until_complete(run())
