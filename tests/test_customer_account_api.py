import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

# Import the application with inert test credentials; tests replace external clients.
os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_ANON_KEY", "test-anon-key")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")

import main
from pydantic import ValidationError


class FakeQuery:
    def __init__(self, db, table):
        self.db = db
        self.table_name = table
        self.mode = "select"
        self.payload = None
        self.filters = []
        self.single = False
        self.sort = None
        self.limit_count = None

    def select(self, *_args, **_kwargs):
        self.mode = "select"
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def maybe_single(self):
        self.single = True
        return self

    def in_(self, key, values):
        self.filters.append((key, set(values)))
        return self

    def update(self, payload):
        self.mode = "update"
        self.payload = payload
        return self

    def delete(self):
        self.mode = "delete"
        return self

    def insert(self, payload):
        self.mode = "insert"
        self.payload = payload
        return self

    def order(self, key, desc=False):
        self.sort = (key, desc)
        return self

    def limit(self, count):
        self.limit_count = count
        return self

    def execute(self):
        rows = self.db.tables.setdefault(self.table_name, [])
        if self.mode == "insert":
            row = dict(self.payload)
            row["id"] = f"customer-{len(rows) + 1}"
            rows.append(row)
            return SimpleNamespace(data=[row])

        selected = [
            row for row in rows
            if all(
                row.get(key) in value if isinstance(value, set) else row.get(key) == value
                for key, value in self.filters
            )
        ]
        if self.mode == "update":
            for row in selected:
                row.update(self.payload)
            return SimpleNamespace(data=selected)
        if self.mode == "delete":
            self.db.tables[self.table_name] = [row for row in rows if row not in selected]
            return SimpleNamespace(data=selected)

        if self.sort:
            key, desc = self.sort
            selected.sort(key=lambda row: row.get(key) or "", reverse=desc)
        if self.limit_count is not None:
            selected = selected[:self.limit_count]
        if self.single:
            return SimpleNamespace(data=selected[0] if selected else None)
        return SimpleNamespace(data=selected)


class FakeDB:
    def __init__(self, tables=None):
        self.tables = tables or {}
        self.fail_service_request_rpc = False

    def table(self, name):
        return FakeQuery(self, name)

    def rpc(self, name, params):
        db = self

        class FakeRpc:
            def execute(self):
                if name != "crm_create_customer_service_request":
                    raise AssertionError("Unexpected RPC: " + name)
                if db.fail_service_request_rpc:
                    raise RuntimeError("Simulated atomic RPC failure")
                orders = db.tables.setdefault("crm_orders", [])
                jobs = db.tables.setdefault("crm_jobs", [])
                order_id = "order-" + str(len(orders) + 1)
                job_id = "job-" + str(len(jobs) + 1)
                order = {
                    "id": order_id,
                    "order_number": 100 + len(orders),
                    "customer_id": params["p_customer_id"],
                    "source": "website",
                    "status": "new",
                    "description": params["p_description"],
                    "total_amount": 0,
                }
                job = {
                    "id": job_id,
                    "order_id": order_id,
                    "title": params["p_title"],
                    "description": params["p_description"],
                    "status": "unassigned",
                    "customer_visible_notes": params["p_customer_visible_notes"],
                }
                orders.append(order)
                jobs.append(job)
                return SimpleNamespace(data=[{
                    "order_id": order_id,
                    "order_number": order["order_number"],
                    "job_id": job_id,
                    "status": "unassigned",
                }])

        return FakeRpc()


