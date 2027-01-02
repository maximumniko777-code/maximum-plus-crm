import os
import types
import unittest
from unittest.mock import patch

os.environ.setdefault("SUPABASE_URL", "http://127.0.0.1:54321")
os.environ.setdefault("SUPABASE_ANON_KEY", "test-anon-key")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")

from fastapi.testclient import TestClient

import main


class FakeRpc:
    def __init__(self, rows):
        self.rows = rows

    def execute(self):
        return types.SimpleNamespace(data=self.rows)


class FakeTableQuery:
    def __init__(self, database, table):
        self.database, self.table = database, table
        self.payload = None
        self.filters = []

    def update(self, payload):
        self.payload = payload
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def execute(self):
        self.database.campaign_updates.append((self.table, self.payload, self.filters))
        return types.SimpleNamespace(data=[self.payload])


class FakeDatabase:
    def __init__(self):
        self.calls = []
        self.campaign_updates = []

    def table(self, name):
        return FakeTableQuery(self, name)

    def rpc(self, name, args):
        self.calls.append((name, args))
        return FakeRpc([{
            "order_id": "11111111-1111-4111-8111-111111111111",
            "order_number": 123,
            "customer_id": "22222222-2222-4222-8222-222222222222",
            "already_processed": True,
        }])


class TelegramOrderApiTests(unittest.TestCase):
    def setUp(self):
        self.database = FakeDatabase()
        self.db_patch = patch.object(main, "DB", self.database)
        self.secret_patch = patch.object(main, "CRM_WEBHOOK_SECRET", "test-webhook-secret")
        self.db_patch.start()
        self.secret_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.addCleanup(self.secret_patch.stop)
        self.client = TestClient(main.app)
        self.payload = {
            "full_name": "Тестовий клієнт",
            "phone": "+380501234567",
            "city": "Миколаїв",
            "category": "Побутова техніка",
            "details": "Тестова заявка",
            "telegram_user_id": "123456",
            "telegram_username": "@test_customer",
            "telegram_update_id": 987654321,
        }

    def test_valid_webhook_secret_calls_idempotent_rpc(self):
        response = self.client.post(
            "/api/public/telegram-order",
            headers={"X-CRM-Webhook-Secret": "test-webhook-secret"},
            json=self.payload,
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["order_number"], 123)
        self.assertTrue(response.json()["already_processed"])
        self.assertEqual(len(self.database.calls), 1)
        name, args = self.database.calls[0]
        self.assertEqual(name, "crm_create_telegram_order")
        self.assertEqual(args["p_telegram_update_id"], 987654321)
        self.assertEqual(args["p_telegram_user_id"], "123456")
        self.assertEqual(args["p_telegram_username"], "test_customer")
        self.assertEqual(args["p_phone"], "+380501234567")

    def test_campaign_code_is_saved_on_idempotency_event(self):
        payload = dict(self.payload, campaign_code="winter_myko_2027")
        response = self.client.post(
            "/api/public/telegram-order",
            headers={"X-CRM-Webhook-Secret": "test-webhook-secret"},
            json=payload,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            self.database.campaign_updates,
            [("crm_telegram_order_events",
              {"campaign_code": "winter_myko_2027", "campaign_source": "telegram"},
              [("telegram_update_id", 987654321)])],
        )

    def test_invalid_campaign_code_is_rejected(self):
        payload = dict(self.payload, campaign_code="private user data!")
        response = self.client.post(
            "/api/public/telegram-order",
            headers={"X-CRM-Webhook-Secret": "test-webhook-secret"},
            json=payload,
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.database.calls, [])
        self.assertEqual(self.database.campaign_updates, [])

    def test_missing_or_invalid_secret_does_not_call_rpc(self):
        response = self.client.post("/api/public/telegram-order", json=self.payload)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.database.calls, [])

    def test_missing_update_id_is_rejected_before_rpc(self):
        payload = dict(self.payload)
        payload.pop("telegram_update_id")
        response = self.client.post(
            "/api/public/telegram-order",
            headers={"X-CRM-Webhook-Secret": "test-webhook-secret"},
            json=payload,
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.database.calls, [])


if __name__ == "__main__":
    unittest.main()
