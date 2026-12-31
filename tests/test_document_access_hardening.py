import unittest
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from delivery_notes import build_delivery_notes_router
from receipts import build_receipts_router


class FakeQuery:
    def __init__(self, db, table):
        self.db = db
        self.table_name = table
        self.filters = []
        self.operation = "select"
        self.payload = None
        self.single = False

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def order(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def maybe_single(self):
        self.single = True
        return self

    def update(self, payload):
        self.operation, self.payload = "update", payload
        return self

    def delete(self):
        self.operation = "delete"
        return self

    def execute(self):
        rows = self.db.tables.setdefault(self.table_name, [])
        selected = [
            row for row in rows
            if all(row.get(key) == value for key, value in self.filters)
        ]
        if self.operation == "update":
            for row in selected:
                row.update(self.payload)
        elif self.operation == "delete":
            for row in selected:
                rows.remove(row)
        if self.single:
            data = selected[0] if selected else None
        else:
            data = selected
        return SimpleNamespace(data=data)


class FakeStorageBucket:
    def create_signed_url(self, path, _expires_in):
        return {"signedURL": f"https://files.invalid/{path}"}


class FakeStorage:
    def from_(self, _bucket):
        return FakeStorageBucket()


class FakeDatabase:
    def __init__(self):
        self.tables = {
            "crm_profiles": [
                {"user_id": "owner-1", "role": "owner", "is_active": True},
                {"user_id": "manager-1", "role": "manager", "is_active": True},
                {"user_id": "master-1", "role": "master", "is_active": True},
                {"user_id": "master-2", "role": "master", "is_active": True},
            ],
            "crm_delivery_notes": [
                {"id": "dn-owner", "created_by": "owner-1", "status": "draft", "file_path": "owner.pdf"},
                {"id": "dn-master", "created_by": "master-1", "status": "draft", "file_path": "master.pdf"},
                {"id": "dn-other", "created_by": "master-2", "status": "draft", "file_path": "other.pdf"},
            ],
            "crm_delivery_note_items": [
                {"id": "item-master", "delivery_note_id": "dn-master"},
                {"id": "item-other", "delivery_note_id": "dn-other"},
            ],
            "crm_receipts": [],
            "crm_receipt_items": [],
        }
        self.storage = FakeStorage()

    def table(self, name):
        return FakeQuery(self, name)


class FakeAuth:
    def get_user(self, token):
        return SimpleNamespace(user=SimpleNamespace(id=token))


class DocumentAccessHTTPTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDatabase()
        auth = SimpleNamespace(auth=FakeAuth())
        app = FastAPI()
        app.include_router(build_delivery_notes_router(self.db, auth))
        app.include_router(build_receipts_router(self.db, auth))
        self.client = TestClient(app)

    def request_as(self, role_id, method, path, **kwargs):
        return self.client.request(
            method, path, headers={"Authorization": f"Bearer {role_id}"}, **kwargs
        )

    def test_owner_and_manager_can_read_document_lists(self):
        for role_id in ("owner-1", "manager-1"):
            with self.subTest(role=role_id):
                self.assertEqual(self.request_as(role_id, "GET", "/api/receipts").status_code, 200)
                self.assertEqual(self.request_as(role_id, "GET", "/api/delivery-notes").status_code, 200)

    def test_master_cannot_access_supplier_receipts(self):
        for method, path, kwargs in (
            ("GET", "/api/receipts", {}),
            ("GET", "/api/receipts/receipt-1", {}),
            ("GET", "/api/receipts/receipt-1/file", {}),
            ("PATCH", "/api/receipts/receipt-1", {"json": {"notes": "blocked"}}),
            (
                "POST", "/api/receipts/upload",
                {"files": {"file": ("receipt.pdf", b"%PDF-test", "application/pdf")}},
            ),
            (
                "POST", "/api/receipts/receipt-1/items",
                {"json": {"line_no": 1, "product_name": "Test", "quantity": 1, "unit_price": 10}},
            ),
            (
                "PATCH", "/api/receipts/items/receipt-item",
                {"json": {"line_no": 2}},
            ),
            ("DELETE", "/api/receipts/items/receipt-item", {}),
            ("POST", "/api/receipts/receipt-1/confirm", {}),
            ("POST", "/api/receipts/receipt-1/reject", {}),
        ):
            with self.subTest(method=method, path=path):
                response = self.request_as("master-1", method, path, **kwargs)
                self.assertEqual(response.status_code, 403)

    def test_master_delivery_note_list_is_limited_to_own_records(self):
        response = self.request_as("master-1", "GET", "/api/delivery-notes")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["id"] for row in response.json()], ["dn-master"])

    def test_master_can_read_own_note_and_signed_file_only(self):
        own = self.request_as("master-1", "GET", "/api/delivery-notes/dn-master")
        self.assertEqual(own.status_code, 200)
        own_file = self.request_as("master-1", "GET", "/api/delivery-notes/dn-master/file")
        self.assertEqual(own_file.status_code, 200)
        self.assertIn("master.pdf", own_file.json()["url"])

        for path in ("/api/delivery-notes/dn-other", "/api/delivery-notes/dn-other/file"):
            with self.subTest(path=path):
                self.assertEqual(self.request_as("master-1", "GET", path).status_code, 404)

    def test_master_cannot_probe_delivery_note_item_ids(self):
        for method, path, kwargs in (
            ("PATCH", "/api/delivery-notes/items/item-other", {"json": {"line_no": 3}}),
            ("PATCH", "/api/delivery-notes/items/missing-item", {"json": {"line_no": 3}}),
            ("DELETE", "/api/delivery-notes/items/item-other", {}),
            ("DELETE", "/api/delivery-notes/items/missing-item", {}),
        ):
            with self.subTest(method=method, path=path):
                response = self.request_as("master-1", method, path, **kwargs)
                self.assertEqual(response.status_code, 403)

    def test_master_cannot_upload_or_mutate_delivery_notes(self):
        responses = [
            self.request_as(
                "master-1", "POST", "/api/delivery-notes/upload",
                files={"file": ("note.pdf", b"%PDF-test", "application/pdf")},
            ),
            self.request_as("master-1", "PATCH", "/api/delivery-notes/dn-master", json={"notes": "blocked"}),
            self.request_as(
                "master-1", "POST", "/api/delivery-notes/dn-master/items",
                json={"line_no": 1, "product_name": "Test", "quantity": 1, "unit_price": 10},
            ),
            self.request_as("master-1", "PATCH", "/api/delivery-notes/items/item-master", json={"line_no": 2}),
            self.request_as("master-1", "DELETE", "/api/delivery-notes/items/item-master"),
            self.request_as("master-1", "POST", "/api/delivery-notes/dn-master/confirm"),
            self.request_as("master-1", "POST", "/api/delivery-notes/dn-master/reject"),
        ]
        self.assertEqual([response.status_code for response in responses], [403] * len(responses))

    def test_manager_can_edit_delivery_note(self):
        response = self.request_as(
            "manager-1", "PATCH", "/api/delivery-notes/dn-master", json={"notes": "manager update"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.db.tables["crm_delivery_notes"][1]["notes"], "manager update")


if __name__ == "__main__":
    unittest.main()
