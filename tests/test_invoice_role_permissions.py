import asyncio
import unittest

from fastapi import HTTPException

from receipts import build_receipts_router
from delivery_notes import build_delivery_notes_router


class InvoiceRolePermissionTests(unittest.TestCase):
    def setUp(self):
        # The master role is allowed to view invoice records but must not mutate
        # financial documents or their line items.
        self.master = {"user_id": "master-1", "role": "master"}

    def _routes(self, builder):
        router = builder(db=None, auth_client=None)
        return {(route.path, method): route.endpoint
                for route in router.routes
                for method in getattr(route, "methods", set())}

    def _assert_forbidden(self, endpoint, *args, **kwargs):
        with self.assertRaises(HTTPException) as error:
            result = endpoint(*args, user=self.master, **kwargs)
            if asyncio.iscoroutine(result):
                asyncio.run(result)
        self.assertEqual(error.exception.status_code, 403)

    def test_master_cannot_mutate_incoming_receipts(self):
        routes = self._routes(build_receipts_router)
        self._assert_forbidden(routes[("/api/receipts/upload", "POST")])
        self._assert_forbidden(routes[("/api/receipts/{receipt_id}", "PATCH")], "receipt-1", None)
        self._assert_forbidden(routes[("/api/receipts/{receipt_id}/items", "POST")], "receipt-1", None)
        self._assert_forbidden(routes[("/api/receipts/items/{item_id}", "PATCH")], "item-1", None)
        self._assert_forbidden(routes[("/api/receipts/items/{item_id}", "DELETE")], "item-1")

    def test_master_cannot_mutate_outgoing_delivery_notes(self):
        routes = self._routes(build_delivery_notes_router)
        self._assert_forbidden(routes[("/api/delivery-notes/upload", "POST")])
        self._assert_forbidden(routes[("/api/delivery-notes/{delivery_note_id}", "PATCH")], "note-1", None)
        self._assert_forbidden(routes[("/api/delivery-notes/{delivery_note_id}/items", "POST")], "note-1", None)
        self._assert_forbidden(routes[("/api/delivery-notes/items/{item_id}", "PATCH")], "item-1", None)
        self._assert_forbidden(routes[("/api/delivery-notes/items/{item_id}", "DELETE")], "item-1")


if __name__ == "__main__":
    unittest.main()
