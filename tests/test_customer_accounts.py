import unittest
from types import SimpleNamespace

from fastapi import HTTPException
from pydantic import ValidationError

from customer_accounts import CustomerProfileIn, ensure_customer_profile


class FakeQuery:
    def __init__(self, db):
        self.db = db
        self.action = "select"
        self.values = {}
        self.filters = []
        self.limit_count = None
        self.single = False

    def select(self, _columns):
        self.action = "select"
        return self

    def eq(self, key, value):
        self.filters.append((key, "eq", value))
        return self

    def is_(self, key, value):
        self.filters.append((key, "is", value))
        return self

    def limit(self, value):
        self.limit_count = value
        return self

    def maybe_single(self):
        self.single = True
        return self

    def update(self, values):
        self.action = "update"
        self.values = values
        return self

    def insert(self, values):
        self.action = "insert"
        self.values = values
        return self

    def execute(self):
        rows = self.db.customers
        if self.action == "insert":
            row = {"id": f"customer-{len(rows) + 1}", **self.values}
            rows.append(row)
            return SimpleNamespace(data=[row])

        matched = []
        for row in rows:
            ok = True
            for key, op, value in self.filters:
                if op == "eq" and row.get(key) != value:
                    ok = False
                if op == "is" and value == "null" and row.get(key) is not None:
                    ok = False
            if ok:
                matched.append(row)

        if self.action == "update":
            for row in matched:
                row.update(self.values)
            return SimpleNamespace(data=matched)

        if self.limit_count is not None:
            matched = matched[: self.limit_count]
        if self.single:
            return SimpleNamespace(data=matched[0] if matched else None)
        return SimpleNamespace(data=matched)


class FakeDB:
    def __init__(self, customers=None):
        self.customers = list(customers or [])

    def table(self, _name):
        return FakeQuery(self)


def user(user_id="auth-1", phone="+380501112233", confirmed=True):
    return SimpleNamespace(
        id=user_id,
        phone=phone,
        phone_confirmed_at="2026-12-30T10:00:00Z" if confirmed else None,
    )


class CustomerAccountTests(unittest.TestCase):
    def setUp(self):
        self.body = CustomerProfileIn(full_name="Тестовий клієнт", city="Миколаїв")

    def test_create_is_idempotent_and_returns_minimal_profile(self):
        db = FakeDB()
        first = ensure_customer_profile(db, user(), self.body)
        second = ensure_customer_profile(db, user(), self.body)

        self.assertEqual(first, second)
        self.assertEqual(len(db.customers), 1)
        self.assertEqual(db.customers[0]["auth_user_id"], "auth-1")
        self.assertNotIn("auth_user_id", first)

    def test_blank_name_is_rejected(self):
        with self.assertRaises(ValidationError):
            CustomerProfileIn(full_name="   ", city="Миколаїв")

    def test_unverified_phone_is_rejected_before_database_write(self):
        db = FakeDB()
        with self.assertRaises(HTTPException) as error:
            ensure_customer_profile(db, user(confirmed=False), self.body)

        self.assertEqual(error.exception.status_code, 403)
        self.assertEqual(db.customers, [])

    def test_existing_phone_linked_to_another_user_is_rejected(self):
        db = FakeDB([{
            "id": "customer-1",
            "full_name": "Existing",
            "phone": "+380501112233",
            "city": "Миколаїв",
            "auth_user_id": "someone-else",
        }])

        with self.assertRaises(HTTPException) as error:
            ensure_customer_profile(db, user(), self.body)

        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(db.customers[0]["auth_user_id"], "someone-else")

    def test_ambiguous_phone_matches_are_rejected(self):
        rows = [
            {"id": "customer-1", "full_name": "A", "phone": "+380501112233", "city": "Миколаїв", "auth_user_id": None},
            {"id": "customer-2", "full_name": "B", "phone": "+380501112233", "city": "Миколаїв", "auth_user_id": None},
        ]
        db = FakeDB(rows)

        with self.assertRaises(HTTPException) as error:
            ensure_customer_profile(db, user(), self.body)

        self.assertEqual(error.exception.status_code, 409)
        self.assertIsNone(db.customers[0]["auth_user_id"])


if __name__ == "__main__":
    unittest.main()
