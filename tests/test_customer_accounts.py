import unittest
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from customer_accounts import CustomerProfileIn, ensure_customer_profile, list_customer_orders, build_customer_account_router


class FakeQuery:
    def __init__(self, db, table_name):
        self.db, self.table_name = db, table_name
        self.action, self.values, self.filters = "select", {}, []
        self.limit_count, self.single, self.columns = None, False, None

    def select(self, columns):
        self.action = "select"
        self.columns = [x.strip() for x in columns.split(",")]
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

    def order(self, *_args, **_kwargs):
        return self

    def update(self, values):
        self.action, self.values = "update", values
        return self

    def insert(self, values):
        self.action, self.values = "insert", values
        return self

    def execute(self):
        rows = self.db.customers if self.table_name == "crm_customers" else self.db.orders
        if self.action == "insert":
            row = {"id": f"customer-{len(rows)+1}", **self.values}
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
            matched = matched[:self.limit_count]
        if self.columns:
            matched = [{k: v for k, v in row.items() if k in self.columns} for row in matched]
        if self.single:
            return SimpleNamespace(data=matched[0] if matched else None)
        return SimpleNamespace(data=matched)


class FakeDB:
    def __init__(self, customers=None, orders=None):
        self.customers, self.orders = list(customers or []), list(orders or [])

    def table(self, name):
        return FakeQuery(self, name)


def user(user_id="auth-1", email="client@example.com", confirmed=True):
    return SimpleNamespace(
        id=user_id,
        email=email,
        email_confirmed_at="2026-12-30T10:00:00Z" if confirmed else None,
    )



class FakeAuth:
    def __init__(self, auth_user):
        self.auth_user = auth_user
        self.auth = self

    def get_user(self, token):
        if token != "valid-token":
            raise ValueError("invalid token")
        return SimpleNamespace(user=self.auth_user)


class CustomerAccountTests(unittest.TestCase):
    def setUp(self):
        self.body = CustomerProfileIn(
            full_name="Тестовий клієнт", phone="+380501112233", city="Миколаїв"
        )

    def test_create_is_idempotent_and_returns_minimal_profile(self):
        db = FakeDB()
        first = ensure_customer_profile(db, user(), self.body)
        second = ensure_customer_profile(db, user(), self.body)
        self.assertEqual(first, second)
        self.assertEqual(len(db.customers), 1)
        self.assertEqual(db.customers[0]["auth_user_id"], "auth-1")
        self.assertEqual(db.customers[0]["email"], "client@example.com")
        self.assertNotIn("auth_user_id", first)

    def test_unverified_email_is_rejected_before_database_write(self):
        db = FakeDB()
        with self.assertRaises(HTTPException) as error:
            ensure_customer_profile(db, user(confirmed=False), self.body)
        self.assertEqual(error.exception.status_code, 403)
        self.assertEqual(db.customers, [])

    def test_existing_verified_email_card_is_linked(self):
        db = FakeDB([{
            "id": "customer-1", "full_name": "Existing", "phone": "+380501112233",
            "email": "client@example.com", "city": "Миколаїв", "auth_user_id": None,
        }])
        result = ensure_customer_profile(db, user(), self.body)
        self.assertEqual(result["id"], "customer-1")
        self.assertEqual(db.customers[0]["auth_user_id"], "auth-1")

    def test_email_card_linked_to_another_user_is_rejected(self):
        db = FakeDB([{
            "id": "customer-1", "full_name": "Existing", "phone": "+380501112233",
            "email": "client@example.com", "city": "Миколаїв", "auth_user_id": "someone-else",
        }])
        with self.assertRaises(HTTPException) as error:
            ensure_customer_profile(db, user(), self.body)
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(db.customers[0]["auth_user_id"], "someone-else")

    def test_ambiguous_email_matches_are_rejected(self):
        rows = [
            {"id": "customer-1", "full_name": "A", "phone": "+380501112233", "email": "client@example.com", "city": "Миколаїв", "auth_user_id": None},
            {"id": "customer-2", "full_name": "B", "phone": "+380501112233", "email": "client@example.com", "city": "Миколаїв", "auth_user_id": None},
        ]
        db = FakeDB(rows)
        with self.assertRaises(HTTPException) as error:
            ensure_customer_profile(db, user(), self.body)
        self.assertEqual(error.exception.status_code, 409)
        self.assertIsNone(db.customers[0]["auth_user_id"])

    def test_blank_name_and_invalid_phone_are_rejected(self):
        with self.assertRaises(ValidationError):
            CustomerProfileIn(full_name="   ", phone="+380501112233")
        with self.assertRaises(ValidationError):
            CustomerProfileIn(full_name="Valid Name", phone="123")

    def test_orders_are_isolated_to_authenticated_customer(self):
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

    def test_orders_are_unavailable_without_linked_profile(self):
        with self.assertRaises(HTTPException) as error:
            list_customer_orders(FakeDB(), user())
        self.assertEqual(error.exception.status_code, 404)

    def test_full_customer_profile_and_order_api_flow(self):
        db = FakeDB()
        app = FastAPI()
        app.include_router(build_customer_account_router(db, FakeAuth(user())))
        client = TestClient(app)

        profile = client.post(
            "/api/customer-account/profile",
            headers={"Authorization": "Bearer valid-token"},
            json={"full_name": "Тестовий клієнт", "phone": "+380501112233", "city": "Миколаїв"},
        )
        self.assertEqual(profile.status_code, 200)
        self.assertEqual(profile.json()["email"], "client@example.com")
        self.assertEqual(len(db.customers), 1)

        db.orders.append({
            "id": "order-1", "customer_id": db.customers[0]["id"],
            "order_number": 501, "status": "new", "total_amount": 1200,
            "created_at": "2026-12-30T08:00:00Z",
        })
        orders = client.get(
            "/api/customer-account/orders",
            headers={"Authorization": "Bearer valid-token"},
        )
        self.assertEqual(orders.status_code, 200)
        self.assertEqual([item["order_number"] for item in orders.json()], [501])

    def test_api_rejects_unverified_email_and_invalid_token(self):
        db = FakeDB()
        app = FastAPI()
        app.include_router(build_customer_account_router(db, FakeAuth(user(confirmed=False))))
        response = TestClient(app).post(
            "/api/customer-account/profile",
            headers={"Authorization": "Bearer valid-token"},
            json={"full_name": "Тестовий клієнт", "phone": "+380501112233", "city": "Миколаїв"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(db.customers, [])

        app2 = FastAPI()
        app2.include_router(build_customer_account_router(db, FakeAuth(user())))
        response = TestClient(app2).get(
            "/api/customer-account/orders",
            headers={"Authorization": "Bearer invalid-token"},
        )
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
