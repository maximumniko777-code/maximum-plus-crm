import os
import types
import unittest
from unittest.mock import patch

os.environ.setdefault("SUPABASE_URL", "http://127.0.0.1:54321")
os.environ.setdefault("SUPABASE_ANON_KEY", "test-anon-key")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")

from fastapi.testclient import TestClient

import main


class FakeQuery:
    def __init__(self, db):
        self.db = db
        self.operation = None
        self.payload = None
        self.key = None
        self.prefix = None

    def select(self, columns):
        self.operation = "select"
        return self

    def like(self, column, pattern):
        self.prefix = pattern[:-1]
        return self

    def limit(self, value):
        return self

    def upsert(self, payload, on_conflict=None):
        self.operation = "upsert"
        self.payload = payload
        return self

    def delete(self):
        self.operation = "delete"
        return self

    def eq(self, column, value):
        self.key = value
        return self

    def execute(self):
        if self.operation == "select":
            rows = [
                {"state_key": key, "payload": value}
                for key, value in self.db.rows.items()
                if key.startswith(self.prefix)
            ]
            return types.SimpleNamespace(data=rows)
        if self.operation == "upsert":
            self.db.rows[self.payload["state_key"]] = self.payload["payload"]
        elif self.operation == "delete":
            self.db.rows.pop(self.key, None)
        return types.SimpleNamespace(data=[])


class FakeDatabase:
    def __init__(self):
        self.rows = {}

    def table(self, name):
        if name != "crm_telegram_bot_state":
            raise AssertionError("Unexpected table")
        return FakeQuery(self)


class TelegramStateApiTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDatabase()
        self.db_patch = patch.object(main, "DB", self.db)
        self.secret_patch = patch.object(main, "CRM_WEBHOOK_SECRET", "test-secret")
        self.db_patch.start()
        self.secret_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.addCleanup(self.secret_patch.stop)
        self.client = TestClient(main.app)

    def test_requires_shared_secret(self):
        response = self.client.get(
            "/api/internal/telegram-state", params={"prefix": "user:"}
        )
        self.assertEqual(response.status_code, 401)

    def test_round_trip_and_prefix_isolation(self):
        headers = {"X-CRM-Webhook-Secret": "test-secret"}
        saved = self.client.put(
            "/api/internal/telegram-state/user:123",
            headers=headers,
            json={"payload": {"step": "phone"}},
        )
        self.assertEqual(saved.status_code, 200)
        loaded = self.client.get(
            "/api/internal/telegram-state",
            headers=headers,
            params={"prefix": "user:"},
        )
        self.assertEqual(loaded.status_code, 200)
        self.assertEqual(loaded.json()["items"][0]["payload"], {"step": "phone"})

        deleted = self.client.delete(
            "/api/internal/telegram-state/user:123", headers=headers
        )
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(self.db.rows, {})

    def test_rejects_unapproved_state_prefix(self):
        response = self.client.get(
            "/api/internal/telegram-state",
            headers={"X-CRM-Webhook-Secret": "test-secret"},
            params={"prefix": "admin:"},
        )
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
