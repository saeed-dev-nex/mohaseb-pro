"""Cheque summary endpoint: unfiltered totals + overdue / due-soon buckets.

The summary cards used to be summed in the browser from the filtered
list, so searching or filtering silently changed the headline totals.
These tests lock the server-side contract the cards now depend on,
including the date boundaries: due today is "due soon", never overdue;
due in exactly 7 days is included, 8 days is not; settled cheques
never count as overdue however old they are.
"""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from api.models import Cheque


class ChequeSummaryTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='chequer', password='test-pass-123')
        self.client.force_authenticate(self.user)
        self.today = timezone.localdate()

    def make(self, amount, *, status='pending', type='incoming', due_offset=30):
        return Cheque.objects.create(
            cheque_number=f'CHQ-{Cheque.objects.count() + 1}',
            bank_name='بانک نمونه',
            amount=Decimal(amount),
            due_date=self.today + timedelta(days=due_offset),
            status=status,
            type=type,
        )

    def summary(self):
        response = self.client.get('/api/cheques/summary/')
        self.assertEqual(response.status_code, 200)
        return response.data

    def test_empty_summary_is_all_zeroes(self):
        data = self.summary()
        self.assertEqual(data['today'], self.today.isoformat())
        for bucket in (
            'incoming_pending', 'outgoing_pending', 'passed',
            'bounced', 'overdue_pending', 'due_soon_pending',
        ):
            self.assertEqual(data[bucket], {'count': 0, 'total': 0}, bucket)

    def test_totals_split_by_status_and_type(self):
        self.make(100000)                                    # incoming pending
        self.make(50000, type='outgoing')                    # outgoing pending
        self.make(70000, status='passed')
        self.make(30000, status='bounced')
        self.make(90000, status='returned')
        data = self.summary()
        self.assertEqual(data['incoming_pending'], {'count': 1, 'total': 100000})
        self.assertEqual(data['outgoing_pending'], {'count': 1, 'total': 50000})
        self.assertEqual(data['passed'], {'count': 1, 'total': 70000})
        self.assertEqual(data['bounced'], {'count': 1, 'total': 30000})

    def test_overdue_and_due_soon_boundaries(self):
        self.make(10000, due_offset=-1)                      # overdue
        self.make(20000, type='outgoing', due_offset=-40)    # overdue too
        self.make(40000, due_offset=0)                       # due today: soon
        self.make(80000, due_offset=7)                       # last soon day
        self.make(160000, due_offset=8)                      # outside window
        self.make(320000, status='passed', due_offset=-90)   # settled: neither
        self.make(640000, status='bounced', due_offset=-90)  # settled: neither
        data = self.summary()
        self.assertEqual(data['overdue_pending'], {'count': 2, 'total': 30000})
        self.assertEqual(data['due_soon_pending'], {'count': 2, 'total': 120000})

    def test_summary_ignores_list_filters(self):
        # The whole point: totals describe every cheque, not the subset
        # the user happens to be looking at.
        self.make(100000)
        self.make(50000, type='outgoing', status='passed')
        filtered = self.client.get('/api/cheques/', {'type': 'incoming'})
        self.assertEqual(len(filtered.data), 1)
        data = self.summary()
        self.assertEqual(data['incoming_pending']['total'], 100000)
        self.assertEqual(data['passed']['total'], 50000)

    def test_summary_requires_authentication(self):
        self.client.force_authenticate(user=None)
        self.assertIn(
            self.client.get('/api/cheques/summary/').status_code, (401, 403))