class CustomerAccountApiTests(unittest.TestCase):
    def setUp(self):
        self.user_a = SimpleNamespace(
            id="auth-user-a",
            phone="+380501112233",
            email=None,
            user_metadata={"full_name": "Клієнт А", "phone": "+380501112233"},
        )
        self.user_b = SimpleNamespace(
            id="auth-user-b",
            phone="+380502223344",
            email=None,
            user_metadata={"full_name": "Клієнт Б", "phone": "+380502223344"},
        )

    def test_customer_auth_rejects_missing_and_invalid_bearer(self):
        with self.assertRaises(main.HTTPException) as missing:
            main.customer_auth_user(None)
        self.assertEqual(missing.exception.status_code, 401)

        fake_auth = SimpleNamespace(
            auth=SimpleNamespace(get_user=lambda _token: (_ for _ in ()).throw(ValueError("bad token")))
        )
        with patch.object(main, "SUPABASE_AUTH", fake_auth):
            with self.assertRaises(main.HTTPException) as invalid:
                main.customer_auth_user("Bearer invalid")
        self.assertEqual(invalid.exception.status_code, 401)

    def test_customer_auth_accepts_valid_token_without_staff_profile(self):
        fake_auth = SimpleNamespace(
            auth=SimpleNamespace(get_user=lambda token: SimpleNamespace(user=self.user_a))
        )
        with patch.object(main, "SUPABASE_AUTH", fake_auth):
            result = main.customer_auth_user("Bearer valid-customer-token")
        self.assertEqual(result.id, self.user_a.id)

    def test_profile_creation_is_idempotent_for_same_auth_user(self):
        db = FakeDB({
            "crm_customers": [],
            "crm_customer_registrations": [{
                "auth_user_id": self.user_a.id, "phone": self.user_a.phone,
                "full_name": "Клієнт А", "status": "approved",
            }],
        })
        with patch.object(main, "DB", db):
            first = main.customer_account_profile(self.user_a)
            second = main.customer_account_profile(self.user_a)
        self.assertTrue(first["ok"])
        self.assertEqual(first["customer_id"], second["customer_id"])
        self.assertEqual(len(db.tables["crm_customers"]), 1)
        self.assertEqual(db.tables["crm_customers"][0]["auth_user_id"], self.user_a.id)

    def test_profile_requires_phone_in_auth_or_server_created_metadata(self):
        db = FakeDB({"crm_customers": []})
        no_phone = SimpleNamespace(id="auth-no-phone", phone=None, email=None, user_metadata={})
        with patch.object(main, "DB", db):
            with self.assertRaises(main.HTTPException) as error:
                main.customer_account_profile(no_phone)
        self.assertEqual(error.exception.status_code, 403)
        self.assertEqual(db.tables["crm_customers"], [])


    def test_profile_uses_server_created_registration_phone_not_editable_metadata(self):
        db = FakeDB({
            "crm_customers": [],
            "crm_customer_registrations": [{
                "auth_user_id": "auth-metadata-phone", "phone": "+380501234567",
                "full_name": "Клієнт Реєстрація", "status": "approved",
            }],
        })
        metadata_user = SimpleNamespace(
            id="auth-metadata-phone", phone=None, email="customer-abc@accounts.maximum-plus.invalid",
            user_metadata={"full_name": "Клієнт Метадані", "phone": "+380509999999"},
        )
        with patch.object(main, "DB", db):
            result = main.customer_account_profile(metadata_user)
        self.assertTrue(result["ok"])
        self.assertEqual(db.tables["crm_customers"][0]["phone"], "+380501234567")
        self.assertIsNone(db.tables["crm_customers"][0]["email"])


    def test_profile_rejects_pending_registration(self):
        db = FakeDB({
            "crm_customers": [],
            "crm_customer_registrations": [{
                "auth_user_id": self.user_a.id, "phone": self.user_a.phone,
                "full_name": "Клієнт А", "status": "pending",
            }],
        })
        with patch.object(main, "DB", db):
            with self.assertRaises(main.HTTPException) as error:
                main.customer_account_profile(self.user_a)
        self.assertEqual(error.exception.status_code, 403)
        self.assertEqual(db.tables["crm_customers"], [])

    def test_orders_are_isolated_to_authenticated_customer(self):
        db = FakeDB({
            "crm_customer_registrations": [
                {"auth_user_id": self.user_a.id, "status": "approved"},
                {"auth_user_id": self.user_b.id, "status": "approved"},
            ],
            "crm_customers": [
                {"id": "customer-a", "auth_user_id": self.user_a.id},
                {"id": "customer-b", "auth_user_id": self.user_b.id},
            ],
            "crm_orders": [
                {"id": "order-a", "customer_id": "customer-a", "order_number": 101, "created_at": "2026-12-01"},
                {"id": "order-b", "customer_id": "customer-b", "order_number": 202, "created_at": "2026-12-02"},
            ],
        })
        with patch.object(main, "DB", db):
            result = main.customer_account_orders(self.user_a)
        self.assertEqual([row["order_number"] for row in result], [101])
        self.assertTrue(all(row["customer_id"] == "customer-a" for row in db.tables["crm_orders"] if row["id"] == "order-a"))


    def test_orders_reject_pending_registration(self):
        db = FakeDB({
            "crm_customer_registrations": [{
                "auth_user_id": self.user_a.id, "status": "pending",
            }],
            "crm_customers": [{
                "id": "customer-a", "auth_user_id": self.user_a.id,
            }],
            "crm_orders": [{
                "id": "order-a", "customer_id": "customer-a", "order_number": 101,
            }],
        })
        with patch.object(main, "DB", db):
            with self.assertRaises(main.HTTPException) as error:
                main.customer_account_orders(self.user_a)
        self.assertEqual(error.exception.status_code, 403)

    def test_customer_checkout_uses_server_prices_and_creates_new_crm_order(self):
        db = FakeDB({
            "crm_customer_registrations": [{
                "auth_user_id": self.user_a.id, "status": "approved",
            }],
            "crm_customers": [{"id": "customer-a", "auth_user_id": self.user_a.id}],
            "crm_products": [{
                "id": "product-a", "name": "Змішувач", "sku": "SKU-1",
                "price": "12.50", "is_active": True, "stock_quantity": 1,
            }],
            "crm_orders": [],
        })
        body = main.CustomerOrderIn(
            items=[main.CustomerOrderItemIn(product_id="product-a", quantity=2)],
            city="Миколаїв", address="Вулиця Тестова, 1", notes="Передзвонити",
        )
        with patch.object(main, "DB", db):
            result = main.create_customer_web_order(body, self.user_a)
        self.assertTrue(result["ok"])
        self.assertEqual(result["total_amount"], 25.0)
        order = db.tables["crm_orders"][0]
        self.assertEqual(order["customer_id"], "customer-a")
        self.assertEqual(order["source"], "website")
        self.assertEqual(order["status"], "new")
        self.assertIn("Змішувач", order["description"])
        self.assertIn("Передзвонити", order["description"])

    def test_customer_checkout_rejects_unapproved_registration(self):
        db = FakeDB({
            "crm_customer_registrations": [{
                "auth_user_id": self.user_a.id, "status": "pending",
            }],
            "crm_customers": [{"id": "customer-a", "auth_user_id": self.user_a.id}],
            "crm_products": [{"id": "product-a", "name": "Товар", "price": 10, "is_active": True}],
            "crm_orders": [],
        })
        body = main.CustomerOrderIn(items=[main.CustomerOrderItemIn(product_id="product-a", quantity=1)])
        with patch.object(main, "DB", db):
            with self.assertRaises(main.HTTPException) as error:
                main.create_customer_web_order(body, self.user_a)
        self.assertEqual(error.exception.status_code, 403)
        self.assertEqual(db.tables["crm_orders"], [])

    def test_delivery_installation_request_creates_order_and_unassigned_master_task(self):
        db = FakeDB({
            "crm_customer_registrations": [{"auth_user_id": self.user_a.id, "status": "approved"}],
            "crm_customers": [{"id": "customer-a", "auth_user_id": self.user_a.id, "full_name": "Клієнт А", "phone": self.user_a.phone}],
            "crm_orders": [],
            "crm_jobs": [],
        })
        body = main.CustomerServiceRequestIn(
            service_type="both",
            city="Миколаїв",
            address="Вулиця Тестова, 15",
            preferred_date="2027-01-10",
            preferred_time="після 15:00",
            notes="Потрібно встановити бойлер",
        )
        with patch.object(main, "DB", db):
            result = main.create_customer_service_request(body, self.user_a)
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "unassigned")
        self.assertEqual(len(db.tables["crm_orders"]), 1)
        self.assertEqual(len(db.tables["crm_jobs"]), 1)
        order = db.tables["crm_orders"][0]
        job = db.tables["crm_jobs"][0]
        self.assertEqual(order["customer_id"], "customer-a")
        self.assertEqual(order["source"], "website")
        self.assertIn("Вулиця Тестова, 15", order["description"])
        self.assertIn("Потрібно встановити бойлер", order["description"])
        self.assertEqual(job["order_id"], order["id"])
        self.assertEqual(job["status"], "unassigned")
        self.assertIn("Менеджер MAXIMUM+", job["customer_visible_notes"])

    def test_delivery_installation_request_rpc_failure_creates_no_partial_records(self):
        db = FakeDB({
            "crm_customer_registrations": [{"auth_user_id": self.user_a.id, "status": "approved"}],
            "crm_customers": [{"id": "customer-a", "auth_user_id": self.user_a.id, "full_name": "Клієнт А", "phone": self.user_a.phone}],
            "crm_orders": [],
            "crm_jobs": [],
        })
        db.fail_service_request_rpc = True
        body = main.CustomerServiceRequestIn(service_type="delivery", address="Вулиця Тестова, 15")
        with patch.object(main, "DB", db):
            with self.assertRaises(main.HTTPException) as error:
                main.create_customer_service_request(body, self.user_a)
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual(db.tables["crm_orders"], [])
        self.assertEqual(db.tables["crm_jobs"], [])

    def test_delivery_installation_request_rejects_pending_customer(self):
        db = FakeDB({
            "crm_customer_registrations": [{"auth_user_id": self.user_a.id, "status": "pending"}],
            "crm_customers": [{"id": "customer-a", "auth_user_id": self.user_a.id}],
            "crm_orders": [],
            "crm_jobs": [],
        })
        body = main.CustomerServiceRequestIn(service_type="delivery", address="Вулиця Тестова, 15")
        with patch.object(main, "DB", db):
            with self.assertRaises(main.HTTPException) as error:
                main.create_customer_service_request(body, self.user_a)
        self.assertEqual(error.exception.status_code, 403)
        self.assertEqual(db.tables["crm_orders"], [])
        self.assertEqual(db.tables["crm_jobs"], [])

    def test_customer_service_requests_are_isolated_to_authenticated_customer(self):
        db = FakeDB({
            "crm_customer_registrations": [
                {"auth_user_id": self.user_a.id, "status": "approved"},
                {"auth_user_id": self.user_b.id, "status": "approved"},
            ],
            "crm_customers": [
                {"id": "customer-a", "auth_user_id": self.user_a.id},
                {"id": "customer-b", "auth_user_id": self.user_b.id},
            ],
            "crm_orders": [
                {"id": "order-a", "customer_id": "customer-a", "source": "website", "order_number": 11,
                 "description": "ЗАЯВКА НА ДОСТАВКУ ТА МОНТАЖ\\nПослуга: Доставка", "created_at": "2027-01-01"},
                {"id": "order-b", "customer_id": "customer-b", "source": "website", "order_number": 22,
                 "description": "ЗАЯВКА НА ДОСТАВКУ ТА МОНТАЖ\\nПослуга: Монтаж", "created_at": "2027-01-02"},
            ],
            "crm_jobs": [
                {"id": "job-a", "order_id": "order-a", "title": "Доставка", "status": "unassigned", "created_at": "2027-01-01"},
                {"id": "job-b", "order_id": "order-b", "title": "Монтаж", "status": "completed", "created_at": "2027-01-02"},
            ],
        })
        with patch.object(main, "DB", db):
            result = main.customer_service_requests(self.user_a)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["id"], "job-a")
        self.assertEqual(result[0]["order_number"], 11)

    def test_public_catalog_exposes_only_active_products(self):
        db = FakeDB({"crm_products": [
            {"id": "active", "name": "Активний", "is_active": True},
            {"id": "inactive", "name": "Неактивний", "is_active": False},
        ]})
        with patch.object(main, "DB", db):
            result = main.public_products()
        self.assertEqual([row["id"] for row in result], ["active"])


    def test_orders_are_empty_when_customer_profile_is_not_linked(self):
        db = FakeDB({"crm_customers": [], "crm_orders": []})
        with patch.object(main, "DB", db):
            self.assertEqual(main.customer_account_orders(self.user_a), [])


    def test_customer_registration_requires_twelve_character_password(self):
        with self.assertRaises(ValidationError):
            main.CustomerRegistrationIn(
                full_name="Тестовий клієнт",
                phone="+380501234567",
                password="Short-123",
            )
        accepted = main.CustomerRegistrationIn(
            full_name="Тестовий клієнт",
            phone="+380501234567",
            password="Longer-Password-123!",
        )
        self.assertEqual(accepted.password, "Longer-Password-123!")

if __name__ == "__main__":
    unittest.main()
