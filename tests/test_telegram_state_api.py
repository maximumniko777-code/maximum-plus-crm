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
        self.lower = None
        self.upper = None
        self.offset = 0
        self.end = None

    def select(self, columns):
        self.operation = "select"
        return self

    def gte(self, column, value):
        self.lower = value
        return self

    def lt(self, column, value):
        self.upper = value
        return self

    def order(self, column):
        return self

    def range(self, start, end):
        self.offset = start
        self.end = end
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
                for key, value in sorted(self.db.rows.items())
                if key >= self.lower and key < self.upper
            ]
            if self.end is not None:
                rows = rows[self.offset:self.end + 1]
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
        self.secret_patch = patch.object(main, "TELEGRAM_STATE_API_SECRET", "test-state-secret")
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
        headers = {"X-CRM-Webhook-Secret": "test-state-secret"}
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


    def test_state_api_paginates_without_truncating(self):
        self.db.rows = {
            f"user:{index:04d}": {"index": index}
            for index in range(1001)
        }
        headers = {"X-CRM-Webhook-Secret": "test-state-secret"}
        first = self.client.get(
            "/api/internal/telegram-state",
            headers=headers,
            params={"prefix": "user:", "offset": 0, "limit": 500},
        )
        second = self.client.get(
            "/api/internal/telegram-state",
            headers=headers,
            params={"prefix": "user:", "offset": 500, "limit": 500},
        )
        third = self.client.get(
            "/api/internal/telegram-state",
            headers=headers,
            params={"prefix": "user:", "offset": 1000, "limit": 500},
        )
        self.assertEqual(len(first.json()["items"]), 500)
        self.assertTrue(first.json()["has_more"])
        self.assertEqual(second.json()["next_offset"], 1000)
        self.assertTrue(second.json()["has_more"])
        self.assertEqual(len(third.json()["items"]), 1)
        self.assertFalse(third.json()["has_more"])
        self.assertIsNone(third.json()["next_offset"])

    def test_rejects_oversized_state_payload(self):
        response = self.client.put(
            "/api/internal/telegram-state/user:123",
            headers={"X-CRM-Webhook-Secret": "test-state-secret"},
            json={"payload": {"data": "x" * 70000}},
        )
        self.assertEqual(response.status_code, 413)
        self.assertNotIn("user:123", self.db.rows)

    def test_rejects_excessively_nested_state_payload(self):
        nested = "leaf"
        for _ in range(20):
            nested = {"child": nested}
        response = self.client.put(
            "/api/internal/telegram-state/user:deep",
            headers={"X-CRM-Webhook-Secret": "test-state-secret"},
            json={"payload": nested},
        )
        self.assertEqual(response.status_code, 413)
        self.assertNotIn("user:deep", self.db.rows)

    def test_rejects_invalid_pagination(self):
        headers = {"X-CRM-Webhook-Secret": "test-state-secret"}
        response = self.client.get(
            "/api/internal/telegram-state",
            headers=headers,
            params={"prefix": "user:", "offset": -1},
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.get(
            "/api/internal/telegram-state",
            headers=headers,
            params={"prefix": "user:", "limit": 501},
        )
        self.assertEqual(response.status_code, 400)

    def test_rejects_unapproved_state_prefix(self):
        response = self.client.get(
            "/api/internal/telegram-state",
            headers={"X-CRM-Webhook-Secret": "test-state-secret"},
            params={"prefix": "admin:"},
        )
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
