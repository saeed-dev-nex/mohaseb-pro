"""Long-poll the shop's Bale bot and answer customers.

    python manage.py bale_bot_poll [--once]

Bale bots cannot be reached by webhook on self-hosted installs (no
public HTTPS endpoint), so updates are pulled with getUpdates long
polling. The offset lives in the database (BaleBotState), so a restart
resumes where the poller stopped. On Windows, run it from Task
Scheduler next to the app launcher (see docs/reminders-delivery.md).

While DJANGO_BALE_BOT_TOKEN is empty the command prints that the bot
is disabled and exits 0. Network failures are logged and retried after
a short backoff instead of crashing the loop.
"""

import time

from django.conf import settings
from django.core.management.base import BaseCommand

from api.models import BaleBotState
from api.services import bale_bot
from api.services.bale_customers import handle_update

POLL_TIMEOUT = 30
ERROR_BACKOFF_SECONDS = 5


class Command(BaseCommand):
    help = 'Long-poll the Bale bot for customer messages (binding + invoice copies).'

    def add_arguments(self, parser):
        parser.add_argument(
            '--once', action='store_true',
            help='Process at most one batch of updates and exit (smoke runs/tests).',
        )

    def handle(self, *args, **options):
        token = (getattr(settings, 'BALE_BOT_TOKEN', '') or '').strip()
        if not token:
            self.stdout.write(
                'Bale bot is disabled: DJANGO_BALE_BOT_TOKEN is empty — nothing to poll.'
            )
            return
        state = BaleBotState.load()
        self.stdout.write(f'Bale bot polling started (offset {state.offset}).')
        while True:
            try:
                body = bale_bot.get_updates(offset=state.offset, timeout=POLL_TIMEOUT, token=token)
            except Exception as exc:  # a dead network must not kill the poller
                self.stderr.write(self.style.ERROR(f'Bale getUpdates failed: {exc}'))
                if options['once']:
                    return
                time.sleep(ERROR_BACKOFF_SECONDS)
                continue
            for update in body.get('result') or []:
                try:
                    handle_update(update)
                except Exception as exc:  # one bad update must not stop the loop
                    self.stderr.write(self.style.ERROR(f'Bale update handling failed: {exc}'))
                update_id = update.get('update_id')
                if update_id is not None and update_id + 1 > state.offset:
                    state.offset = update_id + 1
                    state.save(update_fields=['offset'])
            if options['once']:
                return
