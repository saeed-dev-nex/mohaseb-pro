"""Short-lived WebSocket-only tickets (issue #38, option C).

The web client used to hand its full 30-minute access token to the two
WebSocket consumers as a subprotocol. Instead, an authenticated client
now mints one of these tickets (60 seconds, ``token_type='ws_ticket'``)
and passes *it* to the socket. A leaked ticket is worth at most a
minute of WebSocket-only access: DRF's ``JWTAuthentication`` only
accepts tokens whose ``token_type`` is ``'access'``, so a ticket is
rejected as a REST Bearer token (covered by tests).

Tickets are deliberately *not* single-use: that would need shared
server state for spent JTIs, and buys little at a 60-second lifetime.
"""

from datetime import timedelta

from rest_framework_simplejwt.tokens import AccessToken

WS_TICKET_LIFETIME = timedelta(seconds=60)


class WsTicketToken(AccessToken):
    token_type = 'ws_ticket'
    lifetime = WS_TICKET_LIFETIME
