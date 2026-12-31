import ast
import logging
import pathlib
import types
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


class FakeQuery:
    def __init__(self, result):
        self.result = result
        self.limit_value = None

    def limit(self, value):
        self.limit_value = value
        return self

    def execute(self):
        return self.result


class FakeAdmin:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []
        self.deleted_users = []

    def list_users(self, page, per_page):
        self.calls.append((page, per_page))
        return types.SimpleNamespace(users=self.pages.get(page, []))

    def delete_user(self, user_id):
        self.deleted_users.append(user_id)


class FakeRegistrationQuery:
    def __init__(self, result):
        self.result = result

    def select(self, columns):
        return self

    def eq(self, field, value):
        return self

    def limit(self, value):
        return self

    def execute(self):
        return self.result


class FakeDB:
    def __init__(self, pages, registration_result=None):
        self.auth = types.SimpleNamespace(admin=FakeAdmin(pages))
        self.registration_result = registration_result

    def table(self, name):
        if name != "crm_customer_registrations":
            raise AssertionError(f"Unexpected table: {name}")
        return FakeRegistrationQuery(self.registration_result)


def load_helpers(db=None):
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    wanted = {"optional_row", "find_customer_auth_user_by_email", "cleanup_unlinked_auth_user"}
    helpers = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in wanted
    ]
    if {node.name for node in helpers} != wanted:
        raise AssertionError("Expected customer registration helpers were not found")
    namespace = {"DB": db, "logging": logging}
    module = ast.Module(body=helpers, type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), "main.py", "exec"), namespace)
    return namespace


class CustomerRegistrationEdgeCaseTests(unittest.TestCase):
    def test_optional_row_handles_empty_supabase_response(self):
        helpers = load_helpers()
        self.assertIsNone(helpers["optional_row"](FakeQuery(None)))

    def test_optional_row_returns_first_row_from_list_response(self):
        helpers = load_helpers()
        expected = {"id": "customer-1"}
        query = FakeQuery(types.SimpleNamespace(data=[expected, {"id": "customer-2"}]))
        self.assertEqual(helpers["optional_row"](query), expected)
        self.assertEqual(query.limit_value, 1)

    def test_auth_user_lookup_uses_supported_page_size_and_searches_later_pages(self):
        target = types.SimpleNamespace(
            id="auth-user-123",
            email="customer-test@accounts.maximum-plus.invalid",
        )
        first_page = [
            types.SimpleNamespace(id=f"user-{index}", email=f"user-{index}@example.invalid")
            for index in range(1000)
        ]
        db = FakeDB({1: first_page, 2: [target]})
        helpers = load_helpers(db)

        found = helpers["find_customer_auth_user_by_email"](
            "customer-test@accounts.maximum-plus.invalid"
        )

        self.assertIs(found, target)
        self.assertEqual(db.auth.admin.calls, [(1, 1000), (2, 1000)])

    def test_auth_user_lookup_stops_after_short_empty_page(self):
        db = FakeDB({1: []})
        helpers = load_helpers(db)

        found = helpers["find_customer_auth_user_by_email"](
            "missing@accounts.maximum-plus.invalid"
        )

        self.assertIsNone(found)
        self.assertEqual(db.auth.admin.calls, [(1, 1000)])



    def test_cleanup_keeps_auth_user_when_registration_already_references_it(self):
        db = FakeDB({}, types.SimpleNamespace(data=[{"id": "registration-1"}]))
        helpers = load_helpers(db)

        helpers["cleanup_unlinked_auth_user"]("auth-user-123")

        self.assertEqual(db.auth.admin.deleted_users, [])

    def test_cleanup_deletes_auth_user_only_after_confirming_no_registration(self):
        db = FakeDB({}, types.SimpleNamespace(data=[]))
        helpers = load_helpers(db)

        helpers["cleanup_unlinked_auth_user"]("auth-user-456")

        self.assertEqual(db.auth.admin.deleted_users, ["auth-user-456"])

    def test_cleanup_preserves_auth_user_when_database_cannot_confirm_linkage(self):
        db = FakeDB({}, None)
        helpers = load_helpers(db)

        helpers["cleanup_unlinked_auth_user"]("auth-user-789")

        self.assertEqual(db.auth.admin.deleted_users, [])

if __name__ == "__main__":
    unittest.main()
