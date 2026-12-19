from django.db import connection
from django.test import TestCase


class DatabaseTests(TestCase):
    def test_postgresql_transaction_locks(self):
        self.assertEqual(connection.vendor, "postgresql")
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(123456)")
            self.assertTrue(cursor.fetchone()[0])
