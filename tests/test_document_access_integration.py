import unittest
from types import SimpleNamespace

from fastapi import HTTPException

from delivery_notes import build_delivery_notes_router
from receipts import build_receipts_router


class FakeQuery:
    def __init__(self, db, table):
        self.db = db
        self.table = table
        self.filters = {}

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def order(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def maybe_single(self):
        return self

    def execute(self):
        if self.table == "crm_profiles":
            row = self.db.profiles.get(self.filters.get("user_id"))
            return SimpleNamespace(data=row if row and row.get("is_active") else None)
        if self.table == "crm_delivery_notes":
            rows = [
                row for row in self.db.notes
                if all(row.get(key) == value for key, value in self.filters.items())
            ]
            if "id" in self.filters:
                return SimpleNamespace(data=rows[0] if rows else None)
            return SimpleNamespace(data=rows)
        if self.table == "crm_delivery_note_items":
            rows = [
                row for row in self.db.items
                if all(row.get(key) == value for key, value in self.filters.items())
            ]
            if "id" in self.filters:
                return SimpleNamespace(data=rows[0] if rows else None)
            return SimpleNamespace(data=rows)
        return SimpleNamespace(data=[])


class FakeDB:
    def __init__(self, role="master", user_id="master-1"):
        self.profiles = {
            user_id: {
                "user_id": user_id, "full_name": user_id,
                "role": role, "is_active": True,
            }
        }
        self.notes = [
            {"id": "note-own", "created_by": "master-1", "status": "draft",
             "file_path": "own.pdf"},
            {"id": "note-other", "created_by": "master-2", "status": "draft",
             "file_path": "other.pdf"},
        ]
        self.items = [
            {"id": "item-other", "delivery_note_id": "note-other"}
        ]

    def table(self, name):
        return FakeQuery(self, name)


class AuthClient:
    class Auth:
        @staticmethod
        def get_user(_token):
            return SimpleNamespace(user=SimpleNamespace(id="master-1"))

    auth = Auth()


class DocumentAccessIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.router = build_delivery_notes_router(self.db, AuthClient())
        self.endpoints = {
            (route.path, tuple(sorted(route.methods or []))): route.endpoint
            for route in self.router.routes
        }

    def endpoint(self, path, method):
        return self.endpoints[(path, (method,))]

    def master(self):
        return {"user_id": "master-1", "role": "master"}

    def test_master_list_is_scoped_to_creator(self):
        result = self.endpoint("/api/delivery-notes", "GET")(user=self.master())
        self.assertEqual([row["id"] for row in result], ["note-own"])

    def test_master_can_open_own_note(self):
        result = self.endpoint("/api/delivery-notes/{delivery_note_id}", "GET")(
            "note-own", user=self.master()
        )
        self.assertEqual(result["id"], "note-own")

    def test_master_cannot_open_another_masters_note_or_file(self):
        detail = self.endpoint("/api/delivery-notes/{delivery_note_id}", "GET")
        file_view = self.endpoint("/api/delivery-notes/{delivery_note_id}/file", "GET")
        for endpoint in (detail, file_view):
            with self.subTest(endpoint=endpoint.__name__):
                with self.assertRaises(HTTPException) as caught:
                    endpoint("note-other", user=self.master())
                self.assertEqual(caught.exception.status_code, 404)

    def test_master_cannot_edit_or_add_items_to_another_masters_note(self):
        update = self.endpoint("/api/delivery-notes/{delivery_note_id}", "PATCH")
        add_item = self.endpoint("/api/delivery-notes/{delivery_note_id}/items", "POST")
        body = SimpleNamespace(model_dump=lambda **_kwargs: {})
        for endpoint in (update, add_item):
            with self.subTest(endpoint=endpoint.__name__):
                with self.assertRaises(HTTPException) as caught:
                    endpoint("note-other", body, user=self.master())
                self.assertEqual(caught.exception.status_code, 404)

    def test_master_cannot_edit_or_delete_another_masters_item(self):
        update = self.endpoint("/api/delivery-notes/items/{item_id}", "PATCH")
        delete = self.endpoint("/api/delivery-notes/items/{item_id}", "DELETE")
        body = SimpleNamespace(model_dump=lambda **_kwargs: {})
        with self.assertRaises(HTTPException) as caught_update:
            update("item-other", body, user=self.master())
        self.assertEqual(caught_update.exception.status_code, 404)
        with self.assertRaises(HTTPException) as caught_delete:
            delete("item-other", user=self.master())
        self.assertEqual(caught_delete.exception.status_code, 404)

    def test_receipt_access_is_limited_to_active_owner_and_manager(self):
        for role in ("owner", "manager"):
            db = FakeDB(role=role)
            router = build_receipts_router(db, AuthClient())
            dependency = next(
                dep.call for route in router.routes
                for dep in route.dependant.dependencies
                if getattr(dep.call, "__name__", "") == "current_receipt_user"
            )
            self.assertEqual(dependency(authorization="Bearer test")["role"], role)

        db = FakeDB(role="master")
        router = build_receipts_router(db, AuthClient())
        dependency = next(
            dep.call for route in router.routes
            for dep in route.dependant.dependencies
            if getattr(dep.call, "__name__", "") == "current_receipt_user"
        )
        with self.assertRaises(HTTPException) as caught:
            dependency(authorization="Bearer test")
        self.assertEqual(caught.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
