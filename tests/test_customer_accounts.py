import unittest
from types import SimpleNamespace

from fastapi import HTTPException
from pydantic import ValidationError

from customer_accounts import CustomerProfileIn, ensure_customer_profile, list_customer_orders


class FakeQuery:
    def __init__(self, db, table_name):
        self.db = db
        self.table_name = table_name
        self.action = "select"
        self.values = {}
        self.filters = []
        self.limit_count = None
        self.single = False
        self.selected_columns = None

    def select(self, columns):
        self.action = "select"
        self.selected_columns = [part.strip() for part in columns.split(",")]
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

    def order(self, _column, desc=False):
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
        rows = self.db.customers if self.table_name == "crm_customers" else self.db.orders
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
        if self.action == "select" and self.selected_columns:
            matched = [
                {key: value for key, value in row.items() if key in self.selected_columns}
                for row in matched
            ]
        if self.single:
            return SimpleNamespace(data=matched[0] if matched else None)
        return SimpleNamespace(data=matched)


class FakeDB:
    def __init__(self, customers=None, orders=None):
        self.customers = list(customers or [])
        self.orders = list(orders or [])

    def table(self, name):
        return FakeQuery(self, name)


def user(user_id="auth-1", phone="+380501112233", email="client@example.com", confirmed=True):
    return SimpleNamespace(
        id=user_id,
        phone=phone,
        email_confirmed_at="2026-12-30T10:00:00Z" if confirmed else None,
    )


class CustomerAccountTests(unittest.TestCase):
    def setUp(self):
        self.body = CustomerProfileIn(full_name="Тестовий клієнт", phone="+380501112233", city="Миколаїв")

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

    def test_unverified_email_is_rejected_before_database_write(self):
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

    def test_orders_endpoint_helper_returns_only_the_linked_customer_orders(self):
        db = FakeDB(
            customers=[
                {"id": "customer-1", "auth_user_id": "auth-1"},
                {"id": "customer-2", "auth_user_id": "auth-2"},
            ],
            orders=[
                {"id": "order-1", "customer_id": "customer-1", "order_number": 101, "status": "new", "total_amount": 0, "created_at": "2026-12-30"},
                {"id": "order-2", "customer_id": "customer-2", "order_number": 102, "status": "new", "total_amount": 0, "created_at": "2026-12-30"},
            ],
        )

        result = list_customer_orders(db, user())

        self.assertEqual([row["id"] for row in result], ["order-1"])
        self.assertNotIn("customer_id", result[0])
        self.assertNotIn("description", result[0])

    def test_orders_are_unavailable_without_a_linked_customer_profile(self):
        db = FakeDB()

        with self.assertRaises(HTTPException) as error:
            list_customer_orders(db, user())

        self.assertEqual(error.exception.status_code, 404)

    def test_ambiguous_phone_matches_are_rejected(self):
        rows = [
            {"id": "customer-1", "full_name": "A", "phone": "+380501112233", "email": "client@example.com", "city": "Миколаїв", "email": "client@example.com", "auth_user_id": None},
            {"id": "customer-2", "full_name": "B", "phone": "+380501112233", "email": "client@example.com", "city": "Миколаїв", "auth_user_id": None},
        ]
        db = FakeDB(rows)

        with self.assertRaises(HTTPException) as error:
            ensure_customer_profile(db, user(), self.body)

        self.assertEqual(error.exception.status_code, 409)
        self.assertIsNone(db.customers[0]["auth_user_id"])


if __name__ == "__main__":
    unittest.main()
